"""The "Old-date limits lifted until" flag on a household entry (AVNI, since 2026-12-28).

Tracking, Household Level Daily Reporting and the Family factsheet each have a read-only question for the concept
"Old-date limits lifted until" (a day). While that day is today or later (India time, inclusive), the phone app lets
the field team correct the entry although it is old: on Tracking and Daily Reporting the time limits and the "saved
on an earlier day" locks are lifted and the locked copies are rebuilt from the corrected values on save (the phone
keeps the accepted old dates in "Old-date accepted values", which only the phone writes); on the Family factsheet the
3-month lock is lifted and copied answers are not copied again. After that day the entry behaves as before. The forms' rules: avni-form-mcp/tools/gen-old-date-flag.mjs.

The desk sets the day (today + 1 to 30 days) or removes it ("end early"), on one entry or from a file
(old_date_upload), through safe_write like every other correction. Such a change is made on its own, never mixed
with other corrections. The write does not depend on the form cache knowing the question: the entry is sent back
whole with the answer under the concept name, which AVNI resolves, and the read-back compares it as a day.
"""

from datetime import timedelta

from avni_console.services import locks
from sanitation_desk.services import days

FLAG = "Old-date limits lifted until"
FLAG_UUID = "208713de-5fce-4697-8a2c-48fda3dfb2c2"
LABEL = "Old-date limits lifted until - set by the data team, do not edit"
# Filled by the phone while the flag is on (JSON {date concept: YYYY-MM-DD}): the old dates the data team accepted.
# The desk never writes or clears it; a desk write sends the entry back whole, so it is carried through unchanged.
ACCEPTED = "Old-date accepted values"
ACCEPTED_UUID = "24ee7f7d-baaf-4211-b7a7-e6ee0b347473"
FACTSHEET_FORM = "2160b4e1-cfb4-4eb3-a838-3569f86dd70f"
# The form, and the question that shows the day on it (same uuids on UAT and production).
FORMS = {"tracking": locks.TRACKING, "daily": locks.DAILY, "factsheet": FACTSHEET_FORM}
QUESTIONS = {"tracking": "34d55e43-bcff-4719-8d38-6d5632adcc2c", "daily": "9240813a-0165-4fb0-9a2f-b67a1d5c6b39",
             "factsheet": "f96014d3-fa93-43bb-a2da-2ecb2d919f02"}
KINDS = ("tracking", "daily", "factsheet")
MIN_DAYS, MAX_DAYS, DEFAULT_DAYS = 1, 30, 7
CATEGORY = "old_date"


def days_from(value):
    """A whole number of days from 1 to 30, or None. Accepts 7, 7.0 and " 7 "; not 7.5, "seven" or True."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, float):
        if not value.is_integer():
            return None
        value = int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            return None
        value = int(text)
    if not isinstance(value, int) or not MIN_DAYS <= value <= MAX_DAYS:
        return None
    return value


def until(count, today=None):
    """The last day corrections are allowed when they are allowed for `count` days from today (India)."""
    return (today or days.today()) + timedelta(days=count)


def held(fetched):
    """The day the entry holds, or None. The question sits at the top of the form on all three forms."""
    return days.to_day((fetched.get("observations") or {}).get(FLAG))


def state(fetched, today=None):
    """What the desk shows on an entry: the day, and whether corrections are allowed now or that day has passed."""
    day, today = held(fetched), today or days.today()
    return {"until": day.isoformat() if day else None, "until_shown": days.show(day), "active": bool(day and day >= today),
            "ended": bool(day and day < today)}


def asks(wanted):
    return FLAG in (wanted.get("set") or {}) or FLAG in (wanted.get("clear") or ())


def lifted(profile_key):
    if profile_key == "factsheet":
        return "the 3-month lock is lifted (copied answers are not copied again: what was saved is kept)"
    return "the time limits and the “saved on an earlier day” locks are lifted, and the locked copies are written again from the corrected values when they save"


def build(plan, fetched, wanted, context):
    """Fill `plan` with the flag's change: a day from today to 30 days ahead, or its removal. Nothing else."""
    key = context["profile"].key if context.get("profile") else "tracking"
    others = [name for name in (wanted.get("set") or {}) if name != FLAG] + [name for name in (wanted.get("clear") or ()) if name != FLAG]
    if others or (FLAG in (wanted.get("set") or {}) and FLAG in (wanted.get("clear") or ())):
        plan.errors.append("Allowing old-date corrections is saved on its own. Save the other corrections separately.")
        return plan
    today = context.get("today") or days.today()
    now = held(fetched)
    if FLAG in (wanted.get("clear") or ()):
        if now is None:
            return plan
        plan.changes[FLAG] = None
        plan.field(FLAG, days.show(now), None, "clear")
        plan.notes.append("The old-date limits apply again from now: the field team cannot correct this entry in the app "
                          "once it is past the form's time limits.")
        return plan
    raw = wanted["set"][FLAG]
    day = days.strict_day(raw) if isinstance(raw, str) else None
    if day is None:
        plan.errors.append("{}: '{}' is not a date. Write it as DD-MM-YYYY.".format(FLAG, raw))
        return plan
    last = until(MAX_DAYS, today)
    if day < today:
        plan.errors.append("{} has passed. Old-date corrections can be allowed from today up to {} days ahead.".format(days.show(day), MAX_DAYS))
        return plan
    if day > last:
        plan.errors.append("Old-date corrections can be allowed for at most {} days, until {}.".format(MAX_DAYS, days.show(last)))
        return plan
    if now == day:
        return plan
    plan.changes[FLAG] = day.isoformat()
    plan.field(FLAG, days.show(now) or None, days.show(day), "set")
    plan.notes.append("Until {} (India time, that day included) the field team can correct this entry in the app although it is "
                      "old: {}. After that day the entry is locked as before.".format(days.show(day), lifted(key)))
    return plan
