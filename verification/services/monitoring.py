"""Whether each material phase of a household has been monitored: one rule for the gate before Accounts, the gaps,
the household's readiness for a donor and the screens."""

from collections import defaultdict

from mastersheet.models import ToiletConstruction
from mastersheet.sheet.challans import PHASE_NAMES
from mastersheet.sheet.legacy import normalize_household_number
from mastersheet.writeoff import WRITTEN_OFF
from verification.models import AGREEMENT, MONITORING, REJECTED, VERIFIED, WITHDRAWN, Gap, Item, MonitoringLink
from verification.services import form_history
from verification.services.facts import MONITORED_PHASES

OK, EXCEPTION, WAITING, REJECTED_STATE, MISSING, NOT_DUE = "ok", "exception", "waiting", "rejected", "missing", "not_due"
COVERED = {"checked": (OK, EXCEPTION), "visit": (OK, EXCEPTION, WAITING)}


def covered_states(setting):
    """The states that count as monitored in a city (CitySetting.monitoring_rule)."""
    return COVERED.get(setting.monitoring_rule if setting else "checked", COVERED["checked"])


def covers(visit, phase, given, linked):
    """A visit covers a phase when the form ticks it on or after the day it was given, or the data team linked it.
    The team often opens the earlier visit's form again and ticks the new phase; AVNI keeps the first visit's date, so
    a real change in the form since that day counts too (remark S46); saving it again with nothing changed does not."""
    return linked or (phase in visit["phases"] and (visit["day"] >= given or bool(
        form_history.change_since(phase, given, visit.get("updated"), visit.get("known")))))


def updated_for(visit, phase, given):
    """The day a visit's form was updated, when only that update (not the visit's date) covers the phase; else ""."""
    day, updated = visit.facts.get("day") or "", visit.info.get("updated") or ""
    if phase not in (visit.facts.get("phases") or []) or day >= given:
        return ""
    return updated if form_history.change_since(phase, given, updated, visit.info.get("known")) else ""


def cover(phase, given, visits, links):
    """(state, visit) for one phase given on `given` (ISO day): visits = [{id, day, phases, status, exception}],
    links = {visit id: [phases]}."""
    found = [visit for visit in visits if covers(visit, phase, given, phase in links.get(visit["id"], []))]
    live = [visit for visit in found if visit["status"] != REJECTED]
    done = [visit for visit in live if visit["status"] == VERIFIED]
    if done:
        best = done[0]
        return (EXCEPTION if best["exception"] else OK), best
    if live:
        return WAITING, live[0]
    if found:
        return REJECTED_STATE, found[0]
    return MISSING, None


def written_off_numbers(slum_id):
    """House numbers of the slum that are written off: no monitoring is due there, and their material is still paid."""
    return {normalize_household_number(number) for number in ToiletConstruction.objects.filter(
        slum_id=slum_id, status=WRITTEN_OFF).values_list("household_number", flat=True) if number}


def by_household(slum_id, start, uuids=None):
    """{household uuid: {phase: {state, given, visit, gap, linked}}} for the phases given on or after `start`.
    A written-off house has none."""
    start_text = start.isoformat() if start else ""
    items = Item.objects.filter(slum_id=slum_id, kind__in=(AGREEMENT, MONITORING)).exclude(status=WITHDRAWN)
    if uuids is not None:
        items = items.filter(household_uuid__in=list(uuids))
    given, visits, off = {}, defaultdict(list), written_off_numbers(slum_id)
    for item in items:
        if item.kind == AGREEMENT:
            if normalize_household_number(item.household_number) in off:
                continue
            given[item.household_uuid] = {phase: day for phase, day in (item.info.get("phases") or {}).items()
                                          if phase in MONITORED_PHASES and day and day >= start_text}
        else:
            visits[item.household_uuid].append(item)
    links = defaultdict(lambda: defaultdict(list))
    for link in MonitoringLink.objects.filter(slum_id=slum_id, removed_on__isnull=True):
        links[link.household_uuid][link.visit_uuid] += list(link.phases)
    linked_ids = {uuid for house in links.values() for uuid in house}
    linked_items = {item.record_uuid: item for item in Item.objects.filter(kind=MONITORING, record_uuid__in=linked_ids)
                    .exclude(status=WITHDRAWN)}
    excepted = {(gap.household_uuid, gap.phase): gap for gap in Gap.objects.filter(
        slum_id=slum_id, kind="no_monitoring").exclude(closed_as="corrected")}
    found = {}
    for uuid, phases in given.items():
        own = list(visits[uuid]) + [linked_items[visit] for visit in links[uuid] if visit in linked_items
                                    and linked_items[visit].household_uuid != uuid]
        shaped = [{"id": item.record_uuid, "item": item, "day": item.facts.get("day") or "", "status": item.status,
                   "exception": item.exception, "phases": item.facts.get("phases") or [],
                   "updated": item.info.get("updated") or "",
                   "known": item.info.get("known")} for item in own]
        shaped.sort(key=lambda visit: visit["day"])
        found[uuid] = {}
        for phase, day in sorted(phases.items()):
            state, visit = cover(phase, day, shaped, links[uuid])
            gap = excepted.get((uuid, phase))
            if state in (MISSING, REJECTED_STATE) and gap is not None and gap.closed_as == "excepted":
                state = EXCEPTION
            found[uuid][phase] = {"state": state, "given": day, "visit": visit["item"] if visit else None,
                                  "updated": updated_for(visit["item"], phase, day) if visit else "",
                                  "gap": gap, "label": "{} monitoring".format(PHASE_NAMES[phase])}
    return found


