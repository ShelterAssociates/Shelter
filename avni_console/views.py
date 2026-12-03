"""The AVNI sync console: queue syncs, dry-run counts, bulk updates, run history."""

import csv
import json
import os
import uuid as uuid_module
from datetime import datetime
from io import BytesIO

from django.conf import settings
from django.core.files.base import ContentFile
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.views.decorators.http import require_GET, require_POST
from openpyxl import Workbook

from avni import excel, metadata
from avni.client import AvniError
from avni.models import AvniForm
from avni_console import catalog
from avni_console.models import BulkUpdate
from avni_console.permissions import can_write_avni, console_required, write_required
from avni_console.services import addresses, dry_run, encounter_move, headers, retry, schedule, values
from graphs.jobs.dashboard_update import ACTIVE_CITY_NAMES
from master.models import City
from avni.jobs import resume as resuming
from notification.models import JobRequest
from notification.services import queue
from survey import connector

DASHBOARD_JOB = "dashboard_update"
BULK_JOB = "avni_bulk_update"
MOVE_JOB = encounter_move.JOB_KEY
WRITE_JOB_TITLES = {BULK_JOB: "Bulk update into AVNI", MOVE_JOB: encounter_move.TITLE}
MOVE_LINES_SHOWN = 200
SUBJECT_SYNC_JOB = "subject_sync"
PREVIEW_ROWS = 10
UUID_COLUMN = "uuid"


def limits():
    return {
        "max_rows": getattr(settings, "AVNI_BULK_MAX_ROWS", 50),
        "workers": getattr(settings, "AVNI_BULK_WORKERS", 1),
        "dashboard_hour": getattr(settings, "AVNI_DASHBOARD_QUEUE_HOUR", 1),
    }


def request_payload(request):
    if request.content_type == "application/json":
        try:
            return json.loads(request.body.decode("utf-8") or "{}")
        except ValueError:
            return {}
    return {key: request.POST.getlist(key) if len(request.POST.getlist(key)) > 1 else request.POST.get(key) for key in request.POST}


# -- console home -------------------------------------------------------------

@login_required
@console_required
@require_GET
def index(request):
    cities = City.objects.filter(name__city_name__in=ACTIVE_CITY_NAMES).order_by("name__city_name")
    # Rendered once each as json_script and searched in the browser, instead of
    # ~800 <option> tags per picker on every card that takes one.
    slum_index = catalog.slum_search_index()
    location_index = catalog.location_search_index()
    context = {
        "jobs": catalog.visible_jobs(),
        "slum_search_index": slum_index,
        "slum_count": len(slum_index),
        "cities": [(city.id, city.name.city_name) for city in cities],
        "subject_types": catalog.enabled_subject_types(),
        "encounter_types": catalog.enabled_direct_encounter_types(),
        "household_encounter_types": catalog.household_encounter_choices(),
        "location_search_index": location_index,
        "location_count": len(location_index),
        "limits": limits(),
        "can_write": can_write_avni(request.user),
        "cache_stale": metadata.cache_is_stale(),
        "recent": own_requests(request.user)[:8],
    }
    return render(request, "avni_console/index.html", context)


@login_required
@console_required
@require_POST
def dry_run_rhs(request):
    data = request_payload(request)
    try:
        params = catalog.build_params("rhs_sync", data)
    except catalog.ParamError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    if not params.get("from_date"):
        return JsonResponse({"error": "A from date is required for a dry run."}, status=400)
    try:
        result = dry_run.count_households(params["subject_types"], params["from_date"])
    except AvniError as exc:
        return JsonResponse({"error": "AVNI did not answer: {}".format(exc)}, status=502)
    return JsonResponse(result)


@login_required
@console_required
@require_POST
def queue_job(request, job_key):
    job = catalog.BY_KEY.get(job_key)
    if job is None:
        raise Http404("Unknown job")
    if not catalog.is_visible(job):
        return JsonResponse({"error": "This sync is switched off (Admin > Survey > Sync switches)."}, status=400)
    try:
        params = catalog.build_params(job_key, request_payload(request))
    except catalog.ParamError as exc:
        return JsonResponse({"error": str(exc)}, status=400)

    if job.scheduled:
        when = schedule.next_run_at(limits()["dashboard_hour"])
        job_request = queue.enqueue(job_key, params, request.user, scheduled_for=when, dedupe_key=schedule.slot_key(job_key, when))
        message = "Queued. It will run tonight at {} IST; check the dashboards tomorrow morning.".format(
            timezone.localtime(when).strftime("%H:%M"))
        return JsonResponse({"status": "queued", "id": job_request.pk, "message": message})

    if duplicate_pending(job_key, params, request.user):
        return JsonResponse({"error": "You already have this exact request queued or running. See My runs."}, status=409)
    job_request = queue.enqueue(job_key, params, request.user)
    return JsonResponse({
        "status": "queued", "id": job_request.pk,
        "message": "Queued as run #{}. It starts within two minutes; you will get an email when it finishes.".format(job_request.pk),
    })


