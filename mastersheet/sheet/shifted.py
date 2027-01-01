"""What the new mastersheet says about material that moved between houses and about extra material on top of it."""

from collections import OrderedDict

from mastersheet.extra_material import AWAY_QUESTIONS, CAME_FROM, DELIVERIES, UNKNOWN_HOUSE, deliveries, shift_sources, shifted_away
from mastersheet.sheet.legacy import normalize_household_number

PHASE_NAMES = OrderedDict((("p1", "Phase 1"), ("p2", "Phase 2"), ("st", "Septic tank"), ("p3", "Phase 3 (door)")))
# The count questions of the Tracking form, by the name a total is shown under.
COUNTS = OrderedDict((
    ("Number of bricks given", "Bricks"), ("Number of cement bags given", "Cement"),
    ("Number of river sand bags given", "River sand"), ("Number of crush sand bags given", "Crush sand"),
    ("Number of fine sand bags given", "Fine sand"), ("Number of sand bags given", "Sand"),
    ("Number of Sanala bags given", "Sanala"), ("Number of Pre mix plaster bags are given ?", "Pre-mix plaster"),
    ("Number of tile boxes given", "Tiles"),
))
QUESTIONS = (CAME_FROM,) + AWAY_QUESTIONS + tuple(DELIVERIES.values()) + tuple(COUNTS)
SHOWN = ("received_from", "extra_material", "material_total")


def number_text(value):
    return "{:f}".format(value).rstrip("0").rstrip(".") if "." in "{:f}".format(value) else "{:f}".format(value)


def house_of(value):
    return normalize_household_number(value) if value not in (None, "") and str(value).strip() else ""


def by_house(pairs):
    """"43 (Phase 1, Phase 2), 44 (Phase 1)" of [(house, phase code)]."""
    found = OrderedDict()
    for house, phase in pairs:
        phases = found.setdefault(house, [])
        if PHASE_NAMES[phase] not in phases:
            phases.append(PHASE_NAMES[phase])
    return ", ".join("{} ({})".format(house, ", ".join(phases)) for house, phases in found.items())


def named_houses(tracking):
    """{uuid} of every house the Tracking entries of a slum name as the place their material went to."""
    return {uuid for answers in tracking.values() for away in shifted_away(answers).values() for uuid in away.houses}


def given_away(away):
    """{receiving house: [(giving house, phase)]} from {giving house: shifted_away}."""
    found = {}
    for house, phases in away.items():
        for phase, went in phases.items():
            for target in went.to:
                if target not in (house, UNKNOWN_HOUSE):
                    found.setdefault(target, []).append((house, phase))
    return found


def of_house(away, answers, received=()):
    """{received_from, shifted_to, extra_material, material_total: text; received, gave: {phases}; shifted_on: {phase: day}}.

    away: shifted_away of the house; received: the pairs of given_away for it, for shifts its own entry does not name."""
    sources = shift_sources(next(iter(answers.get(CAME_FROM) or []), None))
    pairs, days = [], {}
    for phase, source in sources.items():
        pairs += [(house_of(giver["number"]) or UNKNOWN_HOUSE, phase) for giver in source["houses"]]
        moved = [giver["shifted_on"] for giver in source["houses"] if giver["shifted_on"]]
        if moved:
            days[phase] = max(moved)
    pairs += [pair for pair in received if pair[1] not in sources]
    gave = [(house, phase) for phase in PHASE_NAMES if phase in away for house in away[phase].to or ["outside the slum"]]
    extras = [delivery for question in DELIVERIES.values()
              for delivery in deliveries(next(iter(answers.get(question) or []), None))]
    return {
        "received_from": by_house(pairs), "shifted_to": by_house(gave), "extra_material": "; ".join(map(delivery_text, extras)),
        "material_total": totals_text(extras, answers), "received": {phase for house, phase in pairs},
        "gave": {phase for house, phase in gave}, "shifted_on": days}


def delivery_text(delivery):
    """"09 Dec 2026: Bricks 40, Cement 2 (Krupa)"; an item without a count is named alone."""
    counted = [COUNTS.get(question, question) for question in delivery["counts"]]
    parts = ["{} {}".format(COUNTS.get(question, question), number_text(count)) for question, count in delivery["counts"].items()]
    parts += [item for item in delivery["items"] if item not in counted]
    text = "{}: {}".format(delivery["day"].strftime("%d %b %Y") if delivery["day"] else "No date", ", ".join(parts))
    return text + (" ({})".format(", ".join(delivery["vendors"])) if delivery["vendors"] else "")


def totals_text(extras, answers):
    """"Bricks 130 + 40 = 170" for every counted item that came as extra: the normal count first, then each delivery."""
    found = []
    questions = list(COUNTS) + [question for delivery in extras for question in delivery["counts"] if question not in COUNTS]
    for question in OrderedDict.fromkeys(questions):
        extra = [delivery["counts"][question] for delivery in extras if question in delivery["counts"]]
        if not extra:
            continue
        normal = [value for value in (answers.get(question) or [])[:1] if isinstance(value, (int, float)) or hasattr(value, "quantize")]
        counts = [value for value in normal if value] + extra
        name = COUNTS.get(question, question)
        if len(counts) == 1:
            found.append("{} {}".format(name, number_text(counts[0])))
        else:
            found.append("{} {} = {}".format(name, " + ".join(number_text(value) for value in counts), number_text(sum(counts))))
    return ", ".join(found)


# The flags of legacy.delay_flag, and the phase each one counts its days from.
LATE_AFTER = {"#f2f29f": ("p1",), "#aaf9a4": ("p2",), "#aaa4f4": ("p3", "p2")}


def still_late(flag, moved, is_delayed):
    """Whether a late flag stands on a house that received material: the days count from the day of the shift, not from the
    original delivery. Unknown day of the shift: nobody can say it is late."""
    bases = [phase for phase in LATE_AFTER.get(flag, ()) if phase in moved["received"]]
    if not bases:
        return True
    day = moved["shifted_on"].get(bases[0])
    return bool(day) and is_delayed(day.isoformat())
