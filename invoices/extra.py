"""Extra material a receiving house got on top of what was shifted to it, and which of its deliveries a challan is for.

Every delivery is paid once, to the vendor who brought it: the normal one with the house's own counts, each extra one with
the counts of that delivery. Where the papers do not say which delivery is meant, the bill stops (A35) and a person decides.
"""

from django.conf import settings

from invoices.money import to_decimal
from mastersheet import extra_material

VENDOR_QUESTIONS = ("Phase 1 extra vendors", "Phase 2 extra vendors")
ANY_SAND = "Number of sand bags given"
# The count questions of each item, as the form writes them. An item that is not here has no count (Pan, hardware).
ITEM_QUESTIONS = {
    "Bricks": ("Number of bricks given",), "Pre-mix plaster": ("Number of Pre mix plaster bags are given ?",),
    "Cement": ("Number of cement bags given",), "Sanala": ("Number of Sanala bags given",),
    "Crush sand": ("Number of crush sand bags given", ANY_SAND), "Fine sand": ("Number of fine sand bags given", ANY_SAND),
    "River sand": ("Number of river sand bags given", ANY_SAND), "Tiles": ("Number of tile boxes given",),
}
FAR = 10 ** 6


def day_text(day):
    return day.strftime("%d-%b-%Y") if day else "no date"


def label(delivery):
    """What a bill's house row keeps to say that it is an extra delivery, not the house's normal material."""
    return "Extra material of {}".format(day_text(delivery["day"]))


def deliveries(text, counts_to, vendors_map):
    """The extra deliveries of one phase as a bill needs them: counts by material, vendors by id."""
    found = [delivery_of(entry, counts_to, vendors_map) for entry in extra_material.deliveries(text)]
    entered = [delivery["key"] for delivery in found]
    for place, delivery in enumerate(found):
        before = entered[:place].count(delivery["key"])     # the form keeps each delivery in its place in the list
        if before:
            delivery["key"] = "{}-{}".format(delivery["key"], before + 1)
        delivery["alike"] = [other["day"] for index, other in enumerate(found) if index != place and is_alike(delivery, other)]
    return found


def delivery_of(entry, counts_to, vendors_map):
    counts, by_hand = {}, []
    for question, count in entry["counts"].items():
        if question in counts_to:
            counts[counts_to[question]] = counts.get(counts_to[question], 0) + to_decimal(count)
    materials = set(counts)
    for item in entry["items"]:
        linked = [counts_to[question] for question in ITEM_QUESTIONS.get(item, ()) if question in counts_to]
        if not linked:
            by_hand.append(item)
        elif not materials.intersection(linked):
            materials.add(linked[0])      # ticked without a count: asked for, never guessed
    names = {name.strip() for name in entry["vendors"]}
    entered = entry["on"] or entry["day"]
    return {"key": entered.isoformat() if entered else "no-date", "day": entry["day"], "items": list(entry["items"]),
            "counts": counts, "materials": materials, "by_hand": by_hand, "vendor_names": names,
            "vendors": {vendors_map[name].id for name in names if name in vendors_map},
            "unmapped": {name for name in names if name not in vendors_map}}


def is_alike(one, other):
    return bool(one["counts"]) and one["counts"] == other["counts"] and one["vendor_names"] == other["vendor_names"]


def vendor_ids(house):
    """Every vendor AVNI names for the house, for its normal and its extra deliveries."""
    found = {vendor_id for ids in house["vendors"].values() for vendor_id in ids}
    return found | {vendor_id for listed in house["extra"].values() for delivery in listed for vendor_id in delivery["vendors"]}


def near(one, other):
    return bool(one and other) and abs((one - other).days) <= settings.VERIFICATION_DATE_TOLERANCE_DAYS


def normal_delivery(house, phase):
    return {"day": house["toilet"]["dates"].get(phase), "vendors": house["vendors"].get(phase, set()),
            "unmapped": house["unmapped"].get(phase, set()), "normal": True}