def duplicate_pending(job_key, params, user):
    return any(row.params == params for row in queue.pending(job_key, user))


# -- runs ---------------------------------------------------------------------

def own_requests(user):
    rows = JobRequest.objects.select_related("job_run", "requested_by")
    if not user.is_superuser:
        rows = rows.filter(requested_by=user)
    return rows


def visible_request(request, pk):
    job_request = get_object_or_404(own_requests(request.user), pk=pk)
    return job_request


@login_required
@console_required
@require_GET
def runs(request):
    requests_ = list(own_requests(request.user)[:200])
    for job_request in requests_:
        job_request.describe = catalog.describe(job_request.job_key, job_request.params)
        job_request.title = job_title(job_request.job_key)
    bulks = BulkUpdate.objects.select_related("form", "job_request")
    if not request.user.is_superuser:
        bulks = bulks.filter(requested_by=request.user)
    return render(request, "avni_console/runs.html", {"requests": requests_, "bulks": list(bulks[:100])})


def job_title(job_key):
    job = catalog.BY_KEY.get(job_key)
    if job:
        return job.title
    return WRITE_JOB_TITLES.get(job_key) or job_key.replace("_", " ")


def changes_file(job_request, bulk):
    """Path of the change list this request wrote (bulk update or encounter move), or ''."""
    if job_request.job_key == MOVE_JOB and job_request.job_run_id:
        path = encounter_move.changes_path(job_request.job_run_id)
    else:
        path = bulk.result_file_path if bulk else ""
    return path if path and os.path.exists(path) else ""


def emptied_sources(job_request):
    """The FROM registrations of a finished real move that did not void them, so the run page can offer to."""
    params = job_request.params or {}
    if job_request.job_key != MOVE_JOB or job_request.status != "done":
        return []
    if params.get("dry_run") or params.get("void_source") or params.get("void_only"):
        return []
    return encounter_move.sources_of(params)


def move_lines(job_request, path):
    if job_request.job_key != MOVE_JOB or not path:
        return []
    with open(path, newline="") as handle:
        rows = list(csv.DictReader(handle))[:MOVE_LINES_SHOWN]
    for row in rows:
        row["day"] = local_day(row.get("encounter_date"))
    return rows


@login_required
@console_required
@require_GET
def run_detail(request, pk):
    job_request = visible_request(request, pk)
    run = job_request.job_run
    steps = list(run.steps.prefetch_related("city_stats")) if run else []
    bulk = BulkUpdate.objects.filter(job_request=job_request).first()
    changes = changes_file(job_request, bulk)
    context = {
        "job_request": job_request, "run": run, "steps": steps, "bulk": bulk,
        "title": job_title(job_request.job_key),
        "describe": catalog.describe(job_request.job_key, job_request.params),
        "has_detail_file": bool(run and run.detail_file_path and os.path.exists(run.detail_file_path)),
        "has_changes": bool(changes), "move_lines": move_lines(job_request, changes),
        "void_sources": emptied_sources(job_request),
        "can_retry": resuming.can_resume(run, job_request.job_key),
        "can_correct": bool(bulk) and not job_request.is_pending and can_write_avni(request.user)
                       and (bulk.requested_by_id == request.user.id or request.user.is_superuser),
    }
    return render(request, "avni_console/run_detail.html", context)


