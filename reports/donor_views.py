"""Donor report editor: its pages and JSON endpoints, all under /reports/donor-report/ and staff-only."""

import json
import mimetypes
import re

from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.http.request import RawPostDataException
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from reports.models import (
    BeneficiaryIndicator,
    Deliverable,
    SponsorProjectMonthlyReportDetails,
    SponsorProjectMonthlyReportVersion,
    SponsorProjectReportDetails,
    WorkProgressParameter,
)
from reports.services import donor_card, donor_figures, donor_history, donor_pdf, donor_readings, donor_setup, sponsor_cards
from reports.services.monthly_report_service import (
    initialize_beneficiary_values,
    initialize_deliverables,
    initialize_monthly_work_progress,
)

STALE_MESSAGE = "This month was changed by someone else — reload to see it."
STALE_CARD_MESSAGE = "The card changed after this page drew it, so it was not finished. Reload to see it, then finish."
NO_PERMISSION = "You do not have permission to do this."
SETTINGS_PERMISSION = "reports.change_sponsorprojectreportdetails"
LOGO_PERMISSION = "sponsor.change_sponsor"
MASTER_PERMISSIONS = {"deliverable": "deliverable", "parameter": "workprogressparameter",
                      "indicator": "beneficiaryindicator"}
UNREADABLE = "The page sent something that could not be read."
NO_SPONSOR_MESSAGE = "This project has no sponsor to hold a logo."


def fresh_only(response):
    """No stored copy: Back in the browser must not bring up a month as it was before it was saved or finished."""
    response["Cache-Control"] = "private, no-store"
    return response


def month_or_404(month_id):
    return get_object_or_404(
        SponsorProjectMonthlyReportDetails.objects.select_related("project_report__sponsor_project__sponsor"),
        id=month_id)


def json_body(request):
    """The request body as a dict, or None when it is not a JSON object."""
    try:
        body = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RawPostDataException):
        return None
    return storable(body) if isinstance(body, dict) else None


def storable(value):
    """The same JSON value without the characters a database text cannot hold: NUL and halves of a character."""
    if isinstance(value, str):
        return value.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")
    if isinstance(value, dict):
        return {storable(key): storable(item) for key, item in value.items()}
    return [storable(item) for item in value] if isinstance(value, list) else value


def refused(message, status=400):
    return JsonResponse({"message": message}, status=status)


