"""Reads straight from AVNI. An edit always starts from these, never from the synced copy."""

from avni import paths
from sanitation_desk.services import register

EVERYTHING = "1900-01-01T00:00:00.000Z"
PAGE_SIZE = 200


def challan(uuid, api):
    return api.get_json(paths.subject(uuid))


def household(uuid, api):
    return api.get_json(paths.subject(uuid))


def challans_at(location_uuids, api):
    """Every live challan registered at these AVNI locations."""
    found = []
    for location in location_uuids:
        path = paths.subjects(register.SUBJECT_TYPE, EVERYTHING, location, size=PAGE_SIZE)
        for content in api.iter_pages(path):
            found.extend(record for record in content if not record.get("Voided"))
    return found


def uuid_of(item):
    """Enrolment and encounter lists hold bare uuids; older responses hold objects."""
    if isinstance(item, dict):
        return item.get("ID") or item.get("uuid") or ""
    return str(item or "")


def latest_tracking(household_record, api):
    """The household's newest done tracking entry, as the form's own rule picks it. None when it has none."""
    return max(tracking_entries(household_record, api), key=order_of, default=None)


def tracking_entries(household_record, api):
    """Every done tracking entry of the household."""
    found = []
    for item in household_record.get("enrolments") or []:
        enrolment = api.get_json(paths.program_enrolment(uuid_of(item)))
        if enrolment.get("Voided") or enrolment.get("Program") != register.PROGRAM:
            continue
        for encounter_item in enrolment.get("encounters") or []:
            encounter = api.get_json(paths.program_encounter(uuid_of(encounter_item)))
            if encounter.get("Voided") or encounter.get("Cancel date time") or not encounter.get("Encounter date time"):
                continue
            if encounter.get("Encounter type") != register.TRACKING:
                continue
            found.append(encounter)
    return found


def order_of(encounter):
    """Newest visit first; on one visit time the latest change, then the uuid, as the copy orders them (slum_view)."""
    return (encounter.get("Encounter date time") or "", modified(encounter), encounter.get("ID") or "")


def modified(record):
    """AVNI's own stamp of the record's last change."""
    return ((record or {}).get("audit") or {}).get("Last modified at") or ""


def modified_by(record):
    return ((record or {}).get("audit") or {}).get("Last modified by") or ""


def number(record):
    return str(((record or {}).get("observations") or {}).get(register.NUMBER) or "").strip()
