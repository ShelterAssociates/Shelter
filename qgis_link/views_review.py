"""The data team's tabs: houses against households, slum verdicts, problem reports and change requests. Own cities only."""

import datetime
from urllib.parse import urlencode

from django.contrib import messages
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from master.models import Slum
from qgis_link import access, changes, gaps, reports, workbook
from qgis_link.forms import ReportAnswerForm, RequestAnswerForm, VerdictForm
from qgis_link.models import ChangeRequest, ProblemReport, SlumVerdict
from qgis_link.views_base import (back, button_of, chosen_city, city_choices, first_error, grouped, guarded, in_cities, page_of, whole,
                                  with_places)
from qgis_link.views_usage import attachment

GAPS = ("surveyed_not_on_map", "on_map_not_surveyed", "number_used_twice")
LISTS = (
    ("surveyed_not_on_map", "Surveyed, not on the map", "Draw these houses in QGIS."),
    ("on_map_not_surveyed", "On the map, not surveyed", "Survey these houses, or take them off the map if they are gone."),
    ("number_used_twice", "Number used twice", "Two shapes carry the same house number."),
    ("on_shop_layer", "On the shop layer", "Counted as on the map. Nothing to do."),
)
ANSWERED_DAYS = 30
ANSWERED_SHOWN = 100


def own_cities(request):
    return city_choices(access.cities_for(request.user))


def slums_of(city):
    return Slum.objects.filter(electoral_ward__administrative_ward__city=city["id"]).order_by("name")


def sheet_link(slum_id, house_no):
    """The household's place on the mastersheet page."""
    return reverse("sheet_page") + "?" + urlencode([("slum", slum_id), ("houses", house_no)])


def slums_with_gaps(city):
    """[{"id", "name", counts}] of the slums where houses and households differ, biggest first."""
    counts = gaps.city_gaps(city)
    names = dict(slums_of({"id": city.pk}).values_list("id", "name"))
    rows = [dict(found, id=pk, name=names.get(pk, "")) for pk, found in counts.items() if any(found.get(key) for key in GAPS)]
    return sorted(rows, key=lambda row: tuple(-(row.get(key) or 0) for key in GAPS) + (row["name"],))


def houses_tab(request):
    cities = own_cities(request)
    city = chosen_city(request, cities)
    found = {"cities": cities, "city": city, "rows": [], "totals": [], "opened": None}
    if city is None:
        return found
    rows = slums_with_gaps(access.city_for(request.user, city["id"]))
    found["rows"] = rows
    found["totals"] = [{"title": title, "number": grouped(sum(row.get(key) or 0 for row in rows))} for key, title, todo in LISTS[:3]]
    wanted = whole(request.GET.get("slum"))
    if wanted:
        slum = access.slum_for(request.user, wanted)
        numbers = gaps.house_gaps(slum)
        found["opened"] = {"id": slum.pk, "name": slum.name, "lists": [
            {"key": key, "title": title, "todo": todo, "numbers": numbers.get(key) or []} for key, title, todo in LISTS]}
    return found


@require_GET
@guarded("review")
def houses_excel(request, city_id):
    """House numbers only: no name, phone or answer is read for this file."""
    city = access.city_for(request.user, whole(city_id))
    return attachment(*workbook.house_gaps_workbook(city, workbook.city_rows(city)))


def verdicts_tab(request):
    cities = own_cities(request)
    city = chosen_city(request, cities)
    query, verdict = request.GET.get("q", "").replace("\x00", "").strip()[:80], request.GET.get("verdict", "")
    found = {"cities": cities, "city": city, "query": query, "verdict": verdict, "verdicts": SlumVerdict.VERDICTS, "rows": [], "page": None}
    if city is None:
        return found
    slums = slums_of(city)
    if query:
        slums = slums.filter(name__icontains=query)
    if verdict in dict(SlumVerdict.VERDICTS):
        given = SlumVerdict.objects.filter(slum__in=slums.order_by().values("pk"))
        if verdict == "not_reviewed":
            slums = slums.exclude(pk__in=given.exclude(verdict="not_reviewed").values("slum"))
        else:
            slums = slums.filter(pk__in=given.filter(verdict=verdict).values("slum"))
    page = page_of(request, slums.values_list("id", "name", "shelter_slum_code"))
    shown = list(page)
    kept = {row.slum_id: row for row in SlumVerdict.objects.filter(slum__in=[pk for pk, name, code in shown]).select_related("set_by")}
    found["page"] = page
    found["rows"] = [{"id": pk, "name": name, "code": code or "", "kept": kept.get(pk),
                      "verdict": kept[pk].verdict if pk in kept else "not_reviewed"} for pk, name, code in shown]
    return found


