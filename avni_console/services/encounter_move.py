"""Move Volunteer Encounters from one or more Volunteer Reporting registrations to another, in AVNI only.

AVNI's PUT and PATCH never change the subject of an encounter. POST does, and it
reuses the encounter whose External ID matches the one sent. So a move gives the
encounter an External ID (its own uuid) with PATCH, then POSTs the whole
encounter back with that External ID and the new Subject ID.

Registry job `avni_encounter_move` (params: sources, target, encounters, void_source, dry_run; or sources + void_only).
Runs queued before several FROM registrations were allowed carry `source` instead of `sources`.
"""

import csv
import json
import logging
import os
from collections import namedtuple

from django.conf import settings

from avni import metadata, paths
from avni.client import AvniError, client
from avni_console.services.payload import READ_ONLY_KEYS, QuestionMap, same
from notification.services import reporting

logger = logging.getLogger(__name__)

JOB_KEY = "avni_encounter_move"
TITLE = "Move Volunteer encounters"
SUBJECT_TYPE = "Volunteer Reporting"
ENCOUNTER_TYPE = "Volunteer Encounter"
EVERYTHING_SINCE = "2000-01-01T00:00:00.000Z"
PAGE_SIZE = 500
DIRECTORY = "encounter_moves"
COMPARED_FIELDS = ("Encounter date time", "Earliest scheduled date", "Max scheduled date", "Cancel date time", "Voided",
                   "Encounter Coordinates", "Cancel location")
SETTLED = ("moved", "would_move", "already_moved")

CSV_COLUMNS = ("encounter", "encounter_date", "from_registration", "to_registration", "status", "error")
Line = namedtuple("Line", CSV_COLUMNS)
Registration = namedtuple("Registration", "uuid name city slum mobile registered_on encounter_count voided")


# -- reading -------------------------------------------------------------------

def registrations(api=None):
    """Every Volunteer Reporting registration AVNI holds, voided ones included, by name."""
    api = api or client()
    rows = []
    for page in api.iter_pages(paths.subjects(SUBJECT_TYPE, EVERYTHING_SINCE, size=PAGE_SIZE)):
        rows.extend(registration(record) for record in page)
    return sorted(rows, key=lambda row: (row.name.casefold(), row.registered_on))


def registration(record):
    observations = record.get("observations") or {}
    location = record.get("location") or {}
    return Registration(
        uuid=record.get("ID") or "",
        name=str(observations.get("First name") or "").strip(),
        city=str(observations.get("Choose City ?") or location.get("City") or ""),
        slum=str(location.get("Slum") or ""),
        mobile=str(observations.get("Volunteer Mobile Number") or ""),
        registered_on=str(record.get("Registration date") or "")[:10],
        encounter_count=len(record.get("encounters") or []),
        voided=bool(record.get("Voided")),
    )


def encounters_of(subject_uuid, api=None):
    """A registration's Volunteer Encounters, oldest first, voided ones included."""
    api = api or client()
    rows = []
    for page in api.iter_pages(paths.subject_encounters(ENCOUNTER_TYPE, subject_uuid, EVERYTHING_SINCE, size=PAGE_SIZE)):
        rows.extend(page)
    return sorted(rows, key=lambda row: row.get("Encounter date time") or "")


def sources_of(params):
    """The FROM registrations of a run's params, old single-`source` runs included."""
    params = params or {}
    if params.get("sources"):
        return list(params["sources"])
    return [params["source"]] if params.get("source") else []


def move_problem(sources, target, known):
    """Why encounters cannot go from `sources` to `target`, or ''. `known`: {uuid: Registration}."""
    if not sources or not target:
        return "Pick the registrations to move from and the correct one."
    if target in sources:
        return "The correct registration is also ticked under Move FROM."
    for uuid in list(sources) + [target]:
        if uuid not in known:
            return "{} is not a Volunteer Reporting registration.".format(uuid)
    if known[target].voided:
        return "The correct registration is voided in AVNI; encounters cannot be moved into it."
    return ""


# -- the job -------------------------------------------------------------------

