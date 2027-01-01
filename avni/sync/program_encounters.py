"""Program encounters: Family factsheet -> ff_data; Daily Reporting and the
Toilet Material & Construction Tracking form -> ToiletConstruction."""

import logging
from datetime import datetime

import dateparser
from django.conf import settings
from django.db import transaction

from avni import mappings, paths
from avni.client import AvniError, client
from avni.locations import slum_and_city_ids
from avni.sync import households
from graphs.models import HouseholdData
from mastersheet.models import ToiletConstruction
from mastersheet.writeoff import WRITTEN_OFF, frozen_q
from notification.services import reporting

logger = logging.getLogger(__name__)

FAMILY_FACTSHEET = "Family factsheet"
DAILY_REPORTING = "Daily Reporting"
DAILY_REPORTING_TYPES = (DAILY_REPORTING, "Household Level Daily Reporting")
TRACKING = "Toilet Material & Construction Tracking"
TRACKING_STATUS = {
    "Toilet completed": 6,
    "Under construction": 5,
    "Agreement cancelled": 2,
}

SHIFTED = "Is the material is shifted ?"
CANCELLED_ON = "Date on which agreement is cancelled"
WRITE_OFF = "Is the material written off ?"
WRITE_OFF_DATE = "Date material written off"
# Houses a person should look at, named on the step of the run and in the nightly mail (notification.services.email).
SHIFTED_WRITE_OFF_EXTRA = "written_off_but_shifted"
OLD_WRITE_OFF_EXTRA = "old_write_off_new_agreement"
UNUSED_WRITE_OFF_EXTRA = "write_off_not_used"
UNUSED_AGREEMENT_EXTRA = "new_agreement_not_used"

PHASE_DATES = ("septic_tank_date", "phase_one_material_date", "phase_two_material_date", "phase_three_material_date")
PHASE_ONE_MATERIALS = [
    "Date on which bricks are given",
    "Date on which sand is given",
    "Date on which crush sand is given",
    "Date on which river sand is given",
    "Date on which cement is given",
    "Date on which Pre mix plaster are given ?",
    "Date on which Sanala are given ?",
]
PHASE_TWO_MATERIALS = [
    "Date on which other hardware items are given",
    "Date on which pan is given",
    "Date on which Tiles are given",
]
SHIFTED_TO = {
    "p1_material_shifted_to": "House numbers of houses where PHASE 1 material bricks, sand and cement is given",
    "p2_material_shifted_to": "House numbers of houses where PHASE 2 material Hardware is given",
    "p3_material_shifted_to": "House numbers where material is shifted - 3rd Phase",
    "st_material_shifted_to": "House numbers of houses where Septic Tank is given",
}

OLD_FORM_EXTRA = "old_form_houses"

STATUS_AGREEMENT_CANCELLED = 2
STATUS_MATERIAL_NOT_GIVEN = 3
STATUS_UNDER_CONSTRUCTION = 5
STATUS_COMPLETED = 6


def has_answers(record):
    return not record.get("Voided") and bool(record.get("observations"))


def parse_date(value):
    return dateparser.parse(value).date() if value else None


# -- family factsheet ------------------------------------------------------

def sync_family_factsheets(from_date=None, api=None):
    return sync_program_encounters(FAMILY_FACTSHEET, from_date, api)


def save_family_factsheet(record, household):
    """Write ff_data and the factsheet dates on ToiletConstruction."""
    slum_id, city_id = slum_and_city_ids(household.slum, location_id=(household.record or {}).get("Location ID"))
    rows = HouseholdData.objects.filter(household_number=household.number, city_id=city_id, slum_id=slum_id)
    if not rows.exists():
        households.save_household(household.record)
        rows = HouseholdData.objects.filter(household_number=household.number, city_id=city_id, slum_id=slum_id)
    ff_data = mappings.map_factsheet_keys(record["observations"])
    ff_data["ff_uuid"] = record["ID"]
    rows.update(ff_data=ff_data)

    done_on = parse_date(record["audit"]["Last modified at"])
    ToiletConstruction.objects.filter(household_number=household.number, slum_id=slum_id).exclude(frozen_q()).update(
        factsheet_done=done_on, **factsheet_toilet_dates(record["observations"], done_on)
    )


