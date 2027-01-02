"""Writes the result of an agreement's check into the house's Tracking or Daily Reporting entry in AVNI: verified, sent
back with the reason, or waiting again. The form reads it: new material, construction and completion can be entered only while the agreement is
verified.

AGREEMENT_CHECK_FROM is the first agreement date the form asks for it (the same day as in the form's rules); empty, AVNI is
told nothing. The write happens after the decision is saved, so a decision never waits for AVNI; what could not be
written is tried again every night."""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from avni import paths
from notification.services import reporting
from survey.models import Record
from verification.models import AGREEMENT, REJECTED, VERIFIED, WITHDRAWN, AgreementCheck, CheckPoint, Event, Item
from verification.services import facts

logger = logging.getLogger(__name__)

STATUS = "Agreement check by the data team"
REASON = "Agreement check - what to correct"
IS_VERIFIED, SENT_BACK, IS_WAITING = "Verified", "Sent back", "Waiting for the data team"
MAX_DAYS = 5
MOST_REASON = 900
OFF = "Saving to AVNI is switched off on this server"


def starts_on():
    value = getattr(settings, "AGREEMENT_CHECK_FROM", None)
    return parse_date(value) if isinstance(value, str) and value else value or None


def reaches(item):
    """Whether this paper's result goes to AVNI: an agreement in a toilet form's entry, while the rule is on."""
    return bool(item.kind == AGREEMENT and starts_on() and item.info.get("source") and encounter_type(item))


def encounter_type(item):
    """The AVNI encounter type that holds this agreement: Tracking or the old Daily Reporting."""
    return {name: kind for kind, name in facts.FORM_NAMES.items()}.get(item.info.get("form"))


def most_days(item):
    """Days older delivery dates can be allowed: only Tracking limits them, Daily Reporting takes 45 days back by itself."""
    return MAX_DAYS if reaches(item) and encounter_type(item) == facts.TRACKING else 0


def days_from(value):
    """Days the team may enter an older delivery date: 0 to MAX_DAYS, None when it is not such a number."""
    if value in (None, ""):
        return 0
    if isinstance(value, bool) or not str(value).isdigit() or int(value) > MAX_DAYS:
        return None
    return int(value)


def oldest_day(today=None):
    """The oldest delivery date the form takes without help: the previous working day."""
    today = today or timezone.localdate()
    return today - timedelta(days={0: 3, 6: 2}.get(today.weekday(), 1))


def state_of(item):
    return {VERIFIED: IS_VERIFIED, REJECTED: SENT_BACK}.get(item.status, IS_WAITING)


def reason_of(item):
    """Why it was sent back, in English and Marathi, with the checker's own words."""
    if item.status != REJECTED:
        return ""
    event = item.events.filter(kind="rejected").last()
    if event is None:
        return ""
    wrong = [code for code, right in event.points.items() if right is False]
    lines = [" / ".join(text for text in (point.text, point.text_mr) if text)
             for point in CheckPoint.objects.filter(kind=AGREEMENT, code__in=wrong).order_by("order", "id")]
    return "; ".join(lines + ([event.comment] if event.comment else []))[:MOST_REASON]


def mark(item, days=0):
    """Note what AVNI must say about this agreement now; nothing is sent here. The row, or None when nothing is due."""
    if not reaches(item):
        return None
    row, state, reason = AgreementCheck.objects.filter(item=item).first(), state_of(item), reason_of(item)
    days = min(days, most_days(item)) if state == IS_VERIFIED else 0
    if row is None:
        recent = (item.facts.get("day") or "") >= starts_on().isoformat()
        # The form waits by itself for a recent agreement; an older one waits only when it is told to.
        holds = state == IS_WAITING and not recent and not item.facts.get("is_cancelled")
        if not (state == SENT_BACK or days or holds or (state == IS_VERIFIED and recent)):
            return None
        row = AgreementCheck(item=item)
    elif not days and (row.state, row.reason, row.record_uuid) == (state, reason, item.info["source"]):
        return row
    row.state, row.reason, row.days, row.record_uuid = state, reason, days, item.info["source"]
    row.asked_on, row.sent_on, row.lifted_until, row.error = timezone.now(), None, None, ""
    row.save()
    return row


def changed_since(item, fetched):
    """Whether the agreement in AVNI is another one than the one that was checked."""
    from sanitation_desk.services import days

    held = fetched.get("observations") or {}
    photos = [held.get(name) or [] for name in facts.AGREEMENT_PHOTOS]
    live = {url for value in photos for url in (value if isinstance(value, list) else [value])}
    day = days.to_day(held.get(facts.AGREEMENT_DATE))
    return live != {photo["url"] for photo in item.facts.get("photos", [])} or bool(day and day.isoformat() != item.facts.get("day"))


def changes_for(row, fetched, today):
    """({concept: value or None to clear}, the day old delivery dates are allowed until)."""
    from sanitation_desk.services import old_date

    held = fetched.get("observations") or {}
    wanted = {STATUS: row.state, REASON: row.reason or None}
    changes = {name: value for name, value in wanted.items() if (held.get(name) or None) != value}
    until, now = row.lifted_until or (old_date.until(row.days, today) if row.days else None), old_date.held(fetched)
    if until is not None and until >= today:
        until = max(until, now or until)
        if until != now:
            changes[old_date.FLAG] = until.isoformat()
    return changes, until