def redrawn(request, monthly_report, **extra):
    """What the editor needs after any change: the new seen mark, the card, its photos and the check box."""
    with donor_history.reading(monthly_report):
        card = donor_card.card_data(monthly_report)
        check = check_box(request, monthly_report, card)
        return JsonResponse(dict(
            extra,
            seen=donor_card.seen_mark(monthly_report),
            drawn=donor_card.drawn_mark(card),
            gaps=donor_figures.gap_words(monthly_report),
            missing=sorted(donor_figures.missing_boxes(monthly_report)),
            may_be_empty=donor_figures.may_be_empty(monthly_report),
            check_html=render_to_string(
                "reports/donor_report/partials/check_box.html", {"check": check}) if check else "",
            state=donor_card.month_state(monthly_report)[1],
            late=donor_readings.late_changes(monthly_report),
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
        "ready": reverse("reports:donor_ready", args=[month_id]),
        "finish": reverse("reports:donor_finish", args=[month_id]),
        "history": reverse("reports:donor_history", args=[month_id]),
        "check": reverse("reports:donor_check", args=[month_id]),
        "seen": reverse("reports:donor_seen", args=[month_id]),
        "readings": reverse("reports:donor_readings", args=[month_id]),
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
    brought = donor_card.carry_forward(monthly_report, request.user)
    with donor_history.reading(monthly_report):
        data = donor_card.editor_data(monthly_report)
        state = donor_card.month_state(monthly_report)[1]
        return fresh_only(render(request, "reports/donor_report/editor.html", {
            "month": monthly_report,
            "card": data["card"],
            "internal_rows": data["internal_rows"],
            "work_slums": donor_card.editor_slums(data["card"]["work"]["locations"], data["card"]["work"]["rows"]),
            "internal_slums": donor_card.editor_slums(data["card"]["work"]["locations"], data["internal_rows"]),
            "photos": data["photos"],
            "state": state,
            "brought": brought,
            "versions": version_rows(monthly_report),
            "can_attach": request.user.has_perm(SETTINGS_PERMISSION),
            "sponsor_sees": sponsor_cards.visible(),
            "check": check_box(request, monthly_report, data["card"]),
            "can_check": donor_figures.can_check(request.user),
            "to_see": donor_readings.to_see(monthly_report),
            "readings_on": donor_figures.enabled(),
            "limits": {"caption": donor_card.CAPTION_LIMIT, "remarks": donor_card.REMARKS_LIMIT,
                       "photos": donor_card.PHOTO_SLOTS, "number": donor_card.NUMBER_LIMIT},
            "page_data": {
                "seen": data["seen"],
                "drawn": donor_card.drawn_mark(donor_card.card_data(monthly_report)),
                "state": state,
                "month": data["card"]["month"],
                "card_html": donor_card.card_html(data["card"]),
                "photos": data["photos"],
                "layout": data["card"]["layout"],
                "urls": editor_urls(monthly_report),
                "may_be_empty": donor_figures.may_be_empty(monthly_report),
                "readings_shown": donor_readings.READINGS_SHOWN,
                "late": donor_readings.late_changes(monthly_report),
                "photo_slots": donor_card.PHOTO_SLOTS,
                "page_sizes": donor_card.PAGE_SIZES,
                "limits": {"number": donor_card.NUMBER_LIMIT, "caption": donor_card.CAPTION_LIMIT,
                           "remarks": donor_card.REMARKS_LIMIT, "lines": donor_card.REMARKS_LINES},
                "a4": [donor_card.A4_WIDTH, donor_card.A4_HEIGHT],
            },
        }))


def version_rows(monthly_report):
    """The Versions box: every finished version, whether its PDF is made, and which one the sponsor has."""
    without_pdf = donor_card.versions_without_pdf(monthly_report)
    attached = sponsor_cards.attached(monthly_report)
    return [
        {
            "number": version.number,
            "when": timezone.localtime(version.created_at).strftime("%d %b %Y"),
            "by": version.created_by.get_username(),
            "note": version.note,
            "has_pdf": version.number not in without_pdf,
            "attached": attached is not None and attached.version_id == version.id,
            "view": reverse("reports:donor_version", args=[monthly_report.id, version.number]),
            "pdf": reverse("reports:donor_version_pdf", args=[monthly_report.id, version.number]),
            "copy": reverse("reports:donor_version_copy", args=[monthly_report.id, version.number]),
            "attach": reverse("reports:donor_version_attach", args=[monthly_report.id, version.number]),
        }
        for version in monthly_report.versions.select_related("created_by")
    ]


def check_box(request, monthly_report, card):
    """The data team's check, or None while the figures from the records are switched off or not there yet."""
    rows = donor_figures.check_rows(monthly_report, card)
    if not rows:
        return None
    return {"rows": rows, "left": sum(1 for row in rows if not row["checked"] and not row["nothing"]),
            "to_decide": sum(1 for row in rows if row["to_decide"]),
            "missing": sum(row["missing"] for row in rows),
            "partly": sum(1 for row in rows if row["gaps"] and not row["checked"]),
            "can_check": donor_figures.can_check(request.user)}


@staff_member_required
@require_POST
def donor_save(request, month_id):
    monthly_report = month_or_404(month_id)
    body = json_body(request)
    if body is None:
        return refused(UNREADABLE)
    try:
        problems = donor_card.save_draft(monthly_report, body, body.get("seen"), request.user)
    except donor_card.StaleDraft:
        return refused(STALE_MESSAGE, status=409)
    return redrawn(request, monthly_report, problems=problems)


@staff_member_required
@require_POST
def donor_photo_add(request, month_id):
    monthly_report = month_or_404(month_id)
    upload = request.FILES.get("photo")
    if upload is None:
        return refused("Choose a photo first.")
    try:
        donor_card.add_photo(monthly_report, upload, request.user, request.POST.get("seen", ""))
    except ValidationError as error:
        return refused(" ".join(error.messages))
    except donor_card.StaleDraft:
        return refused(STALE_MESSAGE, status=409)
    return redrawn(request, monthly_report)


@staff_member_required
@require_POST
def donor_photo_remove(request, month_id, photo_id):
    monthly_report = month_or_404(month_id)
    body = json_body(request)
    if body is None:
        return refused(UNREADABLE)
    try:
        if not donor_card.remove_photo(monthly_report, photo_id, request.user, body.get("seen", "")):
            raise Http404
    except donor_card.StaleDraft:
        return refused(STALE_MESSAGE, status=409)
    return redrawn(request, monthly_report)


@staff_member_required
@require_GET
def donor_card_image(request, month_id):
    """One of the month's project photos; they sit in a private media folder."""
    full_path = donor_card.card_image_path(month_or_404(month_id), request.GET.get("path", ""))
    if full_path is None:
        raise Http404
    response = FileResponse(open(full_path, "rb"), content_type=mimetypes.guess_type(full_path)[0] or "image/jpeg")
    # A photo never changes under its name, so the browser of the person who is signed in may keep it for a day.
    response["Cache-Control"] = "private, max-age=86400"
    return response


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
            with transaction.atomic():
                donor_card.save_donor_logo(sponsor, request.FILES["logo"])
                donor_history.log(project, "setting", request.user, label="Donor logo", after="Replaced")
        except ValidationError as error:
            return refused(" ".join(error.messages))
        return JsonResponse({"logo": sponsor.logo.url})
    if not request.user.has_perm(SETTINGS_PERMISSION):
        return refused(NO_PERMISSION, status=403)
    body = json_body(request)
    if body is None:
        return refused(UNREADABLE)
    problems = donor_card.save_project_settings(project, body, request.user)
    problems.update(donor_setup.update_project(request.user, project, body))
    return JsonResponse({"problems": problems})


def draft_report_id(monthly_report):
    return "%d-draft" % monthly_report.id


@staff_member_required
@require_POST
def donor_check_pdf(request, month_id):
    """Makes the real PDF of the draft, on the page size the editor measured; no version is created."""
    monthly_report = month_or_404(month_id)
    page = donor_card.page_percent((json_body(request) or {}).get("page"))
    if page is None:
        return refused(donor_card.PAGE_PROBLEM + " Shorten the remarks, or show fewer rows, cards or photos.")
    card = donor_card.card_data(monthly_report)
    answer = donor_pdf.make_pdf(
        donor_card.card_html(card, for_pdf=True, page=page),
        draft_report_id(monthly_report), donor_pdf.file_name(card, "DRAFT"))
    donor_history.log_month(monthly_report, "pdf", request.user, label="PDF of the draft",
                            after="Made" if answer == donor_pdf.OK else donor_pdf.MESSAGES[answer])
    if answer != donor_pdf.OK:
        return refused("%s Nothing was changed." % donor_pdf.MESSAGES[answer], status=503)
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
@require_GET
def donor_ready(request, month_id):
    """What is left before the month can be finished; the finish box shows it as soon as it opens."""
    monthly_report = month_or_404(month_id)
    return fresh_only(JsonResponse({"problems": donor_card.finish_problems(monthly_report),
                                    "warnings": donor_card.finish_warnings(monthly_report)}))


@staff_member_required
@require_POST
def donor_finish(request, month_id):
    """Freezes the month's card as its next version, then has its PDF made.

    The month is finished once the version is stored. A PDF service that is down is said in the answer, and the
    PDF is made later from the Versions box."""
    monthly_report = month_or_404(month_id)
    body = json_body(request)
    if body is None:
        return refused(UNREADABLE)
    note = body.get("note") if isinstance(body.get("note"), str) else ""
    attach = body.get("attach") is True
    if attach and not request.user.has_perm(SETTINGS_PERMISSION):
        return refused(NO_PERMISSION, status=403)
    try:
        version = donor_card.finish(monthly_report, request.user, note, body.get("page"), body.get("drawn") or "")
    except donor_card.StaleDraft:
        return refused(STALE_CARD_MESSAGE, status=409)
    except donor_card.NotReady as error:
        return JsonResponse({"problems": error.problems}, status=400)
    if attach:
        sponsor_cards.attach(version, request.user)
    made = donor_card.make_version_pdf(version, request.user)
    return JsonResponse({
        "version": version.number,
        "message": "%s is finished as version %d." % (donor_card.month_label(monthly_report.month), version.number),
        "state": donor_card.month_state(monthly_report)[1],
        "pdf": reverse("reports:donor_version_pdf", args=[monthly_report.id, version.number]),
        "pdf_problem": "" if made == donor_pdf.OK else donor_pdf.MESSAGES[made],
    })


@staff_member_required
@require_GET
def donor_history_lines(request, month_id):
    """The History box: who changed what on this month and in its project's settings."""
    most = request.GET.get("most", "")
    rows, older = donor_history.history(
        month_or_404(month_id), numbers_only=request.GET.get("show") == "numbers",
        most=int(most) if re.fullmatch("[0-9]{1,5}", most) else donor_history.SHOWN_ROWS)
    return fresh_only(JsonResponse({"rows": rows, "older": older}))


@staff_member_required
@require_GET
def donor_readings_lines(request, month_id):
    """The "From the records" box: what each reading of the records said for this month."""
    most = request.GET.get("most", "")
    shown, older = donor_readings.readings(
        month_or_404(month_id), most=int(most) if re.fullmatch("[0-9]{1,5}", most) else donor_readings.READINGS_SHOWN)
    html = render_to_string("reports/donor_report/partials/readings.html", {"readings": shown})
    return fresh_only(JsonResponse({"html": html, "older": older}))


@staff_member_required
@require_POST
def donor_check(request, month_id):
    """The data team ticks one line, or puts the records' numbers of a line on the card.

    JSON: {"line", "do": "tick" | "use", "reason", "seen"}."""
    monthly_report = month_or_404(month_id)
    body = json_body(request)
    if body is None:
        return refused(UNREADABLE)
    line = body.get("line") if isinstance(body.get("line"), str) else ""
    names = dict(donor_figures.shown_lines(donor_card.card_data(monthly_report)))
    if not donor_figures.enabled() or line not in names:
        return refused(donor_figures.NO_LINE)
    if not donor_figures.can_check(request.user):
        return refused(donor_figures.NOT_A_CHECKER, status=403)
    if body.get("seen") != donor_card.seen_mark(monthly_report):
        return refused(STALE_MESSAGE, status=409)
    values = donor_figures.records_values(monthly_report, line) if body.get("do") == "use" else {}
    try:
        if body.get("do") == "use":
            donor_card.save_draft(monthly_report, {"values": values},
                                  body.get("seen"), request.user, source="records")
        else:
            reason = body.get("reason") if isinstance(body.get("reason"), str) else ""
            donor_figures.tick(monthly_report, line, names[line], request.user, reason, body.get("seen"))
    except donor_card.StaleDraft:
        return refused(STALE_MESSAGE, status=409)
    except donor_figures.NotChecked as error:
        return refused(str(error))
    return redrawn(request, month_or_404(month_id), values=values)


@staff_member_required
@require_POST
def donor_seen(request, month_id):
    """The data team has seen a highlighted change. JSON: {"field": a box, or "" for every change of the month}.

    Only a history line is written: a finished month stays finished."""
    monthly_report = month_or_404(month_id)
    if not donor_figures.enabled():
        return refused(donor_readings.OFF)
    body = json_body(request)
    field = body.get("field") if isinstance(body, dict) else None
    upto = body.get("upto") if isinstance(body, dict) else None
    on_card = {key for boxes in donor_figures.fields_of(monthly_report).values() for key in boxes}
    if not isinstance(field, str) or (field and field not in on_card):
        return refused(donor_figures.NO_LINE)
    try:
        donor_readings.mark_seen(monthly_report, request.user, field, upto if isinstance(upto, int) else None)
    except donor_figures.NotChecked as error:
        return refused(str(error), status=403)
    monthly_report = month_or_404(month_id)
    late = donor_readings.late_changes(monthly_report)
    return JsonResponse({"late": late, "to_see": len(late), "state": donor_card.month_state(monthly_report)[1]})


@staff_member_required
@require_POST
def donor_version_attach(request, month_id, number):
    """Attaches a finished version to the sponsor, or takes the attached card off: JSON {"on": true | false}."""
    version = version_or_404(month_id, number)
    if not request.user.has_perm(SETTINGS_PERMISSION):
        return refused(NO_PERMISSION, status=403)
    body = json_body(request)
    if body is None or not isinstance(body.get("on"), bool):
        return refused(UNREADABLE)
    if body["on"]:
        if sponsor_cards.attach(version, request.user) is None:
            return refused("This project has no sponsor to attach the card to.")
    else:
        sponsor_cards.detach(version, request.user)
    return JsonResponse({"attached": body["on"]})


@staff_member_required
@require_GET
def donor_sponsor_preview(request, project_id):
    """What this project's sponsor sees, or will see once the cards are switched on for sponsors."""
    project = get_object_or_404(
        SponsorProjectReportDetails.objects.select_related("sponsor_project__sponsor"), id=project_id)
    sponsor = project.sponsor_project.sponsor
    return fresh_only(render(request, "reports/donor_report/sponsor_cards.html", {
        "cards": [
            {"month": card.monthly_report.month, "project": card.monthly_report.project_report.sponsor_project.name,
             "view": reverse("reports:donor_version", args=[card.monthly_report_id, card.version.number]),
             "pdf": reverse("reports:donor_version_pdf", args=[card.monthly_report_id, card.version.number])}
            for card in (sponsor_cards.cards_of(sponsor) if sponsor else [])],
        "sponsor": sponsor,
        "preview": True,
        "visible": sponsor_cards.visible(),
    }))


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
    name = donor_pdf.file_name(card, "v%d" % version.number)
    pdf = donor_card.version_pdf(version, request.user)
    if pdf is None:
        return HttpResponse("The PDF could not be made. The PDF service did not answer or refused the card; "
                            "app.log on the server says which.", status=503, content_type="text/plain; charset=utf-8")
    donor_history.log_month(version.monthly_report, "pdf", request.user, version=version.number,
                            label="PDF of version %d downloaded" % version.number, after="Made")
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="%s.pdf"' % name
    return response


@staff_member_required
@require_POST
def donor_version_copy(request, month_id, number):
    """Puts a version's numbers, remarks, captions and layout back into the draft."""
    version = version_or_404(month_id, number)
    problems = donor_card.copy_into_draft(version, request.user)
    return redrawn(request, month_or_404(month_id), problems=problems)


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
    row, problems = donor_setup.create_master(kind, request.POST, request.FILES.get("icon"), request.user)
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
    with transaction.atomic():
        problems = donor_setup.save_icon(row, upload)
        if problems:
            return refused(problems["icon"])
        donor_history.log(None, "setting", request.user, label="Icon · %s (every project)" % row.name, after="Replaced")
    return JsonResponse({"icon": row.icon.url})