def run(recorder, params=None):
    params = params or {}
    sources, target = sources_of(params), params.get("target") or ""
    chosen = list(params.get("encounters") or [])
    dry_run = bool(params.get("dry_run", True))
    api = client()
    if params.get("void_only"):
        recorder.set_window("void registration {}".format(", ".join(sources)))
        with recorder.step("void registration") as step:
            error = each_voided(sources, lambda uuid: void_empty(api, uuid))
            if error:
                step.note_error("Left as it is: {}".format(error))
        return
    recorder.set_window("{}{} encounter(s) from {} registration(s) to {}".format(
        "DRY RUN: " if dry_run else "", len(chosen), len(sources), target))

    with recorder.step("check") as step:
        form = metadata.form_for(SUBJECT_TYPE, "encounter", encounter_type=ENCOUNTER_TYPE)
        try:
            problem = move_problem(sources, target, {row.uuid: row for row in registrations(api)})
        except AvniError as exc:
            problem = "The registrations could not be read from AVNI: {}".format(exc)
        if form is None:
            problem = "The Volunteer Encounter form is not in the AVNI form cache; refresh the cache first."
        if problem:
            step.note_error(problem)
            return

    with recorder.step("move", loggers=[__name__]) as step:
        step.expect(len(chosen))
        lines = move_all(api, QuestionMap(form), sources, target, chosen, dry_run, backup_path(recorder.model.pk))
        reporting.note(**counts(lines))
    write_changes(changes_path(recorder.model.pk), lines)

    if params.get("void_source") and not dry_run:
        with recorder.step("void old registrations") as step:
            if any(line.status not in SETTLED for line in lines):
                step.skip(reason="not every encounter moved")
            else:
                error = each_voided(sources, lambda uuid: void_registration(api, uuid))
                if error:
                    step.note_error("Left as it is: {}".format(error))


def each_voided(sources, void):
    """Void every registration in turn; '' or why some were not voided."""
    errors = []
    for uuid in sources:
        error = void(uuid)
        if error:
            errors.append("{}: {}".format(uuid, error))
    return "; ".join(errors)


def move_all(api, questions, sources, target, chosen, dry_run, backup_file):
    """One Line per chosen encounter. Stops writing at the first one that does not move cleanly."""
    lines, stopped = [], ""
    for uuid in chosen:
        if stopped:
            reporting.skip(reason=stopped)
            lines.append(Line(uuid, "", "", target, "not_attempted", stopped))
            continue
        with reporting.record(key=uuid):
            line = move_one(api, questions, uuid, sources, target, dry_run, backup_file)
            if line.status not in SETTLED:
                logger.warning("Encounter %s: %s", uuid, line.error)
                reporting.fail(RuntimeError(line.error))
                stopped = "stopped because {} did not move cleanly".format(uuid)
        lines.append(line)
    return lines


def move_one(api, questions, uuid, sources, target, dry_run, backup_file):
    try:
        fetched = api.get_json(paths.encounter(uuid))
    except AvniError as exc:
        return Line(uuid, "", "", target, "failed", str(exc))
    when = fetched.get("Encounter date time") or ""
    owner = fetched.get("Subject ID")
    if owner == target:
        return Line(uuid, when, "", target, "already_moved", "")
    if owner not in sources:
        return Line(uuid, when, "", target, "failed", "belongs to another registration ({})".format(owner))
    source = owner
    if fetched.get("Encounter type") != ENCOUNTER_TYPE:
        return Line(uuid, when, source, target, "failed", "is a '{}' encounter".format(fetched.get("Encounter type")))
    unknown = unwritable(fetched, questions)
    if unknown:
        return Line(uuid, when, source, target, "failed", "AVNI would not take these answers back: {}".format(", ".join(unknown)))
    if dry_run:
        return Line(uuid, when, source, target, "would_move", "")
    keep_original(backup_file, fetched)
    try:
        status, error = repoint(api, questions, uuid, fetched, target)
    except AvniError as exc:
        status, error = "failed", str(exc)
    return Line(uuid, when, source, target, status, error)


def repoint(api, questions, uuid, fetched, target):
    """(status, error) after putting one fetched encounter under `target`."""
    external_id = fetched.get("External ID") or uuid
    if not fetched.get("External ID"):
        response = api.patch(paths.encounter(uuid), {"Encounter type": fetched["Encounter type"], "External ID": external_id})
        error = write_error("PATCH", response)
        if not error and reply(response).get("External ID") != external_id:
            error = "AVNI did not keep the External ID, so nothing was moved"
        if error:
            return "failed", error

    response = api.post(paths.new_encounter(), move_body(fetched, questions, target, external_id))
    error = write_error("POST", response)
    if error:
        return "failed", error
    saved = reply(response)
    if saved.get("ID") != uuid:
        return "failed", void_copy(api, saved, fetched)
    if saved.get("Subject ID") != target:
        return "failed", "AVNI kept the encounter under {}".format(saved.get("Subject ID"))
    differences = changed_fields(fetched, saved, questions)
    if differences:
        return "moved_with_differences", "moved, but these came back different: {}".format(", ".join(differences))
    return "moved", ""


