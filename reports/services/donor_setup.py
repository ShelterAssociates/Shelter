"""Setting a donor project up without the admin tables: the project, its period and slums, its deliverables,
and the lists of deliverables, work progress parameters and beneficiary indicators."""

import io
import re
from datetime import date

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Max

from master.models import Slum
from photos.views import permitted_cities
from reports.models import (
    BeneficiaryIndicator,
    Deliverable,
    SponsorProjectDeliverable,
    SponsorProjectMonthlyBeneficiaryValue,
    SponsorProjectMonthlyDeliverableAchievement,
    SponsorProjectMonthlyPhoto,
    SponsorProjectMonthlyReportDetails,
    SponsorProjectMonthlyReportVersion,
    SponsorProjectMonthlyWorkProgress,
    SponsorProjectReportDetails,
    WorkProgressParameter,
)
from reports.services.donor_card import NUMBER_PROBLEM, id_list, month_label, state_label, upright, whole_number
from reports.services.monthly_report_service import (
    create_monthly_reports,
    initialize_beneficiary_values,
    initialize_deliverables,
    initialize_monthly_work_progress,
)
from sponsor.models import SponsorProject
from utils.uploads import inspect_photo
from utils.validators import contains_markup

MOST_MONTHS = 60
ICON_SIDE = 600
SEARCH_ROWS = 10
MASTERS = {"deliverable": Deliverable, "parameter": WorkProgressParameter, "indicator": BeneficiaryIndicator}
WITH_ICON = ("deliverable", "indicator")
LIMITS = {"name": 255, "unit": 50, "abbrevation": 50}
NO_PERIOD = "Choose the first and the last month."
NO_SLUM = "Choose at least one slum."


def parse_month(text):
    """"2026-04" as the first day of that month, or None."""
    found = re.fullmatch(r"([0-9]{4})-([0-9]{2})", text) if isinstance(text, str) else None
    if not found or not 1 <= int(found.group(2)) <= 12 or not 1 <= int(found.group(1)) <= 9999:
        return None
    return date(int(found.group(1)), int(found.group(2)), 1)


def months_between(start, end):
    return (end.year - start.year) * 12 + end.month - start.month + 1


def period_problem(start, end):
    if start is None or end is None:
        return NO_PERIOD
    if end < start:
        return "The last month is before the first."
    if months_between(start, end) > MOST_MONTHS:
        return "At most %d months." % MOST_MONTHS
    return ""


def permitted_slums(user, ids):
    """The slums among ids that lie in a city this user may see."""
    return Slum.objects.filter(
        id__in=id_list(ids), electoral_ward__administrative_ward__city__in=permitted_cities(user))


def search_slums(user, text):
    """Up to SEARCH_ROWS slums of the user's cities whose name contains the text."""
    text = (text or "").strip()
    if not text:
        return []
    rows = Slum.objects.filter(
        name__icontains=text, electoral_ward__administrative_ward__city__in=permitted_cities(user),
    ).order_by("name").values_list("id", "name", "electoral_ward__administrative_ward__city__name__city_name")
    return [{"id": slum_id, "name": name, "city": city} for slum_id, name, city in rows[:SEARCH_ROWS]]


def make_rows(project_report):
    """Every month of the project gets the rows its slums, parameters, indicators and deliverables call for."""
    for monthly_report in project_report.monthly_reports.all():
        initialize_monthly_work_progress(monthly_report)
        initialize_beneficiary_values(monthly_report)
        initialize_deliverables(monthly_report)


