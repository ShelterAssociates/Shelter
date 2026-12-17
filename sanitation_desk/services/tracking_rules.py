"""The Tracking form's checks, copied from the AVNI form rules (production, 2026-12-17), as warnings.

The form's field-team locks ("today or the previous working day", "saved on an earlier day so it cannot be
changed") are deliberately not copied: correcting those is what the desk is for. What is copied is what makes
the data itself doubtful: a date in the future or out of order, a material given too long after the agreement,
a quantity outside the form's range, a delivery without a vendor. None blocks; each must be acknowledged.

Not copied: quantities fixed per city (the form holds those tables per question), and the form's visibility rules.
A check is reported only when the change touches one of the answers it reads.
"""

import json
from datetime import timedelta

from avni_console.services.locks import VERSIONED
from sanitation_desk.services import days, tracking as t

AGREEMENT_FIRST = (t.P1_DATE, t.P2_DATE, t.DOOR, t.SEPTIC, t.STARTED, t.DRAINAGE, t.CANCELLED_ON)
MATERIAL = (t.P1_DATE, t.P2_DATE, t.DOOR, t.SEPTIC)
AFTER_FIRST_MATERIAL = MATERIAL + (t.STARTED, t.COMPLETED, t.DRAINAGE)
ALL_DATES = (t.AGREEMENT,) + AGREEMENT_FIRST + (t.COMPLETED, t.SHIFTED_ON)
LABELS = {t.P1_DATE: "Phase 1 delivery date", t.P2_DATE: "Phase 2 delivery date"}
RANGES = {
    "Number of bricks given": ("Number of bricks", 1, 670), "Number of cement bags given": ("Cement bags", 1, 8),
    "Number of crush sand bags given": ("Crush sand bags", 1, 64), "Number of fine sand bags given": ("Fine sand bags", 1, 64),
    "Number of river sand bags given": ("River sand bags", 1, 64), "Number of tile boxes given": ("Number of tile boxes", 1, 6),
}
STANDARD = {     # quantity fixed by "Type of material support provided", the same in every city
    "Number of bricks given": ("Number of bricks", {"Type A - 3 walls and 1 door wall": 230, "Type B - 2 walls and 1 door wall": 180,
                                                    "Type C - 1 wall and 1 door wall": 130, "Type D - door wall only": 80}),
    "Number of sand bags given": ("Number of sand bags", {"Type A - 3 walls and 1 door wall": 36, "Type B - 2 walls and 1 door wall": 31,
                                                          "Type C - 1 wall and 1 door wall": 26, "Type D - door wall only": 21}),
    "Number of Sanala bags given": ("Sanala bags", {"Type A - 3 walls and 1 door wall": 1, "Type B - 2 walls and 1 door wall": 1,
                                                    "Type C - 1 wall and 1 door wall": 1, "Type D - door wall only": 1}),
}
VENDORS = (     # (date, vendor question, label, cities that have a vendor list)
    (t.P1_DATE, "Phase 1 vendors", "Phase 1", ("Pune", "Thane", "Navi Mumbai", "PCMC", "Kolhapur")),
    (t.P2_DATE, "Phase 2 vendors", "Phase 2", ("Pune", "Thane", "Navi Mumbai", "PCMC", "Kolhapur")),
    (t.DOOR, "Phase 3 vendors", "Phase 3 (door)", ("Pune", "Thane", "Navi Mumbai", "PCMC", "Kolhapur")),
)
CONTACT = " Please contact the data team or developer."


def label(concept):
    return LABELS.get(concept, concept)


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def given(value):
    return bool(value) if not isinstance(value, (list, tuple)) else len(value) > 0


def versions_of(values, spec):
    """The delivery versions the form keeps in a phase's lock ([] when it keeps none)."""
    try:
        lock = json.loads(values.get(spec["lock"]) or "{}")
        found = lock["_v"][spec["key"]]
    except (TypeError, ValueError, KeyError):
        return []
    return [entry for entry in found if isinstance(entry, dict)] if isinstance(found, list) else []


