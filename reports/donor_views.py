"""Donor report editor: its pages and JSON endpoints, all under /reports/donor-report/ and staff-only."""

import json
import mimetypes

from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from reports.models import (
    BeneficiaryIndicator,
    SponsorProjectMonthlyReportDetails,
    SponsorProjectMonthlyReportVersion,
    SponsorProjectReportDetails,
    WorkProgressParameter,
)
from reports.models import Deliverable
from reports.services import donor_card, donor_pdf, donor_setup
from reports.services.monthly_report_service import (
    initialize_beneficiary_values,
    initialize_deliverables,
    initialize_monthly_work_progress,
)

STALE_MESSAGE = "This month was changed by someone else — reload to see it."
NO_PERMISSION = "You do not have permission to do this."
SETTINGS_PERMISSION = "reports.change_sponsorprojectreportdetails"
LOGO_PERMISSION = "sponsor.change_sponsor"
MASTER_PERMISSIONS = {"deliverable": "deliverable", "parameter": "workprogressparameter",
                      "indicator": "beneficiaryindicator"}
PDF_DOWN_MESSAGE = "The PDF service did not answer. Nothing was changed."
NO_SPONSOR_MESSAGE = "This project has no sponsor to hold a logo."


def month_or_404(month_id):
    return get_object_or_404(
        SponsorProjectMonthlyReportDetails.objects.select_related("project_report__sponsor_project__sponsor"),
        id=month_id)


def json_body(request):
    """The request body as a dict, or None when it is not a JSON object."""
    try:
        body = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return body if isinstance(body, dict) else None


def refused(message, status=400):
    return JsonResponse({"message": message}, status=status)


def redrawn(monthly_report, **extra):
    """What the editor needs after any change: the new seen mark, the card and its photos."""
    card = donor_card.card_data(monthly_report)
    return JsonResponse(dict(
        extra,
        seen=donor_card.seen_mark(monthly_report),
        saved_at=timezone.localtime().strftime("%H:%M"),
        card_html=donor_card.card_html(card),
        photos=donor_card.editor_photos(card),
    ))


def editor_urls(monthly_report):
    month_id = monthly_report.id
    return {
        "save": reverse("reports:donor_save", args=[month_id]),
        "photos": reverse("reports:donor_photo_add", args=[month_id]),
        "photo_remove": reverse("reports:donor_photo_remove", args=[month_id, 0]),
        "check_pdf": reverse("reports:donor_check_pdf", args=[month_id]),
        "finish": reverse("reports:donor_finish", args=[month_id]),
        "settings": reverse("reports:donor_project_settings", args=[monthly_report.project_report_id]),
    }


@staff_member_required
@require_GET
def donor_editor(request, month_id):
    """The editor: fields on the left, the card on the right."""
    monthly_report = month_or_404(month_id)
    initialize_monthly_work_progress(monthly_report)
    initialize_beneficiary_values(monthly_report)
    initialize_deliverables(monthly_report)
    brought = donor_card.carry_forward(monthly_report)
    data = donor_card.editor_data(monthly_report)
    version, state = donor_card.month_state(monthly_report)
    return render(request, "reports/donor_report/editor.html", {
        "month": monthly_report,
        "card": data["card"],
        "internal_rows": data["internal_rows"],
        "photos": data["photos"],
        "state": state,
        "brought": brought,
        "versions": [
            {
                "number": version.number,
                "when": timezone.localtime(version.created_at).strftime("%d %b %Y"),
                "by": version.created_by.get_username(),
                "note": version.note,
                "view": reverse("reports:donor_version", args=[monthly_report.id, version.number]),
                "pdf": reverse("reports:donor_version_pdf", args=[monthly_report.id, version.number]),
                "copy": reverse("reports:donor_version_copy", args=[monthly_report.id, version.number]),
            }
            for version in monthly_report.versions.select_related("created_by")
        ],
        "limits": {"caption": donor_card.CAPTION_LIMIT, "remarks": donor_card.REMARKS_LIMIT,
                   "photos": donor_card.PHOTO_SLOTS},
        "page_data": {
            "seen": data["seen"],
            "card_html": donor_card.card_html(data["card"]),
            "photos": data["photos"],
            "layout": data["card"]["layout"],
            "urls": editor_urls(monthly_report),
            "photo_slots": donor_card.PHOTO_SLOTS,
        },
    })


@staff_member_required
@require_POST
def donor_save(request, month_id):
    monthly_report = month_or_404(month_id)
    body = json_body(request)
    if body is None:
        return refused("The page sent something that could not be read.")
    try:
        problems = donor_card.save_draft(monthly_report, body, body.get("seen"))
    except donor_card.StaleDraft:
        return refused(STALE_MESSAGE, status=409)
    return redrawn(monthly_report, problems=problems)


@staff_member_required
@require_POST
def donor_photo_add(request, month_id):
    monthly_report = month_or_404(month_id)
    upload = request.FILES.get("photo")
    if upload is None:
        return refused("Choose a photo first.")
    try:
        donor_card.add_photo(monthly_report, upload)
    except ValidationError as error:
        return refused(" ".join(error.messages))
    return redrawn(monthly_report)


