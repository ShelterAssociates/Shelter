"""Builders for the AVNI external API paths this project uses."""

from urllib.parse import quote


def list_path(endpoint, type_param, type_value, since, location_uuid=None, size=None):
    query = [("lastModifiedDateTime", since), (type_param, type_value)]
    if location_uuid:
        query.append(("locationIds", location_uuid))
    if size:
        query.append(("size", size))
    encoded = "&".join("{}={}".format(key, quote(str(value), safe="")) for key, value in query)
    return "{}?{}".format(endpoint, encoded)


def subjects(subject_type, since, location_uuid=None, size=None):
    return list_path("api/subjects", "subjectType", subject_type, since, location_uuid, size)


def encounters(encounter_type, since):
    return list_path("api/encounters", "encounterType", encounter_type, since)


def program_encounters(encounter_type, since):
    return list_path("api/programEncounters", "encounterType", encounter_type, since)


def enrolments(program, since):
    """Every enrolment in one program modified since `since`, whoever the subject."""
    return list_path("api/programEnrolments", "program", program, since)


def program_enrolments(subject_uuid, program, since):
    """One subject's enrolments in one program."""
    return enrolments(program, since) + "&subject=" + quote(str(subject_uuid), safe="")


def subject(uuid):
    return "api/subject/" + uuid


def encounter(uuid):
    return "api/encounter/" + uuid


def program_encounter(uuid):
    return "api/programEncounter/" + uuid


def program_enrolment(uuid):
    return "api/programEnrolment/" + uuid


def locations(since):
    return "api/locations?lastModifiedDateTime=" + quote(str(since), safe="")

