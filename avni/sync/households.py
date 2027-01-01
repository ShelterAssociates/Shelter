"""Household / Structure registration subjects -> graphs.HouseholdData.rhs_data."""

import logging
from collections import namedtuple

from django.conf import settings
from django.utils import timezone

from avni import mappings, paths
from avni.sync import holders, household_checks
from avni.client import AvniError, client
from avni.locations import slum_and_city_ids
from graphs.models import FollowupData, HouseholdData
from mastersheet.models import ToiletConstruction
from mastersheet.writeoff import frozen_q
from notification.services import reporting
from survey import duplicates, versioning
from survey.store import parse_moment

logger = logging.getLogger(__name__)

Household = namedtuple("Household", "city slum number submitted_on record")


def fetch_subject(subject_uuid, api=None):
    return (api or client()).get_json(paths.subject(subject_uuid))


def household_from_record(record):
    """City, slum, household number and last-modified stamp of a subject record."""
    location = record.get("location") or {}
    number = mappings.household_number_from((record.get("observations") or {}).get("First name"))
    return Household(
        city=location.get("City"),
        slum=location.get("Slum"),
        number=number,
        submitted_on=(record.get("audit") or {}).get("Last modified at"),
        record=record,
    )


def fetch_household(subject_uuid, api=None):
    return household_from_record(fetch_subject(subject_uuid, api))


def save_household(record, context=None):
    """Create or update the HouseholdData row for one subject record."""
    observations = mappings.normalize_occupancy(dict(record.get("observations") or {}))
    household = household_from_record(record)
    try:
        if not household.number:
            raise ValueError("subject has no First name (household number)")
        slum_id, city_id = slum_and_city_ids(household.slum, location_id=record.get("Location ID"))
        if not versioning.allows_write(slum_id, parse_moment(household.submitted_on)):
            logger.info("Household %s in %s belongs to a frozen version; live tables left alone",
                        household.number, household.slum)
            return False
        retire_stale_rows(record["ID"], slum_id, city_id, household.number, context)
        existing = HouseholdData.objects.filter(
            household_number=household.number, city_id=city_id, slum_id=slum_id
        )
        if existing.exists():
            state, holder = holder_of(existing, record["ID"], slum_id, household.number, context)
            if held_by_another(existing, record["ID"], slum_id, city_id, household.number, state):
                return False
            if state == VOIDED:
                forget_voided_holder(existing, holder)
            update_household(existing, record, observations)
            if state in (VOIDED, MOVED):
                save_onto_taken_row(record["ID"], context)
        else:
            create_household(slum_id, city_id, record, observations)
        household_checks.flag(existing.first())
        return True
    except Exception as exc:
        logger.error("Household %s in %s not saved: %s", household.number, household.slum, exc)
        reporting.fail(exc)
        return False


# {AVNI id: {row ids}} while a bulk load runs (subject_index); None otherwise.
SUBJECT_ROWS = None


def build_subject_index():
    """Every row's rhs_uuid in one pass (a regular expression in the database, no JSON parsing)."""
    from collections import defaultdict
    from django.db import connection

    index = defaultdict(set)
    with connection.cursor() as cursor:
        cursor.execute("SELECT id, substring(rhs_data::text from '\"rhs_uuid\":\\s*\"([^\"]+)\"') "
                       "FROM graphs_householddata WHERE rhs_data::text LIKE '%%rhs_uuid%%'")
        for row_id, subject_uuid in cursor.fetchall():
            if subject_uuid:
                index[subject_uuid].add(row_id)
    return index


class subject_index(object):
    """For a bulk load: rows_for_subject looks ids up instead of searching the table (about 1 s a search)."""

    def __enter__(self):
        global SUBJECT_ROWS
        SUBJECT_ROWS = build_subject_index()
        return SUBJECT_ROWS

    def __exit__(self, *exc):
        global SUBJECT_ROWS
        SUBJECT_ROWS = None
        return False


def note_subject_row(subject_uuid, row_id):
    """Keep the bulk-load index current when a row gets this AVNI id."""
    if SUBJECT_ROWS is not None and subject_uuid and row_id:
        SUBJECT_ROWS[subject_uuid].add(row_id)


def rows_for_subject(subject_uuid):
    """Every HouseholdData row carrying this subject's uuid (rhs_data is text, so LIKE then confirm)."""
    if SUBJECT_ROWS is not None:
        rows = HouseholdData.objects.filter(id__in=SUBJECT_ROWS.get(subject_uuid, ()))
    else:
        rows = HouseholdData.objects.filter(rhs_data__contains=subject_uuid)
    return [row for row in rows if (row.rhs_data or {}).get("rhs_uuid") == subject_uuid]