def part_delivery(part):
    """What one giving house gave, as a delivery of the house that got the material of several."""
    return {"day": part.day, "vendors": part.vendors, "unmapped": part.unmapped, "parts": [part]}


def delivery_for(house, phase, challan, vendor=None, others=(), parts=()):
    """(what the challan is for: an extra delivery, the parts of some giving houses, or None for the normal delivery; why a
    person must say it, or "").

    others: the other challans of the phase that list the house. The date decides, an equal date before a near one; a
    delivery another challan is dated on is that challan's; after that the vendor being billed decides. parts: what each
    giving house gave, when there are several (holding.Part)."""
    extras = house["extra"].get(phase, [])
    if not extras and not parts:
        return None, ""
    day, went = challan["day"], house["away"].get(phase)
    every = ([part_delivery(part) for part in parts] or [normal_delivery(house, phase)]) + extras
    if went and not went.outside:       # what it had got by shifting went on: only its extras can be on a challan of this house
        every = extras if any(near(one["day"], day) for one in extras) else [normal_delivery(house, phase)]
    fitting = [one for one in every if near(one["day"], day)]
    if not fitting:
        free = [one for one in every if not any(near(one["day"], other["day"]) for other in others)] or every
        return chosen([min(free, key=lambda one: abs((one["day"] - day).days) if one["day"] and day else FAR)]), ""
    exact = [one for one in fitting if one["day"] == day]
    if exact and (len(exact) == len(fitting) or not any(other["day"] == day for other in others)):
        fitting = exact
    elif not exact:
        fitting = [one for one in fitting if not any(other["day"] == one["day"] for other in others)] or fitting
    fitting = of_vendor(fitting, vendor)
    exact = [one for one in fitting if one["day"] == day]
    papers = 1 + sum(1 for other in others if other["day"] == day)
    if exact and vendor is not None and papers <= sum(1 for one in every if one["day"] == day):
        fitting = exact         # each challan of the day has a delivery of the day
    if len(fitting) == 1 or all(one.get("parts") for one in fitting):
        return chosen(fitting), ""      # one challan brought all of it
    place = same_day_place(every, challan, vendor, others) or same_day_place(together(every, day, vendor), challan, vendor, others)
    if place is not None:
        return chosen([place]), ""
    return chosen(fitting[:1]), "House {}: challan {} of {} fits {} deliveries of the house ({}); correct the dates in AVNI so " \
        "that each challan fits one".format(house["number"], challan["number"], day_text(day), len(fitting), ", ".join(
            "{} of {}".format("normal" if one.get("normal") else "house {}'s".format(one["parts"][0].number) if one.get("parts")
                              else "extra", day_text(one["day"])) for one in fitting))


def of_vendor(options, vendor):
    """The deliveries this vendor brought; else those with a vendor name nobody has linked yet; else the first."""
    if len(options) < 2 or vendor is None:
        return options
    return [one for one in options if vendor.id in one["vendors"]] or [one for one in options if one["unmapped"]] or options[:1]


def together(every, day, vendor):
    """The deliveries with what one vendor brought from several giving houses on this day as one: they can share a challan."""
    mine = [one for one in every if one.get("parts") and one["day"] == day and vendor is not None and vendor.id in one["vendors"]]
    rest = [one for one in every if not any(one is other for other in mine)]
    return ([dict(mine[0], parts=[part for one in mine for part in one["parts"]])] if mine else []) + rest


def same_day_place(every, challan, vendor, others):
    """The delivery of a challan when a vendor brought several on its day and every delivery of that day, by whichever vendor,
    has a challan of that day. The challans do not name the vendor, so the first number takes the vendor's first delivery:
    which is which changes nothing in what the vendor is paid. Else None."""
    of_the_day = [one for one in every if one["day"] and one["day"] == challan["day"]]
    mine = [one for one in of_the_day if vendor is not None and vendor.id in one["vendors"]]
    papers = sorted([challan] + [other for other in others if other["day"] == challan["day"]],
                    key=lambda paper: (str(paper["number"]), paper["uuid"]))
    if not mine or len(papers) != len(of_the_day) or any(one["unmapped"] for one in of_the_day) or any(len(one["vendors"]) != 1 for one in mine):
        return None
    return mine[papers.index(challan) % len(mine)]


