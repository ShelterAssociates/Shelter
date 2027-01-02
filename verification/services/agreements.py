"""Whose papers a level may ask for before it passes a challan, and which agreements on it are not verified yet."""

from mastersheet.extra_material import shifted_away
from mastersheet.sheet.legacy import normalize_household_number
from survey.models import Record
from verification.models import AGREEMENT, CHALLAN_HOUSE, VERIFIED, WITHDRAWN, Item
from verification.services import facts


def houses_on(challan):
    """[(house line, its agreement paper or None)] of a challan. Left out: a house that is written off, whose agreement is
    cancelled, or whose material of this phase moved to another place. Nothing more is due there."""
    from verification.services.monitoring import written_off_numbers

    lines = list(Item.objects.filter(kind=CHALLAN_HOUSE, record_uuid=challan.record_uuid).exclude(status=WITHDRAWN)
                 .order_by("household_number", "id"))
    papers = {paper.household_uuid: paper for paper in Item.objects.filter(
        kind=AGREEMENT, household_uuid__in=[line.household_uuid for line in lines]).exclude(status=WITHDRAWN)}
    off, found = written_off_numbers(challan.slum_id) if lines else set(), []
    for line in lines:
        paper = papers.get(line.household_uuid)
        gone = line.facts.get("agreement_cancelled") or (paper and paper.facts.get("is_cancelled"))
        if gone or normalize_household_number(line.household_number) in off or moved(line, paper, challan.phase):
            continue
        found.append((line, paper))
    return found


def moved(line, paper, phase):
    """The Tracking entry says this house's material of the phase went to another house or out of the slum."""
    if not line.facts.get("shifted") or paper is None or not paper.info.get("source"):
        return False
    entry = Record.objects.filter(external_id=paper.info["source"], is_voided=False).values_list("id", flat=True).first()
    return entry is not None and phase in shifted_away(facts.plain(facts.read([entry], facts.TOILET_QUESTIONS)[entry]))


def unverified_on_challan(challan):
    """House numbers on a challan whose agreement is not verified yet (or is not there at all)."""
    return [line.household_number or "?" for line, paper in houses_on(challan) if paper is None or paper.status != VERIFIED]