@staff_member_required
@require_POST
def donor_photo_remove(request, month_id, photo_id):
    monthly_report = month_or_404(month_id)
    if not donor_card.remove_photo(monthly_report, photo_id):
        raise Http404
    return redrawn(monthly_report)


@staff_member_required
@require_GET
def donor_card_image(request, month_id):
    """One of the month's project photos; they sit in a private media folder."""
    full_path = donor_card.card_image_path(month_or_404(month_id), request.GET.get("path", ""))
    if full_path is None:
        raise Http404
    return FileResponse(open(full_path, "rb"), content_type=mimetypes.guess_type(full_path)[0] or "image/jpeg")


def settings_panel(request, project):
    """Everything the project settings panel lists, each item marked shown or hidden in its saved order."""
    chosen = donor_card.project_settings(project)
    names = chosen["names"]

    def ordered(rows, shown_ids, kind):
        rows = {row.id: row for row in rows}
        order = [i for i in shown_ids if i in rows] + [i for i in rows if i not in shown_ids]
        return [{"id": i, "name": rows[i].name, "shown": i in shown_ids, "display": names.get("%s:%d" % (kind, i), ""),
                 "icon": bool(getattr(rows[i], "icon", None))} for i in order]

    sponsor = project.sponsor_project.sponsor
    in_project = project.project_deliverables.values_list("deliverable_id", flat=True)
    return render(request, "reports/donor_report/partials/project_settings.html", {
        "project": project,
        "start": project.start_month.strftime("%Y-%m"),
        "end": project.end_month.strftime("%Y-%m"),
        "other_deliverables": Deliverable.objects.filter(is_active=True).exclude(id__in=in_project).order_by("name"),
        "slums_url": reverse("reports:donor_slums"),
        "master_url": reverse("reports:donor_master_new", args=["deliverable"]).replace("/deliverable/", "/KIND/"),
        "icon_url": reverse("reports:donor_master_icon", args=["deliverable", 0]).replace("/deliverable/0/", "/KIND/ID/"),
        "sponsor": sponsor,
        "logo": sponsor.logo.url if sponsor and sponsor.logo else "",
        "deliverables": [
            {"row": row, "display": names.get("deliverable:%d" % row.deliverable_id, "")}
            for row in project.project_deliverables.select_related("deliverable").order_by("id")
        ],
        "parameters": ordered(WorkProgressParameter.objects.filter(is_active=True).order_by("name"),
                              chosen["parameters"], "parameter"),
        "indicators": ordered(BeneficiaryIndicator.objects.filter(is_active=True).order_by("id"),
                              chosen["indicators"], "indicator"),
        "locations": [{"id": slum.id, "name": slum.name, "display": names.get("location:%d" % slum.id, "")}
                      for slum in project.project_locations.order_by("id")],
        "wording": [{"key": key, "text": chosen["wording"][key], "default": default}
                    for key, default in donor_card.DEFAULT_WORDING.items()],
        "indicator_slots": donor_card.INDICATOR_SLOTS,
        "can_change": request.user.has_perm(SETTINGS_PERMISSION),
        "can_change_logo": request.user.has_perm(LOGO_PERMISSION),
    })


@staff_member_required
@require_http_methods(["GET", "POST"])
def donor_project_settings(request, project_id):
    """GET: the settings panel. POST JSON: save settings. POST with a `logo` file: replace the donor logo.

    Settings decide what the donor sees, so saving them needs the right to change donor projects; the logo
    belongs to the sponsor, so replacing it needs the right to change sponsors.
    """
    project = get_object_or_404(
        SponsorProjectReportDetails.objects.select_related("sponsor_project__sponsor"), id=project_id)
    if request.method == "GET":
        return settings_panel(request, project)
    if request.FILES.get("logo") is not None:
        if not request.user.has_perm(LOGO_PERMISSION):
            return refused(NO_PERMISSION, status=403)
        sponsor = project.sponsor_project.sponsor
        if sponsor is None:
            return refused(NO_SPONSOR_MESSAGE)
        try:
            donor_card.save_donor_logo(sponsor, request.FILES["logo"])
        except ValidationError as error:
            return refused(" ".join(error.messages))
        return JsonResponse({"logo": sponsor.logo.url})
    if not request.user.has_perm(SETTINGS_PERMISSION):
        return refused(NO_PERMISSION, status=403)
    body = json_body(request)
    if body is None:
        return refused("The page sent something that could not be read.")
    problems = donor_card.save_project_settings(project, body)
    problems.update(donor_setup.update_project(request.user, project, body))
    return JsonResponse({"problems": problems})


def draft_report_id(monthly_report):
    return "%d-draft" % monthly_report.id


@staff_member_required
@require_POST
def donor_check_pdf(request, month_id):
    """Makes the real PDF of the draft; no version is created."""
    monthly_report = month_or_404(month_id)
    card = donor_card.card_data(monthly_report)
    sent = donor_pdf.send_to_pdf_service(
        donor_card.card_html(card, for_pdf=True), draft_report_id(monthly_report), donor_pdf.file_name(card, "DRAFT"))
    if not sent:
        return refused(PDF_DOWN_MESSAGE, status=503)
    return JsonResponse({"url": reverse("reports:donor_draft_pdf", args=[monthly_report.id])})


