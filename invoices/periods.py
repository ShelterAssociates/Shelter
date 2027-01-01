"""A house with a second agreement, seen as one house per agreement.

After a write-off a house can get a new agreement: a new Tracking entry, with its own material, challans and vendor. What was
brought in the first period is still paid, once, with the first entry's counts. So the bills see such a house as one house for
each of its agreements ("period"). Only a house with an earlier entry that was cancelled with its material still there has
periods; every other house is one house, exactly as before (house["periods"] is not there)."""

from invoices import extra
from invoices.models import house_key

MARK = "#"


def real(uuid):
    """The household's AVNI uuid of a period's own id."""
    return uuid.split(MARK)[0]


def given_days(toilet):
    return [day for day in toilet["dates"].values() if day]


def start(toilet):
    """The day an agreement starts: its date, else the first delivery, else None."""
    return toilet["agreement"] or min(given_days(toilet), default=None)


def make_periods(earlier, newest, by_delivery=False):
    """Joins the facts of the entries of one house, oldest agreement first. Each knows the others and from when to when it goes.
    by_delivery: an agreement without a date starts with its first delivery."""
    every = earlier + [newest]
    starts = [start(house["toilet"]) if by_delivery else house["toilet"]["agreement"] for house in every]
    told = None not in starts and all(one < other for one, other in zip(starts, starts[1:]))
    for place, house in enumerate(every):
        house["periods"] = every
        house["since"] = starts[place] if told else None
        house["until"] = starts[place + 1] if told and place + 1 < len(every) else None
        if house is not newest:
            house["uuid"] = "{}{}{}".format(house["uuid"], MARK, house["record_uuid"])


def slot(house):
    """The key of the house's material on bills: its number, with the entry for an earlier period."""
    key = house_key(house["number"])
    return key + MARK + house["record_uuid"] if MARK in house["uuid"] else key


def given(house, phase):
    return bool(house["toilet"]["dates"].get(phase) or house["vendors"].get(phase) or house["unmapped"].get(phase))


def listed(house, phase):
    """The periods in which the phase can have been brought, oldest first. An ended one without it never got it."""
    every = house.get("periods") or [house]
    return [one for one in every[:-1] if given(one, phase)] + every[-1:]


def several(house, phase):
    return bool(house.get("periods")) and len(listed(house, phase)) > 1


def pick(house, phase, day):
    """The period a delivery of this day belongs to, or None when it cannot be told.

    The entry that has this very day, for its normal or its extra material; else the agreement that ran on that day, unless its material is of another day and
    exactly one other entry's fits."""
    options = listed(house, phase)
    if len(options) == 1:
        return options[0]
    if day is None:
        return None
    days = [[one["toilet"]["dates"].get(phase)] + [more["day"] for more in one["extra"].get(phase, ())] for one in options]
    exact = [one for one, its in zip(options, days) if day in its]
    if len(exact) == 1:
        return exact[0]
    near = [one for one, its in zip(options, days) if any(extra.near(when, day) for when in its)]
    within = None
    if all(one["since"] for one in options):
        within = next((one for one in reversed(options) if one["since"] <= day), options[0])
        if not near or within in near or within["toilet"]["dates"].get(phase) is None:
            return within
    return near[0] if len(near) == 1 else within


def ran_on(house, day):
    """Whether a house's period includes the day; always for a house with one agreement."""
    if not house.get("periods"):
        return True
    if not house["since"] or day is None:
        return house["uuid"] == house["periods"][-1]["uuid"]
    first = house["periods"][0]["uuid"] == house["uuid"]
    return (first or house["since"] <= day) and (house["until"] is None or day < house["until"])


def mark(house, phase):
    """What a bill's row keeps of the period, None for a house that got the phase in one period only."""
    if not several(house, phase):
        return None
    agreement = house["toilet"]["agreement"]
    return {"entry": house["record_uuid"], "agreement": agreement.isoformat() if agreement else ""}


def key(marked):
    return "agreement-{}".format(marked.get("agreement") or marked.get("entry")) if marked else ""


def label(marked):
    from mastersheet.extra_material import day

    return "Agreement of {}".format(extra.day_text(day(marked["agreement"]))) if marked["agreement"] else "Agreement without a date"


def of_row(row, house, challans):
    """The period a stored bill row is for, or None when neither the bill nor AVNI says it."""
    from mastersheet.extra_material import day

    options = listed(house, row.phase)
    saved = row.saved if isinstance(row.saved, dict) else {}
    entry = (saved.get("period") or {}).get("entry")
    for one in options:
        if len(options) == 1 or entry and one["record_uuid"] == entry:
            return one
    challan = challans.get(row.challan_uuid) if row.challan_uuid else None
    on = challan["day"] if challan else row.challan_date or day((saved.get("extra") or {}).get("day"))
    if on:
        return pick(house, row.phase, on)
    second = options[1]["since"]
    return options[0] if second and row.bill_date and row.bill_date < second else None      # billed before the next agreement


def untold(house, phase, challan):
    """A35: the question about a challan no period can be told for."""
    return "House {}: it has more than one agreement, and it cannot be told which one challan {} of {} is for. Enter the date of agreement in " \
           "each of its Tracking entries in AVNI".format(house["number"], challan["number"], extra.day_text(challan["day"]))
