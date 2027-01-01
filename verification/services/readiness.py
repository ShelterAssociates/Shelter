"""Whether a household's papers are complete enough for a donor. Worked out, never typed."""

from collections import defaultdict

from mastersheet.models import ToiletConstruction
from mastersheet.sheet.challans import PHASE_NAMES
from mastersheet.sheet.legacy import normalize_household_number
from verification.models import (
    AGREEMENT, CHALLAN, CHALLAN_HOUSE, FACTSHEET, GAP_NAMES, STATUS_NAMES, VERIFIED, WITHDRAWN, Clearance, Gap, Item,
)
from verification.services import monitoring, scope
from verification.services.gaps import IN_DAILY, in_daily

OK, EXCEPTION, NOT_DUE = "ok", "exception", "not_due"
STATE_NAMES = dict(STATUS_NAMES, ok="Verified", exception="Verified with exception", missing="Missing",
                   not_due="Not due yet", in_daily="Came in the old form")
PHASES = ("p1", "p2", "p3", "st")


def state_of(item):
    """ok | exception | the item's own status when it is not verified."""
    if item is None:
        return "missing"
    if item.status == VERIFIED:
        return EXCEPTION if item.exception else OK
    return item.status


def line(key, label, state, detail="", item=None, gap=None):
    return {"key": key, "label": label, "state": state, "detail": detail, "item": item.pk if item else None,
            "fingerprint": item.fingerprint if item else "", "gap": gap.pk if gap else None}


def phase_line(phase, lines, challans, gaps_open, gaps_excepted, came_in_daily=()):
    """The best challan of a phase the toilet form marks as given."""
    label = "{} challan".format(PHASE_NAMES[phase])
    best = None
    for item in lines:
        challan = challans.get(item.record_uuid)
        states = (state_of(item), state_of(challan))
        number = item.info.get("challan") or "(no number)"
        if all(state in (OK, EXCEPTION) for state in states):
            state = EXCEPTION if EXCEPTION in states else OK
            return line(phase, label, state, "Challan {}".format(number), item)
        if states[0] not in (OK, EXCEPTION):
            detail = "House on challan {} is {}".format(number, STATUS_NAMES.get(states[0], states[0]).lower())
        else:
            detail = "Challan {} is {}".format(number, STATUS_NAMES.get(states[1], states[1]).lower())
        best = best or line(phase, label, next(state for state in states if state not in (OK, EXCEPTION)), detail, item)
    if best:
        return best
    if phase in gaps_excepted:
        return line(phase, label, EXCEPTION, "Accepted without a challan", gap=gaps_excepted[phase])
    gap = gaps_open.get(phase)
    if gap and gap.pk in came_in_daily:
        return line(phase, label, IN_DAILY, "The challan photo is in Daily Reporting, not in the register yet", gap=gap)
    return line(phase, label, "missing", "Material given, no challan", gap=gap)


def households(slum_id, uuids=None, start=None):
    """{household uuid: {number, lines, ready}} for the slum's households that have items.

    A phase is asked for when it has a challan line, or when the toilet form dates it on or after the city's start day.
    """
    if start is None:
        from master.models import Slum

        city_id = Slum.objects.filter(pk=slum_id).values_list("electoral_ward__administrative_ward__city_id", flat=True).first()
        setting = scope.setting_for(city_id)
        start = setting.verify_from if setting else None
    start_text = start.isoformat() if start else ""
    items = list(Item.objects.filter(slum_id=slum_id).exclude(status=WITHDRAWN))
    challans = {item.record_uuid: item for item in items if item.kind == CHALLAN}
    by_house = defaultdict(list)
    for item in items:
        if item.household_uuid and (uuids is None or item.household_uuid in uuids):
            by_house[item.household_uuid].append(item)
    open_gaps, excepted = defaultdict(list), defaultdict(dict)
    for gap in Gap.objects.filter(slum_id=slum_id).exclude(closed_as="corrected"):
        if gap.closed_on is None:
            open_gaps[gap.household_uuid].append(gap)
        elif gap.kind == "no_challan":
            excepted[gap.household_uuid][gap.phase] = gap
    came_in_daily = in_daily([gap for rows in open_gaps.values() for gap in rows])
    watched = monitoring.by_household(slum_id, start, uuids)
    found = {}
    for uuid, own in by_house.items():
        agreement = next((item for item in own if item.kind == AGREEMENT), None)
        factsheet = next((item for item in own if item.kind == FACTSHEET), None)
        given = (agreement.info.get("phases") or {}) if agreement else {}
        missing_challan = {gap.phase: gap for gap in open_gaps[uuid] if gap.kind == "no_challan"}
        lines = [line("agreement", "Agreement", state_of(agreement), item=agreement)]
        if agreement and agreement.facts.get("is_cancelled"):
            lines[0] = line("agreement", "Agreement", "missing",
                            "The house is written off" if agreement.facts.get("written_off") else "The agreement is cancelled", agreement)
        for phase in PHASES:
            on_phase = [item for item in own if item.kind == CHALLAN_HOUSE and item.phase == phase]
            if on_phase or (given.get(phase) and given[phase] >= start_text):
                lines.append(phase_line(phase, on_phase, challans, missing_challan, excepted[uuid], came_in_daily))
        if factsheet is None and not (agreement and agreement.info.get("completed")):
            lines.append(line("factsheet", "Family factsheet", NOT_DUE, "The toilet is not completed yet"))
        else:
            lines.append(line("factsheet", "Family factsheet", state_of(factsheet),
                              "" if factsheet else "No factsheet yet", factsheet))
        for phase, entry in sorted(watched.get(uuid, {}).items()):
            lines.append(line("m_" + phase, entry["label"], entry["state"], monitoring.detail(entry), entry["visit"], entry["gap"]))
        for gap in open_gaps[uuid]:
            if gap.kind not in ("no_challan", "no_monitoring"):
                lines.append(line("gap", GAP_NAMES[gap.kind], "missing", gap=gap))
        number = next((item.household_number for item in own if item.household_number), "")
        found[uuid] = {
            "uuid": uuid, "number": number, "lines": lines,
            "ready": all(entry["state"] in (OK, EXCEPTION) for entry in lines),
            "exception": any(entry["state"] == EXCEPTION for entry in lines),
        }
    return found