def move_body(fetched, questions, target, external_id):
    """The whole encounter as AVNI wants it written, under the new registration."""
    body = {key: value for key, value in fetched.items() if key not in READ_ONLY_KEYS}
    body["Subject ID"] = target
    body["External ID"] = external_id
    for key in ("observations", "cancelObservations"):
        body[key] = {name: questions.group_by_name(value) for name, value in (fetched.get(key) or {}).items()}
    return body


def unwritable(fetched, questions):
    """Grouped answers that cannot be sent back by name, so the encounter must not be rewritten."""
    names = []
    for key in ("observations", "cancelObservations"):
        for name, value in (fetched.get(key) or {}).items():
            if isinstance(value, list) and any(isinstance(item, dict) for item in value):
                names.append(name)
            elif isinstance(value, dict) and any(child not in questions.name_by_concept_uuid and child not in questions.questions for child in value):
                names.append(name)
    return names


def void_copy(api, saved, fetched):
    """AVNI made a new encounter instead of moving the old one: void the new one and say so."""
    copy = saved.get("ID")
    if not copy:
        return "AVNI's reply named no encounter; check both registrations in AVNI before trying again"
    error = write_error("PATCH", api.patch(paths.encounter(copy), {"Encounter type": fetched["Encounter type"], "Voided": True}))
    outcome = "it could NOT be voided ({})".format(error) if error else "it was voided"
    return "AVNI created a copy ({}) instead of moving the encounter; {}. This AVNI server cannot move encounters this way".format(copy, outcome)


def changed_fields(fetched, saved, questions):
    """Names of answers and top-level fields that differ between the two copies.

    GET gives a group's children by concept uuid, the POST reply by name, so both are named before comparing.
    """
    names = []
    for key in ("observations", "cancelObservations"):
        old, new = fetched.get(key) or {}, saved.get(key) or {}
        names.extend(name for name in sorted(set(old) | set(new))
                     if not same_value(questions.group_by_name(old.get(name)), questions.group_by_name(new.get(name))))
    names.extend(field for field in COMPARED_FIELDS if fetched.get(field) != saved.get(field))
    return names


def same_value(old, new):
    if isinstance(old, dict) and isinstance(new, dict):
        return set(old) == set(new) and all(same_value(old[key], new[key]) for key in old)
    return same(old, new)


def void_empty(api, uuid):
    """Void a Volunteer registration that holds no encounters; '' or why it was not voided."""
    try:
        if uuid not in {row.uuid for row in registrations(api)}:
            return "{} is not a Volunteer Reporting registration".format(uuid)
        return void_registration(api, uuid)
    except AvniError as exc:
        return str(exc)


def void_registration(api, uuid):
    """'' when the emptied registration was voided, otherwise why it was not."""
    left = api.get_json(paths.subject(uuid)).get("encounters") or []
    if left:
        return "{} encounter(s) are still under it".format(len(left))
    return write_error("PATCH", api.patch(paths.subject(uuid), {"Subject type": SUBJECT_TYPE, "Voided": True}))


def write_error(method, response):
    if response.status_code >= 300:
        return "AVNI {} {}: {}".format(method, response.status_code, (response.text or "")[:300])
    return ""


def reply(response):
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


# -- files ---------------------------------------------------------------------

def directory():
    return os.path.join(settings.MEDIA_ROOT, getattr(settings, "AVNI_BULK_UPLOAD_DIR_NAME", "avni_bulk_updates"), DIRECTORY)


def changes_path(run_pk):
    return os.path.join(directory(), "moves-run{}.csv".format(run_pk))


def backup_path(run_pk):
    return os.path.join(directory(), "originals-run{}.jsonl".format(run_pk))


def keep_original(path, fetched):
    """Append the encounter as AVNI held it before the move, one JSON object per line."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as handle:
        handle.write(json.dumps(fetched, sort_keys=True) + "\n")


def write_changes(path, lines):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_COLUMNS)
        writer.writerows(lines)


def counts(lines):
    totals = {}
    for line in lines:
        totals[line.status] = totals.get(line.status, 0) + 1
    return totals