def create_project(user, payload):
    """(the new donor project, {}) or (None, {field: message})."""
    payload = payload if isinstance(payload, dict) else {}
    problems = {}
    chosen = payload.get("sponsor_project")
    sponsor_project = SponsorProject.objects.filter(id=chosen).first() if isinstance(chosen, int) else None
    if sponsor_project is None:
        problems["sponsor_project"] = "Choose a sponsor project."
    elif SponsorProjectReportDetails.objects.filter(sponsor_project=sponsor_project).exists():
        problems["sponsor_project"] = "This sponsor project already has a donor report."
    start, end = parse_month(payload.get("start")), parse_month(payload.get("end"))
    if period_problem(start, end):
        problems["period"] = period_problem(start, end)
    slums = list(permitted_slums(user, payload.get("locations")))
    if not slums:
        problems["locations"] = NO_SLUM
    if problems:
        return None, problems
    with transaction.atomic():
        project_report = SponsorProjectReportDetails.objects.create(
            sponsor_project=sponsor_project, start_month=start, end_month=end)
        project_report.project_locations.add(*slums)
        make_rows(project_report)
    return project_report, {}


def update_project(user, project_report, payload):
    """Changes the period, slums and deliverables named in the payload; returns {field: message} for refusals."""
    payload = payload if isinstance(payload, dict) else {}
    problems = {}
    with transaction.atomic():
        if isinstance(payload.get("period"), dict):
            start, end = parse_month(payload["period"].get("start")), parse_month(payload["period"].get("end"))
            problem = period_problem(start, end)
            if not problem and (start > project_report.start_month or end < project_report.end_month):
                problem = "Months already made are kept, so the period can only be made longer."
            if problem:
                problems["period"] = problem
            elif (start, end) != (project_report.start_month, project_report.end_month):
                project_report.start_month, project_report.end_month = start, end
                project_report.save()
                create_monthly_reports(project_report)
        if isinstance(payload.get("locations"), list):
            wanted = id_list(payload["locations"])
            kept = set(project_report.project_locations.filter(id__in=wanted).values_list("id", flat=True))
            added = set(permitted_slums(user, wanted).values_list("id", flat=True))
            if not kept | added:
                problems["locations"] = NO_SLUM
            else:
                project_report.project_locations.set(Slum.objects.filter(id__in=kept | added))
        for deliverable in Deliverable.objects.filter(id__in=id_list(payload.get("add_deliverables"))):
            SponsorProjectDeliverable.objects.get_or_create(project_report=project_report, deliverable=deliverable)
        add_with_targets(project_report, payload.get("new_deliverables"), problems)
        project_report.project_deliverables.filter(id__in=id_list(payload.get("remove_deliverables"))).delete()
        make_rows(project_report)
    return problems


def add_with_targets(project_report, entries, problems):
    """Adds deliverables given as [{"id", "target_value", "unit"}], each with the target and unit typed for it."""
    for entry in entries if isinstance(entries, list) else []:
        chosen = entry.get("id") if isinstance(entry, dict) else None
        deliverable = Deliverable.objects.filter(id=chosen).first() if isinstance(chosen, int) else None
        if deliverable is None:
            continue
        row, made = SponsorProjectDeliverable.objects.get_or_create(
            project_report=project_report, deliverable=deliverable)
        target = entry.get("target_value")
        if target not in ("", None):
            if whole_number(target) is None:
                problems["new_deliverables.%d" % deliverable.id] = NUMBER_PROBLEM
            else:
                row.target_value = whole_number(target)
        unit = entry.get("unit")
        if isinstance(unit, str) and not contains_markup(unit) and len(unit.strip()) <= 100:
            row.unit = unit.strip()
        row.save()


def text_of(fields, name):
    value = fields.get(name, "")
    return value.strip() if isinstance(value, str) else ""


def icon_file(upload):
    """The uploaded icon as (file name, content) in its own format, no larger than ICON_SIDE."""
    image_format = inspect_photo(upload)
    image = upright(upload)
    if image_format == "JPEG":
        image = image.convert("RGB")
    image.thumbnail((ICON_SIDE, ICON_SIDE))
    stored = io.BytesIO()
    image.save(stored, image_format)
    return "icon.%s" % ("jpg" if image_format == "JPEG" else "png"), ContentFile(stored.getvalue())


