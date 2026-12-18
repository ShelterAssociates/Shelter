"""The jobs the console offers and how their form fields become job params."""

import json
from collections import namedtuple

from avni.jobs.manual_sync import HOUSEHOLD_SUBJECT_TYPES, MEMBER_SUBJECT_TYPE
from avni.sync.deliveries import SUBJECT_TYPE as DELIVERY_REGISTER
from avni.sync.encounters import DIRECT_ENCOUNTER_TYPES  # noqa: F401 (re-exported for views)
from avni.sync.mobilization import SUBJECT_TYPE as MOBILIZATION_SUBJECT_TYPE
from avni.sync.program_encounters import DAILY_REPORTING, FAMILY_FACTSHEET
from survey import connector, switches

# `requires` names the survey.switches switch a job needs (subject type, kind,
# program, encounter type); None = always offered. `hidden` jobs have no card.
Job = namedtuple("Job", "key title description fields dry_run scheduled requires hidden")
Job.__new__.__defaults__ = (None, False)

JOBS = [
    Job("rhs_sync", "RHS registration (Household / Structure / Detailed Socio Economic Survey)",
        "Pull registrations modified since a date into the mastersheet. "
        "Dry run tells you how many records AVNI would send.",
        ["from_date", "locations", "subject_types"], True, False),
    Job("daily_reporting_sync", "Daily Reporting (toilet construction)",
        "Program encounters that drive ToiletConstruction dates and status.", ["from_date"], False, False,
        ("Household", "program_encounter", "", DAILY_REPORTING)),
    Job("family_factsheet_sync", "Family factsheet", "Factsheet program encounters into ff_data.", ["from_date"], False, False,
        ("Household", "program_encounter", "", FAMILY_FACTSHEET)),
    Job("mobilization_sync", "Community mobilization",
        "Mobilization activity subjects into the mastersheet. 'All dates' re-reads every record AVNI has.",
        ["from_date", "all_dates"], False, False, (MOBILIZATION_SUBJECT_TYPE, "subject", "", "")),
    Job("encounter_sync", "Direct encounters (Sanitation, Water, Waste, Property tax, Electricity)",
        "Household-level follow-up encounters merged into rhs_data.", ["from_date", "encounter_types"], False, False,
        ("Household", "subject", "", "")),
    Job("household_encounter_sync", "All household encounters (every form, every household type)",
        "Every enabled enrolment, encounter and program encounter of Household, Structure and Detailed Socio "
        "Economic Survey subjects: merged into rhs_data as today and mirrored into the survey tables. "
        "Nothing ticked = everything enabled.",
        ["from_date", "locations", "household_subject_types", "household_encounter_types"], False, False),
    Job("material_delivery_sync", "Material delivery challans",
        "Material Delivery Register challans, read by the new mastersheet and by data verification. "
        "Run Daily reporting first when its households are new.", ["from_date"], False, False,
        (DELIVERY_REGISTER, "subject", "", "")),
    Job("member_sync", "Family members",
        "Family Member subjects, their program enrolments and program encounters.", ["from_date"], False, False,
        (MEMBER_SUBJECT_TYPE, "subject", "", "")),
    Job("rim_sync", "RIM and community toilet blocks (slum level)",
        "Slum-RIM registration and Toilet subjects for the chosen slums (all dates).", ["slum_ids", "include_toilets"], False, False),
    Job("dashboard_update", "Dashboard refresh",
        "Rebuilds the dashboard aggregates for the chosen cities. Heavy: it runs only in the night slot.",
        ["city_ids"], False, True),
    Job("avni_form_cache_refresh", "Refresh AVNI form cache",
        "Re-reads every AVNI form so bulk uploads validate against today's questions. Also runs nightly.", [], False, False),
    Job("subject_sync", "Sync whole subjects",
        "Registration plus every form under the listed subjects (queued from the subject explorer).",
        ["subject_ids"], False, False, None, True),
]
BY_KEY = {job.key: job for job in JOBS}


def is_visible(job):
    return not job.hidden and (job.requires is None or switches.is_enabled(*job.requires))


def visible_jobs():
    """The job cards the console shows: switched-off syncs are left out."""
    return [job for job in JOBS if is_visible(job)]


def enabled_subject_types():
    return [kind for kind in HOUSEHOLD_SUBJECT_TYPES if switches.is_enabled(kind, "subject")]


