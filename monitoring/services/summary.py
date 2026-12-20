"""The list the page, the Excel and the mail show: households grouped by the exact set of phases still to monitor."""

from collections import OrderedDict, defaultdict

from django.db.models import Q

from monitoring import cycles
from monitoring.models import REMAINING, Entry, TeamCity
from verification.services.mail import house_order

COMBOS = ("p1", "p2", "p3", "p1+p2", "p2+p3", "p1+p3", "p1+p2+p3")
PHASE_WORDS = {"p1": "P1", "p2": "P2", "p3": "P3"}
PHASE_NAMES = {"p1": "Phase 1", "p2": "Phase 2", "p3": "Door (phase 3)"}
CHALLAN_WORDS = {"no_challan": "No challan", "not_checked": "Not checked", "checked": "Checked", "sent_back": "Sent back",
                 "n/a": ""}
STATE_WORDS = {"missing": "Not monitored", "rejected": "Visit sent back", "waiting": "Visit waiting for check",
               "ok": "Monitored", "exception": "Accepted without a visit"}


def combo_label(combo):
    return "+".join(PHASE_WORDS[phase] for phase in combo.split("+")) if combo else ""


def combo_name(combo):
    """Phase 1 / Phase 1 and 2 / Phase 1, 2 and 3 for headings."""
    names = [phase[1] for phase in combo.split("+")]
    if len(names) == 1:
        return "Phase {}".format(names[0]) + (" (door)" if names[0] == "3" else "")
    return "Phase {} and {}".format(", ".join(names[:-1]), names[-1])


def entries_for(cycle, floor, city_ids=None, show_all=False):
    """Current entries up to the viewed cycle: still to do, or also the monitored ones of the viewed cycle when show_all."""
    rows = Entry.objects.filter(is_current=True, cycle_start__lte=cycle.start, cycle_start__gte=cycles.cycle_of(floor).start)
    if city_ids is not None:
        rows = rows.filter(city_id__in=city_ids)
    rows = rows.filter(Q(cycle_start=cycle.start) | Q(state__in=REMAINING)) if show_all else rows.filter(state__in=REMAINING)
    return rows.select_related("slum", "city__name")


def status_text(state, visit_day):
    """'Not monitored', 'Monitored 12 Dec', 'Visit waiting for check', 'Accepted without a visit'."""
    day = " " + cycles.short(visit_day) if state == "ok" and visit_day else ""
    return STATE_WORDS[state] + day


def phase_row(entry, cycle):
    own = cycles.cycle_of(entry.given)
    moved = own.start != entry.cycle_start and not entry.baseline
    return {
        "phase": entry.phase, "given": entry.given.isoformat(), "given_text": cycles.short(entry.given),
        "cycle": cycles.label(cycles.cycle_of(entry.cycle_start)), "carried": entry.cycle_start < cycle.start,
        "state": entry.state, "state_text": STATE_WORDS[entry.state], "remaining": entry.state in REMAINING,
        "status": status_text(entry.state, entry.visit_day), "visit_day": cycles.short(entry.visit_day) if entry.visit_day else "", "linked": entry.linked,
        "challan": entry.challan_state, "challan_text": CHALLAN_WORDS[entry.challan_state],
        "changed": entry.changed, "was": cycles.short(entry.previous_given) if entry.previous_given else "",
        "filed": cycles.short(cycles.ist_day(entry.filed_on)) if moved and entry.filed_on else "",
        "backend": entry.backend, "by": entry.modified_by if entry.backend else "",
        "created_by": entry.created_by, "modified_by": entry.modified_by,
        "modified_at": cycles.ist_day(entry.modified_at).isoformat() if entry.modified_at else "",
        "future": False,
    }


