"""Which mail a city is due today. Pure: the caller passes what was already sent."""

import hashlib

from monitoring import cycles


def window_end(cycle, off):
    """The last day an update mail may still go: two working days after the update day."""
    update = cycles.mail_days(cycle, off)[2]
    return cycles.next_working(cycles.next_working(update, off), off)


def due(today, cycle, off, sent, changed):
    """'first', 'second', 'update' or None. `sent` = kinds already sent for the cycle, `changed` = the list differs
    from the last mail. A missed run is made good on the next one; never more than one mail a day."""
    first, second, update = cycles.mail_days(cycle, off)
    if today < first or today > window_end(cycle, off):
        return None
    if not ({"first", "second"} & set(sent)):
        return "first" if today < second else "second"
    if today >= second and today < update and "second" not in sent:
        return "second"
    if today >= update and "update" not in sent and changed:
        return "update"
    return None


def fingerprint(houses):
    """Same households, same phases, same dates: same fingerprint."""
    lines = sorted("{}|{}".format(house["uuid"], ",".join("{}={}".format(row["phase"], row["given"]) for row in house["phases"]
                                                       if row["remaining"])) for house in houses if house["combo"])
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def listed_keys(houses):
    return sorted("{}:{}".format(house["uuid"], row["phase"]) for house in houses for row in house["phases"] if row["remaining"])
