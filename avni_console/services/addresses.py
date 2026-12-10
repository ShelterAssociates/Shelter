"""AVNI slum addresses: the "City, Ward, Slum" text AVNI needs to move a registration to another slum."""

import time
from collections import namedtuple

from django.core.cache import cache

from avni import paths
from avni.client import AvniError, client
from avni.sync.locations import LOCATIONS_SINCE, SLUM_TYPE

FIELD = "Address"
CACHE_KEY = "avni_console:slum_addresses"
CACHE_SECONDS = 3600
PAGE_SIZE = 1000
SEPARATOR = ", "
LEVELS = ("City", "Admin", "Ward", "Slum")
MEMBER_FIELD = "Address (member)"
MEMBER_PAGE_SIZE = 100
MOVE_CHECKS = 6
MOVE_PAUSE_SECONDS = 5
STILL_THERE = "AVNI accepted the move but the record is still in its old slum"

Address = namedtuple("Address", "uuid text slum within")
Move = namedtuple("Move", "source target followers left")


def slum_addresses(api=None):
    """Every live Slum location AVNI holds, by slum name. Kept for an hour."""
    rows = cache.get(CACHE_KEY)
    if rows is None:
        rows = fetch(api or client())
        cache.set(CACHE_KEY, rows, CACHE_SECONDS)
    return [Address(*row) for row in rows]


def fetch(api):
    rows = []
    for page in api.iter_pages(paths.locations(LOCATIONS_SINCE, size=PAGE_SIZE)):
        for location in page:
            if location.get("Type") == SLUM_TYPE and not location.get("Voided"):
                titles = lineage_titles(location)
                rows.append((location.get("ID"), SEPARATOR.join(titles), titles[-1], SEPARATOR.join(reversed(titles[:-1]))))
    return sorted(rows, key=lambda row: (row[2].casefold(), row[1].casefold()))


def lineage_titles(location):
    """Titles from the top level down to this location, walking the nested Parent chain."""
    titles = []
    while location:
        titles.append(str(location.get("Title") or "").strip())
        location = location.get("Parent")
    return list(reversed(titles))


def canonical(cell):
    """The address as AVNI spells it, or CellError when no live slum has it."""
    from avni_console.services.values import CellError

    wanted = SEPARATOR.join(part.strip() for part in str(cell).split(",")).casefold()
    for address in slum_addresses():
        if address.text.casefold() == wanted:
            return address.text
    raise CellError("'{}' is not a slum address in AVNI; write it as City, Ward, Slum exactly as AVNI shows it".format(cell))


def current(fetched):
    """The address a fetched subject has today ('' when it has none)."""
    known = {address.uuid: address.text for address in slum_addresses()}
    if fetched.get("Location ID") in known:
        return known[fetched["Location ID"]]
    location = fetched.get("location") or {}
    return SEPARATOR.join(str(location[level]) for level in LEVELS if location.get(level))


def text_of(location_uuid):
    """The address of a slum location uuid ('' when it is not a live slum)."""
    return {address.uuid: address.text for address in slum_addresses()}.get(location_uuid, "")


def members(api, group_uuid):
    """Live members of a group subject (a household's family members) as (uuid, location uuid)."""
    found = []
    for page in api.iter_pages(paths.group_members(group_uuid, size=MEMBER_PAGE_SIZE)):
        for link in page:
            member = link.get("Member subject") or {}
            if not (link.get("Voided") or link.get("Membership end date") or member.get("Voided")):
                found.append((member.get("ID"), member.get("Location ID")))
    return found


def plan_move(api, uuid, fetched, address):
    """Where a subject goes and who goes with it: its live members registered in the same slum follow."""
    from avni_console.services.values import CellError

    source, slums = fetched.get("Location ID"), {row.text: row.uuid for row in slum_addresses()}
    if source not in slums.values():
        raise CellError("the record is not registered in a live AVNI slum, so it cannot be moved from here")
    followers, left = [], []
    for member, location in members(api, uuid):
        if location == source:
            followers.append(member)
        else:
            left.append((member, location))
    return Move(source, slums[address], followers, left)


def move(api, uuids, source, target):
    """AVNI's own migration of these subjects from one location to another. {uuid: error} for those not moved."""
    try:
        body = {"subjectIds": [internal_id(api, paths.subject_profile(uuid)) for uuid in uuids],
                "destinationAddresses": {str(internal_id(api, paths.location_detail(source))):
                                         str(internal_id(api, paths.location_detail(target)))}}
        reply = api.post(paths.subject_migration(), body)
    except Exception as exc:  # noqa: BLE001 - nothing was sent or the send failed; every record is reported
        return dict.fromkeys(uuids, "{}: {}".format(type(exc).__name__, exc))
    if reply.status_code >= 300:
        return dict.fromkeys(uuids, "AVNI POST {}: {}".format(reply.status_code, (reply.text or "")[:300]))
    pending = list(uuids)
    for attempt in range(MOVE_CHECKS):
        if attempt:
            time.sleep(MOVE_PAUSE_SECONDS)
        pending = [uuid for uuid in pending if location_now(api, uuid) != target]
        if not pending:
            break
    return dict.fromkeys(pending, STILL_THERE)


def internal_id(api, path):
    """AVNI's numeric id of a subject or location; only the migration endpoint asks for it."""
    number = api.get_json(path).get("id")
    if number is None:
        raise ValueError("AVNI gave no id for {}".format(path))
    return number


def location_now(api, uuid):
    try:
        return api.get_json(paths.subject(uuid)).get("Location ID")
    except AvniError:
        return None
