"""Builders for the AVNI external API paths this project uses."""

from urllib.parse import quote

FAR_FUTURE = "2100-01-01T00:00:00.000Z"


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


def subject_encounters(encounter_type, subject_uuid, since, size=None):
    """One subject's encounters of one type, voided ones included."""
    path = encounters(encounter_type, since) + "&subjectId=" + quote(str(subject_uuid), safe="")
    return path + ("&size={}".format(size) if size else "")


def new_encounter():
    return "api/encounter"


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


def locations(since, size=None):
    path = "api/locations?lastModifiedDateTime=" + quote(str(since), safe="")
    return path + ("&size={}".format(size) if size else "")


def group_members(group_uuid, size=None):
    """The member subjects of one group subject (a household's family members); `now` is required by AVNI and unused."""
    path = "api/groupSubjects?groupSubjectId={}&now={}".format(quote(str(group_uuid), safe=""), quote(FAR_FUTURE, safe=""))
    return path + ("&size={}".format(size) if size else "")


def subject_migration():
    """AVNI's own move of subjects from one location to another (numeric ids only)."""
    return "api/subjectMigration/bulk?mode=byAddress"


def subject_profile(uuid):
    """Web view of a subject; the only read that gives its numeric id."""
    return "web/subjectProfile?uuid=" + quote(str(uuid), safe="")


def location_detail(uuid):
    """Web view of a location; the only read that gives its numeric id."""
    return "locations/web?uuid=" + quote(str(uuid), safe="")