@login_required
@console_required
@require_POST
def run_retry(request, pk):
    """Queue the same job again, resuming every step from where this run stopped."""
    job_request = visible_request(request, pk)
    run = job_request.job_run
    if not resuming.can_resume(run, job_request.job_key):
        return JsonResponse({"error": "Only a failed, partial or crashed run of a sync job can be retried."}, status=400)
    params = dict(job_request.params or {})
    params[resuming.PARAM] = run.pk
    if duplicate_pending(job_request.job_key, params, request.user):
        return JsonResponse({"error": "This retry is already queued or running. See My runs."}, status=409)
    retry = queue.enqueue(job_request.job_key, params, request.user)
    return JsonResponse({
        "status": "queued", "id": retry.pk,
        "message": "Queued as run #{}: it resumes from where run #{} stopped. You will get an email when it finishes.".format(
            retry.pk, run.pk),
    })


@login_required
@console_required
@require_GET
def run_detail_file(request, pk):
    job_request = visible_request(request, pk)
    run = job_request.job_run
    if not run or not run.detail_file_path or not os.path.exists(run.detail_file_path):
        raise Http404("No detail file for this run")
    return FileResponse(open(run.detail_file_path, "rb"), as_attachment=True, filename=os.path.basename(run.detail_file_path))


@login_required
@console_required
@require_GET
def run_changes_csv(request, pk):
    job_request = visible_request(request, pk)
    bulk = BulkUpdate.objects.filter(job_request=job_request).first()
    path = changes_file(job_request, bulk)
    if not path:
        raise Http404("No change list for this run")
    return FileResponse(open(path, "rb"), as_attachment=True, filename="changes-run{}.csv".format(job_request.pk))


# -- form metadata for the picker --------------------------------------------

def form_json(form):
    return {"form_id": form.pk, "uuid": form.uuid, "name": form.name} if form else None


@login_required
@write_required
@require_GET
def levels_json(request):
    subject_type = request.GET.get("subject_type", "")
    levels = metadata.levels_for(subject_type)
    return JsonResponse({
        "subject_type": subject_type,
        "registration": form_json(levels["registration"]),
        "enrolments": [{"program": program, **form_json(form)} for program, form in levels["enrolments"]],
        "program_encounters": [{"program": program, "encounter_type": kind, **form_json(form)} for program, kind, form in levels["program_encounters"]],
        "encounters": [{"encounter_type": kind, **form_json(form)} for kind, form in levels["encounters"]],
    })


@login_required
@write_required
@require_GET
def questions_json(request, pk):
    form = get_object_or_404(AvniForm, pk=pk)
    questions = [
        {"question_name": q.question_name, "concept_name": q.concept_name, "data_type": q.data_type,
         "multi": q.is_multi_select, "answers": q.answers or [], "mandatory": q.is_mandatory,
         "group": q.group_name, "supported": q.data_type not in headers.UNSUPPORTED_TYPES}
        for q in metadata.questions_for(form)
    ]
    return JsonResponse({"form": form_json(form), "questions": questions, "reserved": sorted(headers.reserved_for(form)),
                         "fetched_on": form.fetched_on.isoformat()})


@login_required
@write_required
@require_GET
def addresses_json(request):
    """Every live AVNI slum with the address text a registration needs to move there."""
    try:
        rows = addresses.slum_addresses()
    except AvniError as exc:
        return JsonResponse({"error": "The slum list could not be read from AVNI: {}".format(exc)}, status=502)
    return JsonResponse({"addresses": [{"address": row.text, "slum": row.slum, "within": row.within} for row in rows]})


