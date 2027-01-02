"""The Usage tab, one person's page, and the Excel file with the same lines."""

import datetime

from django.contrib.auth.models import User
from django.db.models import Count
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from master.models import City
from qgis_link import access, activity, usage, workbook
from qgis_link.models import ChangeRequest
from qgis_link.views_base import (can_see_changes, city_choices, counted, grouped, guarded, page_of, plugin_people, tab_url, tabs_for, whole,
                                  with_places)

PERIODS = ((0, "Today"), (6, "7 days"), (29, "30 days"), (89, "90 days"))
STARTING_DAYS = 29
YEARS = (2000, 2100)
REQUESTS_SHOWN, SIGN_INS_SHOWN = 50, 20


def day_from(text):
    """A day from the address, or None. A half-typed year (0002) can't be turned into a moment and counts as no day."""
    try:
        day = datetime.datetime.strptime(text or "", "%Y-%m-%d").date()
    except ValueError:
        return None
    return day if YEARS[0] <= day.year < YEARS[1] else None


def known(rows, pk):
    """The record number when there is such a record, else None: the page then says "All", and shows all."""
    return pk if pk and rows.filter(pk=pk).exists() else None


def filters_from(request, user_id=None):
    """usage.Filters from the address. What can't be read is left out; the last 30 days when no day is given."""
    today = timezone.localdate()
    end = day_from(request.GET.get("end")) or today
    start = day_from(request.GET.get("start")) or end - datetime.timedelta(days=STARTING_DAYS)
    if start > end:
        start, end = end, start
    kind = request.GET.get("kind", "")
    return usage.Filters(start=start, end=end, city_id=known(City.objects, whole(request.GET.get("city"))),
                         user_id=user_id or known(User.objects, whole(request.GET.get("person"))), kind=kind if kind in activity.TITLES else "")


def periods(request, found):
    """Links to the usual spans, with the other filters kept."""
    today, links = timezone.localdate(), []
    for days, title in PERIODS:
        start = today - datetime.timedelta(days=days)
        kept = request.GET.copy()
        kept.pop("page", None)
        kept["start"], kept["end"] = start.isoformat(), today.isoformat()
        links.append({"title": title, "query": kept.urlencode(), "current": (found.start, found.end) == (start, today)})
    return links


def shown_lines(page):
    """A page of Activity as the table shows it."""
    rows, names = [], usage.usernames()
    for line in page:
        rows.append({
            "when": line.happened_on, "day_only": line.source == "plugin", "user_id": line.user_id, "username": line.username, "laptop": line.laptop_name,
            "city": line.city.name.city_name if line.city_id else "", "text": usage.sentence(line, names), "refused": line.kind == "refused",
        })
    return rows


def lead(figures):
    """The first sentence of the page."""
    if not figures["active_30"]:
        return "Nobody has used the plugin in the last 30 days."
    return "{} used the plugin in the last 30 days, {} in the last 7 days and {} today.".format(
        counted(figures["active_30"], "person", "people"), grouped(figures["active_7"]), grouped(figures["active_today"]))


def may_open_city(user, city_id):
    return not city_id or access.can_manage(user) or access.cities_for(user).filter(pk=city_id).exists()


def changes_url(user, found, **more):
    """The Changes tab with the same city and person, or "" for those who may not open it."""
    if not can_see_changes(user) or not may_open_city(user, found.city_id):
        return ""
    return tab_url("changes", city=found.city_id, person=found.user_id, **more)


def attention(figures, user, found):
    """What someone should look at, biggest worry first. Only what is not zero. Each link opens the rows that were counted."""
    manages = access.can_manage(user)
    days = {"start": found.start.isoformat(), "end": found.end.isoformat()}
    everything = access.can_review(user) and not found.city_id and not found.user_id
    rows = (
        (figures["laptops_waiting"], "laptop waits", "laptops wait", "for approval", tab_url("people") if manages else ""),
        (figures["changes_waiting"], "change request waits", "change requests wait", "for an answer",
         tab_url("reports") if everything else changes_url(user, found, state="unanswered")),
        (figures["refused_sign_ins"], "sign-in was", "sign-ins were", "refused",
         tab_url("usage", kind="refused", person=found.user_id, **days)),
        (figures["personal_downloads"], "download held", "downloads held", "personal details",
         tab_url("downloads", personal=1, city=found.city_id, person=found.user_id, **days) if manages else ""),
        (figures["latest_failed"], "sync from the field", "syncs from the field", "failed", tab_url("latest") if manages else ""),
    )
    return [{"number": grouped(number), "text": "{} {}".format(one if number == 1 else many, rest), "url": url}
            for number, one, many, rest, url in rows if number]