def households(entries, cycle, today=None):
    """One dict per household: its phases, the exact combination still to do, and what to highlight."""
    grouped = OrderedDict()
    for entry in entries:
        house = grouped.setdefault(entry.household_uuid, {
            "uuid": entry.household_uuid, "number": entry.house_number, "slum_id": entry.slum_id,
            "slum": entry.slum.name, "city_id": entry.city_id, "city": str(entry.city), "phases": [],
        })
        house["phases"].append(phase_row(entry, cycle))
    for house in grouped.values():
        house["phases"].sort(key=lambda row: row["phase"])
        todo = [row for row in house["phases"] if row["remaining"]]
        house["combo"] = "+".join(row["phase"] for row in todo)
        house["combo_label"] = combo_label(house["combo"])
        house["carried"] = [row["phase"] for row in todo if row["carried"]]
        house["changed"] = any(row["changed"] for row in house["phases"])
        house["backend"] = any(row["backend"] for row in house["phases"])
        house["unchecked"] = any(row["challan"] in ("no_challan", "not_checked", "sent_back") for row in todo)
        if today is not None:
            for row in house["phases"]:
                row["future"] = row["given"] > today.isoformat()
    return sorted(grouped.values(), key=lambda house: (not house["changed"], house["city"], house["slum"], house_order(house["number"])))


def challan_rows(house):
    return [row for row in house["phases"] if row["remaining"]] or house["phases"]


def narrowed(houses, slum=None, phase="", carried=False, flagged=False, number="", challan=""):
    found = houses
    if challan:
        found = [house for house in found if any(row["challan"] == challan for row in challan_rows(house))]
    if slum:
        found = [house for house in found if house["slum_id"] == slum]
    if phase:
        found = [house for house in found if phase in (house["combo"] or "+".join(row["phase"] for row in house["phases"])).split("+")]
    if carried:
        found = [house for house in found if house["carried"]]
    if flagged:
        found = [house for house in found if house["changed"] or house["backend"]]
    if number:
        found = [house for house in found if number.lower() in house["number"].lower()]
    return found


def shown(houses, show="both"):
    """Households to list: both (default), 'todo' (still to monitor) or 'done' (fully monitored)."""
    if show == "todo":
        return [house for house in houses if house["combo"]]
    if show == "done":
        return [house for house in houses if not house["combo"]]
    return houses


def counts(houses):
    combos = defaultdict(int)
    for house in houses:
        if house["combo"]:
            combos[house["combo"]] += 1
    return {combo: combos[combo] for combo in COMBOS if combos[combo]}


def figures(houses):
    """{remaining, monitored, combos, carried, changed} for a set of households (monitored = nothing left to do)."""
    todo = [house for house in houses if house["combo"]]
    return {
        "remaining": len(todo), "monitored": len(houses) - len(todo), "combos": counts(todo),
        "carried": sum(1 for house in todo if house["carried"]), "changed": sum(1 for house in todo if house["changed"]),
    }


def by_city(houses):
    """Summary rows, one per city that has a household in the list."""
    grouped = defaultdict(list)
    for house in houses:
        grouped[house["city_id"]].append(house)
    rows = [dict(figures(found), id=key, name=found[0]["city"], slums=len({house["slum_id"] for house in found}))
            for key, found in grouped.items()]
    return sorted(rows, key=lambda row: row["name"])


def by_slum(houses, show="both"):
    """One dict per slum: its figures (all its houses), `houses` still to monitor and `monitored_houses`, as `show` allows."""
    grouped = OrderedDict()
    for house in houses:
        grouped.setdefault(house["slum_id"], []).append(house)
    rows = []
    for key, found in grouped.items():
        listed = shown(found, show)
        if listed:
            rows.append(dict(figures(found), id=key, name=found[0]["slum"], houses=[house for house in listed if house["combo"]],
                             monitored_houses=[house for house in listed if not house["combo"]]))
    return rows


def unassigned(city_ids=None):
    """Cities on the list that no team leader has: [{city_id, city, houses}] by city, houses being those to monitor."""
    rows = Entry.objects.filter(is_current=True).exclude(city_id__in=TeamCity.objects.values("city_id"))
    if city_ids is not None:
        rows = rows.filter(city_id__in=city_ids)
    found = {row["city_id"]: row["city__name__city_name"] for row in rows.values("city_id", "city__name__city_name").distinct()}
    todo = defaultdict(set)
    for city_id, uuid in rows.filter(state__in=REMAINING).values_list("city_id", "household_uuid"):
        todo[city_id].add(uuid)
    return sorted(({"city_id": key, "city": name, "houses": len(todo[key])} for key, name in found.items()),
                  key=lambda row: row["city"])
