"""What the Tracking form keeps as JSON about extra deliveries and about material that came by shifting.

Pure: text in, plain values out. Text that cannot be read, or a part of it that is not what the form writes, counts as
nothing there; it never raises.
"""

import datetime
import json
from collections import namedtuple
from decimal import Decimal

from mastersheet.sheet.legacy import normalize_household_number

# The form's phase answers and the web app's codes for them.
PHASE_CODES = {"Phase 1": "p1", "Phase 2": "p2", "Phase 3 (door)": "p3", "Septic tank": "st"}
# The form's questions that hold this JSON.
DELIVERIES = {"p1": "Phase 1 extra deliveries", "p2": "Phase 2 extra deliveries"}
CAME_FROM = "Shifted material (locked)"
# The questions of the giving house's entry, and the toilet row's columns for the same (filled by the old form only).
SHIFTED, SHIFTED_ON = "Is the material is shifted ?", "Date material shifted"
WITHIN, OUTSIDE = "Yes, Within the Slum", "Yes, Outside the Slum"
SHIFTED_TO = {
    "p1": "Phase 1 material shifted to", "p2": "Phase 2 material shifted to",
    "p3": "Phase 3 (door) shifted to", "st": "Septic tank shifted to",
}
GIVEN_ON = {
    "p1": "Phase 1 delivery date (latest)", "p2": "Phase 2 delivery date (latest)",
    "p3": "Date on which door is given", "st": "Date on which septic tank is given",
}
SHIFTED_COLUMNS = {phase: phase + "_material_shifted_to" for phase in GIVEN_ON}
AWAY_QUESTIONS = (SHIFTED, SHIFTED_ON) + tuple(SHIFTED_TO.values()) + tuple(GIVEN_ON.values())
UNKNOWN_HOUSE = "another house"
# Where a phase went: to = house numbers (none when it left the slum), houses = their uuids, on = the day or None.
Away = namedtuple("Away", "to houses outside on")
VERSION = 1
MOST = Decimal(10) ** 9      # no real count comes near this; what is above it is a damaged value


def deliveries(text):
    """[{"on": day entered, "day": delivery date, "items": [str], "counts": {question: Decimal}, "vendors": [str]}]."""
    found = []
    for entry in listed(stored(text).get("list")):
        if not isinstance(entry, dict):
            continue
        delivery = {"on": day(entry.get("on")), "day": day(entry.get("d")), "items": names(entry.get("items")),
                    "counts": counts(entry.get("qty")), "vendors": names(entry.get("vendors"))}
        if delivery["items"] or delivery["counts"]:
            found.append(delivery)
    return found


def totals(text):
    """{question: Decimal} over all extra deliveries."""
    total = {}
    for delivery in deliveries(text):
        for question, count in delivery["counts"].items():
            total[question] = total.get(question, Decimal(0)) + count
    return total


def shift_sources(text):
    """{"p1" | "p2" | "p3" | "st": {"day": original delivery date, "houses": [{"uuid", "number", "shifted_on"}],
    "counts": {question: Decimal}}} for the phases that came by shifting."""
    phases = stored(text).get("ph")
    found = {}
    for name, code in PHASE_CODES.items():
        entry = phases.get(name) if isinstance(phases, dict) else None
        if not isinstance(entry, dict):
            continue
        houses = [{"uuid": source["u"], "number": source["n"] if isinstance(source.get("n"), str) else "",
                   "shifted_on": day(source.get("sd"))}
                  for source in listed(entry.get("src")) if isinstance(source, dict) and name_of(source.get("u"))]
        found[code] = {"day": day(entry.get("d")), "houses": houses, "counts": counts(entry.get("qty"))}
    return found


def shifted_away(answers, toilet=None, numbers=None, ever=False):
    """{phase: Away} of a house whose material went to another one. The one answer to "was this phase shifted, where to, when".

    answers: {question: [values]} of its Tracking entry, days as dates; toilet: its ToiletConstruction values or row;
    numbers: {household uuid: number}. Material given after the day of the shift is the house's own again, and so is what a
    Tracking entry has as given and not shifted: the toilet row can still hold the old form's shift of an earlier delivery.
    ever: also the shifts from before the material the house has now."""
    said, on = str(first(answers, SHIFTED) or "").strip(), first(answers, SHIFTED_ON)
    found = {}
    for phase, column in SHIFTED_COLUMNS.items():
        given = first(answers, GIVEN_ON[phase])
        if said in (WITHIN, OUTSIDE) and given and on and given > on and not ever:
            continue
        houses = [str(uuid).strip() for uuid in answers.get(SHIFTED_TO[phase]) or [] if uuid] if said == WITHIN else []
        typed = toilet.get(column) if isinstance(toilet, dict) else getattr(toilet, column, None)
        if houses:
            found[phase] = Away([(numbers or {}).get(uuid) or UNKNOWN_HOUSE for uuid in houses], houses, False, on)
        elif said == OUTSIDE and given:
            found[phase] = Away([], [], True, on)
        elif typed not in (None, "") and str(typed).strip() and not (said == "No" and given):
            found[phase] = Away([normalize_household_number(typed)], [], False, None)
    return found


def first(answers, question):
    values = answers.get(question) or []
    return values[0] if values else None


def stored(text):
    """The JSON object the form wrote, or {}. A later version of it is not guessed at."""
    if not isinstance(text, str):
        return {}
    try:
        data = json.loads(text, parse_float=Decimal)
    except (ValueError, ArithmeticError, RecursionError):
        return {}
    return data if isinstance(data, dict) and data.get("v", VERSION) == VERSION else {}


def listed(value):
    return value if isinstance(value, list) else []


def name_of(value):
    return isinstance(value, str) and bool(value.strip())


def names(value):
    return [name for name in listed(value) if name_of(name)]


def day(value):
    try:
        return datetime.datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def counts(value):
    """Only real counts: a negative one, a text or anything else that is not a number is left out."""
    found = {}
    for question, count in (value.items() if isinstance(value, dict) else ()):
        if isinstance(count, bool) or not isinstance(count, (int, float, Decimal)):
            continue
        count = Decimal(count) if isinstance(count, (int, Decimal)) else Decimal(str(count))     # a float here is NaN or Infinity
        if count.is_finite() and 0 <= count < MOST:
            found[question] = count
    return found
