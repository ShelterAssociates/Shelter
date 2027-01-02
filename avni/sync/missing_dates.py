"""Houses whose toilet entry has a date the mastersheet lacks: the last step of the nightly sync.

The sync skips an entry that did not change, so a date lost from the mastersheet afterwards (another entry of the house
was voided, or an empty one saved) stays lost and no step fails. This compares our own copy with the toilet table: no
AVNI call, and no toilet row is changed. Left out, because their dates are meant to be empty: cancelled agreements,
shifted material, write-offs, an old form entry of a house on the Tracking form, slums whose sync is off.

A house is named in the nightly mail when it is first found. The first check only gives their number.
"""

from collections import defaultdict

from avni.models import MissingSheetDate
from avni.sync import program_encounters, voided_entries
from mastersheet.models import ToiletConstruction
from mastersheet.writeoff import WRITTEN_OFF
from notification.services import reporting
from survey import slum_sync, versions
from survey.identity import household_number_from
from survey.models import Answer, Record

STEP = "missing_dates"
NEW_EXTRA = "dates_not_in_sheet"
FIRST_EXTRA = "dates_not_in_sheet_before"
NAMED_IN_MAIL = 40
DATES = (
    ("agreement_date", "agreement"),
    ("phase_one_material_date", "1st material"),
    ("phase_two_material_date", "2nd material"),
    ("phase_three_material_date", "door"),
    ("completion_date", "completion"),
)
QUESTIONS = {
    "Date of agreement": "agreement_date",
    "Phase 1 delivery date (latest)": "phase_one_material_date",
    "Phase 2 delivery date (latest)": "phase_two_material_date",
    "Date on which door is given": "phase_three_material_date",
    "Date on which toilet construction is complete": "completion_date",
}
QUESTIONS.update(dict.fromkeys(program_encounters.PHASE_ONE_MATERIALS, "phase_one_material_date"))
QUESTIONS.update(dict.fromkeys(program_encounters.PHASE_TWO_MATERIALS, "phase_two_material_date"))


def after_sync(from_date=None):
    """Bring the list up to date and name the new houses on the step. Returns how many houses are on it."""
    first = not checked_before()
    known = {row.record_uuid: row for row in MissingSheetDate.objects.all()}
    found = find()
    fresh = []
    for item in found:
        dates = " + ".join(item["dates"])
        row = known.pop(item["record_uuid"], None)
        if row is not None and row.dates == dates:
            continue
        if row is None or set(item["dates"]) - set(row.dates.split(" + ")):
            fresh.append("{} {} ({})".format(item["slum_name"].replace(", ", " / "), item["number"], dates))
        MissingSheetDate.objects.update_or_create(record_uuid=item["record_uuid"], defaults={
            "encounter_type": item["encounter_type"], "slum_id": item["slum_id"], "household_number": item["number"], "dates": dates})
    MissingSheetDate.objects.filter(record_uuid__in=list(known)).delete()
    if fresh and first:
        reporting.note(**{FIRST_EXTRA: "{} house{}".format(len(fresh), "" if len(fresh) == 1 else "s")})
    elif fresh:
        more = len(fresh) - NAMED_IN_MAIL
        reporting.note(**{NEW_EXTRA: ", ".join(sorted(fresh)[:NAMED_IN_MAIL]) + (" and {} more".format(more) if more > 0 else "")})
    return len(found)


def checked_before():
    from notification.models import JobStep

    return JobStep.objects.filter(name=STEP, status="success").exists()


def find():
    """[{"record_uuid", "encounter_type", "slum_id", "slum_name", "number", "dates"}] of the entries with a date the sheet lacks."""
    houses = live_entries()
    sheet = {(row.slum_id, household_number_from(row.household_number)): row
             for row in ToiletConstruction.objects.only("slum", "household_number", "status", *[column for column, _ in DATES])}
    answered = answered_columns()
    found = []
    for (slum_id, number), entries in houses.items():
        row = sheet.get((slum_id, number))
        if row is not None and row.status == WRITTEN_OFF:
            continue
        if not any(lacks(row, column) for entry in entries for column in answered.get(entry["id"], ())):
            continue
        given = [(record, voided_entries.toilet_columns(record)) for record in
                 Record.objects.filter(pk__in=[entry["id"] for entry in entries]).select_related("slum").order_by("-record_datetime", "pk")]
        if any(columns.get("agreement_cancelled") or columns.get("written_off_uuid") for _, columns in given):
            continue
        for record, columns in given:
            dates = [label for column, label in DATES if columns.get(column) and lacks(row, column)]
            if dates:
                found.append({"record_uuid": record.external_id, "encounter_type": record.encounter_type, "slum_id": slum_id,
                              "slum_name": record.slum.name, "number": number, "dates": dates})
                break       # the newest entry that has one speaks for the house
    return found


def lacks(row, column):
    return row is None or getattr(row, column) is None


def toilet_records():
    return Record.objects.filter(kind="program_encounter", encounter_type__in=voided_entries.TOILET_FORMS, is_voided=False,
                                 cancel_datetime__isnull=True, record_datetime__isnull=False, slum__isnull=False)


def live_entries():
    """{(slum id, the house's number today): its entries}, only those of the Tracking form when it has one."""
    rows = list(toilet_records().exclude(slum_id__in=slum_sync.disabled_slum_ids())
                .values("id", "subject_external_id", "slum_id", "household_number", "encounter_type", "version"))
    registered = {uuid: (number, voided) for uuid, number, voided in Record.objects.filter(
        kind="subject", external_id__in={row["subject_external_id"] for row in rows}).order_by("version")
        .values_list("external_id", "household_number", "is_voided")}
    houses, cache = defaultdict(list), {}
    for row in rows:
        number, voided = registered.get(row["subject_external_id"], ("", False))
        number = household_number_from(number or row["household_number"])
        if voided or not number or row["version"] != versions.current_version(row["slum_id"], cache):
            continue
        houses[(row["slum_id"], number)].append(row)
    for key, entries in houses.items():
        tracking = [entry for entry in entries if entry["encounter_type"] == voided_entries.TRACKING]
        houses[key] = tracking or entries
    return houses


def answered_columns():
    """{record id: columns its entry may fill}: a quick first look, so that only doubtful houses are read in full."""
    found = defaultdict(set)
    rows = Answer.objects.filter(record__in=toilet_records(), question__name__in=list(QUESTIONS), value_date__isnull=False)
    for record_id, question in rows.values_list("record_id", "question__name"):
        found[record_id].add(QUESTIONS[question])
    return found
