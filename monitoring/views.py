"""The Monitoring pages: households to monitor in a billing cycle, by city, slum and household. Internal only."""

import logging
import re

from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from master.models import City, Slum
from monitoring import cycles
from monitoring.models import Entry
from monitoring.permissions import city_ids, data_only, in_group, is_data, view_required
from monitoring.services import book, build, pull, summary
from notification.services import routine
from utils.asked import as_id, plain_text

logger = logging.getLogger(__name__)
PHASES = ("p1", "p2", "p3")
CHALLANS = ("not_checked", "checked", "no_challan", "sent_back")
CHALLAN_CHOICES = (("", "Any"), ("not_checked", "Not checked"), ("checked", "Checked"), ("no_challan", "No challan"),
                   ("sent_back", "Sent back"))
SHOWS = ("both", "todo", "done")
HOUSE_URL = re.compile(r"^[^/]+$")


def read_filters(request):
    """The page's filters from the address, with every value checked."""
    floor, today = build.floor_day(), timezone.localdate()
    try:
        day = cycles.parse(request.GET.get("cycle", ""))
    except ValueError:
        day = None
    cycle = cycles.cycle_of(day) if day else cycles.review_cycle(today, floor)
    if cycle.start < cycles.cycle_of(floor).start or cycle.start > cycles.cycle_of(today).start:
        cycle = cycles.review_cycle(today, floor)
    city, slum = request.GET.get("city", ""), request.GET.get("slum", "")
    phase = request.GET.get("phase", "")
    if as_id(slum) and not as_id(city):
        city = str(Entry.objects.filter(slum_id=as_id(slum)).values_list("city_id", flat=True).first() or "")
    return {
        "cycle": cycle, "city": as_id(city), "slum": as_id(slum),
        "phase": phase if phase in PHASES else "", "show": request.GET.get("show") if request.GET.get("show") in SHOWS else "both",
        "carried": request.GET.get("carried") == "1", "flagged": request.GET.get("flagged") == "1",
        "number": plain_text(request.GET.get("q"))[:20],
        "challan": request.GET.get("challan", "") if request.GET.get("challan", "") in CHALLANS else "",
    }


def allowed_cities(user, wanted):
    """Ids the user may read: all they cover, or the one asked for (404 when it is outside their cities)."""
    covered = city_ids(user)
    if wanted is None:
        return covered
    if covered is not None and wanted not in covered:
        raise Http404("City outside the user's cities")
    return {wanted}


def listed(user, found, show_all=True, narrow=True):
    """Households of the viewed cycle in the user's cities, narrowed by the filters (not by Show: the counts need both
    kinds). show_all False reads only the phases still to monitor."""
    ids = allowed_cities(user, found["city"])
    entries = summary.entries_for(found["cycle"], build.floor_day(), ids, show_all)
    houses = summary.households(entries, found["cycle"], timezone.localdate())
    if narrow:
        houses = summary.narrowed(houses, found["slum"], found["phase"], found["carried"], found["flagged"], found["number"],
                                  found["challan"])
    if in_group(user, "Data"):
        for house in houses:
            if not HOUSE_URL.match(house["number"]):
                continue
            page = reverse("verification:household", args=[house["slum_id"], house["number"]])
            if house["unchecked"]:
                house["challan_url"] = page
            if any(row["state"] == "waiting" for row in house["phases"]):
                house["visit_url"] = page + "#papers"
    return houses, ids


def mails_text(first, second):
    """'Tue 22 and Wed 23 Dec' (both months when they differ)."""
    if first.month == second.month:
        return "{} and {}".format(first.strftime("%a %-d"), second.strftime("%a %-d %b"))
    return "{} and {}".format(first.strftime("%a %-d %b"), second.strftime("%a %-d %b"))


def cycle_facts(cycle):
    off = build.holidays()
    first, second, update = cycles.mail_days(cycle, off)
    return {"start": cycle.start.isoformat(), "end": cycle.end.isoformat(), "label": cycles.label(cycle), "short": cycles.label(cycle).rsplit(" ", 1)[0] if cycle.start.year == cycle.end.year else cycles.label(cycle),
            "start_text": cycle.start.strftime("%-d %b"), "end_text": cycle.end.strftime("%-d %b"),
            "closing": cycles.closing_day(cycle).strftime("%a %-d %b"), "first": first.strftime("%a %-d %b"),
            "second": second.strftime("%a %-d %b"), "update": update.strftime("%a %-d %b"),
            "mails_text": mails_text(first, second)}


def built_text(user):
    moment = build.built_on(city_ids(user))
    return timezone.localtime(moment).strftime("%-d %b %H:%M") if moment else ""


