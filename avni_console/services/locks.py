"""Keep the read-only lock fields of AVNI forms in step when the console changes the question they lock.

The app's form rules compare each lock with its question and refuse to save a
visit whose lock is stale, so every write that changes a locked question also
writes its lock. Mappings are keyed by form uuid, then concept uuid: one concept
(e.g. the door date) has a different lock on each form. A lock is written only
when its concept is a question of the form, so forms without it are left alone.
"""

import json
import logging
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone

from dateutil import parser

from avni_console.services import payload, values

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
SAVED_EARLIER = "saved-earlier"

DAILY = "35387477-c0a5-46ae-bcf7-019e7310a488"
TRACKING = "7d335ec2-7c29-47b2-b084-20503e1cd8e4"
MOBILIZATION = "9d144e8c-11d6-416f-9cb6-40413eedb955"
SANITATION = "e92ec2d8-6e04-465d-80f1-f19bba4b7ee1"
SANITATION_INP = "9c2e1782-3792-4618-8a46-7bf4c8953400"

AGREEMENT = "df2bcfc9-3cb3-4fbb-95db-9d3eb8a2bfdb"
AGREEMENT_LOCK = "1ac05952-9177-453f-9dcf-855ca5dbb9cb"
SURVEY_DATE = "a594f087-caa1-4210-93e6-247420569d61"
ACTIVITY_LOCK = "f5a836c6-b08c-4091-94b0-7bffdaa1eb56"
TOILET_AT_HOME = "7bc6494f-5101-4e28-b4f0-e9856d432d27"
TOILET_STATUS = "5b492cf8-f55d-48d1-a88b-2a59c66d7fc0"
TOILET_TYPE = "104d124c-d926-456f-90a3-20549c56427b"
TOILET_LOCK = "55db8592-f742-447b-91e9-786052474df1"

# Same value as the question, on these forms.
DATE_LOCKS = {
    DAILY: {AGREEMENT: AGREEMENT_LOCK},
    TRACKING: {AGREEMENT: AGREEMENT_LOCK},
}

DAILY_SAVED_DATES = "a6b54a27-fd4d-46db-a0a4-588da6a61d48"
PHASE1_LOCK = "4e36240e-399b-4694-818c-6094efb5bf3d"
PHASE2_LOCK = "c25165bd-4368-48e7-bca9-4f812b389123"
DOOR_LOCK = "2258af28-cce8-4f74-9aad-3aa9ce106756"
SEPTIC_LOCK = "75d7040a-93ae-49f5-abb4-22bab611951b"
CONSTRUCTION_LOCK = "dfa47743-da63-42cc-8aca-db79d16f7e26"
CANCELLATION_LOCK = "ad2ba186-656d-4edd-b7ed-9659b50b946b"

