"""The Material Delivery Register's checks, copied from the AVNI form rules (production, 2026-12-17; shifted material
2026-12-18; E6 per phase 2026-12-24).

The wording is the form's own, so the data team reads on the desk what the field
team reads in the app. On the desk none of these blocks a change: each is a
warning that must be acknowledged, and is logged. `rule_history.PORTED` holds the
fingerprints of the rules these were copied from; when AVNI's rule changes, the
desk says so until this file is brought back in step.
"""

import json
from collections import namedtuple

from sanitation_desk.services import days, register

Reason = namedtuple("Reason", "code text")


def answers(record, concept):
    return register.as_list(((record or {}).get("observations") or {}).get(concept))


def household_reason(tracking, phase, materials, delivery_day):
    """Why the form would not list this household for a challan, or None when it would.

    `tracking` is the household's newest done tracking entry (None when it has none).
    """
    if tracking is None:
        return Reason("W1", "no Toilet Material & Construction Tracking entry yet")
    observations = tracking.get("observations") or {}
    if observations.get(register.STATUS) == register.CANCELLED:
        return Reason("W2", "agreement cancelled")
    if came_by_shifting(observations, phase):
        return Reason("W11", "{} came by shifting from another household (it is in that household's challan)".format(phase))
    given = answers(tracking, register.GIVEN)
    if phase not in given:
        return Reason("W3", "{} is not ticked in its tracking entry".format(phase))
    if phase in ("Phase 2", "Phase 3 (door)") and "Phase 1" not in given:
        return Reason("W4", "Phase 1 not given yet")
    concept = register.items_concept(phase)
    if concept:
        ticked = answers(tracking, concept)
        missing = [material for material in materials if material not in ticked]
        if missing:
            return Reason("W5", "{} not ticked in {} in its tracking entry".format(", ".join(missing), concept))
    phase_day = days.to_day(observations.get(register.PHASE_DATE[phase]))
    if days.to_day(delivery_day) is None:
        return Reason("W6", "this challan has no delivery date, so the {} date cannot be compared".format(phase))
    if phase_day is None:
        return Reason("W6", "{} date is missing in its tracking entry".format(phase))
    if abs((phase_day - days.to_day(delivery_day)).days) > register.WINDOW_DAYS:
        return Reason("W6", "{} date in its tracking entry ({}) is more than {} days from this delivery date".format(
            phase, days.show(phase_day), register.WINDOW_DAYS))
    return None


def came_by_shifting(observations, phase):
    """The form's 2026-12-18 check: this phase came to the household by shifting from another household.

    The tracking entry's "Shifted material (locked)" holds {"ph": {phase: {"d": original delivery day}}}; the phase
    counts as shifted while the entry's own date of that phase is still that India day. As in the form, a record
    that cannot be read counts as no shift.
    """
    text = observations.get(register.SHIFTED)
    concept = register.PHASE_DATE.get(phase)
    if not isinstance(text, str) or not text.strip() or not concept:
        return False
    try:
        stored = json.loads(text)
    except (ValueError, RecursionError):
        return False
    shifted = stored.get("ph") if isinstance(stored, dict) else None
    shifted = shifted.get(phase) if isinstance(shifted, dict) else None
    shifted_day = shifted.get("d") if isinstance(shifted, dict) else None
    if not isinstance(shifted_day, str) or not shifted_day:
        return False
    return days.iso(observations.get(concept)) == shifted_day


def already_served(challans, own_uuid, phase, materials):
    """{household uuid: reason} for households on another live challan of this phase (Phase 1 / 2: sharing a material)."""
    concept = register.items_concept(phase)
    served = {}
    for other in challans:
        if other.get("Voided") or other.get("ID") == own_uuid:
            continue
        observations = other.get("observations") or {}
        if observations.get(register.PHASE) != phase:
            continue
        overlap = []
        if concept:
            theirs = answers(other, concept)
            overlap = [material for material in materials if material in theirs]
            if not overlap:
                continue
        number = str(observations.get(register.NUMBER) or "").strip() or "another entry"
        for household in answers(other, register.HOUSEHOLDS):
            served.setdefault(household, "already in challan {} for {}".format(
                number, ", ".join(overlap) if concept else phase))
    return served


def same_number(challans, own_uuid, number, phase):
    """The form's message when another live challan of the slum carries this number for the same phase.

    Since 2026-12-24 one paper challan may carry two phases and is entered once per phase, so the same
    number for another phase is fine (AVNI save rule E6).
    """
    wanted = "".join(str(number or "").split()).lower()       # spaces anywhere do not make another number
    if not wanted or not phase:
        return None
    for other in challans:
        if other.get("Voided") or other.get("ID") == own_uuid:
            continue
        observations = other.get("observations") or {}
        if observations.get(register.PHASE) != phase:
            continue
        if "".join(str(observations.get(register.NUMBER) or "").split()).lower() == wanted:
            return "Challan number {} is already entered for {} in this slum. Please check!!!".format(str(number).strip(), phase)
    return None