def plan_stale_rows(subject_uuid, slum_id, number):
    """Rows this subject left behind after a renumber or slum move in AVNI.

    Returns (row to rename, rows to delete): the newest stale row is renamed
    when the new number has no row yet, every other one is a duplicate.
    """
    stale = [
        row for row in rows_for_subject(subject_uuid)
        if (row.household_number, row.slum_id) != (number, slum_id)
    ]
    stale.sort(key=lambda row: row.submission_date, reverse=True)
    if not stale or HouseholdData.objects.filter(household_number=number, slum_id=slum_id).exists():
        return None, stale
    return stale[0], stale[1:]


def survivors_of(row, leaving, context, location_ids=()):
    """Ids of the other live AVNI households that hold this row's slum and number."""
    number = mappings.household_number_from(row.household_number)
    others = holders.live_households(row.slum_id, number, context, besides=(leaving,), location_ids=location_ids)
    return [other["ID"] for other in others]


def save_survivors(ids, context, own_context):
    """Queue the survivors to be saved in full; a caller outside the sync loop saves them now."""
    from survey import connector

    context.survivors.extend(ids)
    if own_context:
        connector.save_survivors(context)


def removes_all(record):
    """A registration voided on or after settings.AVNI_VOID_REMOVES_ALL_FROM takes everything AVNI holds
    under it along; an earlier void (or no date set) only its answers."""
    start = getattr(settings, "AVNI_VOID_REMOVES_ALL_FROM", None)
    voided_on = ((record.get("audit") or {}).get("Last modified at") or "")[:10]
    return bool(start) and bool(record.get("Voided")) and voided_on >= str(start)[:10]


def remove_records_under(record, row):
    """The family factsheet and toilet progress saved from a voided registration's own AVNI records leave
    with it. A record with no such AVNI id - KoboToolbox era, typed in the mastersheet - stays, and so does an old write-off."""
    from survey.models import Record

    ids = set(Record.objects.filter(provider=household_checks.PROVIDER, kind="program_encounter",
                                    subject_external_id=record["ID"]).values_list("external_id", flat=True))
    if not ids:
        return
    if (row.ff_data or {}).get("ff_uuid") in ids:
        HouseholdData.objects.filter(id=row.id).update(ff_data=None)
        logger.info("Household %s in slum %s: factsheet of voided %s removed", row.household_number, row.slum_id, record["ID"])
    toilets = ToiletConstruction.objects.filter(slum_id=row.slum_id, household_number=row.household_number, source_uuid__in=ids) \
        .exclude(frozen_q())
    if toilets.exists():
        toilets.delete()
        logger.info("Household %s in slum %s: toilet progress of voided %s removed", row.household_number, row.slum_id, record["ID"])


OWN, STILL_THERE, VOIDED, MOVED = "own", "still there", "voided", "moved"


def holder_of(rows, subject_uuid, slum_id, number, context=None):
    """(state, holder's AVNI record) for a household about to be saved onto a row: the row is its OWN (or
    nobody's), or another household's that AVNI has STILL_THERE under this slum and number, has VOIDED,
    or has MOVED elsewhere."""
    holder = (rows.values_list("rhs_data", flat=True).first() or {}).get("rhs_uuid")
    if holder in (None, subject_uuid):
        return OWN, None
    try:
        record = holders.run_context(context).subject(holder)
    except Exception as exc:
        raise holders.NotConfirmed("household {} holding the row not read: {}".format(holder, exc))
    if record.get("Voided"):
        return VOIDED, record
    here = (holders.number_of(record), holders.slum_of(record)) == (number, slum_id)
    return (STILL_THERE if here else MOVED), record


def forget_voided_holder(rows, holder):
    """No answer of a voided household stays on the row its survivor takes: its sanitation follow-ups go
    here, its registration and visit answers in update_household, and (removes_all) the records under it."""
    for row in rows:
        FollowupData.objects.filter(slum_id=row.slum_id, household_number=row.household_number).delete()
        if removes_all(holder):
            remove_records_under(holder, row)


def save_onto_taken_row(subject_uuid, context=None):
    """A household that has taken a row another one left starts from its registration alone, so its
    visits and factsheet are read again too (once: not while it is already being saved in full)."""
    own_context = context is None
    context = holders.run_context(context)
    if subject_uuid not in context.in_full:
        save_survivors([subject_uuid], context, own_context)


def held_by_another(rows, subject_uuid, slum_id, city_id, number, state):
    """True when the row is another household's and AVNI still has it there: the two are flagged as a
    duplicate and the row is left as it is."""
    if state != STILL_THERE:
        return False
    holder = (rows.values_list("rhs_data", flat=True).first() or {}).get("rhs_uuid")
    duplicates.remember_household(household_checks.PROVIDER, slum_id, city_id, number, [subject_uuid, holder])
    logger.warning("Household %s in slum %s not saved for %s: %s still holds the number in AVNI (duplicate)",
                   number, slum_id, subject_uuid, holder)
    reporting.skip(reason="duplicate household")
    return True


