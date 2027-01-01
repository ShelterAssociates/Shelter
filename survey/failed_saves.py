"""Entries that are in the copy although their mastersheet row could not be written, tried again on the next runs.

The copy is stored before the legacy writer runs, so an entry whose save failed would count as unchanged from then on and
never be tried again. The provider names the entries that matter (SyncContext.unsaved); survey.connector keeps them on
this list, reads each one again after the listing of its form, and takes it off once saved. After MAX_TRIES an entry only
stays on the list, named in the run summary for a week, so one bad answer does not fail every night. A change in the
provider, or saving the households again (`resync_households`), tries it once more.

Without the table (new code before `migrate`) the sync goes on: a failed entry loses its last-modified stamp in the copy
instead, so it is never "unchanged", and `waiting` finds it by that.
"""

import logging
from contextlib import contextmanager
from datetime import timedelta

from django.db import DatabaseError, transaction
from django.db.models import F
from django.utils import timezone

from notification.services import reporting
from survey import slum_sync
from survey.models import FailedSave, Record

logger = logging.getLogger(__name__)

MAX_TRIES = 5
GIVEN_UP_EXTRA = "not_saved"
NAMED_FOR = timedelta(days=7)


@contextmanager
def list_or_not():
    """The work on the list, in its own savepoint: when it fails, the sync and the transaction around it go on."""
    try:
        with transaction.atomic():
            yield
    except DatabaseError as exc:
        logger.warning("List of failed saves not used: %s", exc)


def tries_of(external_id, context):
    """How often this entry could not be saved; 0 when it is not on the list. The list is read once per run."""
    if context.failed_saves is None:
        context.failed_saves = {}
        with list_or_not():
            context.failed_saves = dict(FailedSave.objects.filter(provider=context.provider.key).values_list("external_id", "tries"))
    return context.failed_saves.get(external_id, 0)


def due(external_id, context):
    return 0 < tries_of(external_id, context) < MAX_TRIES


def on_list(external_id, context):
    """On the list, or marked in the copy while there was no list."""
    return bool(tries_of(external_id, context)) or Record.objects.filter(
        provider=context.provider.key, external_id=external_id, last_modified_at=None).exists()


def settle(kind, encounter_type, external_id, context, failed=False):
    """After a try: the entry goes on the list (or counts one more failure), or comes off it."""
    tries = tries_of(external_id, context)
    context.tried.add(external_id)
    if failed or external_id in context.unsaved:
        context.unsaved.discard(external_id)
        context.failed_saves[external_id] = 0
        with list_or_not():
            row, created = FailedSave.objects.get_or_create(
                provider=context.provider.key, external_id=external_id,
                defaults={"kind": kind, "encounter_type": encounter_type, "house": house_of(external_id, context)})
            if not created:
                FailedSave.objects.filter(pk=row.pk).update(tries=F("tries") + 1, last_failed=timezone.now())
            context.failed_saves[external_id] = tries + 1
        if not context.failed_saves[external_id]:
            Record.objects.filter(pk=getattr(stored(external_id, context), "pk", None)).update(last_modified_at=None)
    elif tries:
        with list_or_not():
            FailedSave.objects.filter(provider=context.provider.key, external_id=external_id).delete()
        del context.failed_saves[external_id]


def stored(external_id, context):
    return Record.objects.filter(provider=context.provider.key, external_id=external_id).order_by("-version").first()


def house_of(external_id, context):
    row = stored(external_id, context)
    return "{} {}".format(row.slum_name.replace(", ", " / "), row.household_number)[:300].strip() if row else ""


def waiting(kind, encounter_type, context):
    """Ids of this form still to try in this run, without those of a slum whose sync is off. Those given up in the last
    week are named on the step."""
    of_form = {"provider": context.provider.key, "kind": kind, "encounter_type": encounter_type}
    ids, rows, given_up = [], [], set()
    with list_or_not():
        rows = list(FailedSave.objects.filter(**of_form).order_by("pk"))
    for row in rows:
        if row.tries < MAX_TRIES:
            ids.append(row.external_id)
            continue
        given_up.add(row.external_id)
        if row.last_failed > timezone.now() - NAMED_FOR:
            reporting.note_slum(GIVEN_UP_EXTRA, row.house or row.external_id)
    ids += Record.objects.filter(last_modified_at=None, **of_form).order_by("pk").values_list("external_id", flat=True)
    off = set(Record.objects.filter(provider=context.provider.key, external_id__in=ids,
                                    slum_id__in=slum_sync.disabled_slum_ids()).values_list("external_id", flat=True))
    return [external_id for external_id in dict.fromkeys(ids) if external_id not in off | given_up | context.tried]