def write(row, api):
    """(error, AVNI's stamp of the entry, the lifted day). Reads the entry, sends only these answers, reads it back."""
    from avni.models import AvniForm
    from avni_console.services import locks, payload, values
    from sanitation_desk.services import live, register, safe_write

    path, item = paths.program_encounter(row.record_uuid), row.item
    fetched = api.get_json(path)
    if (fetched.get("ID") != row.record_uuid or fetched.get("Encounter type") != encounter_type(item)
            or fetched.get("Subject ID") != item.household_uuid):
        return "AVNI answered with another entry", None, None
    if fetched.get("Voided"):
        return "The entry is voided in AVNI", None, None
    if row.state == IS_VERIFIED and changed_since(item, fetched):
        return "The agreement was changed in AVNI after it was read here. It comes back for a check after the next sync", None, None
    changes, until = changes_for(row, fetched, timezone.localdate())
    if not changes:
        return "", live.modified(fetched), until
    form = AvniForm.objects.get(uuid=locks.DAILY if encounter_type(item) == facts.DAILY else locks.TRACKING)
    api.reserve(2)      # the write and its read-back
    body = payload.build_write(form, register.HOUSEHOLD_TYPE, row.record_uuid, fetched,
                               {name: values.CLEAR if value is None else value for name, value in changes.items()}, {})
    response = api.put(body.path, body.body)
    if response.status_code >= 300:
        return "AVNI answered {}: {}".format(response.status_code, (response.text or "")[:300]), None, None
    after = api.get_json(path)
    wrong = safe_write.compare(form, fetched, after, changes, {})
    return ("AVNI does not hold what was sent: " + "; ".join(wrong))[:1000] if wrong else "", live.modified(after), until


def send(row, user=None, api=None):
    """Write one row to AVNI, holding the entry's lock so a save from the Sanitation desk cannot interleave. True when done."""
    from sanitation_desk.services import safe_write

    if row.sent_on is not None:
        return True
    error, stamp, until, asked = OFF, None, None, row.asked_on
    if safe_write.writes_enabled():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(hashtext(%s))", [safe_write.lock_name(row.record_uuid)])
            held = cursor.fetchone()[0]
        try:
            if held:
                error, stamp, until = write(row, api or safe_write.default_api())
            else:
                error = "This entry is being saved by someone else right now"
        except Exception as exc:  # noqa: BLE001 - the decision stands; the write is tried again
            logger.exception("Agreement check of item %s not written to AVNI", row.item_id)
            error = "{}: {}".format(type(exc).__name__, exc)[:1000]
        finally:
            if held:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_unlock(hashtext(%s))", [safe_write.lock_name(row.record_uuid)])
    now = timezone.now()
    # A newer decision made meanwhile keeps its own row values and is sent on its own.
    same = AgreementCheck.objects.filter(pk=row.pk, asked_on=asked)
    if error:
        same.update(error=error, tried_on=now)
    elif same.update(error="", tried_on=now, sent_on=now, lifted_until=until, avni_modified=parse_datetime(stamp or "")):
        words = "AVNI says: " + row.state + (". " + row.reason if row.reason else "")
        if until and row.days:
            words += ". Older delivery dates allowed until " + until.strftime("%d-%m-%Y")
        Event.objects.create(item=row.item, kind="told_avni", step_order=row.item.step_order, user=user,
                             fingerprint=row.item.fingerprint, facts=row.item.facts, comment=words)
    row.refresh_from_db()
    return not error


def overwritten(rows):
    """Rows whose entry was saved in AVNI after our write and lost it: a phone that had not synced sends its own version."""
    rows = {row.record_uuid: row for row in rows}
    records = dict(Record.objects.filter(external_id__in=list(rows), kind="program_encounter", is_voided=False)
                   .values_list("id", "external_id"))
    saved = dict(Record.objects.filter(id__in=list(records)).values_list("external_id", "last_modified_at"))
    answers = facts.read(list(records), (STATUS,))
    return [rows[uuid] for record, uuid in records.items()
            if rows[uuid].avni_modified and saved[uuid] and saved[uuid] > rows[uuid].avni_modified
            and facts.text(answers[record], STATUS) != rows[uuid].state]


def nightly(api=None):
    """After the sync: note what changed, find the writes a phone undid, and send everything that is due."""
    from sanitation_desk.services import budget, safe_write

    if starts_on() is None:
        return 0
    for item in Item.objects.filter(kind=AGREEMENT).exclude(status=WITHDRAWN).select_related("slum"):
        mark(item)
    for row in overwritten(AgreementCheck.objects.filter(sent_on__isnull=False).exclude(item__status=WITHDRAWN)):
        AgreementCheck.objects.filter(pk=row.pk).update(sent_on=None, asked_on=timezone.now())
    if not safe_write.writes_enabled():
        return 0
    api, done = api or budget.Api(safe_write.client()), 0
    for row in AgreementCheck.objects.filter(sent_on__isnull=True).exclude(item__status=WITHDRAWN).select_related("item__slum"):
        with reporting.record(slum=row.item.slum.name, key=row.record_uuid):
            if send(row, api=api):
                done += 1
            else:
                reporting.fail(RuntimeError("House {}: {}".format(row.item.household_number, row.error)))
    return done


def shown(item):
    """What the check screen says about AVNI for one agreement; None when AVNI is not told about it."""
    row = AgreementCheck.objects.filter(item=item).first() if item.kind == AGREEMENT else None
    if row is None:
        return None
    return {"state": row.state, "sent": row.sent_on is not None, "error": row.error,
            "until": row.lifted_until.strftime("%d-%m-%Y") if row.lifted_until else ""}