def create_master(kind, fields, icon):
    """A new deliverable, work progress parameter or beneficiary indicator: (row, {}) or (None, {field: message})."""
    model = MASTERS.get(kind)
    if model is None:
        return None, {"kind": "Unknown list."}
    problems = {}
    values = {name: text_of(fields, name) for name in LIMITS if name == "name" or hasattr(model, name)}
    for name, text in values.items():
        if contains_markup(text):
            problems[name] = "Text cannot contain < or >."
        elif len(text) > LIMITS[name]:
            problems[name] = "At most %d characters." % LIMITS[name]
    if not values["name"]:
        problems["name"] = "Give it a name."
    elif "name" not in problems and model.objects.filter(name__iexact=values["name"]).exists():
        problems["name"] = "There is already one with this name."
    stored_icon = None
    if icon is not None and kind in WITH_ICON:
        try:
            stored_icon = icon_file(icon)
        except ValidationError as error:
            problems["icon"] = " ".join(error.messages)
    if problems:
        return None, problems
    row = model(**values)
    row.save()
    if stored_icon:
        row.icon.save(*stored_icon)
    return row, {}


def save_icon(row, upload):
    """Replaces a deliverable's or indicator's icon; returns {} or {"icon": message}."""
    try:
        name, content = icon_file(upload)
    except ValidationError as error:
        return {"icon": " ".join(error.messages)}
    row.icon.save(name, content)
    return {}


def project_overviews(projects):
    """The donor projects as the Donor Report tab shows them: who, when, where, and each month with its state.

    The number of queries does not grow with the number of months.
    """
    projects = list(projects)
    ids = [project.id for project in projects]
    names = {
        project_id: (name, sponsor or "")
        for project_id, name, sponsor in SponsorProjectReportDetails.objects.filter(id__in=ids).values_list(
            "id", "sponsor_project__name", "sponsor_project__sponsor__organization_name")
    }
    slums = {}
    places = SponsorProjectReportDetails.project_locations.through.objects.filter(
        sponsorprojectreportdetails_id__in=ids).order_by("slum_id").values_list(
        "sponsorprojectreportdetails_id", "slum__name")
    for project_id, name in places:
        slums.setdefault(project_id, []).append(name)
    months = list(SponsorProjectMonthlyReportDetails.objects.filter(project_report_id__in=ids).order_by("month").values(
        "id", "project_report_id", "month", "status", "remarks"))
    month_ids = [month["id"] for month in months]
    latest = dict(SponsorProjectMonthlyReportVersion.objects.filter(monthly_report_id__in=month_ids)
                  .values_list("monthly_report_id").annotate(number=Max("number")))
    entered = set(SponsorProjectMonthlyPhoto.objects.filter(monthly_report_id__in=month_ids)
                  .values_list("monthly_report_id", flat=True))
    for model in (SponsorProjectMonthlyWorkProgress, SponsorProjectMonthlyBeneficiaryValue,
                  SponsorProjectMonthlyDeliverableAchievement):
        entered.update(model.objects.filter(monthly_report_id__in=month_ids, value__gt=0)
                       .values_list("monthly_report_id", flat=True))
    tiles = {}
    for month in months:
        nothing = month["id"] not in entered and not month["remarks"]
        label = state_label(month["status"], latest.get(month["id"]), nothing)
        kind = "completed" if month["status"] == "completed" else ("new" if label == "Not started" else "draft")
        tiles.setdefault(month["project_report_id"], []).append(
            {"id": month["id"], "month": month_label(month["month"]), "label": label, "kind": kind})
    return [
        {
            "id": project.id,
            "name": names.get(project.id, ("", ""))[0],
            "sponsor": names.get(project.id, ("", ""))[1],
            "period": "%s – %s" % (month_label(project.start_month), month_label(project.end_month)),
            "slums": slums.get(project.id, []),
            "months": tiles.get(project.id, []),
            "completed": sum(1 for tile in tiles.get(project.id, []) if tile["kind"] == "completed"),
            "draft": sum(1 for tile in tiles.get(project.id, []) if tile["kind"] == "draft"),
        }
        for project in projects
    ]


def project_overview(project_report):
    return project_overviews([project_report])[0]