@login_required
@write_required
@require_GET
def template_xlsx(request, pk):
    form = get_object_or_404(AvniForm, pk=pk)
    book = Workbook()
    sheet = book.active
    sheet.title = "update"
    concepts = [q.concept_name for q in metadata.questions_for(form) if q.data_type not in headers.UNSUPPORTED_TYPES]
    sheet.append(["uuid"] + concepts + ["Voided"])
    buffer = BytesIO()
    book.save(buffer)
    response = HttpResponse(buffer.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="avni-update-template-{}.xlsx"'.format(form.pk)
    return response


# -- bulk update flow ---------------------------------------------------------

@login_required
@write_required
def bulk_new(request):
    context = {"subject_types": metadata.subject_types(), "limits": limits(), "cache_stale": metadata.cache_is_stale(), "error": ""}
    if request.method != "POST":
        return render(request, "avni_console/bulk_new.html", context)
    try:
        if request.POST.get("mode") == "single":
            bulk = create_single_update(request)
        else:
            bulk = create_bulk_update(request)
    except ValueError as exc:
        context["error"] = str(exc)
        return render(request, "avni_console/bulk_new.html", context)
    return redirect("avni_console:bulk_preview", pk=bulk.pk)


def chosen_target(post):
    """(form, subject type, level, program, encounter type) picked on the form, or ValueError."""
    subject_type = post.get("subject_type", "").strip()
    level = post.get("level", "registration")
    program = post.get("program", "").strip()
    encounter_type = post.get("encounter_type", "").strip()
    form = metadata.form_for(subject_type, level, program=program, encounter_type=encounter_type)
    if form is None:
        raise ValueError("No form in AVNI for {} / {} {} {}. Refresh the form cache if it was added recently.".format(
            subject_type, level, program, encounter_type).replace("  ", " "))
    return form, subject_type, level, program, encounter_type


def create_bulk_update(request):
    upload = request.FILES.get("file")
    if not upload:
        raise ValueError("Choose an .xlsx file.")
    if not upload.name.lower().endswith((".xlsx", ".xlsm")):
        raise ValueError("Only .xlsx files are accepted (save the sheet as Excel Workbook).")
    form, subject_type, level, program, encounter_type = chosen_target(request.POST)

    bulk = BulkUpdate(requested_by=request.user, form=form, subject_type=subject_type, level=level, program=program,
                      encounter_type=encounter_type, original_name=upload.name[:300])
    bulk.file.save(upload.name, upload)
    try:
        header_list, rows = checked_rows(bulk.file.path)
    except ValueError:
        bulk.file.delete(save=False)
        bulk.delete()
        raise
    bulk.headers = header_list
    bulk.header_map = {}
    bulk.row_count = len(rows)
    bulk.save()
    return bulk


def checked_rows(path):
    """Headers and rows of an upload, or ValueError with the message to show the user."""
    try:
        header_list, rows = excel.read_rows(path)
    except Exception as exc:
        raise ValueError("The file could not be read as a spreadsheet: {}".format(exc))
    max_rows = limits()["max_rows"]
    if len(rows) > max_rows:
        raise ValueError("This file has {} rows; the limit here is {} rows per file. For larger updates ask the developer, "
                         "who can run it from the shell without the limit.".format(len(rows), max_rows))
    if not any(headers.normalize(h) in headers.ID_HEADERS for h in header_list):
        raise ValueError("The first row must contain a 'uuid' column.")
    if not rows:
        raise ValueError("The file has no data rows.")
    return header_list, rows


def create_single_update(request):
    """One record typed into the page, saved as a one-row sheet so it takes the same preview / dry run / apply path."""
    form, subject_type, level, program, encounter_type = chosen_target(request.POST)
    record_uuid = request.POST.get("uuid", "").strip()
    try:
        record_uuid = str(uuid_module.UUID(record_uuid))
    except ValueError:
        raise ValueError("'{}' is not a valid AVNI uuid.".format(record_uuid) if record_uuid else "Enter the record's uuid.")
    cells = single_cells(request.POST, form)

    book = Workbook()
    sheet = book.active
    sheet.title = "update"
    sheet.append([UUID_COLUMN] + list(cells))
    sheet.append([record_uuid] + list(cells.values()))
    buffer = BytesIO()
    book.save(buffer)

    name = "single-update-{}.xlsx".format(record_uuid)
    bulk = BulkUpdate(requested_by=request.user, form=form, subject_type=subject_type, level=level, program=program,
                      encounter_type=encounter_type, original_name=name, headers=[UUID_COLUMN] + list(cells),
                      header_map={}, row_count=1)
    bulk.file.save(name, ContentFile(buffer.getvalue()))
    bulk.save()
    return bulk


def single_cells(post, form):
    """{concept name: cell} from the question rows, each value checked the way the run will read it."""
    questions = {q.concept_name: q for q in metadata.questions_for(form) if q.data_type not in headers.UNSUPPORTED_TYPES}
    cells = {}
    for row in post.getlist("row"):
        concept = post.get("concept_" + row, "")
        if concept == addresses.FIELD and concept in headers.reserved_for(form) and concept not in cells:
            cells[concept] = single_address(post.get("value_" + row, ""))
            continue
        question = questions.get(concept)
        if question is None:
            raise ValueError("'{}' is not a question of this form.".format(concept))
        if concept in cells:
            raise ValueError("'{}' is listed twice.".format(concept))
        if post.get("clear_" + row):
            cells[concept] = values.CLEAR_TOKEN.upper()
            continue
        picked = [value.strip() for value in post.getlist("value_" + row) if value.strip()]
        if not picked:
            raise ValueError("Give a value for '{}', or tick 'Clear this value'.".format(question.question_name))
        cell = "; ".join(picked) if question.is_multi_select else picked[0]
        try:
            values.coerce(cell, question)
        except values.CellError as exc:
            raise ValueError("'{}': {}".format(question.question_name, exc))
        cells[concept] = cell
    if not cells:
        raise ValueError("Add at least one question to update.")
    return cells


def single_address(value):
    """The slum address picked for a single-record update, spelled as AVNI has it."""
    if not value.strip():
        raise ValueError("Pick the slum to move the record to.")
    try:
        return addresses.canonical(value)
    except values.CellError as exc:
        raise ValueError(str(exc))
    except AvniError as exc:
        raise ValueError("The slum list could not be read from AVNI: {}".format(exc))


def own_bulk(request, pk):
    bulk = get_object_or_404(BulkUpdate.objects.select_related("form", "job_request"), pk=pk)
    if bulk.requested_by_id != request.user.id and not request.user.is_superuser:
        raise PermissionDeniedForBulk()
    return bulk


class PermissionDeniedForBulk(Exception):
    pass


@login_required
@write_required
def bulk_preview(request, pk):
    try:
        bulk = own_bulk(request, pk)
    except PermissionDeniedForBulk:
        return HttpResponseForbidden("Not your upload.")
    header_map = dict(bulk.header_map or {})
    message = ""
    if request.method == "POST":
        header_map.update(chosen_from_post(request.POST))
        bulk.header_map = header_map
        bulk.save(update_fields=["header_map"])
    resolutions = headers.resolve_headers(bulk.form, bulk.headers or [], header_map)
    problems = headers.problems(resolutions)
    pending_run = bulk.job_request if bulk.job_request and bulk.job_request.is_pending else None

    if request.method == "POST" and request.POST.get("action") in ("dry_run", "apply"):
        if problems:
            message = "Fix the columns first: " + " ".join(problems)
        elif pending_run:
            message = "This upload is already queued (run #{}). Wait for it to finish.".format(pending_run.pk)
        else:
            queue_bulk(bulk, request.POST["action"] == "dry_run", request.user)
            return redirect("avni_console:bulk_detail", pk=bulk.pk)

    header_list, rows = excel.read_rows(bulk.file.path)
    context = {
        "bulk": bulk, "resolutions": resolutions, "problems": problems, "message": message,
        "can_run": not problems and not pending_run, "pending_run": pending_run,
        "preview_headers": header_list, "preview_rows": [[row.get(h) for h in header_list] for row in rows[:PREVIEW_ROWS]],
        "questions": [q.concept_name for q in metadata.questions_for(bulk.form) if q.data_type not in headers.UNSUPPORTED_TYPES],
        "limits": limits(),
    }
    return render(request, "avni_console/bulk_preview.html", context)


def queue_bulk(bulk, dry, user):
    bulk.job_request = queue.enqueue(BULK_JOB, {"bulk_update_id": bulk.pk, "dry_run": dry}, user)
    bulk.status = "queued"
    bulk.dry_run = dry
    bulk.save()


def chosen_from_post(post):
    chosen = {}
    for key in post:
        if key.startswith("map__"):
            value = post.get(key, "").strip()
            if value:
                chosen[key[len("map__"):]] = value
    return chosen


@login_required
@write_required
@require_GET
def bulk_detail(request, pk):
    try:
        bulk = own_bulk(request, pk)
    except PermissionDeniedForBulk:
        return HttpResponseForbidden("Not your upload.")
    run = bulk.job_request.job_run if bulk.job_request else None
    context = {
        "bulk": bulk, "job_request": bulk.job_request, "run": run,
        "has_changes": bool(bulk.result_file_path and os.path.exists(bulk.result_file_path)),
        "can_write": can_write_avni(request.user), "failed_rows": len(retry.failures(bulk)),
    }
    return render(request, "avni_console/bulk_detail.html", context)


@login_required
@write_required
def bulk_retry(request, pk):
    """Correct the failed rows of an upload on the page and run them again as a new upload."""
    try:
        bulk = own_bulk(request, pk)
    except PermissionDeniedForBulk:
        return HttpResponseForbidden("Not your upload.")
    if bulk.job_request and bulk.job_request.is_pending:
        return redirect("avni_console:bulk_detail", pk=bulk.pk)
    header_list, rows, only_failed = retry.rows_to_retry(bulk)
    error = ""
    if request.method == "POST":
        rows = retry.posted(rows, request.POST)
        try:
            again = retry.create(bulk, header_list, rows, request.user)
        except ValueError as exc:
            error = str(exc)
        else:
            action = request.POST.get("action")
            resolutions = headers.resolve_headers(again.form, again.headers or [], again.header_map or {})
            if action not in ("dry_run", "apply") or headers.problems(resolutions):
                return redirect("avni_console:bulk_preview", pk=again.pk)
            queue_bulk(again, action == "dry_run", request.user)
            return redirect("avni_console:bulk_detail", pk=again.pk)
    context = {"bulk": bulk, "headers": header_list, "only_failed": only_failed,
               "rows": [(row, list(zip(header_list, row.cells))) for row in rows if row.editable],
               "carried": sum(1 for row in rows if not row.editable), "error": error}
    return render(request, "avni_console/bulk_retry.html", context)


# -- moving Volunteer encounters ----------------------------------------------

def local_day(text):
    """An AVNI timestamp as a local date, e.g. '19 Aug 2026'; the text itself when it is not a timestamp."""
    text = str(text or "")
    try:
        moment = parse_datetime(text) or parse_date(text)
    except ValueError:
        moment = None
    if moment is None:
        return text
    if isinstance(moment, datetime) and timezone.is_aware(moment):
        moment = timezone.localtime(moment)
    return moment.strftime("%d %b %Y")


def move_pick_context(rows, error="", sources=(), target=""):
    """Registrations for the two pick lists: names registered more than once come first."""
    listed = [row for row in rows if not row.voided or row.encounter_count]
    names = [row.name.casefold() for row in listed if row.name and not row.voided]
    shown = [
        {"row": row, "registered": local_day(row.registered_on),
         "same_name": bool(row.name) and not row.voided and names.count(row.name.casefold()) > 1}
        for row in listed
    ]
    shown.sort(key=lambda item: not item["same_name"])
    return {"rows": shown, "repeated": sum(1 for item in shown if item["same_name"]),
            "voided_count": sum(1 for row in listed if row.voided),
            "error": error, "sources": list(sources), "target": [target] if target else []}


@login_required
@write_required
def encounter_move_new(request):
    """Pick the old Volunteer registrations and the correct one; a POST shows what would move."""
    try:
        rows = encounter_move.registrations()
    except AvniError as exc:
        error = "The registrations could not be read from AVNI: {}".format(exc)
        return render(request, "avni_console/encounter_move.html", move_pick_context([], error=error))
    if request.method != "POST":
        return render(request, "avni_console/encounter_move.html", move_pick_context(rows))

    sources, target = unique(request.POST.getlist("source")), request.POST.get("target", "").strip()
    known = {row.uuid: row for row in rows}
    error = encounter_move.move_problem(sources, target, known)
    held, taken_days = {}, set()
    if not error:
        try:
            held = {uuid: encounter_move.encounters_of(uuid) for uuid in sources}
            taken_days = {encounter_day(record) for record in encounter_move.encounters_of(target) if not record.get("Voided")}
        except AvniError as exc:
            error = "The encounters could not be read from AVNI: {}".format(exc)
    if error:
        return render(request, "avni_console/encounter_move.html", move_pick_context(rows, error, sources, target))
    groups, moving_days = [], set()
    for uuid in sources:
        summaries = [encounter_summary(record, taken_days, moving_days) for record in held[uuid]]
        moving_days.update(row["day"] for row in summaries if not row["voided"])
        groups.append({"registration": known[uuid], "registered": local_day(known[uuid].registered_on), "encounters": summaries})
    context = {
        "groups": groups, "target": known[target], "target_registered": local_day(known[target].registered_on),
        "all_voided": all(known[uuid].voided for uuid in sources),
        "entry_count": sum(len(group["encounters"]) for group in groups),
        "repeat_count": sum(1 for group in groups for row in group["encounters"] if row["repeat"]),
    }
    return render(request, "avni_console/encounter_move_review.html", context)


def encounter_day(record):
    return local_day((record.get("observations") or {}).get("date") or record.get("Encounter date time"))


def encounter_summary(record, taken_days=(), moving_days=()):
    """One row of the review table.

    `same_day`: the correct registration already has an entry on that date; `shared_day`: an entry of an
    earlier FROM registration has it. Either makes the date show twice after the move (`repeat`).
    """
    observations = record.get("observations") or {}
    work = observations.get("Type of Work") or []
    day = encounter_day(record)
    live = not record.get("Voided")
    same_day = live and day in taken_days
    shared_day = live and not same_day and day in moving_days
    return {
        "uuid": record.get("ID"),
        "day": day,
        "same_day": same_day,
        "shared_day": shared_day,
        "repeat": same_day or shared_day,
        "slum": observations.get("Community/Slum Name") or "",
        "work": ", ".join(work) if isinstance(work, list) else str(work),
        "voided": bool(record.get("Voided")),
    }


@login_required
@write_required
@require_POST
def encounter_move_queue(request):
    """Queue the dry run or the real move of the ticked encounters."""
    sources, target = unique(request.POST.getlist("source")), request.POST.get("target", "").strip()
    try:
        chosen = [str(uuid_module.UUID(value)) for value in unique(request.POST.getlist("encounters"))]
        error = encounter_move.move_problem(sources, target, {row.uuid: row for row in encounter_move.registrations()})
    except ValueError:
        error = "One of the ticked encounters is not a valid AVNI uuid."
    except AvniError as exc:
        error = "The registrations could not be read from AVNI: {}".format(exc)
    if not error and not chosen:
        error = "Tick at least one encounter to move."
    if error:
        return render(request, "avni_console/encounter_move.html", move_pick_context([], error=error), status=400)

    dry = request.POST.get("action") != "apply"
    params = {"sources": sources, "target": target, "encounters": chosen, "dry_run": dry,
              "void_source": bool(request.POST.get("void_source")) and not dry}
    pending = busy_with(set(sources) | {target})
    if pending:
        error = "Run #{} is already working on one of these registrations. Wait for it to finish.".format(pending.pk)
        return render(request, "avni_console/encounter_move.html", move_pick_context([], error=error), status=409)
    job_request = queue.enqueue(MOVE_JOB, params, request.user)
    return redirect("avni_console:run_detail", pk=job_request.pk)


@login_required
@write_required
@require_POST
def encounter_move_void(request):
    """Queue voiding Volunteer registrations that hold no encounters any more."""
    sources = unique(request.POST.getlist("source"))
    try:
        known = {row.uuid: row for row in encounter_move.registrations()}
    except AvniError as exc:
        error = "The registrations could not be read from AVNI: {}".format(exc)
        return render(request, "avni_console/encounter_move.html", move_pick_context([], error=error), status=400)
    live, error = voidable(sources, known)
    if not error and busy_with(set(live)):
        error = "A run is already working on one of these registrations. Wait for it to finish."
    if not error:
        job_request = queue.enqueue(MOVE_JOB, {"sources": live, "void_only": True, "dry_run": False}, request.user)
        return redirect("avni_console:run_detail", pk=job_request.pk)
    return render(request, "avni_console/encounter_move.html", move_pick_context(known.values(), error, sources), status=400)


def voidable(sources, known):
    """(live registrations to queue, error). Already voided ones are dropped; the job leaves any that still hold entries.

    Refused only when nothing could be voided: an unknown uuid, all voided already, or every live one holds entries.
    """
    if not sources or any(uuid not in known for uuid in sources):
        return [], "Pick the registration to void."
    live = [uuid for uuid in sources if not known[uuid].voided]
    if not live:
        row = known[sources[0]]
        return [], "{} is already voided in AVNI.".format(row.name or row.uuid)
    if all(known[uuid].encounter_count for uuid in live):
        row = known[live[0]]
        count = row.encounter_count
        return [], "{} still holds {} entr{}; move them first.".format(row.name or row.uuid, count, "y" if count == 1 else "ies")
    return live, ""


def busy_with(uuids):
    """The first pending move or void that touches any of these registrations, or None."""
    for row in queue.pending(MOVE_JOB):
        touched = set(encounter_move.sources_of(row.params)) | {(row.params or {}).get("target")}
        if touched & uuids:
            return row
    return None


# -- subject explorer ---------------------------------------------------------

def preview_limit():
    return getattr(settings, "AVNI_SUBJECT_PREVIEW_MAX_IDS", 25)


def explorer_context(request, subjects=(), error="", pasted="", not_previewed=()):
    subjects = list(subjects)
    return {
        "subjects": subjects,
        "not_previewed": list(not_previewed),
        "subject_ids": [entry["subject_id"] for entry in subjects if entry.get("subject_id")] + list(not_previewed),
        "error": error,
        "pasted": pasted,
        "preview_max": preview_limit(),
        "cache_stale": metadata.cache_is_stale(),
        "recent": [r for r in own_requests(request.user)[:20] if r.job_key == SUBJECT_SYNC_JOB][:8],
    }


@login_required
@console_required
@require_GET
def subject_explorer(request):
    """Paste subject uuids (or upload an .xlsx with a uuid column) and see every form under them."""
    pasted = (request.GET.get("uuids") or "").strip()
    if not pasted:
        return render(request, "avni_console/subjects.html", explorer_context(request))
    return preview_response(request, split_ids(pasted), pasted)


@login_required
@console_required
@require_POST
def subject_preview(request):
    pasted = (request.POST.get("uuids") or "").strip()
    try:
        ids = collect_subject_ids(request, pasted)
    except ValueError as exc:
        return render(request, "avni_console/subjects.html", explorer_context(request, error=str(exc), pasted=pasted))
    return preview_response(request, ids, pasted)


def split_ids(pasted):
    return catalog.as_list(pasted.replace("\r", "\n").replace("\n", ","))


def collect_subject_ids(request, pasted):
    ids = split_ids(pasted) if pasted else []
    upload = request.FILES.get("file")
    if upload:
        if not upload.name.lower().endswith((".xlsx", ".xlsm")):
            raise ValueError("Only .xlsx files are accepted (save the sheet as Excel Workbook).")
        try:
            ids += excel.read_column(BytesIO(upload.read()), UUID_COLUMN)
        except KeyError as exc:
            raise ValueError(str(exc))
        except Exception as exc:
            raise ValueError("The spreadsheet could not be read: {}".format(exc))
    ids = unique(ids)
    if not ids:
        raise ValueError("Paste at least one subject uuid or upload an .xlsx with a '{}' column.".format(UUID_COLUMN))
    return ids


def preview_response(request, ids, pasted):
    """Preview the first few live; the rest are listed and still included in the sync."""
    ids = unique(ids)
    shown, rest = ids[:preview_limit()], ids[preview_limit():]
    subjects = [describe_one(subject_id) for subject_id in shown]
    return render(request, "avni_console/subjects.html",
                  explorer_context(request, subjects, pasted=pasted, not_previewed=rest))


def describe_one(subject_id):
    """connector.describe_subject with the error kept inline, so one bad uuid never hides the rest."""
    try:
        described = dict(connector.describe_subject(subject_id))
    except AvniError as exc:
        return {"subject_id": subject_id, "error": "AVNI: {}".format(exc), "forms": []}
    except Exception as exc:
        return {"subject_id": subject_id, "error": str(exc), "forms": []}
    described["requested_id"] = subject_id
    described["done"] = sum(1 for form in described["forms"] if form["status"] == "done")
    described["scheduled"] = sum(1 for form in described["forms"] if form["status"] == "scheduled")
    described["pending"] = sum(1 for form in described["forms"] if form["status"] == "done" and not form["synced"])
    return described


@login_required
@console_required
@require_POST
def subject_sync_queue(request):
    """Queue subject_sync for every uuid given; it runs in the background like any console job."""
    ids = unique(catalog.as_list(request_payload(request).get("subject_ids")))
    if not ids:
        return JsonResponse({"error": "Nothing to sync: preview some subjects first."}, status=400)
    params = {"subject_ids": ids}
    if duplicate_pending(SUBJECT_SYNC_JOB, params, request.user):
        return JsonResponse({"error": "You already have this exact request queued or running. See My runs."}, status=409)
    job_request = queue.enqueue(SUBJECT_SYNC_JOB, params, request.user)
    return JsonResponse({
        "status": "queued", "id": job_request.pk,
        "message": "Queued as run #{} for {} subject(s). It starts within two minutes; you will get an email when it finishes.".format(
            job_request.pk, len(ids)),
    })


def unique(values):
    seen, ordered = set(), []
    for value in values:
        text = str(value).strip()
        if text and text not in seen:
            seen.add(text)
            ordered.append(text)
    return ordered