def changes_line(user, found):
    """How much was asked to change in these days: counts for everyone, the link only for those who may see the values."""
    rows = usage.narrowed(ChangeRequest.objects.filter(**usage.between("sent_on", found)), found, city_field="slum__" + usage.SLUM_CITY)
    figures = rows.order_by().aggregate(changes=Count("id"), people=Count("username", distinct=True), slums=Count("slum", distinct=True))
    if not figures["changes"]:
        return {"text": "No change was asked for in these days.", "url": "", "link": ""}
    link = "See each change" if access.can_manage(user) else "See each change in your cities"
    url = changes_url(user, found, start=found.start.isoformat(), end=found.end.isoformat())
    return {"text": "{} asked for in these days, by {} in {}.".format(
        counted(figures["changes"], "change"), counted(figures["people"], "person", "people"), counted(figures["slums"], "slum")),
        "url": url, "link": link}


def figure_groups(figures):
    return (
        ("People", (("Active today", figures["active_today"]), ("Active in 7 days", figures["active_7"]),
                    ("Active in 30 days", figures["active_30"]))),
        ("Data taken to laptops", (("Slums", figures["slums_downloaded"]), ("Household rows", figures["rows_downloaded"]),
                                   ("Downloads with personal details", figures["personal_downloads"]))),
        ("Get latest from the field", (("Syncs started", figures["latest_runs"]), ("Failed", figures["latest_failed"]))),
        ("Change requests", (("Waiting", figures["changes_waiting"]), ("Accepted", figures["changes_accepted"]),
                             ("Refused", figures["changes_refused"]))),
    )


def usage_tab(request):
    now = timezone.now()
    found = filters_from(request)
    figures = usage.overview(found, now)
    page = page_of(request, usage.lines(found))
    people = list(plugin_people().values("id", "username"))
    ids = {person["username"]: person["id"] for person in people}
    return {
        "found": found, "periods": periods(request, found), "people": people, "kinds": activity.KINDS,
        "cities": city_choices(City.objects.order_by("name__city_name")), "lead": lead(figures),
        "attention": attention(figures, request.user, found),
        "groups": [{"title": title, "figures": [{"title": name, "number": grouped(number), "none": not number} for name, number in rows]}
                   for title, rows in figure_groups(figures)],
        "changes": changes_line(request.user, found),
        "quiet": [{"username": name, "id": ids.get(name)} for name in figures["quiet_people"]],
        "in_use": usage.in_use(found), "page": page, "lines": shown_lines(page), "total": grouped(page.paginator.count),
        "excel": reverse("qgis:usage_excel") + "?" + page.query,
    }


@require_GET
@guarded("usage")
def usage_excel(request):
    name, content, mimetype = workbook.usage_workbook(filters_from(request), timezone.now())
    return attachment(name, content, mimetype)


def attachment(name, content, mimetype):
    response = HttpResponse(content, content_type=mimetype)
    safe = "".join(letter if letter.isalnum() and ord(letter) < 128 or letter in "-_." else "-" for letter in name)
    response["Content-Disposition"] = 'attachment; filename="{}"'.format(safe)
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_GET
@guarded("usage")
def person(request, pk):
    """Everything one person did. Someone who never had to do with the plugin has no page here."""
    get_object_or_404(plugin_people().values("pk"), pk=pk)
    someone = User.objects.get(pk=pk)
    now = timezone.now()
    found = filters_from(request, user_id=someone.pk)
    page = page_of(request, usage.lines(found))
    facts = usage.person(someone, now)
    sign_ins = [{"sign_in": sign_in, "live": sign_in.live(now)} for sign_in in facts["sign_ins"].select_related("laptop")[:SIGN_INS_SHOWN]]
    return render(request, "qgis_link/person.html", {
        "tabs": tabs_for(request.user, "usage"), "tab": "usage", "person": someone, "facts": facts, "sign_ins": sign_ins,
        "all_sign_ins": facts["sign_ins"].count(), "all_requests": facts["requests"].count(),
        "requests": with_places(facts["requests"]).order_by("-sent_on")[:REQUESTS_SHOWN],
        "sees_households": access.may_see_households(someone), "shared": access.is_shared(someone),
        "found": found, "periods": periods(request, found), "kinds": activity.KINDS, "page": page, "lines": shown_lines(page),
        "total": grouped(page.paginator.count), "manages": access.can_manage(request.user), "now": now,
        "values": tab_url("changes", person=someone.pk) if can_see_changes(request.user) else "",
    })