def factsheet_toilet_dates(observations, done_on):
    connected = observations.get("Where the individual toilet is connected ?")
    in_use = observations.get("Use of toilet")
    return {
        "toilet_connected_to": done_on if connected not in (None, "Not connected") else None,
        "use_of_toilet": done_on if in_use is not None else None,
    }


# -- write-off --------------------------------------------------------------

def says_written_off(data):
    return data.get(WRITE_OFF) == "Yes" and CANCELLED_ON in data


def material_shifted(data):
    """Shifted, or a receiving house named: "Phase 1 material shifted to" and the like, or the old form's questions."""
    return str(data.get(SHIFTED) or "").startswith("Yes") or any(
        answer for question, answer in data.items() if "shifted to" in question or question in SHIFTED_TO.values())


def write_off_of(data, entry_uuid):
    """The entry's uuid when it writes the house off (agreement cancelled, material given and not shifted), else None.
    Without a uuid it stays a cancelled agreement: a write-off with no AVNI entry would be an old, frozen one."""
    if not says_written_off(data) or material_shifted(data) or data.get("Date on which toilet construction is complete"):
        return None
    return entry_uuid or None


def name_house(key, slum_name, household_number):
    reporting.note_slum(key, "{} {}".format(slum_name.replace(", ", " / "), household_number))


def entry_fields(reader, data, rows, slum_name, household_number, entry_uuid):
    """What an entry gives the toilet table, or None. Material that left the slum gives nothing, except for the house
    this entry had written off: that one goes back to a cancelled agreement."""
    if settings.WRITE_OFF_FROM_AVNI and says_written_off(data) and material_shifted(data):
        name_house(SHIFTED_WRITE_OFF_EXTRA, slum_name, household_number)
    fields = reader(data, entry_uuid if settings.WRITE_OFF_FROM_AVNI else None)
    undone = rows.filter(status=WRITTEN_OFF, written_off_uuid=entry_uuid).first() if entry_uuid else None
    if undone is not None:
        if fields is None:
            fields = reader(dict(data, **{SHIFTED: "Yes"}))
        if fields is not None and not fields["written_off_uuid"]:
            keep_typed_dates(undone, fields, reader, data)
    return fields


def keep_typed_dates(row, fields, reader, data):
    """An undone write-off loses the phase dates its entry gave; any other date in the row was typed and stays."""
    gave = reader({question: answer for question, answer in data.items() if question not in (CANCELLED_ON, SHIFTED, WRITE_OFF)}) or {}
    for column in PHASE_DATES:
        held, given = getattr(row, column), gave.get(column)
        if fields[column] is None and held and held != (given.date() if isinstance(given, datetime) else given):
            del fields[column]


def left_written_off(rows, slum_name, household_number, fields, entry_uuid):
    """True when this entry must not change the house; it is then counted as skipped. So it is for

    - an old write-off, which no entry changes (the run summary names it when a new agreement runs);
    - another entry's write-off, unless this one is newer and has an agreement date;
    - a write-off with a newer agreement: the newer entry counts, and the run summary names the house;
    - a house a new agreement has taken over from a write-off, when this entry is older than that agreement. Such a row
      keeps `written_off_uuid` while its status is no longer "7".
    """
    from avni.sync import voided_entries

    row = rows.first()
    if row is not None and rows.filter(frozen_q()).exists():
        reason = "written-off house left as it is"
        if fields["agreement_date"] and not fields["agreement_cancelled"] and not fields["written_off_uuid"]:
            name_house(OLD_WRITE_OFF_EXTRA, slum_name, household_number)
            reason += "; it has a new agreement, a person decides"
        reporting.skip_record(slum=slum_name, reason=reason)
        return True
    held = row.written_off_uuid if row is not None else None
    stands = row is not None and row.status == WRITTEN_OFF and held != entry_uuid
    if stands and not voided_entries.replaces_write_off(entry_uuid, fields, held):
        if fields["agreement_date"] and not fields["written_off_uuid"] and (
                row.agreement_date is None or fields["agreement_date"] > row.agreement_date):
            name_house(UNUSED_AGREEMENT_EXTRA, slum_name, household_number)
        reporting.skip_record(slum=slum_name, reason="written off by another entry of the house")
        return True
    if (fields["written_off_uuid"] or (held and row.status != WRITTEN_OFF)) and voided_entries.has_newer_agreement(entry_uuid):
        if fields["written_off_uuid"]:
            name_house(UNUSED_WRITE_OFF_EXTRA, slum_name, household_number)
            if not held:
                rows.update(written_off_uuid=entry_uuid)
        reporting.skip_record(slum=slum_name, reason="a newer agreement of the house counts")
        return True
    if held and held != entry_uuid and not fields["written_off_uuid"]:
        if stands and row.agreement_date and fields["agreement_date"] <= row.agreement_date:
            name_house(UNUSED_WRITE_OFF_EXTRA, slum_name, household_number)     # no new agreement: the two entries disagree
        fields["written_off_uuid"] = held
    elif fields["written_off_uuid"] and voided_entries.has_later_agreement(entry_uuid, fields["agreement_date"]):
        name_house(UNUSED_AGREEMENT_EXTRA, slum_name, household_number)
    return False