def warnings(values, changed, today=None):
    """[(code, text)] for the entry as it would be after the change. `values`: {concept: value}."""
    today = today or days.today()
    changed = set(changed)
    day = {concept: days.to_day(values.get(concept)) for concept in ALL_DATES}
    found = []

    def warn(code, text, *reads):
        if changed & set(reads):
            found.append((code, text))

    agreement = day[t.AGREEMENT]
    # First material given: the earliest of the four dates. A "(latest)" delivery date can have moved later,
    # so the earliest delivery the form kept in its lock counts too, as in the form's own rule.
    materials = [day[concept] for concept in MATERIAL if day[concept]]
    for spec in VERSIONED.get(t.FORM_UUID, ()):
        materials.extend(found for found in (days.to_day(entry.get("d")) for entry in versions_of(values, spec)) if found)
    first = min(materials) if materials else None

    for concept in ALL_DATES:
        value = day[concept]
        if value is None:
            continue
        if value > today:
            warn("T1", label(concept) + " cannot be a future date.", concept)
            continue
        if concept in AGREEMENT_FIRST and agreement and value < agreement:
            warn("T2", label(concept) + " cannot be before the Date of agreement.", concept, t.AGREEMENT)
        elif concept == t.COMPLETED and day[t.STARTED] and value < day[t.STARTED]:
            warn("T2", label(concept) + " cannot be before the construction start date.", concept, t.STARTED)
        elif concept == t.SHIFTED_ON and day[t.P1_DATE] and value < day[t.P1_DATE]:
            warn("T2", label(concept) + " cannot be before the Phase 1 delivery date.", concept, t.P1_DATE)
        elif concept in MATERIAL and agreement and value == first and value > agreement + timedelta(days=60):
            warn("T3", label(concept) + " is the first material given, so it cannot be more than 60 days after the Date of agreement.",
                 t.AGREEMENT, *MATERIAL)
        elif concept in AFTER_FIRST_MATERIAL and first and value > first + timedelta(days=45):
            warn("T4", "{} cannot be more than 45 days after the first material given ({}).".format(label(concept), days.show(first)),
                 concept, *MATERIAL)
        elif concept == t.CANCELLED_ON and agreement and value > agreement + timedelta(days=45):
            warn("T5", label(concept) + " cannot be more than 45 days after the Date of agreement.", concept, t.AGREEMENT)

    later = max([value for value in (day[t.DOOR], day[t.P2_DATE]) if value], default=None)
    if day[t.COMPLETED] and later and day[t.COMPLETED] < later:
        warn("T6", "Date on which toilet construction is complete cannot be before the latest material delivery date. Please check!!!",
             t.COMPLETED, t.DOOR, t.P2_DATE)
    status = values.get(t.STATUS)
    if (day[t.COMPLETED] or status == "Toilet completed") and not day[t.STARTED]:
        warn("T7", "Please enter the Date construction started. The completion date shows after it.", t.COMPLETED, t.STARTED, t.STATUS)
    # The form freezes a status once its date is saved. Those dates are mandatory, so the desk cannot remove
    # them; a status moved away from one leaves an entry the app flags for the field team.
    for concept, fits in ((t.CANCELLED_ON, "Agreement cancelled"), (t.COMPLETED, "Toilet completed")):
        if day[concept] and status and status != fits:
            warn("T12", "The status is no longer {}, but {} stays on the entry (it is mandatory and cannot be removed here). "
                        "The app will show the field team an error.".format(fits, concept), t.STATUS)
    # A delivery entered today is still compared by the form with the delivery before it.
    for spec in VERSIONED.get(t.FORM_UUID, ()):
        kept = versions_of(values, spec)
        if len(kept) < 2 or kept[-1].get("on") != today.isoformat():
            continue
        before, now = kept[-2], days.to_day(values.get(spec["date"]))
        items = values.get(spec["items"]) or []
        items = items if isinstance(items, (list, tuple)) else [items]
        earlier = bool(before.get("d") and now and now.isoformat() < before["d"])
        dropped = any(item not in items for item in before.get("items") or [])
        lowered = any(number(values.get(name)) is None or number(values.get(name)) < amount
                      for name, amount in (before.get("qty") or {}).items())
        if earlier or dropped or lowered:
            warn("T13", "This delivery was entered today, and the correction contradicts the delivery before it ({}). The app "
                        "shows the field team an error on this entry until tomorrow.".format(days.show(before.get("d")) or "no date"),
                 spec["date"], spec["items"], *[name for name, text in spec["qty"]])

    city = values.get(t.CITY)
    for date_concept, vendor, name, cities in VENDORS:
        if day[date_concept] and city in cities and not given(values.get(vendor)):
            warn("T8", name + " has a delivery date but no vendor is selected. Please check!!!", date_concept, vendor, t.CITY)

    for concept, (name, low, high) in RANGES.items():
        value = number(values.get(concept))
        if value is not None and not low <= value <= high:
            warn("T9", "{} must be between {} and {}".format(name, low, high), concept)
    support = values.get(t.SUPPORT_TYPE)
    for concept, (name, table) in STANDARD.items():
        value = number(values.get(concept))
        if value is not None and support in table and value != table[support]:
            warn("T10", "{} is set by the selected material support type ({}) and must not be changed".format(name, table[support]),
                 concept, t.SUPPORT_TYPE)

    ticked = values.get(t.GIVEN) or []
    ticked = ticked if isinstance(ticked, (list, tuple)) else [ticked]
    for phase, date_concept in t.MATERIAL_DATES.items():
        if phase in ticked and not day[date_concept]:
            warn("T11", "{} is ticked in Material given so far but has no date.".format(phase), t.GIVEN, date_concept)
        if day[date_concept] and phase not in ticked:
            warn("T11", "{} has a date but is not ticked in Material given so far.".format(phase), t.GIVEN, date_concept)
    return found
