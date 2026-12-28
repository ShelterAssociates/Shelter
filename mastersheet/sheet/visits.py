"""Reads of the survey tables for one slum: live records and their answers, a few queries per slum."""

from collections import defaultdict

from django.utils import timezone

from mastersheet.sheet.legacy import normalize_household_number
from survey.models import Answer, Record
from survey.versions import current_version

MONITORING = "Monitoring Form"
TRACKING = "Toilet Material & Construction Tracking"
DAILY_REPORTING = "Daily Reporting"
DELIVERY_REGISTER = "Material Delivery Register"
HOUSEHOLD_TYPES = ("Household", "Structure", "Detailed Socio Economic Survey")

FIELDS = (
    "id", "external_id", "subject_external_id", "kind", "subject_type", "program", "encounter_type",
    "household_number", "record_datetime", "cancel_datetime", "exit_datetime", "slum_id",
    "last_modified_at",
)


def day(moment):
    """Calendar day of a stored moment, read the way the legacy writers read AVNI dates."""
    return moment.date() if moment else None


def visit_day(moment):
    """Local day a visit was made on."""
    if not moment:
        return None
    return timezone.localtime(moment).date() if timezone.is_aware(moment) else moment.date()


def live(slum_id, **filters):
    """Records of the slum's current version that are not voided, as dicts with a normalised `house`."""
    rows = list(Record.objects.filter(
        slum_id=slum_id, is_voided=False, version=current_version(slum_id), **filters
    ).values(*FIELDS))
    for row in rows:
        row["house"] = normalize_household_number(row["household_number"]) if row["household_number"] else None
    return rows


def done(rows):
    """Visits actually made: not cancelled and dated."""
    return [row for row in rows if row["cancel_datetime"] is None and row["record_datetime"] is not None]


def answers(record_ids, questions=None):
    """{record id: {question name: [values]}}; dates become days, numbers stay numbers, the rest text."""
    found = defaultdict(lambda: defaultdict(list))
    if not record_ids:
        return found
    rows = Answer.objects.filter(record_id__in=list(record_ids))
    if questions:
        rows = rows.filter(question__name__in=list(questions))
    for record_id, name, text, number, moment in rows.order_by("record_id", "position", "id").values_list(
            "record_id", "question__name", "value_text", "value_number", "value_date"):
        if moment is not None:
            value = day(moment)
        elif number is not None:
            value = int(number) if number == int(number) else number
        else:
            value = text
        found[record_id][name].append(value)
    return found


def first(values):
    return values[0] if values else None


def by_house(rows):
    houses = defaultdict(list)
    for row in rows:
        if row["house"]:
            houses[row["house"]].append(row)
    return houses


def latest(rows):
    dated = [row for row in rows if row["record_datetime"]]
    return max(dated, key=lambda row: row["record_datetime"]) if dated else None