def write_off_is_back(rows, slum_name, observations, entry_uuid):
    """A new agreement emptied later: when no entry with an agreement date counts before the write-off any more, the house
    is the write-off again. True when this entry has nothing else to say; it is counted as skipped."""
    from avni.sync import voided_entries

    row = rows.first()
    held = row.written_off_uuid if row is not None else None
    if not held or row.status == WRITTEN_OFF or held == entry_uuid or observations.get("Date of agreement"):
        return False
    fields = voided_entries.standing_write_off(held)
    if fields is None:
        return False
    rows.update(**fields)
    reporting.skip_record(slum=slum_name, reason="no agreement in it any more: the write-off counts again")
    return True


# -- daily reporting -------------------------------------------------------

def sync_daily_reporting(from_date=None, api=None):
    return sync_program_encounters(DAILY_REPORTING, from_date, api)


def on_tracking(slum_id, household_number, subject_uuid=None):
    """Whether the house has a live Tracking entry. A voided one does not count, so voiding it brings the old form back."""
    from survey.models import Record
    from survey.versions import current_version

    entries = Record.objects.filter(kind="program_encounter", encounter_type=TRACKING, version=current_version(slum_id))
    if subject_uuid and entries.filter(subject_external_id=subject_uuid, is_voided=False, cancel_datetime__isnull=True).exists():
        return True
    filled_from = ToiletConstruction.objects.filter(
        slum_id=slum_id, household_number=household_number, source_form=ToiletConstruction.FORM_TRACKING,
    ).values_list("source_uuid", flat=True)
    return any(not entries.filter(external_id=uuid, is_voided=True).exists() for uuid in filled_from)


def save_daily_reporting(observations, slum_name, household_number, source_uuid=None, subject_uuid=None):
    """Upsert the ToiletConstruction row from one Daily Reporting encounter, unless the house is on the Tracking form.

    `source_uuid` is the AVNI program encounter id; the Kobo path passes None.
    """
    slum_id, city_id = slum_and_city_ids(slum_name)
    rows = ToiletConstruction.objects.filter(household_number=household_number, slum_id=slum_id)
    if write_off_is_back(rows, slum_name, observations, source_uuid):
        return False
    fields = entry_fields(toilet_construction_fields, observations, rows, slum_name, household_number, source_uuid)
    if fields is None or len(observations) <= 1:
        return False
    if on_tracking(slum_id, household_number, subject_uuid):
        reporting.note_slum(OLD_FORM_EXTRA, "{} {}".format(slum_name.replace(", ", " / "), household_number))
        return False
    fields["source_form"] = ToiletConstruction.FORM_DAILY_REPORTING
    if left_written_off(rows, slum_name, household_number, fields, source_uuid):
        return False
    if rows.exists():
        if source_uuid:
            fields["source_uuid"] = source_uuid
        rows.update(**fields)
    else:       # the model's save reads the receiving houses as text
        fields.update((key, str(fields[key])) for key in SHIFTED_TO if fields[key] is not None)
        ToiletConstruction.objects.create(
            household_number=household_number, slum_id=slum_id, source_uuid=source_uuid, **fields
        )
    return True


# -- toilet material & construction tracking --------------------------------

