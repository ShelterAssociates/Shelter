"""The old reader for days before a city's verification started, and for cities without verification: toilet
construction dates and the Monitoring Form visits of the mastersheet."""

from mastersheet.models import ToiletConstruction
from mastersheet.sheet import monitoring, visits
from mastersheet.sheet.legacy import normalize_household_number
from mastersheet.writeoff import WRITTEN_OFF
from survey.models import Record
from survey.versions import current_version

PHASE_FIELDS = {"p1": "phase_one_material_date", "p2": "phase_two_material_date", "p3": "phase_three_material_date"}


def household_keys(slum_id):
    """{normalised house number: household uuid} of the slum's households."""
    rows = Record.objects.filter(
        slum_id=slum_id, kind="subject", subject_type__in=visits.HOUSEHOLD_TYPES, is_voided=False,
        version=current_version(slum_id),
    ).values_list("household_number", "external_id")
    return {normalize_household_number(number): uuid for number, uuid in rows if number}


def wanted(slum, floor, before=None):
    """Rows for phases given from `floor` up to (not including) `before`: done or due, nothing else."""
    toilets = [row for row in ToiletConstruction.objects.filter(slum=slum)
               if not row.agreement_cancelled and row.status != WRITTEN_OFF]
    if not toilets:
        return []
    found, keys, seen = [], household_keys(slum.id), monitoring.visits_by_house(slum.id)
    for toilet in toilets:
        number = normalize_household_number(toilet.household_number)
        for phase, field in PHASE_FIELDS.items():
            given = getattr(toilet, field)
            if given is None or given < floor or (before is not None and given >= before):
                continue
            status, done_on = monitoring.phase_status(phase, given, False, seen.get(number, []), required_from=floor)
            if status not in (monitoring.DONE, monitoring.DUE):
                continue
            found.append({
                "uuid": keys.get(number) or "no:{}:{}".format(slum.id, number), "number": number, "phase": phase,
                "given": given, "state": "ok" if status == monitoring.DONE else "missing", "visit_day": done_on,
                "visit_uuid": "", "linked": False, "exception": False, "legacy": True,
            })
    return found