def detail(entry):
    visit = entry["visit"]
    if entry["state"] == MISSING:
        return "No monitoring visit since it was given ({})".format(day_text(entry["given"]))
    if entry["state"] == EXCEPTION and visit is None:
        return "Accepted without a visit"
    if entry["state"] == REJECTED_STATE:
        return "The visit of {} was sent back".format(day_text(visit.facts.get("day")))
    if visit is None:
        return ""
    updated = ", form updated {}".format(day_text(entry["updated"])) if entry.get("updated") else ""
    return "Visit of {}{}".format(day_text(visit.facts.get("day")), updated)


def day_text(value):
    parts = str(value or "")[:10].split("-")
    return "-".join(reversed(parts)) if len(parts) == 3 else ""


def why_not(phase, given, visits):
    """{why, visit, saved} of the newest form saved again since the phase was given that still does not cover it."""
    for visit in sorted(visits, key=lambda row: row.get("updated") or "", reverse=True):
        if (visit.get("updated") or "") >= given and visit["day"] < given:
            why = form_history.UNCHANGED if phase in visit["phases"] else form_history.UNTICKED
            return {"why": why, "visit": visit["day"], "saved": visit["updated"]}
    return {}


def wanted_gaps(picture, links, start, known=None, off=()):
    """{(household uuid, phase): (number, detail)} of phases given on or after `start` that no visit covers. `known`:
    {visit uuid: what changed in its form and when}. `off`: numbers of the written-off houses."""
    known = known or {}
    found = {}
    for uuid, toilet in picture["toilets"].items():
        house = picture["houses"].get(uuid)
        if house is None or normalize_household_number(house["number"]) in off:
            continue
        visits = [{"id": visit["uuid"], "day": visit["day"].isoformat(), "phases": visit["phases"], "status": "waiting",
                   "updated": visit["updated"].isoformat() if visit["updated"] else "",
                   "known": known.get(visit["uuid"]), "exception": False}
                  for visit in picture.get("monitoring", {}).get(uuid, [])]
        for visit_uuid in links.get(uuid, {}):
            if all(visit["id"] != visit_uuid for visit in visits):
                visits.append({"id": visit_uuid, "day": "", "phases": [], "status": "waiting", "exception": False})
        for phase in MONITORED_PHASES:
            day = toilet["dates"].get(phase)
            if day is None or day < start:
                continue
            state, _ = cover(phase, day.isoformat(), visits, links.get(uuid, {}))
            if state == MISSING:
                found[(uuid, phase)] = (house["number"], dict(why_not(phase, day.isoformat(), visits), given=day.isoformat()))
    return found


def active_links(slum_id):
    links = defaultdict(lambda: defaultdict(list))
    for link in MonitoringLink.objects.filter(slum_id=slum_id, removed_on__isnull=True):
        links[link.household_uuid][link.visit_uuid] += list(link.phases)
    return links


def unmonitored_on_challan(challan):
    """House numbers on a challan whose phase is not monitored yet by the city's rule (nor accepted as an exception)."""
    phase = challan.phase
    if phase not in MONITORED_PHASES:
        return []
    from verification.services import agreements, scope

    setting = scope.setting_for(challan.city_id)
    houses, good = agreements.houses_on(challan), covered_states(setting)
    covered = by_household(challan.slum_id, setting.verify_from if setting else None, {line.household_uuid for line, _ in houses})
    held = []
    for line, paper in houses:
        entry = covered.get(line.household_uuid, {}).get(phase)
        # Given before the start day, or no toilet record: no visit is asked for, so nobody could clear it.
        given = paper is None or (paper.info.get("phases") or {}).get(phase)
        if (entry["state"] not in good) if entry else not given:
            held.append(line.household_number or "?")
    return held
