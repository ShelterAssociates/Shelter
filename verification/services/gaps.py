"""Things that should be there and are not: opened when first seen, closed when the data is corrected."""

from collections import Counter, defaultdict

from django.conf import settings
from django.utils import timezone

from verification.models import CHALLAN_HOUSE, GAP_KINDS, MONITORING, Gap, GapNote
from verification.services import facts

NO_PHOTO_CODES = ("S1", "S20", "S30")
ON_LINE = ("challan_no_delivery", "date_mismatch")
IN_DAILY = "in_daily"  # how a no_challan gap is shown when the photo is in Daily Reporting; not a stored kind
IN_DAILY_NAME = "Challan came in the old Daily Reporting form"
SHOWN_KINDS = GAP_KINDS[:1] + ((IN_DAILY, IN_DAILY_NAME),) + GAP_KINDS[1:]
SHOWN_NAMES = dict(SHOWN_KINDS)
OWN_LINES = ("no_challan", "no_monitoring")  # shown on the phase lines of a household, not as separate lines


def in_daily(rows):
    """{gap id} of the open missing challans whose photo is in Daily Reporting for that phase. A house that has a
    Tracking entry too still counts: its challan was sent in the old form."""
    asked = [gap for gap in rows if gap.kind == "no_challan" and gap.closed_on is None and gap.household_uuid]
    found = facts.daily_challans({gap.household_uuid for gap in asked})
    return {gap.pk for gap in asked if (gap.household_uuid, gap.phase) in found}


def still_missing(rows):
    """The open gaps (a queryset) without the challans that came in Daily Reporting: those are marked, not missing."""
    return rows.exclude(pk__in=in_daily(rows.filter(kind="no_challan")))


def shown_kinds(rows):
    """{gap id: the kind it is shown as}."""
    rows = list(rows)
    daily = in_daily(rows)
    return {gap.pk: IN_DAILY if gap.pk in daily else gap.kind for gap in rows}


def notes_of(rows):
    """{gap id: [GapNote]}, the newest last."""
    found = defaultdict(list)
    for note in GapNote.objects.filter(gap__in=[gap.pk for gap in rows]).select_related("user"):
        found[note.gap_id].append(note)
    return found


def wanted(picture, drafts, start, today):
    """{key: (household number, detail)} of the gaps the slum has now."""
    found = {}
    challans, houses = picture["challans"], picture["houses"]
    listed = {(uuid, challan["phase"]) for challan in challans for uuid in challan["households"]} | picture.get("listed", set())
    for uuid, toilet in picture["toilets"].items():
        number = houses[uuid]["number"]
        for phase, day in toilet["dates"].items():
            if day and day >= start and (uuid, phase) not in listed and phase not in toilet["gave"]:
                found[("no_challan", uuid, phase, "")] = (number, {"given": day.isoformat(), "form": toilet["form"]})
        late = settings.VERIFICATION_FACTSHEET_DAYS
        if toilet["completed"] and (today - toilet["completed"]).days > late and uuid not in picture["factsheets"]:
            found[("no_factsheet", uuid, "", "")] = (number, {"completed": toilet["completed"].isoformat()})
    for draft in drafts.values():
        codes = {finding["code"] for finding in draft.findings}
        if codes & set(NO_PHOTO_CODES):
            found[("no_photo", draft.household_uuid, "", draft.record_uuid)] = (
                draft.household_number, {"what": draft.kind, "label": draft.label})
        if draft.kind != CHALLAN_HOUSE or not draft.facts.get("house"):
            continue
        detail = {"challan": draft.info.get("challan"), "challan_day": draft.info.get("challan_day"),
                  "form_day": draft.facts.get("form_day")}
        if "S12" in codes:
            found[("challan_no_delivery", draft.household_uuid, draft.phase, draft.record_uuid)] = (draft.household_number, detail)
        if "S13" in codes:
            found[("date_mismatch", draft.household_uuid, draft.phase, draft.record_uuid)] = (draft.household_number, detail)
    return found


def sync(slum, city_id, picture, drafts, start, now=None):
    from verification.services import monitoring

    now = now or timezone.now()
    needed = wanted(picture, drafts, start, timezone.localtime(now).date())
    known = {draft.record_uuid: draft.info.get("known") for draft in drafts.values() if draft.kind == MONITORING}
    for (uuid, phase), (number, detail) in monitoring.wanted_gaps(
            picture, monitoring.active_links(slum.id), start, known, monitoring.written_off_numbers(slum.id)).items():
        needed[("no_monitoring", uuid, phase, "")] = (number, detail)
    counts = Counter()
    open_gaps, excepted = {}, set()
    for gap in Gap.objects.filter(slum=slum):
        if gap.closed_on is None:
            open_gaps[gap.key] = gap
        elif gap.closed_as == "excepted":
            excepted.add(gap.key)
    for key, (number, detail) in needed.items():
        gap = open_gaps.get(key)
        if gap is not None:
            if gap.detail != detail or gap.household_number != number:
                gap.detail, gap.household_number = detail, number
                gap.save(update_fields=["detail", "household_number"])
        elif key not in excepted:
            kind, household_uuid, phase, record_uuid = key
            Gap.objects.create(kind=kind, slum=slum, city_id=city_id, household_uuid=household_uuid,
                               household_number=number, phase=phase, record_uuid=record_uuid, detail=detail, first_seen=now)
            counts["gaps_opened"] += 1
    for key, gap in open_gaps.items():
        if key not in needed:
            gap.closed_on, gap.closed_as = now, "corrected"
            gap.save(update_fields=["closed_on", "closed_as"])
            counts["gaps_closed"] += 1
    return counts


def accept(gap, user, category, reason, now=None):
    """Close an open gap as an exception."""
    gap.closed_on, gap.closed_as = now or timezone.now(), "excepted"
    gap.excepted_by, gap.exception_category, gap.exception_reason = user, category, reason
    gap.save(update_fields=["closed_on", "closed_as", "excepted_by", "exception_category", "exception_reason"])


def accept_for_item(item, user, category, reason, kinds, now=None):
    """Close the open gaps of these kinds that belong to an item the checker has just passed."""
    rows = Gap.objects.filter(slum_id=item.slum_id, closed_on__isnull=True, kind__in=kinds, record_uuid=item.record_uuid,
                              household_uuid=item.household_uuid)
    for gap in rows:
        accept(gap, user, category, reason, now)
