"""Toilet progress left under the number its household had before AVNI renumbered it.

ToiletConstruction is keyed by slum and household number. The sync now carries a household's toilet
record along when AVNI gives it a new number (households.carry_toilet_record); records renumbered
before that stayed behind, so the summary shows the old number as "RHS Not Done" with a toilet and
the new number with no toilet. `manage.py move_renumbered_toilets [--apply]` lists them and moves
each to its household's number: within the slum, when the old number has no household row and the
new number no toilet record. Invoices and funder lists are typed by number and are not changed.
An old write-off stays under its old number (mastersheet/writeoff.py).
"""

from avni.sync import household_checks, households
from graphs.models import HouseholdData
from mastersheet.models import ToiletConstruction
from mastersheet.writeoff import frozen_q
from survey.identity import household_number_from
from survey.models import Record


def left_behind():
    """[(toilet record, its household's row)] where the household's row now carries another number."""
    rows_of = households.build_subject_index()
    household_of = dict(Record.objects.filter(provider=household_checks.PROVIDER, kind="program_encounter")
                        .values_list("external_id", "subject_external_id"))
    found = []
    for toilet in ToiletConstruction.objects.exclude(source_uuid=None).exclude(source_uuid="").exclude(frozen_q()).order_by("slum_id", "household_number"):
        row_ids = rows_of.get(household_of.get(toilet.source_uuid), ())
        rows = list(HouseholdData.objects.filter(id__in=row_ids, slum_id=toilet.slum_id))
        number = household_number_from(toilet.household_number)
        if not rows or any(household_number_from(row.household_number) == number for row in rows):
            continue
        row = rows[0]
        if (HouseholdData.objects.filter(slum_id=toilet.slum_id, household_number=number).exists()
                or ToiletConstruction.objects.filter(slum_id=toilet.slum_id, household_number=row.household_number).exists()):
            continue
        found.append((toilet, row))
    return found


def run(apply=False, out=print):
    """List (and with `apply` move) the toilet records left behind. Returns how many."""
    found = left_behind()
    for toilet, row in found:
        out("Slum {}: toilet record under {} -> {} (household {})".format(
            toilet.slum_id, toilet.household_number, row.household_number, (row.rhs_data or {}).get("rhs_uuid")))
        if apply:
            ToiletConstruction.objects.filter(id=toilet.id).update(household_number=row.household_number)
    out("{} toilet record(s) {}.".format(len(found), "moved" if apply else "to move; run again with --apply"))
    return len(found)
