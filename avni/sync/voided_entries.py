"""A single household entry voided in AVNI (toilet tracking, daily reporting, family factsheet) leaves the mastersheet.

The nightly sync removes a whole voided household with its data (households.remove_voided_household), but a single
voided entry used to stay: its dates in the toilet table and its answers as the household's factsheet. This takes
out what that entry gave, working only from the web app's own copy of AVNI (survey.Record and Answer), so it makes
no AVNI call:

- Toilet table: each column the voided entry gave, that no live entry of the household gives too, takes the value
  of the newest live entry that has one, or is cleared. Status, cancelled and write-off go together: all three come
  from one entry. Rows with no AVNI source (Kobo era, typed in the mastersheet) are never touched.
- Factsheet: if the household shows the voided factsheet, it shows its newest live factsheet instead, or none.

Every change is logged in the Sanitation desk's change log as an "AVNI void" (so it also reaches the 9 AM email).
"""

import json
import logging
import secrets
from datetime import date, datetime, timedelta, timezone

from django.conf import settings
from django.db import transaction
from django.db.models import Q

from graphs.models import HouseholdData
from mastersheet.models import ToiletConstruction
from mastersheet.writeoff import WRITTEN_OFF, frozen_q
from survey.models import Answer, Record

from avni import mappings
from avni.sync import program_encounters

logger = logging.getLogger(__name__)

TRACKING, DAILY, FACTSHEET = "Toilet Material & Construction Tracking", "Daily Reporting", "Family factsheet"
TOILET_FORMS = (TRACKING, DAILY)
ENTRY_TYPES = TOILET_FORMS + (FACTSHEET,)
INDIA = timedelta(hours=5, minutes=30)
STATE = ("status", "agreement_cancelled", "written_off_uuid")       # one entry's word on how far the toilet got


# -- reading an entry back from the copy -------------------------------------------------

def observations(record_id, india=False):
    """{concept name: value} of a stored entry, shaped as AVNI sends it (dates as ISO instants, numbers as numbers).

    india=True gives every date as its day in India instead (YYYY-MM-DD): the app stores a day as the instant of India
    midnight (18:30 UTC the evening before), the console as a bare day, so one day can be stored two ways.
    """
    found = {}
    for name, text, number, moment in Answer.objects.filter(record_id=record_id).order_by("position", "id").values_list(
            "question__name", "value_text", "value_number", "value_date"):
        if moment is not None and india:
            value = (moment.astimezone(timezone.utc) + INDIA).date().isoformat()
        elif moment is not None:
            value = moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        elif number is not None:
            value = int(number) if float(number).is_integer() else number
        else:
            value = text
            if isinstance(text, str) and text[:1] in "[{":
                try:
                    value = json.loads(text)
                except ValueError:
                    pass
        if name in found:
            found[name] = (found[name] if isinstance(found[name], list) else [found[name]]) + [value]
        else:
            found[name] = value
    return found


def toilet_columns(record, india=False, write_off=None):
    """{column: value} the entry gives the toilet table, as the nightly writers work it out; {} when it gives none.
    A False (not cancelled) is not something given. write_off: read a "written off" answer as one (default: the setting)."""
    write_off = settings.WRITE_OFF_FROM_AVNI if write_off is None else write_off
    data = observations(record.pk, india)
    fields = (program_encounters.tracking_fields if record.encounter_type == TRACKING else program_encounters.toilet_construction_fields)(
        data, record.external_id if write_off else None)
    given = {column: plain(value) for column, value in (fields or {}).items() if value not in (None, "", False)}
    if "status" in given:
        given["status"] = str(given["status"])      # the column is text
    return given


def toilet_values(record, write_off=None):
    """(as the writer stores them, with every date as its India day): both readings of one entry."""
    return toilet_columns(record, False, write_off), toilet_columns(record, True, write_off)


def plain(value):
    return value.date() if isinstance(value, datetime) else value