def by_number(slum_id):
    """{house number: one line for the mastersheet} for the slum's households being checked."""
    return {
        normalize_household_number(entry["number"]): (
            ("Ready, with an exception" if entry["exception"] else "Ready") if entry["ready"]
            else "Not ready: " + "; ".join(missing_of(entry))
        ) for entry in households(slum_id).values() if entry["number"]
    }


def missing_of(entry):
    return ["{}: {}".format(row["label"], row["detail"] or STATE_NAMES.get(row["state"], row["state"]).lower())
            for row in entry["lines"] if row["state"] not in (OK, EXCEPTION)]


def check(slum, numbers):
    """{house number: {ready, missing, basis}} for house numbers about to go to a donor.

    `ready` is None for a household outside the rule (agreement before the city's start day and no item).
    """
    setting = scope.setting_for(slum.electoral_ward.administrative_ward.city_id)
    wanted = {normalize_household_number(number): number for number in numbers}
    result = {number: {"ready": None, "missing": [], "basis": []} for number in numbers}
    if setting is None:
        return result
    by_number = {}
    for entry in households(slum.id).values():
        by_number[normalize_household_number(entry["number"])] = entry
    late = {
        normalize_household_number(number) for number in ToiletConstruction.objects.filter(
            slum=slum, agreement_date__gte=setting.verify_from).values_list("household_number", flat=True)
    }
    # Papers checked once and now gone (voided, moved, a new slum data version) keep the household in the rule.
    once = {normalize_household_number(number) for number in Item.objects.filter(
        slum=slum, status=WITHDRAWN).exclude(household_number="").values_list("household_number", flat=True)}
    for key, number in wanted.items():
        entry = by_number.get(key)
        if entry is not None:
            result[number] = {
                "ready": entry["ready"], "missing": missing_of(entry),
                "basis": [{key: row[key] for key in ("key", "state", "item", "fingerprint", "gap")}
                          for row in entry["lines"]],
            }
        elif key in once:
            result[number] = {"ready": False, "missing": ["Its papers are no longer in the synced copy of AVNI; check the household"],
                              "basis": []}
        elif key in late:
            result[number] = {"ready": False, "missing": ["Nothing of this household has been checked yet"], "basis": []}
    return result


def clear(slum, checked, sponsor_project_id, user, rule):
    """One Clearance line per house allocated."""
    Clearance.objects.bulk_create([
        Clearance(slum=slum, household_number=str(number), sponsor_project_id=sponsor_project_id, user=user,
                  rule=rule, ready=entry["ready"], missing=entry["missing"], basis=entry["basis"])
        for number, entry in checked.items()
    ])


def rule_for(slum):
    """off | warn | block for the slum's city."""
    setting = scope.setting_for(slum.electoral_ward.administrative_ward.city_id)
    return setting.donor_rule if setting else "off"


def not_ready(checked):
    """{house number: [what is missing]} for the households the rule covers that are not complete."""
    return {number: entry["missing"] for number, entry in checked.items() if entry["ready"] is False}


def refusal(held):
    """The message shown when the rule blocks an allocation."""
    lines = ["House {}: {}".format(number, "; ".join(missing)) for number, missing in sorted(held.items())]
    return "These households are not fully verified, so they cannot go to a donor yet.\n" + "\n".join(lines)
