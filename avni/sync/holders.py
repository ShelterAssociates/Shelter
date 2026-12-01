"""Who holds a household number in AVNI - asked before a HouseholdData row is removed or overwritten.

HouseholdData keeps one row per slum and household number; AVNI can hold several registrations with
that number (after a clean-up, one voided and one live). A row therefore goes only when AVNI confirms
that no other live household holds its slum and number; that household is then saved onto the row.
When AVNI cannot be asked - an offline bundle, an error, a slum with no AVNI location - the row stays
(NotConfirmed).
"""

import logging
from collections import defaultdict

from avni import mappings, paths
from avni.locations import slum_and_city_ids, slum_location_uuids
from survey import switches
from survey.window import HOUSEHOLD_SUBJECT_TYPES

logger = logging.getLogger(__name__)

EVERYTHING = "1900-01-01T00:00:00.000Z"
PAGE_SIZE = 500
FAMILY_FACTSHEET = "Family factsheet"
MOBILIZATION_ENCOUNTER = "Daily Mobilization Activity"


class NotConfirmed(Exception):
    """AVNI could not be asked who holds a household number."""


def run_context(context=None):
    if context is not None:
        return context
    from avni.provider import sync_context

    return sync_context()


def number_of(record):
    return mappings.household_number_from((record.get("observations") or {}).get("First name"))


def slum_of(record):
    try:
        return slum_and_city_ids((record.get("location") or {}).get("Slum"), location_id=record.get("Location ID"))[0]
    except LookupError:
        return None


def identity_of(record):
    """What tells a registration apart, without its answers (a slum's listing runs to thousands)."""
    return {
        "ID": record.get("ID"), "Subject type": record.get("Subject type"), "location": record.get("location"),
        "Location ID": record.get("Location ID"),
        "observations": {"First name": (record.get("observations") or {}).get("First name")},
    }


def location_households(location_uuid, context):
    """{household number: [live registrations]} at one AVNI location, listed once per run."""
    memo = context.location_households
    if location_uuid not in memo:
        found = defaultdict(list)
        for subject_type in HOUSEHOLD_SUBJECT_TYPES:
            if not switches.is_enabled(subject_type, "subject", provider=context.provider.key):
                continue
            path = paths.subjects(subject_type, EVERYTHING, location_uuid, size=PAGE_SIZE)
            for record in context.provider.iter_path(path, "subject", subject_type):
                if not record.get("Voided"):
                    found[number_of(record)].append(identity_of(record))
        memo[location_uuid] = found
    return memo[location_uuid]


def live_households(slum_id, number, context, besides=(), location_ids=()):
    """Live AVNI registrations that hold this slum and number, other than `besides`."""
    locations = []
    for location_uuid in list(location_ids) + slum_location_uuids(slum_id):
        if location_uuid and location_uuid not in locations:
            locations.append(location_uuid)
    if not locations:
        raise NotConfirmed("slum {} has no AVNI location".format(slum_id))
    found = []
    try:
        for location_uuid in locations:
            found.extend(location_households(location_uuid, context).get(number, ()))
    except Exception as exc:
        raise NotConfirmed("AVNI not read: {}".format(exc))
    return [record for record in found if record.get("ID") not in besides and slum_of(record) == slum_id]


def held_in_row(kind, raw):
    """The records a HouseholdData row holds: registration, visits and the family factsheet."""
    if kind == "program_encounter":
        return raw.get("Encounter type") == FAMILY_FACTSHEET
    return kind != "encounter" or raw.get("Encounter type") != MOBILIZATION_ENCOUNTER


def save_in_full(subject_uuid, context):
    """Save a household again, unchanged records included, with everything its row holds."""
    from survey import connector

    unchanged, context.save_unchanged = context.save_unchanged, True
    context.in_full.add(subject_uuid)
    try:
        return connector.sync_subject(subject_uuid, context, only=held_in_row)
    finally:
        context.save_unchanged = unchanged
        context.in_full.discard(subject_uuid)