# {form uuid: {question concept uuid: (lock concept uuid, json key)}}; the lock holds {key: "YYYY-MM-DD"}.
JSON_LOCKS = {
    DAILY: {
        "79a468ad-87ef-4758-b551-b7f2150df654": (DAILY_SAVED_DATES, "bricks"),
        "4c9bef07-0258-41de-9e12-1751528aa670": (DAILY_SAVED_DATES, "premix"),
        "cdb26620-2edc-4a9c-8d61-c2a2c0b75e3d": (DAILY_SAVED_DATES, "sanala"),
        "4e22c6d4-449a-41b9-9454-48cd3889cade": (DAILY_SAVED_DATES, "crushSand"),
        "d65aa6d5-0937-4082-8e9e-135fa3e126af": (DAILY_SAVED_DATES, "fineSand"),
        "ca3cdd2f-93f4-4424-918d-1ff70fe5f67f": (DAILY_SAVED_DATES, "riverSand"),
        "c48f459a-c0b5-4928-a4d0-2f85251c9e16": (DAILY_SAVED_DATES, "cement"),
        "8ca3659c-90cd-475b-b65e-15d20eb920d5": (DAILY_SAVED_DATES, "pan"),
        "9bba18c7-8c93-4c08-ac0d-0eb7ef69ec7b": (DAILY_SAVED_DATES, "tiles"),
        "563ba6d8-3675-44df-98f5-e55df8307d62": (DAILY_SAVED_DATES, "hardware"),
        "ee41ce0e-33a0-4913-a044-298114e82fd6": (DAILY_SAVED_DATES, "door"),
        "cf7321e2-ea56-4a81-ae1b-639b05590afc": (DAILY_SAVED_DATES, "septicTank"),
        "7eac830d-5f10-4b20-98c3-ed181d14c2b5": (DAILY_SAVED_DATES, "started"),
        "f9551ca3-3fa9-4ac5-94cd-502c9bf9541f": (DAILY_SAVED_DATES, "completed"),
        "52e00f64-3987-4c19-b56a-4f7ad69c4308": (DAILY_SAVED_DATES, "drainage"),
        "edd533cc-3670-4cfa-a08c-11e4a549de1b": (DAILY_SAVED_DATES, "cancelled"),
        "fd5d3a79-47d2-4f29-bd7a-f9e4f972033e": (DAILY_SAVED_DATES, "shift1"),
        "e4158ba7-e98f-426c-bdb0-9bd2853b4851": (DAILY_SAVED_DATES, "shift2"),
        "f81df4e5-7f24-4279-a077-4469f5d47e0b": (DAILY_SAVED_DATES, "shift3"),
    },
    TRACKING: {
        "53075a94-153f-4bc4-b467-d75379549cdb": (PHASE1_LOCK, "p1"),
        "40b40de7-ee6c-411f-ad62-4ea42f0fd867": (PHASE2_LOCK, "p2"),
        "ee41ce0e-33a0-4913-a044-298114e82fd6": (DOOR_LOCK, "door"),
        "cf7321e2-ea56-4a81-ae1b-639b05590afc": (SEPTIC_LOCK, "septicTank"),
        "7eac830d-5f10-4b20-98c3-ed181d14c2b5": (CONSTRUCTION_LOCK, "started"),
        "f9551ca3-3fa9-4ac5-94cd-502c9bf9541f": (CONSTRUCTION_LOCK, "completed"),
        "52e00f64-3987-4c19-b56a-4f7ad69c4308": (CONSTRUCTION_LOCK, "drainage"),
        "edd533cc-3670-4cfa-a08c-11e4a549de1b": (CANCELLATION_LOCK, "cancelled"),
        "e9c46a7f-ff85-4ee1-b1e9-47151c44ee10": (CANCELLATION_LOCK, "shifted"),
    },
}

# Phase 1 and Phase 2 of the Tracking form (since 2026-12-04): their lock also holds `_v`, the list of delivery
# versions (date, items, quantities, the day each was entered), and `_on`, the day the current date was entered.
# The form compares what is on the page with the latest version, so a correction made here must replace that
# version, or the app shows the field team an error on the entry. Names are the form's concept names.
VERSIONED = {
    TRACKING: (
        {"key": "p1", "date": "Phase 1 delivery date (latest)", "items": "Phase 1 items given",
         "lock": "Saved dates (locked) - Phase 1", "history": "Phase 1 delivery history",
         "qty": (("Number of bricks given", "bricks"), ("Number of Pre mix plaster bags are given ?", "pre-mix plaster bags"),
                 ("Number of sand bags given", "sand bags"), ("Number of crush sand bags given", "crush sand bags"),
                 ("Number of fine sand bags given", "fine sand bags"), ("Number of river sand bags given", "river sand bags"),
                 ("Number of cement bags given", "cement bags"), ("Number of Sanala bags given", "Sanala bags"))},
        {"key": "p2", "date": "Phase 2 delivery date (latest)", "items": "Phase 2 items given",
         "lock": "Saved dates (locked) - Phase 2", "history": "Phase 2 delivery history",
         "qty": (("Number of tile boxes given", "tile boxes"),)},
    ),
}
ENTERED_EARLIER = "earlier"

TOILET_FORMS = (SANITATION, SANITATION_INP)
COMPLETED = "Completed, connected and in use"
SBM_TOILET = "Toilet under SBM"
OWN = "own"


def sync_lock_fields(form, fetched, changes, record_uuid="", today=None):
    """`changes` plus the lock fields they move; a lock the request sets itself is kept as sent."""
    names = concept_names(form)
    today = today or ist_today()
    locks = {}
    locks.update(date_locks(form, names, changes))
    locks.update(json_locks(form, names, fetched, changes, record_uuid))
    locks.update(version_locks(form, names, fetched, changes))
    locks.update(activity_lock(form, names, changes, today))
    locks.update(toilet_lock(form, names, fetched, changes, today))
    locks = {name: value for name, value in locks.items() if name not in changes}
    merged = dict(changes)
    merged.update(payload.real_changes(form, fetched, locks))
    return merged