def sync_tracking(from_date=None, api=None):
    return sync_program_encounters(TRACKING, from_date, api)


def save_tracking(observations, slum_name, household_number, source_uuid=None):
    """Upsert ToiletConstruction from one Tracking form visit. A date already held is never blanked, except when a
    write-off is undone or a new agreement takes its place."""
    slum_id, city_id = slum_and_city_ids(slum_name)
    rows = ToiletConstruction.objects.filter(household_number=household_number, slum_id=slum_id)
    if write_off_is_back(rows, slum_name, observations, source_uuid):
        return False
    fields = entry_fields(tracking_fields, observations, rows, slum_name, household_number, source_uuid)
    if fields is None:
        return False
    fields["source_form"] = ToiletConstruction.FORM_TRACKING
    if source_uuid:
        fields["source_uuid"] = source_uuid
    if left_written_off(rows, slum_name, household_number, fields, source_uuid):
        return False
    row = rows.first()
    if row is not None:
        rows.update(**tracking_update(row, fields))
    else:
        ToiletConstruction.objects.create(household_number=household_number, slum_id=slum_id, **fields)
    return True


def tracking_update(row, fields):
    """The columns one update of the row sets. Status, write-off and phase dates change together."""
    values = {key: value for key, value in fields.items() if value is not None}
    if row.status != WRITTEN_OFF:
        return dict(values, written_off_uuid=fields["written_off_uuid"])
    if row.written_off_uuid != fields.get("source_uuid"):
        return fields       # a new agreement: nothing of the written-off one stays
    values.update(status=fields["status"], written_off_uuid=fields["written_off_uuid"])
    if not fields["written_off_uuid"]:
        values.update((column, None) for column in PHASE_DATES if column in fields and fields[column] is None)      # see keep_typed_dates
    return values


def tracking_dates(data):
    return {
        "septic_tank_date": parse_date(data.get("Date on which septic tank is given")),
        "phase_one_material_date": parse_date(data.get("Phase 1 delivery date (latest)")),
        "phase_two_material_date": parse_date(data.get("Phase 2 delivery date (latest)")),
        "phase_three_material_date": parse_date(data.get("Date on which door is given")),
    }


def tracking_fields(data, entry_uuid=None):
    """ToiletConstruction columns from the Tracking form, or None when the material left the slum."""
    if data.get(SHIFTED) == "Yes, Outside the Slum" or len(data) <= 1:
        return None
    written_off = write_off_of(data, entry_uuid)
    cancelled = CANCELLED_ON in data and not written_off
    dates = tracking_dates(data)
    fields = {
        "agreement_date": parse_date(data.get("Date of agreement")),
        "agreement_cancelled": cancelled,
        "written_off_uuid": written_off,
        "completion_date": parse_date(data.get("Date on which toilet construction is complete")),
        "toilet_connected_to": parse_date(data.get("Date on whcih toilet is connected to drainage line")),
        "comment": data.get("Comment if any ?"),
        "material_support_type": data.get("Type of material support provided"),
    }
    fields.update(dict.fromkeys(dates) if cancelled else dates)
    fields["status"] = WRITTEN_OFF if written_off else tracking_status(data.get("Construction status"), fields)
    return fields


def tracking_status(answer, fields):
    """The form's own status when it gives one; else the same rule as Daily Reporting."""
    if fields["completion_date"] is not None:
        return STATUS_COMPLETED
    if fields["agreement_cancelled"]:
        return STATUS_AGREEMENT_CANCELLED
    if answer in TRACKING_STATUS:
        return TRACKING_STATUS[answer]
    return construction_status(fields)