def carry_toilet_record(subject_uuid, old_slum_id, old_number, slum_id, number):
    """The toilet progress saved from a household's own Daily Reporting follows it to its new slum and
    number, unless that number has a toilet record already or it is an old write-off. Returns True when it moved."""
    from survey.models import Record

    ids = Record.objects.filter(provider=household_checks.PROVIDER, kind="program_encounter",
                                subject_external_id=subject_uuid).values_list("external_id", flat=True)
    toilets = ToiletConstruction.objects.filter(slum_id=old_slum_id, household_number=old_number, source_uuid__in=list(ids)) \
        .exclude(frozen_q())
    if not toilets.exists() or ToiletConstruction.objects.filter(slum_id=slum_id, household_number=number).exists():
        return False
    toilets.update(slum_id=slum_id, household_number=number)
    logger.info("Toilet progress of household %s in slum %s moved to %s in slum %s (subject %s)",
                old_number, old_slum_id, number, slum_id, subject_uuid)
    return True


def retire_stale_rows(subject_uuid, slum_id, city_id, number, context=None):
    """A renumbered or moved household takes its row and its toilet progress along; another live household
    AVNI still has under the old slum and number is saved again, onto a row of its own."""
    rename, delete = plan_stale_rows(subject_uuid, slum_id, number)
    left = [row for row in ([rename] if rename is not None else []) + delete]
    own_context = context is None and bool(left)
    survivors = []
    if left:
        context = holders.run_context(context)
        for row in left:
            try:
                survivors.extend(survivors_of(row, subject_uuid, context))
            except holders.NotConfirmed as exc:
                logger.warning("Household %s in slum %s: who else holds the number not checked: %s",
                               row.household_number, row.slum_id, exc)
    for row in left:
        carry_toilet_record(subject_uuid, row.slum_id, row.household_number, slum_id, number)
    if rename is not None:
        logger.info("Household %s in slum %s renamed to %s (subject %s)", rename.household_number, rename.slum_id, number, subject_uuid)
        rename.household_number, rename.slum_id, rename.city_id = number, slum_id, city_id
        rename.save(update_fields=["household_number", "slum", "city"])
    for row in delete:
        logger.info("Household %s in slum %s removed: subject %s is now %s in slum %s", row.household_number, row.slum_id, subject_uuid, number, slum_id)
        row.delete()
    if survivors:
        save_survivors(sorted(set(survivors)), context, own_context)
    return len(delete) + int(rename is not None)


def remove_voided_household(record, context=None):
    """A subject voided in AVNI takes its HouseholdData rows with it (matched by uuid, never by number),
    and with each row its members (with their enrolments, follow-ups and summary rows) and follow-up data.
    A row whose slum and number another live AVNI household holds stays and that household is saved onto
    it, keeping no answer of the voided one; a row stays too when AVNI could not be asked. From
    settings.AVNI_VOID_REMOVES_ALL_FROM on, the records under the voided registration go as well."""
    from avni.sync import members

    rows = []
    own_context = context is None
    context = holders.run_context(context)
    context.subjects[record["ID"]] = record
    for row in rows_for_subject(record["ID"]):
        own_location = [record.get("Location ID")] if holders.slum_of(record) == row.slum_id else []
        try:
            survivors = survivors_of(row, record["ID"], context, own_location)
        except holders.NotConfirmed as exc:
            logger.error("Household %s in slum %s kept though %s is voided: %s", row.household_number, row.slum_id, record["ID"], exc)
            continue
        if removes_all(record):
            remove_records_under(record, row)
        if survivors:
            logger.info("Household %s in slum %s kept: %s is voided, %s still holds it in AVNI",
                        row.household_number, row.slum_id, record["ID"], ", ".join(survivors))
            save_survivors(survivors, context, own_context)
        else:
            rows.append(row)
    for row in rows:
        logger.info("Household %s in slum %s removed: subject %s voided", row.household_number, row.slum_id, record["ID"])
        linked = members.linked_member_uuids(row.id)
        row.delete()
        removed = members.remove_household_members(row.slum_id, row.household_number, linked)
        FollowupData.objects.filter(slum_id=row.slum_id, household_number=row.household_number).delete()
        logger.info("Household %s in slum %s: %s member(s) removed with it", row.household_number, row.slum_id, removed)
    return len(rows)


