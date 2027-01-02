"""The Material Delivery Register's checks, copied from the AVNI form rules (production, 2026-12-17; shifted material
2026-12-18; E6 per phase 2026-12-24; extra deliveries and the original challan of shifted material 2026-12-31; extra
deliveries of every household 2027-01-02).
tests/register_rule/compare.py compares "Households served" with the rule itself, case by case.

The wording is the form's own, so the data team reads on the desk what the field
team reads in the app. On the desk none of these blocks a change: each is a
warning that must be acknowledged, and is logged. `rule_history.PORTED` holds the
fingerprints of the rules these were copied from; when AVNI's rule changes, the
desk says so until this file is brought back in step.
"""

from collections import namedtuple

from mastersheet import extra_material
from mastersheet.extra_material import PHASE_CODES, shift_sources
from sanitation_desk.services import days, register

Reason = namedtuple("Reason", "code text")


def answers(record, concept):
    return register.as_list(((record or {}).get("observations") or {}).get(concept))


class OtherChallans(object):
    """The slum's other live challans of this phase, as one challan's households are judged against them."""

    def __init__(self, challans, own_uuid, phase, materials):
        self.served = already_served(challans, own_uuid, phase, materials)
        self.rows = [other for other in challans if not other.get("Voided") and other.get("ID") != own_uuid
                     and (other.get("observations") or {}).get(register.PHASE) == phase]

    def days_with(self, uuid, concept, material):
        """The delivery day of each of them that has this material for this household."""
        return [days.iso(other["observations"].get(register.DATE)) for other in self.rows
                if material in answers(other, concept) and uuid in answers(other, register.HOUSEHOLDS)]


def household_reason(tracking, phase, materials, delivery_day, uuid=None, others=None, saved=True):
    """Why the form would not list this household for a challan, or None when it would.

    `tracking` is the household's newest done tracking entry (None when it has none). `others`: the challans it is judged
    against (`uuid` is the household on them). `saved`: the challan is in AVNI already, as every challan on the desk is.
    """
    others = others or OtherChallans((), None, phase, materials)
    extra = tracking is not None and extra_fits(tracking.get("observations") or {}, phase, materials, delivery_day, uuid, others, saved)
    if uuid in others.served and not extra:
        return Reason("W7", others.served[uuid])
    if tracking is None:
        return Reason("W1", "no Toilet Material & Construction Tracking entry yet")
    observations = tracking.get("observations") or {}
    if observations.get(register.STATUS) == register.CANCELLED:
        return Reason("W2", "agreement cancelled")
    if extra:
        return None
    shifted = came_by_shifting(observations, phase)
    if shifted and (has_extra(observations, phase, materials)
                    or not is_original(shift_of(observations, phase), delivery_day, others, saved)):
        return Reason("W11", "{} came by shifting from another household (it is in that household's challan)".format(phase))
    given = answers(tracking, register.GIVEN)
    if phase not in given:
        return Reason("W3", "{} is not ticked in its tracking entry".format(phase))
    if phase in ("Phase 2", "Phase 3 (door)") and "Phase 1" not in given and not shifted:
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
    shift, concept = shift_of(observations, phase), register.PHASE_DATE.get(phase)
    return bool(shift and concept and shift["day"]) and days.iso(observations.get(concept)) == shift["day"]


def shift_of(observations, phase):
    """{"day", "last_day", "givers", "items"} of the shift that brought this phase, or None. `last_day` is the last day the
    material can have been delivered: the day it was shifted. Days are YYYY-MM-DD texts, as the form compares them."""
    text = observations.get(register.SHIFTED)
    source = shift_sources(text).get(PHASE_CODES.get(phase))
    if source is None:
        return None
    first = days.iso(source["day"])
    return {"day": first, "last_day": max([days.iso(house["shifted_on"]) for house in source["houses"] if house["shifted_on"]] or [first]),
            "givers": [house["uuid"] for house in source["houses"]],
            "items": extra_material.names(extra_material.stored(text)["ph"][phase].get("items"))}


def extra_deliveries(observations, phase):
    """[{"day", "items"}] of the phase's extra deliveries that have a date."""
    found = extra_material.deliveries(observations.get(extra_material.DELIVERIES.get(PHASE_CODES.get(phase))))
    return [{"day": days.iso(delivery["day"]), "items": delivery["items"]} for delivery in found if delivery["day"]]


def has_extra(observations, phase, materials):
    """An extra delivery of the phase holds one of these materials (with a date or without)."""
    found = extra_material.deliveries(observations.get(extra_material.DELIVERIES.get(PHASE_CODES.get(phase))))
    return any(material in delivery["items"] for delivery in found for material in materials)