@view_required
def index(request):
    found = read_filters(request)
    if found["city"]:
        allowed_cities(request.user, found["city"])
    cities = City.objects.filter(id__in=Entry.objects.values("city_id")).select_related("name")
    covered = city_ids(request.user)
    if covered is not None:
        cities = cities.filter(id__in=covered)
    today = timezone.localdate()
    running = cycles.cycle_of(today)
    slums = Slum.objects.filter(id__in=Entry.objects.filter(city_id=found["city"]).values("slum_id")).order_by("name") if found["city"] else []
    config = {"summary": reverse("monitoring:summary_json"), "city": reverse("monitoring:city_json", args=[0]),
              "refresh": reverse("monitoring:refresh_json", args=[0]), "sync": reverse("monitoring:sync_json", args=[0]),
              "sync_status": reverse("monitoring:sync_status_json", args=[0]),
              "export": reverse("monitoring:export"),
              "query": request.GET.urlencode(),
              "narrowed": bool(found["slum"] or found["phase"] or found["carried"] or found["flagged"] or found["number"] or found["challan"]),
              "unassigned": reverse("monitoring:unassigned_json") if covered is None else ""}
    context = {
        "cycle": cycle_facts(found["cycle"]), "found": found, "config": config, "slums": slums,
        "cycles": [{"start": cycle.start.isoformat(), "label": cycles.label(cycle) + (" (running)" if cycle == running else "")}
                   for cycle in cycles.cycles_from(build.floor_day(), today)],
        "cities": [{"id": city.id, "name": str(city)} for city in cities], "built": built_text(request.user), "synced": pull.synced_text(), "synced_short": pull.synced_short(),
        "can_refresh": True, "can_sync": bool(found["city"]) or bool(covered is None or covered), "all_cities": covered is None, "no_cities": covered is not None and not covered,
        "challan_choices": CHALLAN_CHOICES, "is_data": covered is None,
    }
    context["mails_note"] = routine.words("Team leaders get the list by mail on {first} and {second}.".format(**context["cycle"]),
                                          "Scheduled mails are off. Team leaders see the list of their cities on this page.")
    return render(request, "monitoring/index.html", context)


@view_required
def summary_json(request):
    found = read_filters(request)
    houses, ids = listed(request.user, found)
    return JsonResponse({"cycle": cycle_facts(found["cycle"]), "built": built_text(request.user),
                         "cities": summary.by_city(houses)})


@view_required
def city_json(request, city_id):
    found = dict(read_filters(request), city=int(city_id))
    houses, ids = listed(request.user, found)
    slums = summary.by_slum(houses, found["show"])
    changed = [house for house in summary.shown(houses, found["show"]) if house["changed"] and house["combo"]]
    return JsonResponse({"slums": slums, "changed": changed})


@view_required
def export(request):
    found = read_filters(request)
    whole = request.GET.get("scope") == "view"
    houses, ids = listed(request.user, found, show_all=whole, narrow=whole)
    if whole:
        houses = summary.shown(houses, found["show"])
    city = City.objects.filter(id=found["city"]).select_related("name").first() if found["city"] else None
    name = str(city) if city else "all cities"
    lacking = summary.unassigned(ids) if is_data(request.user) else None
    file_name, content, mime = book.workbook(name, found["cycle"], houses, unassigned=lacking, everything=whole)
    response = HttpResponse(content, content_type=mime)
    response["Content-Disposition"] = 'attachment; filename="{}"'.format(file_name)
    response["Cache-Control"] = "private, no-store"
    return response


@require_POST
@view_required
def refresh_json(request, city_id):
    ids = allowed_cities(request.user, int(city_id))
    city = City.objects.filter(id__in=ids).select_related("name").first()
    if city is None:
        raise Http404("No such city")
    totals = build.refresh_city(city)
    return JsonResponse({"built": built_text(request.user), "rows": sum(totals.values())})


def city_of(user, city_id):
    ids = allowed_cities(user, int(city_id))
    city = City.objects.filter(id__in=ids).select_related("name").first()
    if city is None:
        raise Http404("No such city")
    return city


def sync_scope(user, city_id):
    """(city, cities) for a sync route: one city, or (None, every city the user covers) for id 0, All cities."""
    if int(city_id):
        city = city_of(user, city_id)
        return city, [city]
    covered = city_ids(user)
    found = City.objects.select_related("name").order_by("name__city_name")
    if covered is not None:
        found = found.filter(id__in=covered)
    return None, list(found)


@require_POST
@view_required
def sync_json(request, city_id):
    """Queue a read of the new Monitoring Form visits and Toilet construction entries from AVNI for the city (id 0:
    all the user's cities); the queue runner does the work."""
    city, cities = sync_scope(request.user, city_id)
    if not cities:
        return JsonResponse({"error": "No cities are assigned to you yet. Ask the data team."}, status=404)
    try:
        pull.request_sync(city, request.user, cities=cities)
    except pull.Refused as refused:
        return JsonResponse({"error": str(refused)}, status=refused.status)
    return JsonResponse(pull.status_of(city), status=202)


@view_required
def sync_status_json(request, city_id):
    city, cities = sync_scope(request.user, city_id)
    return JsonResponse(pull.status_of(city))


@view_required
@data_only
def unassigned_json(request):
    """Cities on the list with no team leader, for the data team, with the houses to monitor in each."""
    found = summary.unassigned(allowed_cities(request.user, read_filters(request)["city"]))
    return JsonResponse({"cities": [{"city": row["city"], "houses": row["houses"]} for row in found]})
