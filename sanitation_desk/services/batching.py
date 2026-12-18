"""Splitting a large save into batches that each fit about one minute of AVNI calls.

A save is reviewed and confirmed batch by batch, one request each. A batch is sized by the AVNI calls it will make,
worked out from the synced copy (no AVNI call): a challan reads itself and, for every household it judges, the
household, its enrolments and its sanitation visits; a date, phase, materials or unvoid change judges every household
on the challan. Confirming reads the same again and adds a last read, the write and its read-back. Each request so
stays near a minute instead of holding the person and a web worker for five.
"""

from collections import Counter

from django.conf import settings

from sanitation_desk.services import budget, register, slum_view
from sanitation_desk.services.challan_io import JUDGES_EVERYONE
from sanitation_desk.services.live import PAGE_SIZE
from survey.models import Record

WRITE_CALLS = 3          # the read just before the write, the write, the read-back
UNKNOWN_HOUSEHOLD = 3    # a household the copy does not know: itself, one enrolment, one visit


def calls_per_batch():
    """AVNI calls one request may plan for: a little under the desk's minute, so a batch rarely waits."""
    return int(getattr(settings, "SANITATION_DESK_BATCH_CALLS", max(budget.cap() - 10, 10)))


def household_costs(uuids):
    """{household uuid: AVNI reads to judge it}, from the copy: the household, each enrolment, each sanitation visit."""
    uuids = list(set(uuids))
    if not uuids:
        return {}
    enrolments, visits = Counter(), Counter()
    for subject, _ in set(Record.objects.filter(kind="enrolment", subject_external_id__in=uuids)
                          .values_list("subject_external_id", "external_id")):
        enrolments[subject] += 1
    for subject, _ in set(Record.objects.filter(kind="program_encounter", program=register.PROGRAM,
                                                subject_external_id__in=uuids).values_list("subject_external_id", "external_id")):
        visits[subject] += 1
    known = set(Record.objects.filter(kind="subject", external_id__in=uuids).values_list("external_id", flat=True))
    return {uuid: 1 + enrolments[uuid] + visits[uuid] if uuid in known else UNKNOWN_HOUSEHOLD for uuid in uuids}


def judged(item, on_challan):
    """The households a challan's review reads: those added, and every one on it when the change judges everyone."""
    wanted = item.get("wanted") or {}
    added = list(wanted.get("add") or [])
    if any(wanted.get(key) is not None for key in JUDGES_EVERYONE):
        return list(on_challan) + added
    return added


def listing_calls(slum, challans):
    """Reading the slum's challan list, done once per request: a page per 200 challans at each AVNI location."""
    locations = max(len(slum_view.locations(slum)), 1)
    return locations * max((len(challans) + PAGE_SIZE - 1) // PAGE_SIZE, 1)


def needs(source, slum, items):
    """[(fixed calls of the record, households it reads)] per item; a household's reads are counted once a batch."""
    if source != "challan":
        # An entry reads itself and its household (the household once per batch).
        found = Record.objects.filter(kind="program_encounter", external_id__in=[item["uuid"] for item in items])
        household_of = dict(found.values_list("external_id", "subject_external_id"))
        return [(1, [household_of[item["uuid"]]] if household_of.get(item["uuid"]) else []) for item in items]
    challans = {challan["ID"]: challan for challan in slum_view.copy_challans(slum)}
    found = []
    for item in items:
        observations = (challans.get(item["uuid"]) or {}).get("observations") or {}
        found.append((1, judged(item, register.as_list(observations.get(register.HOUSEHOLDS)))))
    return found


def batches(source, slum, items, most=None, limit=None):
    """{"batches": [[item index, ...]], "calls": [AVNI calls of each batch's save], "minutes": about how long in all}.

    The review and the save of a batch are two requests; the save reads what the review read and adds the write, so
    it is the one kept under `limit`. Items stay in their order. A batch closes when the next item would take it past
    `limit` calls or `most` records; an item that needs more than `limit` on its own gets a batch of its own.
    """
    limit = limit or calls_per_batch()
    most = most or len(items) or 1
    wanted = needs(source, slum, items)
    costs = household_costs(uuid for _, households in wanted for uuid in households)
    fixed = listing_calls(slum, slum_view.copy_challans(slum)) if source == "challan" else 0

    def cost(own, households):
        reads = sum(costs.get(uuid, UNKNOWN_HOUSEHOLD) for uuid in households) if source == "challan" else len(households)
        return own + reads + WRITE_CALLS

    groups, calls = [], []
    current, seen, total = [], set(), fixed
    for index, (own, households) in enumerate(wanted):
        households = set(households)
        extra = cost(own, households - seen)
        if current and (total + extra > limit or len(current) >= most):
            groups.append(current)
            calls.append(total)
            current, seen, total = [], set(), fixed
            extra = cost(own, households)
        current.append(index)
        seen |= households
        total += extra
    if current:
        groups.append(current)
        calls.append(total)
    review_and_save = sum(calls) * 2 - WRITE_CALLS * len(items)
    return {"batches": groups, "calls": calls,
            "minutes": max(int(round(review_and_save / float(budget.cap()))), 1) if calls else 0}