def concept_names(form):
    """{concept uuid: concept name} of the form's active questions."""
    return {q.concept_uuid: q.concept_name for q in form.questions.filter(is_active=True) if q.concept_uuid}


def ist_today():
    return datetime.now(IST).date()


def ist_day(value):
    """'YYYY-MM-DD' of a stored AVNI date in India time: 2026-11-19T18:30:00.000Z is 2026-11-20."""
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        return value.isoformat()
    else:
        moment = parser.isoparse(str(value).strip())
    if moment.tzinfo is None:
        return moment.date().isoformat()
    return moment.astimezone(IST).date().isoformat()


def cleared(value):
    return value is values.CLEAR or value is None or value == ""


def date_locks(form, names, changes):
    locks = {}
    for question, lock in DATE_LOCKS.get(form.uuid, {}).items():
        name, lock_name = names.get(question), names.get(lock)
        if name in changes and lock_name:
            locks[lock_name] = changes[name]
    return locks


def json_locks(form, names, fetched, changes, record_uuid):
    covered = {}
    for question, (lock, key) in JSON_LOCKS.get(form.uuid, {}).items():
        if names.get(question) and names.get(lock):
            covered.setdefault(names[lock], []).append((names[question], key))
    locks = {}
    for lock_name, fields in covered.items():
        if not any(name in changes for name, key in fields):
            continue
        written = json_lock(form, fetched, changes, lock_name, fields, record_uuid)
        if written is not None:
            locks[lock_name] = written
    return locks


def json_lock(form, fetched, changes, lock_name, fields, record_uuid):
    """The lock's new text, or None to leave it as it is (missing locks are filled by the app)."""
    raw = payload.current_values(form, fetched, [lock_name])[lock_name]
    if raw is None or not str(raw).strip():
        return None
    try:
        lock = raw if isinstance(raw, dict) else json.loads(raw)
    except (TypeError, ValueError):
        lock = None
    if not isinstance(lock, dict):
        logger.warning("%s: '%s' is not valid JSON (%r); rebuilt from the saved dates", record_uuid, lock_name, raw)
        current = payload.current_values(form, fetched, [name for name, key in fields])
        current.update({name: changes[name] for name, key in fields if name in changes})
        lock = {key: ist_day(current[name]) for name, key in fields if not cleared(current[name])}
        return dump(lock)
    for name, key in fields:
        if name not in changes:
            continue
        # A lock that records the day each date was entered (`_on`) keeps it in step: a date written from here
        # counts as entered earlier, which is what the app itself writes for a date saved on an earlier day.
        entered = lock.get("_on") if isinstance(lock.get("_on"), dict) else None
        if cleared(changes[name]):
            lock.pop(key, None)
            if entered is not None:
                entered.pop(key, None)
        else:
            lock[key] = ist_day(changes[name])
            if entered is not None:
                entered[key] = ENTERED_EARLIER
    return dump(lock)


def version_locks(form, names, fetched, changes):
    """Phase 1 / 2: the corrected date, items and quantities replace the latest delivery version in the lock.

    The day that version was entered is kept, so the correction is a correction and not a further delivery.
    A lock that is missing, unreadable or from before versions were kept is left to the plain-key handler.
    """
    present = set(names.values())
    locks = {}
    for spec in VERSIONED.get(form.uuid, ()):
        watched = [spec["date"], spec["items"]] + [name for name, label in spec["qty"]]
        if spec["lock"] not in present or not any(name in changes for name in watched):
            continue
        lock = parsed_lock(payload.current_values(form, fetched, [spec["lock"]])[spec["lock"]])
        key = spec["key"]
        if lock is None or not isinstance(lock.get("_v"), dict) or not isinstance(lock["_v"].get(key), list):
            continue
        current = payload.current_values(form, fetched, watched)
        for name in watched:
            if name in changes:
                current[name] = None if cleared(changes[name]) else changes[name]
        versions = [entry for entry in lock["_v"][key] if isinstance(entry, dict)]
        entered = (versions[-1].get("on") if versions and isinstance(versions[-1], dict) else None) or ENTERED_EARLIER
        latest = snapshot(spec, current)
        if not latest["d"] and not latest["items"] and not latest["qty"]:
            # The phase is taken off the entry altogether: no delivery is left, so no version and no history.
            locks[spec["lock"]] = dump(OrderedDict([("_v", {key: []})]))
            if spec["history"] in present:
                locks[spec["history"]] = values.CLEAR
            continue
        latest["on"] = entered
        versions = versions[:-1] + [latest]
        rebuilt = OrderedDict()
        if latest["d"]:
            rebuilt[key] = latest["d"]
            rebuilt["_on"] = {key: entered}
        rebuilt["_v"] = {key: versions}
        locks[spec["lock"]] = dump(rebuilt)
        if spec["history"] in present:
            locks[spec["history"]] = history_text(spec, versions)
    return locks