@staff_member_required
@require_GET
def donor_draft_pdf(request, month_id):
    monthly_report = month_or_404(month_id)
    pdf = donor_pdf.fetch_pdf(draft_report_id(monthly_report))
    if pdf is None:
        raise Http404
    name = donor_pdf.file_name(donor_card.card_data(monthly_report), "DRAFT")
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = 'inline; filename="%s.pdf"' % name
    return response


def version_or_404(month_id, number):
    return get_object_or_404(
        SponsorProjectMonthlyReportVersion.objects.select_related("monthly_report__project_report__sponsor_project"),
        monthly_report_id=month_id, number=number)


@staff_member_required
@require_POST
def donor_finish(request, month_id):
    """Freezes the month's card as its next version and has the PDF made."""
    monthly_report = month_or_404(month_id)
    body = json_body(request)
    if body is None:
        return refused("The page sent something that could not be read.")
    try:
        version = donor_card.finish(monthly_report, request.user, body.get("note") if isinstance(body.get("note"), str) else "",
                                    body.get("fits") is True)
    except donor_card.NotReady as error:
        return JsonResponse({"problems": error.problems}, status=400)
    except donor_card.PdfServiceDown:
        return refused(PDF_DOWN_MESSAGE, status=503)
    return JsonResponse({
        "version": version.number,
        "pdf": reverse("reports:donor_version_pdf", args=[monthly_report.id, version.number]),
    })


@staff_member_required
@require_GET
def donor_version(request, month_id, number):
    """A finished version, shown as its frozen card."""
    return HttpResponse(donor_card.card_html(donor_card.version_card(version_or_404(month_id, number))))


@staff_member_required
@require_GET
def donor_version_pdf(request, month_id, number):
    """Downloads a version's PDF; if the PDF service no longer has it, it is made again from the snapshot."""
    version = version_or_404(month_id, number)
    card = donor_card.version_card(version)
    report_id = donor_card.version_report_id(version.monthly_report, version.number)
    name = donor_pdf.file_name(card, "v%d" % version.number)
    pdf = donor_pdf.fetch_pdf(report_id)
    if pdf is None and donor_pdf.send_to_pdf_service(donor_card.card_html(card, for_pdf=True), report_id, name):
        pdf = donor_pdf.fetch_pdf(report_id)
    if pdf is None:
        return HttpResponse(PDF_DOWN_MESSAGE, status=503, content_type="text/plain; charset=utf-8")
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="%s.pdf"' % name
    return response


@staff_member_required
@require_POST
def donor_version_copy(request, month_id, number):
    """Puts a version's numbers, remarks, captions and layout back into the draft."""
    version = version_or_404(month_id, number)
    donor_card.copy_into_draft(version)
    return redrawn(month_or_404(month_id))


@staff_member_required
@require_GET
def donor_slums(request):
    """Slums of the user's cities whose name contains ?q=, for the slum pickers."""
    return JsonResponse({"slums": donor_setup.search_slums(request.user, request.GET.get("q", ""))})


@staff_member_required
@require_POST
def donor_project_new(request):
    """A new donor project for an existing sponsor project: its period and slums."""
    if not request.user.has_perm("reports.add_sponsorprojectreportdetails"):
        return refused(NO_PERMISSION, status=403)
    project, problems = donor_setup.create_project(request.user, json_body(request))
    if problems:
        return JsonResponse({"problems": problems}, status=400)
    return JsonResponse({"project": project.id, "name": str(project.sponsor_project)})


@staff_member_required
@require_POST
def donor_master_new(request, kind):
    """A new deliverable, work progress parameter or beneficiary indicator (multipart: name, unit, abbrevation, icon)."""
    if kind not in MASTER_PERMISSIONS:
        raise Http404
    if not request.user.has_perm("reports.add_%s" % MASTER_PERMISSIONS[kind]):
        return refused(NO_PERMISSION, status=403)
    row, problems = donor_setup.create_master(kind, request.POST, request.FILES.get("icon"))
    if problems:
        return JsonResponse({"problems": problems}, status=400)
    icon = getattr(row, "icon", None)
    return JsonResponse({"id": row.id, "name": row.name, "icon": icon.url if icon else ""})


@staff_member_required
@require_POST
def donor_master_icon(request, kind, row_id):
    """Replaces the icon of a deliverable or a beneficiary indicator."""
    if kind not in donor_setup.WITH_ICON:
        raise Http404
    if not request.user.has_perm("reports.change_%s" % MASTER_PERMISSIONS[kind]):
        return refused(NO_PERMISSION, status=403)
    row = get_object_or_404(donor_setup.MASTERS[kind], id=row_id)
    upload = request.FILES.get("icon")
    if upload is None:
        return refused("Choose an image first.")
    problems = donor_setup.save_icon(row, upload)
    if problems:
        return refused(problems["icon"])
    return JsonResponse({"icon": row.icon.url})