def newest(record):
    stored = Record.objects.filter(external_id=record.external_id, kind="program_encounter").order_by("-version").first()
    return stored


def live_entries(record, kinds, leaving_out, undated=False):
    """The house's live entries of these forms in the copy, newest first: under its registration, and under any other
    registration with the same slum and number (a house registered again keeps its toilet row). undated: also those
    without a visit time."""
    same_house = Q(subject_external_id=record.subject_external_id) | Q(slum_id=record.slum_id, household_number=record.household_number)
    rows = Record.objects.filter(same_house, kind="program_encounter", encounter_type__in=list(kinds),
                                 is_voided=False, cancel_datetime__isnull=True) \
        .exclude(external_id=leaving_out).order_by("-record_datetime", "-last_modified_at", "-external_id")
    if not undated:
        rows = rows.filter(record_datetime__isnull=False)
    kept, seen = [], set()
    for row in rows:
        if row.external_id not in seen:
            seen.add(row.external_id)
            kept.append(row)
    return kept


def entry_of(external_id):
    return Record.objects.filter(kind="program_encounter", external_id=external_id).order_by("-version").first() if external_id else None


def rank(entry):
    """Which of a house's entries counts first: the Tracking form before the old Daily Reporting form, then the later visit."""
    return entry.encounter_type == TRACKING, entry.record_datetime.timestamp() if entry.record_datetime else 0, entry.external_id


def has_newer_agreement(external_id):
    """Whether another live entry of the house counts before this one and has an agreement date. An entry with a comment
    or a visit only does not count against a write-off."""
    record = entry_of(external_id)
    if record is None or record.slum_id is None or not record.household_number:
        return False
    return any(rank(entry) > rank(record) and toilet_columns(entry).get("agreement_date")
               for entry in live_entries(record, TOILET_FORMS, external_id) if entry.version >= record.version)


def has_later_agreement(external_id, day):
    """Whether another live entry of the house, whatever its visit time, has an agreement date after this day."""
    record = entry_of(external_id)
    if record is None or record.slum_id is None or not record.household_number:
        return False
    given = (toilet_columns(entry).get("agreement_date") for entry in live_entries(record, TOILET_FORMS, external_id, undated=True))
    return any(other and (day is None or other > day) for other in given)


def standing_write_off(external_id):
    """All columns of this entry's write-off when it is live, still a write-off and no newer agreement counts; else None."""
    entry = entry_of(external_id)
    if entry is None or entry.is_voided or not toilet_columns(entry).get("written_off_uuid") or has_newer_agreement(external_id):
        return None
    tracking = entry.encounter_type == TRACKING
    fields = (program_encounters.tracking_fields if tracking else program_encounters.toilet_construction_fields)(
        observations(entry.pk), external_id)
    return dict(fields, source_uuid=external_id,
                source_form=ToiletConstruction.FORM_TRACKING if tracking else ToiletConstruction.FORM_DAILY_REPORTING)


def replaces_write_off(external_id, fields, held):
    """Whether this entry takes the place of the write-off made by the entry `held`: a new agreement does, and of two
    write-offs the newer one, but never one without an agreement date before one that has it."""
    mine, theirs = entry_of(external_id), entry_of(held)
    agreement = bool(fields["agreement_date"])
    if mine is None or theirs is None:
        return agreement
    if fields["written_off_uuid"]:
        return (agreement, rank(mine)) > (bool(toilet_columns(theirs).get("agreement_date")), rank(theirs))
    return agreement and rank(mine) > rank(theirs)


# -- taking an entry out ---------------------------------------------------------------