def parsed_lock(raw):
    if raw is None or not str(raw).strip():
        return None
    try:
        lock = raw if isinstance(raw, dict) else json.loads(raw)
    except (TypeError, ValueError):
        return None
    return lock if isinstance(lock, dict) else None


def snapshot(spec, current):
    """One delivery as the form keeps it: {d, items (sorted), qty (only the numbers present)}."""
    items = current.get(spec["items"])
    items = sorted(items) if isinstance(items, list) else ([items] if items else [])
    quantities = OrderedDict()
    for name, label in spec["qty"]:
        number = as_number(current.get(name))
        if number is not None:
            quantities[name] = number
    day = current.get(spec["date"])
    return OrderedDict([("d", None if cleared(day) else ist_day(day)), ("items", items), ("qty", quantities)])


def as_number(value):
    """A stored quantity as JSON would print it in the app: 180, not 180.0."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number == int(number) else number


def history_text(spec, versions):
    """The read-only history question, in the form's own wording."""
    labels = dict(spec["qty"])

    def day_first(day):
        return "{}-{}-{}".format(day[8:10], day[5:7], day[0:4]) if day else "-"

    lines = []
    for number, entry in enumerate(versions, 1):
        entered = entry.get("on")
        when = " (saved before versions were kept)" if entered == ENTERED_EARLIER else " (entered on {})".format(day_first(entered))
        quantities = entry.get("qty") or {}
        line = "Version {}{}: delivery date {}; items: {}".format(
            number, when, day_first(entry.get("d")), ", ".join(entry.get("items") or []) or "-")
        if quantities:
            line += "; " + ", ".join("{} {}".format(labels.get(name, name), quantities[name]) for name in quantities)
        lines.append(line)
    return "\n".join(lines)


def dump(lock):
    return json.dumps(lock, separators=(",", ":"))


def activity_lock(form, names, changes, today):
    """Meeting & Mobilization: '<day>|saved-earlier' freezes the new activity date; '|<today>' when it is cleared."""
    if form.uuid != MOBILIZATION:
        return {}
    name, lock_name = names.get(SURVEY_DATE), names.get(ACTIVITY_LOCK)
    if name not in changes or not lock_name:
        return {}
    value = changes[name]
    if cleared(value):
        return {lock_name: "|" + today.isoformat()}
    return {lock_name: "{}|{}".format(ist_day(value), SAVED_EARLIER)}


def toilet_lock(form, names, fetched, changes, today):
    """Sanitation: 'own|saved-earlier' when the visit becomes own toilet, '|<today>' when it stops being one."""
    if form.uuid not in TOILET_FORMS or not names.get(TOILET_LOCK):
        return {}
    deciding = [names[uuid] for uuid in (TOILET_AT_HOME, TOILET_STATUS, TOILET_TYPE) if names.get(uuid)]
    if not any(name in changes for name in deciding):
        return {}
    before = payload.current_values(form, fetched, deciding)
    after = dict(before)
    after.update({name: None if changes[name] is values.CLEAR else changes[name] for name in deciding if name in changes})
    was_own, is_own = own_toilet(form, names, before), own_toilet(form, names, after)
    if is_own and not was_own:
        return {names[TOILET_LOCK]: "{}|{}".format(OWN, SAVED_EARLIER)}
    if was_own and not is_own:
        return {names[TOILET_LOCK]: "|" + today.isoformat()}
    return {}


def own_toilet(form, names, answers):
    if not has(answers.get(names.get(TOILET_AT_HOME)), "Yes"):
        return False
    completed = has(answers.get(names.get(TOILET_STATUS)), COMPLETED)
    if form.uuid == SANITATION:
        return completed
    return completed or not has(answers.get(names.get(TOILET_TYPE)), SBM_TOILET)


def has(answer, wanted):
    if isinstance(answer, list):
        return wanted in answer
    return answer == wanted