def toilet_construction_fields(data, entry_uuid=None):
    """All ToiletConstruction columns derived from the answers, or None when the
    material moved to another slum (nothing to record here)."""
    shifted = data.get(SHIFTED)
    if shifted == "Yes, Outside the Slum":
        return None
    written_off = write_off_of(data, entry_uuid)
    cancelled = CANCELLED_ON in data and not written_off
    shifted_within_slum = shifted == "Yes, Within the Slum"

    def date_unless_shifted(value, shifted_key):
        blocked = cancelled or (shifted_within_slum and SHIFTED_TO[shifted_key] in data)
        return None if blocked or not value else value

    phase_one = latest_date(data, PHASE_ONE_MATERIALS)
    phase_two = latest_date(data, PHASE_TWO_MATERIALS)
    fields = {
        "agreement_date": parse_date(data.get("Date of agreement")),
        "agreement_cancelled": cancelled,
        "septic_tank_date": parse_date(date_unless_shifted(data.get("Date on which septic tank is given"), "st_material_shifted_to")),
        "phase_one_material_date": date_unless_shifted(phase_one, "p1_material_shifted_to"),
        "phase_two_material_date": date_unless_shifted(phase_two, "p2_material_shifted_to"),
        "phase_three_material_date": parse_date(date_unless_shifted(data.get("Date on which door is given"), "p3_material_shifted_to")),
        "completion_date": parse_date(data.get("Date on which toilet construction is complete")),
        "comment": data.get("Comment if any ?"),
    }
    fields.update(shifted_house_numbers(data, cancelled or shifted_within_slum))
    fields["written_off_uuid"] = written_off
    fields["status"] = WRITTEN_OFF if written_off else construction_status(fields)
    return fields


def latest_date(data, keys):
    """Newest of the material dates present, as a naive datetime (legacy column type)."""
    values = sorted((data[key] for key in keys if key in data), reverse=True)
    return dateparser.parse(values[0]).replace(tzinfo=None) if values else None


def shifted_house_numbers(data, shifting_applies):
    numbers = {}
    for field, question in SHIFTED_TO.items():
        value = data.get(question) if shifting_applies else None
        numbers[field] = int(value) if value not in (None, "") else None
    return numbers


def construction_status(fields):
    materials_given = any(
        fields[key] for key in ("phase_one_material_date", "phase_two_material_date", "phase_three_material_date")
    )
    if fields["completion_date"] is not None:
        return STATUS_COMPLETED
    if materials_given and not fields["agreement_cancelled"]:
        return STATUS_UNDER_CONSTRUCTION
    if fields["agreement_date"] is not None and not materials_given and not fields["agreement_cancelled"]:
        return STATUS_MATERIAL_NOT_GIVEN
    if fields["agreement_cancelled"]:
        return STATUS_AGREEMENT_CANCELLED
    return None


# -- shared ----------------------------------------------------------------

@transaction.atomic
def save_program_encounter(record, household):
    """Dispatch one program encounter to its handler. Returns True when something was written. In its own savepoint, so
    one that fails does not end the transaction around it (a city saved again in one go)."""
    encounter_type = record.get("Encounter type")
    if encounter_type == FAMILY_FACTSHEET:
        save_family_factsheet(record, household)
        return True
    if encounter_type in DAILY_REPORTING_TYPES:
        return save_daily_reporting(record["observations"], household.slum, household.number, record.get("ID"),
                                    record.get("Subject ID"))
    if encounter_type == TRACKING:
        return save_tracking(record["observations"], household.slum, household.number, record.get("ID"))
    raise LookupError("Program encounter type {} has no handler".format(encounter_type))


def save_program_encounter_record(record, api=None):
    """Save one listed program encounter against the active job step."""
    if not has_answers(record):
        reporting.skip(reason="voided or empty observations")
        return False
    try:
        household = households.fetch_household(record["Subject ID"], api)
    except AvniError as exc:
        with reporting.record(key=record.get("ID")):
            reporting.fail(exc)
        return False
    with reporting.record(slum=household.slum, household=household.number, key=record.get("ID")):
        try:
            return save_program_encounter(record, household)
        except Exception as exc:
            logger.error("Program encounter %s not saved: %s", record.get("ID"), exc)
            reporting.fail(exc)
            return False


def sync_program_encounters(encounter_type, from_date=None, api=None, context=None):
    """Runs through survey.connector so the core store is fed in the same pass."""
    from avni.provider import sync_context
    from survey import connector

    return connector.sync_kind(
        "program_encounter", "", encounter_type=encounter_type, from_date=from_date,
        context=context or sync_context(api),
    )


def sync_program_encounter_by_uuid(encounter_uuid, api=None):
    api = api or client()
    record = api.get_json(paths.program_encounter(encounter_uuid))
    return save_program_encounter_record(record, api)