@guarded("review")
@button_of("verdicts")
def verdict_save(request, slum_id):
    slum = access.slum_for(request.user, whole(slum_id))
    form = VerdictForm(request.POST)
    if form.is_valid():
        SlumVerdict.objects.update_or_create(slum=slum, defaults={
            "verdict": form.cleaned_data["verdict"], "note": form.cleaned_data["note"], "set_by": request.user, "set_on": timezone.now()})
        messages.success(request, "The verdict on {} is saved.".format(slum.name))
    else:
        messages.error(request, first_error(form))
    return back("verdicts", "slum-{}".format(slum.pk), city=slum.electoral_ward.administrative_ward.city_id,
                page=whole(request.POST.get("page")), q=request.POST.get("q", "")[:80], verdict=request.POST.get("shown", "")[:20])


def shown_requests(page):
    return [{"row": row, "sheet": sheet_link(row.slum_id, row.house_no)} for row in page]


def reports_tab(request):
    """What waits, oldest first and page by page, then the newest of what was answered in the last 30 days."""
    cities = own_cities(request)
    city = chosen_city(request, cities, first=False)
    ids = [city["id"]] if city else [row["id"] for row in cities]
    since = timezone.now() - datetime.timedelta(days=ANSWERED_DAYS)
    asked = with_places(in_cities(ChangeRequest.objects.all(), ids))
    sent = with_places(in_cities(ProblemReport.objects.select_related("sent_by"), ids))
    oldest_first = ("city_title", "sent_on", "pk")
    requests = page_of(request, asked.filter(state__in=("waiting", "data_changed")).order_by(*oldest_first), name="requests")
    accepted = page_of(request, asked.filter(state="accepted").order_by(*oldest_first), name="accepted")
    waiting = page_of(request, sent.filter(status="open").order_by(*oldest_first), name="reports")
    closed = asked.filter(state__in=("done", "refused", "withdrawn"), answered_on__gte=since)
    return {
        "cities": cities, "city": city, "answered_days": ANSWERED_DAYS, "answered_shown": ANSWERED_SHOWN,
        "requests": shown_requests(requests), "requests_page": requests,
        "accepted": shown_requests(accepted), "accepted_page": accepted,
        "waiting": [{"row": row, "sheet": sheet_link(row.slum_id, row.house_number) if row.house_number else ""} for row in waiting],
        "waiting_page": waiting,
        "closed_requests": closed.order_by("-answered_on", "-pk")[:ANSWERED_SHOWN],
        "closed_reports": sent.exclude(status="open").filter(answered_on__gte=since).order_by("-answered_on", "-pk")[:ANSWERED_SHOWN],
    }


def back_to(request, anchor):
    """The same city, page and list the answer was given in."""
    return back("reports", anchor, city=whole(request.POST.get("city")), requests=whole(request.POST.get("requests")),
                reports=whole(request.POST.get("reports")))


def own_row(request, model, pk):
    """A report or request of the reviewer's own cities, with a 403 for any other city's."""
    row = get_object_or_404(model.objects.all(), pk=pk)
    access.slum_for(request.user, row.slum_id)
    return row


@guarded("review")
@button_of("reports")
def report_answer(request, pk):
    report = own_row(request, ProblemReport, pk)
    form = ReportAnswerForm(request.POST)
    if not form.is_valid():
        messages.error(request, first_error(form))
    elif report.status != "open":
        messages.error(request, "Someone else has already answered this report.")
    else:
        try:
            reports.answer(report, request.user, form.cleaned_data["status"], form.cleaned_data["answer"], timezone.now())
        except ValueError as problem:
            messages.error(request, str(problem))
        else:
            messages.success(request, "The answer is saved. The person who reported it sees it in QGIS.")
    return back_to(request, "ql-reports")


@guarded("review")
@button_of("reports")
def request_answer(request, pk):
    asked = own_row(request, ChangeRequest, pk)
    form = RequestAnswerForm(request.POST)
    if not form.is_valid():
        messages.error(request, first_error(form))
    elif asked.state not in ("waiting", "data_changed") and (asked.state, form.cleaned_data["state"]) != ("accepted", "refused"):
        messages.error(request, "This request is already answered or withdrawn.")
    else:
        try:
            changes.answer(asked, request.user, form.cleaned_data["state"], form.cleaned_data["note"], timezone.now())
        except ValueError as problem:
            messages.error(request, str(problem))
        else:
            messages.success(request, "Accepted. Correct it in AVNI now; the request closes by itself after the sync."
                             if form.cleaned_data["state"] == "accepted" else "Refused. The person who asked sees your note in QGIS.")
    return back_to(request, "ql-requests")