@transaction.atomic
def undo(external_id, apply=True):
    """Take a voided entry's data out of the mastersheet. [{"table", "column", "old", "new", ...}] of what changes."""
    record = Record.objects.filter(kind="program_encounter", external_id=external_id, encounter_type__in=list(ENTRY_TYPES)) \
        .order_by("-version").first()
    if record is None or record.slum_id is None or not record.household_number:
        return []
    if record.encounter_type == FACTSHEET:
        changes = factsheet_changes(record)
    else:
        changes = toilet_changes(record)
    if apply and changes:
        write(record, changes)
    return changes


def toilet_changes(record):
    live = sorted(live_entries(record, TOILET_FORMS, record.external_id), key=lambda entry: entry.encounter_type != TRACKING)
    others = [toilet_values(other) for other in live]       # the Tracking form counts before the old form
    changes = []
    for row in ToiletConstruction.objects.filter(slum_id=record.slum_id, household_number=record.household_number).exclude(frozen_q()):
        # only a row the copy can account for: written by this entry or another entry the copy holds (never a row typed
        # in the mastersheet, from Kobo, or from an entry the copy has not seen)
        if not row.source_uuid or not Record.objects.filter(kind="program_encounter", external_id=row.source_uuid).exists():
            continue
        written_off = row.status == WRITTEN_OFF and row.written_off_uuid == record.external_id
        gave, gave_india = toilet_values(record, written_off)
        for column, value in gave.items():
            if column in STATE:
                continue
            held = plain(getattr(row, column))
            if held not in (value, gave_india.get(column)):
                continue        # not this entry's value
            if any(held in (legacy.get(column), india.get(column)) for legacy, india in others):
                continue        # a live entry gives the same (the same India day counts as the same)
            fallback = next((legacy[column] for legacy, india in others if legacy.get(column) not in (None, "")), None)
            changes.append({"table": "toilet", "row": row.pk, "column": column, "old": held, "new": fallback})
        if gave:
            entries = [(entry.external_id, legacy) for entry, (legacy, india) in zip(live, others)]
            changes += state_changes(record, row, gave, written_off, entries, changes)
    return changes


def state_changes(record, row, gave, written_off, others, date_changes):
    """Status, cancelled and write-off when the voided entry gave them: those of the live entry that counts now, or empty.
    others: [(external id, columns)], first the one that counts first. A write-off that comes back brings its phase dates."""
    gave_status = row.source_uuid == record.external_id and row.status and row.status == gave.get("status")
    if row.status == WRITTEN_OFF and not written_off:
        return []       # another entry's write-off
    # taken over from another entry's write-off, which may count again now, whichever entry saved the row last
    taken_over = row.written_off_uuid and row.written_off_uuid != record.external_id and gave.get("agreement_date")
    if written_off or gave_status or taken_over or (row.agreement_cancelled and gave.get("agreement_cancelled")):
        winner, new = deciding(others)
    elif date_changes and not others and row.status:
        winner, new = None, {}      # nothing live is left to say how far the toilet got: the status goes with the dates
    else:
        return []
    new = dict(new)
    if winner and not new.get("written_off_uuid") and row.written_off_uuid not in (record.external_id, winner):
        new["written_off_uuid"] = row.written_off_uuid      # still a house taken over from a write-off
    changes = [{"table": "toilet", "row": row.pk, "column": column, "old": getattr(row, column), "new": new.get(column)}
               for column in STATE if (getattr(row, column) or None) != new.get(column)]
    if new.get("status") == WRITTEN_OFF:
        now = {change["column"]: change["new"] for change in date_changes if change["row"] == row.pk}
        changes += [{"table": "toilet", "row": row.pk, "column": column, "old": getattr(row, column), "new": new[column]}
                    for column in program_encounters.PHASE_DATES if new.get(column) and not now.get(column, getattr(row, column))]
    return changes


def deciding(others):
    """(external id, columns) of the live entry that says how far the toilet got: the first with a status, but a write-off
    stands unless an entry before it has an agreement date."""
    for position, (external_id, columns) in enumerate(others):
        if columns.get("written_off_uuid"):
            if not any(before.get("agreement_date") for _, before in others[:position]):
                return external_id, columns
            break
    return next(((external_id, columns) for external_id, columns in others if columns.get("status")), (None, {}))