def chosen(options):
    """None for the normal delivery, else the extra one, or the parts taken together."""
    if options[0].get("parts"):
        return dict(options[0], parts=[part for one in options for part in one["parts"]])
    return None if options[0].get("normal") else options[0]


def part_facts(house, phase, delivery, day):
    """The house as the parts of some giving houses see it: their day and vendors. The counts are worked out for each
    material (holding.counted), after what other bills have."""
    parts = delivery["parts"]
    days = [part.day for part in parts if part.day]
    nearest = min(days, key=lambda one: abs((one - day).days)) if days and day else (days or [None])[0]
    toilet = dict(house["toilet"], dates=dict(house["toilet"]["dates"], **{phase: nearest}))
    return dict(house, parts=parts, toilet=toilet, **{
        name: dict(house[name], **{phase: set().union(*[getattr(part, name) for part in parts])})
        for name in ("vendors", "vendor_names", "unmapped")})


def facts_for(house, phase, delivery):
    """The house as one extra delivery sees it: that delivery's counts, vendor and date. The extra stays with the house
    when its shifted material moves on, so nothing of the phase counts as shifted."""
    toilet = dict(house["toilet"], dates=dict(house["toilet"]["dates"], **{phase: delivery["day"]}))
    return dict(house, delivery=delivery, counts=delivery["counts"], toilet=toilet, moved_on=phase in house["away"],
                vendors=dict(house["vendors"], **{phase: delivery["vendors"]}),
                vendor_names=dict(house["vendor_names"], **{phase: delivery["vendor_names"]}),
                unmapped=dict(house["unmapped"], **{phase: delivery["unmapped"]}),
                shifted_to={code: number for code, number in house["shifted_to"].items() if code != phase},
                away={code: went for code, went in house["away"].items() if code != phase})


def part_label(numbers):
    return "Material shifted from house {}".format(", ".join(numbers))


def entry_key(uuid, delivery, marked=None):
    """What the page calls a house on a challan: an extra delivery of a house is not the house's own row, nor is what it got in
    another agreement (marked: periods.mark)."""
    from invoices import periods

    if delivery and delivery.get("parts"):
        uuid = "{}@from-{}".format(uuid, "-".join(part.number for part in delivery["parts"]))
    elif delivery:
        uuid = "{}@{}".format(uuid, delivery["key"])
    return "{}@{}".format(uuid, periods.key(marked)) if marked else uuid


def questions_for_a_person(house, phase, delivery):
    """[(stops the bill, text)] about an extra delivery that the bill cannot answer itself."""
    number, day, found = house["number"], day_text(delivery["day"]), []
    if len(delivery["vendors"]) + len(delivery["unmapped"]) > 1:
        found.append((True, "House {}: the extra delivery of {} names {} vendors ({}) with one count; AVNI must say who "
                            "brought how much, one vendor for each delivery".format(
                                number, day, len(delivery["vendor_names"]), ", ".join(sorted(delivery["vendor_names"])))))
    alike = [day_text(other) for other in delivery["alike"]]
    own = {material: count for material, count in house["counts"].items() if material in delivery["counts"]}
    if is_alike(delivery, {"counts": own, "vendor_names": house["vendor_names"].get(phase, set())}):
        alike.insert(0, "{} (the normal one)".format(day_text(house["toilet"]["dates"].get(phase))))
    if alike:
        found.append((False, "House {}: the extra delivery of {} has the same counts and vendor as the delivery of {}; check "
                             "that both really came".format(number, day, " and ".join(alike))))
    return found