def recheck_voided(context=None):
    """Rows still carrying a household the survey store knows as voided - kept while AVNI could not be
    asked who else holds the number - are checked against AVNI again. Only voids from
    settings.AVNI_VOID_REMOVES_ALL_FROM on: rows of earlier voids are left as they are. Returns the rows removed."""
    from survey import connector
    from survey.models import Record

    start = getattr(settings, "AVNI_VOID_REMOVES_ALL_FROM", None)
    if not start:
        return 0
    voided = Record.objects.filter(provider=household_checks.PROVIDER, kind="subject", is_voided=True,
                                   subject_type__in=holders.HOUSEHOLD_SUBJECT_TYPES,
                                   last_modified_at__gte=registration_datetime(str(start)))
    if not voided.exists():
        return 0
    context = holders.run_context(context)
    held = build_subject_index()
    removed = 0
    for subject_uuid in sorted({uuid for uuid in voided.values_list("external_id", flat=True) if uuid in held}):
        try:
            record = context.subject(subject_uuid)
        except Exception as exc:
            logger.warning("Voided household %s not read again: %s", subject_uuid, exc)
            continue
        if record.get("Voided"):
            removed += remove_voided_household(record, context)
            connector.save_survivors(context)
    return removed


def registration_fields(record):
    return {
        "submission_date": record["audit"]["Last modified at"],
        "created_date": registration_datetime(record["Registration date"]),
    }


def registration_datetime(value):
    """AVNI gives a bare 'YYYY-MM-DD'; store it as local midnight, not a naive datetime."""
    parsed = timezone.datetime.strptime(value[:10], "%Y-%m-%d")
    return timezone.make_aware(parsed)


def create_household(slum_id, city_id, record, observations):
    rhs_data = mappings.merge_rhs_keys({}, observations)
    mappings.apply_household_overrides(rhs_data)
    rhs_data["rhs_uuid"] = record["ID"]
    rhs_data.setdefault("group_og5bx85/Type_of_survey", "RHS")
    row = HouseholdData.objects.create(
        household_number=mappings.household_number_from(observations.get("First name")),
        slum_id=slum_id,
        city_id=city_id,
        rhs_data=rhs_data,
        **registration_fields(record)
    )
    note_subject_row(record["ID"], row.id)


def update_household(existing, record, observations):
    """Merge the answers into the row; a row another AVNI household left (voided, or numbers swapped)
    starts empty."""
    rhs_data = existing.values_list("rhs_data", flat=True)[0] or {}
    if rhs_data.get("rhs_uuid") not in (None, record["ID"]):
        rhs_data = {}
    rhs_data = mappings.normalize_occupancy(rhs_data)
    mappings.apply_household_overrides(observations)
    rhs_data = mappings.merge_rhs_keys(rhs_data, observations)
    if household_checks.in_open_group(record["ID"]):
        for key, concept in mappings.REGISTRATION_ONLY_KEYS.items():
            if concept not in observations:
                rhs_data.pop(key, None)
    rhs_data["rhs_uuid"] = record["ID"]
    rhs_data["group_og5bx85/Type_of_survey"] = "RHS"
    existing.update(rhs_data=rhs_data, **registration_fields(record))
    for row_id in existing.values_list("id", flat=True):
        note_subject_row(record["ID"], row_id)


def sync_households(subject_type, from_date=None, api=None, context=None, locations=None):
    """Pull every Household/Structure subject modified since the window start.

    Runs through survey.connector so the core store is fed in the same pass.
    `locations` limits the pull to those AVNI locations.
    """
    from avni.provider import sync_context
    from survey import connector

    return connector.sync_kind(
        "subject", subject_type, from_date=from_date, context=context or sync_context(api), locations=locations,
    )


def save_household_record(record, context=None):
    """Record one listed subject against the active job step; voided ones are skipped."""
    slum = (record.get("location") or {}).get("Slum")
    if record.get("Voided"):
        reporting.skip(slum=slum, reason="voided")
        remove_voided_household(record, context)
        return False
    number = (record.get("observations") or {}).get("First name")
    with reporting.record(slum=slum, household=number, key=record.get("ID")):
        return save_household(record, context)


def sync_household_by_uuid(subject_uuid, api=None):
    try:
        record = fetch_subject(subject_uuid, api)
    except AvniError as exc:
        logger.error("Subject %s not fetched: %s", subject_uuid, exc)
        return False
    return save_household_record(record)


def sync_households_by_uuid(subject_uuids, api=None):
    return sum(int(sync_household_by_uuid(uuid, api)) for uuid in subject_uuids)


def merge_into_rhs_data(household, data):
    """Merge encounter answers into the household's rhs_data, registering it first if unknown."""
    slum_id, _ = slum_and_city_ids(household.slum, location_id=(household.record or {}).get("Location ID"))
    rows = HouseholdData.objects.filter(slum_id=slum_id, household_number=household.number)
    if not rows.exists():
        save_household(household.record)
        rows = HouseholdData.objects.filter(slum_id=slum_id, household_number=household.number)
    rhs_data = rows.values_list("rhs_data", flat=True)[0] or {}
    rhs_data.update(data)
    rows.update(rhs_data=rhs_data)