def factsheet_changes(record):
    rows = [row for row in HouseholdData.objects.filter(slum_id=record.slum_id, household_number=record.household_number)
            if (row.ff_data or {}).get("ff_uuid") == record.external_id]
    if not rows:
        return []
    others = live_entries(record, (FACTSHEET,), record.external_id)
    replacement = None
    if others:
        replacement = mappings.map_factsheet_keys(observations(others[0].pk))
        replacement["ff_uuid"] = others[0].external_id
    changes = [{"table": "factsheet", "row": row.pk, "column": "ff_data", "old": (row.ff_data or {}).get("ff_uuid"),
                "new": replacement["ff_uuid"] if replacement else None, "value": replacement} for row in rows]
    # the factsheet dates the toilet table took from it
    done = record.last_modified_at.date() if record.last_modified_at else None
    later_done = others[0].last_modified_at.date() if others and others[0].last_modified_at else None
    for row in ToiletConstruction.objects.filter(slum_id=record.slum_id, household_number=record.household_number).exclude(frozen_q()):
        if done and row.factsheet_done == done:
            changes.append({"table": "toilet", "row": row.pk, "column": "factsheet_done", "old": done, "new": later_done})
    return changes


@transaction.atomic
def write(record, changes):
    toilets = {}
    for change in changes:
        if change["table"] == "toilet":
            toilets.setdefault(change["row"], {})[change["column"]] = change["new"]
        else:
            HouseholdData.objects.filter(pk=change["row"]).update(ff_data=change["value"])
    for row, columns in toilets.items():        # one update a house: a write-off and its uuid go together
        ToiletConstruction.objects.filter(pk=row).update(**columns)
    logger.info("Voided %s %s of house %s in slum %s: %s mastersheet value(s) taken out",
                record.encounter_type, record.external_id, record.household_number, record.slum_id, len(changes))
    log(record, changes)


def log(record, changes):
    """The Sanitation desk's change log: who (nobody: the nightly sync), what, before and after."""
    try:
        from sanitation_desk.models import ChangeSet, FieldChange, RecordChange
    except ImportError:
        return
    change_set = ChangeSet.objects.create(
        user=None, slum_id=record.slum_id, city_id=record.city_id, source="avni_void", status="done", token=secrets.token_hex(24),
        token_spent=True, reason_category="other", record_count=1,
        reason="Voided in AVNI: {} of house {}. What it gave the mastersheet was taken out.".format(record.encounter_type, record.household_number),
        summary="{} mastersheet value(s) taken out".format(len(changes)),
    )
    now = datetime.now(timezone.utc)
    ChangeSet.objects.filter(pk=change_set.pk).update(confirmed_on=now, finished_on=now)
    item = RecordChange.objects.create(
        change_set=change_set, kind="program_encounter", record_uuid=record.external_id, form_uuid="", status="verified",
        label="{}, house {}".format(record.encounter_type, record.household_number), slum_id=record.slum_id,
        household_uuids=record.subject_external_id, household_numbers=record.household_number, plan={},
    )
    for change in changes:
        FieldChange.objects.create(record_change=item, concept_name="Mastersheet {} table: {}".format(change["table"], change["column"]),
                                   old_value=shown(change["old"]), new_value=shown(change["new"]),
                                   action="clear" if change["new"] is None else "set", automatic=True, target="web_app")


def shown(value):
    return value.isoformat() if isinstance(value, date) else value


def voided_in_copy():
    """Every household entry of these forms that the copy holds as voided (one per entry)."""
    ids = Record.objects.filter(kind="program_encounter", is_voided=True, encounter_type__in=list(ENTRY_TYPES)) \
        .values_list("external_id", flat=True).distinct()
    return sorted(set(ids))