def enabled_direct_encounter_types():
    return [kind for kind in DIRECT_ENCOUNTER_TYPES if switches.is_enabled("Household", "encounter", "", kind)]


def location_choices():
    """[(uuid, label)] of every mapped AVNI location, so a run can be narrowed to one."""
    from survey.models import SlumAlias

    rows = (
        SlumAlias.objects.filter(provider="avni")
        .select_related("slum")
        .order_by("slum__name", "-is_primary")
    )
    return [
        (row.external_id, "{}{}".format(row.slum.name, "" if row.is_primary else " (second location)"))
        for row in rows
    ]


def location_search_index():
    """[{id: AVNI location uuid, name, city, aw, ew, tag}] for the locations search box.

    Same rows as location_choices, carrying the slum's full path so the search
    box can show it the way the reports and KML upload pages do. Keyed on the
    AVNI location uuid, which is what the jobs take.

    values_list, not select_related: Slum.shape and both ward shapes are
    PolygonFields, so select_related would transfer and parse three geometries
    per row on every page load (same reason as
    component.views.build_slum_search_index).
    """
    from survey.models import SlumAlias

    rows = (
        SlumAlias.objects.filter(provider="avni")
        .order_by("slum__name", "-is_primary")
        .values_list(
            "external_id",
            "is_primary",
            "slum__name",
            "slum__electoral_ward__name",
            "slum__electoral_ward__administrative_ward__name",
            "slum__electoral_ward__administrative_ward__city__name__city_name",
        )
    )
    index = []
    for external_id, is_primary, name, ew, aw, city in rows:
        row = {"id": external_id, "name": name, "ew": ew or "", "aw": aw or "", "city": city or ""}
        if not is_primary:
            # A slum can be mapped to two AVNI locations; the search box tags
            # the non-primary one, as the old option labels did. Left off the
            # primaries rather than sent empty: this index ships ~800 rows.
            row["tag"] = "second location"
        index.append(row)
    return index


def slum_search_index():
    """[{id: slum id, name, city, aw, ew}] for the RIM slum search box.

    Every mapped slum, the same set the plain multi-select listed. values_list
    for the same PolygonField reason as location_search_index.
    """
    from avni.locations import mapped_slum_ids
    from master.models import Slum

    rows = (
        Slum.objects.filter(id__in=mapped_slum_ids())
        .order_by("name")
        .values_list(
            "id",
            "name",
            "electoral_ward__name",
            "electoral_ward__administrative_ward__name",
            "electoral_ward__administrative_ward__city__name__city_name",
        )
    )
    return [
        {"id": slum_id, "name": name, "ew": ew or "", "aw": aw or "", "city": city or ""}
        for slum_id, name, ew, aw, city in rows
    ]


def household_encounter_choices():
    """[(encounter type, label)] for every enabled non-registration kind of the household types."""
    choices = []
    for row in connector.enabled_rows(HOUSEHOLD_SUBJECT_TYPES, exclude=()):
        name = row.encounter_type or row.program
        label = "{} ({}, {})".format(name, row.subject_type, row.get_kind_display().lower())
        choices.append((name, label))
    return choices


class ParamError(ValueError):
    pass


def build_params(job_key, data):
    """Validated job params from a request payload; raises ParamError with a user-facing message."""
    job = BY_KEY.get(job_key)
    if job is None:
        raise ParamError("Unknown job.")
    params = {}
    for field in job.fields:
        BUILDERS[field](params, data)
    return params


def from_date(params, data):
    value = (data.get("from_date") or "").strip()
    if value:
        parse_iso_date(value)
        params["from_date"] = value


def parse_iso_date(value):
    from datetime import datetime

    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise ParamError("From date must be YYYY-MM-DD.")


def subject_types(params, data):
    chosen = as_list(data.get("subject_types"))
    unknown = [kind for kind in chosen if kind not in HOUSEHOLD_SUBJECT_TYPES]
    if unknown:
        raise ParamError("Unknown subject type(s): {}".format(", ".join(unknown)))
    off = [kind for kind in chosen if kind not in enabled_subject_types()]
    if off:
        raise ParamError("Switched off: {}".format(", ".join(off)))
    if not chosen:
        raise ParamError("Pick at least one subject type.")
    params["subject_types"] = chosen