def gap(first, second):
    return abs((days.to_day(first) - days.to_day(second)).days)


def near(day, delivery_day):
    return bool(day and delivery_day) and gap(day, delivery_day) <= register.WINDOW_DAYS


def is_original(shift, delivery_day, others, saved=True):
    """The original challan of a shifted phase: saved before, its date fits, and a giving household is on no other one."""
    day = days.iso(delivery_day)
    return (saved and near(shift["day"], day) and day <= shift["last_day"]
            and any(giver not in others.served for giver in shift["givers"]))


def dated_as_original(day, shift, extras):
    """Nearer to the original date than to any of these extra deliveries; one with the date of an extra never is."""
    if shift is None:
        return all(day != extra["day"] for extra in extras)
    return bool(day) and day <= shift["last_day"] and all(gap(day, shift["day"]) < gap(day, extra["day"]) for extra in extras)


def extra_fits(observations, phase, materials, delivery_day, uuid, others, saved=True):
    """A household with extra deliveries: for each material this challan is the one of its first delivery, or of one of its
    extra deliveries near this date that no other challan has yet."""
    concept, extras = register.items_concept(phase), extra_deliveries(observations, phase)
    shift, day = shift_of(observations, phase), days.iso(delivery_day)
    if not concept or not extras or day is None or (shift is not None and shift["day"] is None):
        return False

    own_day, ticked = (days.iso(observations.get(register.PHASE_DATE[phase])) if phase in register.as_list(observations.get(register.GIVEN))
                       else None), register.as_list(observations.get(concept))

    def fits_ordinary(material):
        """No shift: its own delivery and each extra one take one challan; the nearest date says which (2027-01-02)."""
        own = ([own_day] if own_day and material in ticked else []) + [extra["day"] for extra in extras if material in extra["items"]]
        if not own:
            return False
        mine = min(own, key=lambda one: gap(day, one))
        held = [other for other in others.days_with(uuid, concept, material) if other and min(own, key=lambda one: gap(other, one)) == mine]
        return near(mine, day) and len(held) < own.count(mine)
    if shift is None:
        return all(fits_ordinary(material) for material in materials)

    def fits(material):
        mine = [extra for extra in extras if material in extra["items"]]
        held = [dated_as_original(other, shift, mine) for other in others.days_with(uuid, concept, material)]
        if dated_as_original(day, shift, mine):
            return shift is not None and material in shift["items"] and is_original(shift, day, others, saved) and not any(held)
        return any(near(extra["day"], day) for extra in mine) and held.count(False) < len(mine)
    return all(fits(material) for material in materials)


def brought_extra(observations, phase, materials, day):
    """This challan is one of the household's extra deliveries, not the one its shifted material came on."""
    shift, extras = shift_of(observations, phase), extra_deliveries(observations, phase)
    if shift is None or not shift["day"] or day is None:
        return False
    return any(not dated_as_original(days.iso(day), shift, [extra for extra in extras if material in extra["items"]])
               for material in materials if any(material in extra["items"] for extra in extras))


def went_by_shifting(observations, phase):
    """This household shifted the phase away (to households of the slum, or out of it)."""
    if phase not in register.as_list(observations.get(register.GIVEN)):
        return False
    where = observations.get(register.IS_SHIFTED)
    return where == register.OUTSIDE_SLUM or (
        where == register.WITHIN_SLUM and bool(register.as_list(observations.get(register.SHIFTED_TO[phase]))))


def may_be_the_extra(observations, phase, materials, delivery_day, uuid, others):
    """A household with extra deliveries of these materials, where this challan is not surely its original one."""
    return has_extra(observations, phase, materials) and (
        brought_extra(observations, phase, materials, delivery_day)
        or not extra_fits(observations, phase, materials, delivery_day, uuid, others))


def took_its_place(observations, phase, materials, delivery_day, on_challan):
    """The challan is the one the shifted phase was delivered on and its giving household is off it, so nothing needs
    attention. The form still says W11 when the giving household started again and has a new challan of its own."""
    if has_extra(observations, phase, materials):
        return False        # one of its challans may be for the extra: the form's own answer stands
    source = shift_sources(observations.get(register.SHIFTED)).get(PHASE_CODES.get(phase))
    if not source or source["day"] is None or not source["houses"]:
        return False
    shifted_on = max([house["shifted_on"] for house in source["houses"] if house["shifted_on"]] or [source["day"]])
    return (abs((delivery_day - source["day"]).days) <= register.WINDOW_DAYS and delivery_day <= shifted_on
            and not {house["uuid"] for house in source["houses"]} & set(on_challan))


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