def household_subject_types(params, data):
    chosen = as_list(data.get("household_subject_types"))
    unknown = [kind for kind in chosen if kind not in enabled_subject_types()]
    if unknown:
        raise ParamError("Unknown or switched-off subject type(s): {}".format(", ".join(unknown)))
    if chosen:
        params["subject_types"] = chosen


def household_encounter_types(params, data):
    chosen = as_list(data.get("household_encounter_types"))
    known = {name for name, label in household_encounter_choices()}
    unknown = [kind for kind in chosen if kind not in known]
    if unknown:
        raise ParamError("Unknown or switched-off encounter type(s): {}".format(", ".join(unknown)))
    if chosen:
        params["encounter_types"] = chosen


def subject_ids(params, data):
    chosen = as_list(data.get("subject_ids"))
    if not chosen:
        raise ParamError("Paste at least one subject uuid.")
    params["subject_ids"] = chosen


def all_dates(params, data):
    if truthy(data.get("all_dates")):
        params["all_dates"] = True
        params.pop("from_date", None)


def encounter_types(params, data):
    chosen = as_list(data.get("encounter_types"))
    unknown = [kind for kind in chosen if kind not in DIRECT_ENCOUNTER_TYPES]
    if unknown:
        raise ParamError("Unknown encounter type(s): {}".format(", ".join(unknown)))
    off = [kind for kind in chosen if kind not in enabled_direct_encounter_types()]
    if off:
        raise ParamError("Switched off: {}".format(", ".join(off)))
    if chosen:
        params["encounter_types"] = chosen


def locations(params, data):
    """Nothing picked means every location, which is how the jobs behaved before."""
    chosen = as_list(data.get("locations"))
    if chosen:
        known = {uuid for uuid, _ in location_choices()}
        unknown = [uuid for uuid in chosen if uuid not in known]
        if unknown:
            raise ParamError("Unknown location(s): {}".format(", ".join(unknown)))
        params["locations"] = chosen


def slum_ids(params, data):
    chosen = as_int_list(data.get("slum_ids"), "Slum")
    if chosen:
        params["slum_ids"] = chosen


def include_toilets(params, data):
    params["include_toilets"] = truthy(data.get("include_toilets", True))


def city_ids(params, data):
    chosen = as_int_list(data.get("city_ids"), "City")
    if not chosen:
        raise ParamError("Pick at least one city.")
    params["city_ids"] = chosen


BUILDERS = {
    "from_date": from_date, "subject_types": subject_types, "all_dates": all_dates,
    "encounter_types": encounter_types, "slum_ids": slum_ids, "include_toilets": include_toilets,
    "city_ids": city_ids, "household_subject_types": household_subject_types,
    "household_encounter_types": household_encounter_types, "subject_ids": subject_ids,
    "locations": locations,
}


def as_list(value):
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.startswith("["):
        return as_list(json.loads(value))
    return [part.strip() for part in str(value).split(",") if part.strip()]


def as_int_list(value, label):
    try:
        return [int(item) for item in as_list(value)]
    except ValueError:
        raise ParamError("{} ids must be numbers.".format(label))


def truthy(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().casefold() in ("1", "true", "yes", "on")


def describe(job_key, params):
    """Human-readable params for emails and the runs page."""
    params = params or {}
    parts = []
    labels = {
        "from_date": "from {}", "subject_types": "types: {}", "all_dates": "all dates", "encounter_types": "types: {}",
        "slum_ids": "{} slum(s)", "include_toilets": "with toilets", "city_ids": "{} city/cities",
        "dry_run": "DRY RUN", "bulk_update_id": "upload #{}", "kind": "{}", "path": "{}",
        "subject_ids": "{} subject(s)", "resume_run": "resumes run #{}",
        "encounters": "{} encounter(s)", "source": "from {}", "sources": "from {} registration(s)", "target": "to {}", "void_source": "then void the old registration",
        "void_only": "void the empty registration",
    }
    for key, value in params.items():
        label = labels.get(key)
        if label is None or value in (False, None, ""):
            continue
        if isinstance(value, list):
            value = len(value) if key in ("slum_ids", "city_ids", "subject_ids", "encounters", "sources") else ", ".join(str(v) for v in value)
        parts.append(label.format(value) if "{}" in label else label)
    return "; ".join(parts)
