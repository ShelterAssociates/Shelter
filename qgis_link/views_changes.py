"""The Changes tab: who asked to change which value, the same list as Excel, and one slum's changed houses on a map.

Old and new values are shown here only. A manager sees every city, a reviewer the own cities."""

from collections import Counter

from django.db.models import Count
from django.http import Http404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from master.models import City, Slum
from qgis_link import access, changes, usage
from qgis_link.numbers import in_order
from qgis_link.views_base import (CITY_NAME, chosen_city, city_choices, counted, guarded, page_of, whole, with_places)
from qgis_link.views_review import sheet_link
from qgis_link.views_usage import attachment, day_from, periods
from qgis_link.workbook_changes import STATE_TITLES, changes_workbook

UNANSWERED = ("waiting", "data_changed")
STATE_FILTERS = (
    ("unanswered", "Not answered yet", UNANSWERED),
    ("accepted", "Accepted, not in AVNI yet", ("accepted",)),
    ("done", "Done", ("done",)),
    ("refused", "Refused", ("refused",)),
    ("withdrawn", "Withdrawn", ("withdrawn",)),
)
LEGEND = (
    ("waiting", "nobody has answered yet"),
    ("data_changed", "the field value moved since it was asked"),
    ("accepted", "the data team corrects AVNI next"),
    ("done", "the new value has arrived"),
    ("refused", "the old value stays"),
    ("withdrawn", "taken back by the person"),
)


def slum_shown(user, slum_id):
    """The slum of the map: any slum for a manager, one of the own cities for a reviewer."""
    if not access.can_manage(user):
        return access.slum_for(user, slum_id)
    slum = Slum.objects.filter(pk=slum_id).first()
    if slum is None:
        raise Http404("No such slum")
    return slum


def picked(request, now):
    """What the address asks for. All dates when it gives none, so an old request without an answer is never hidden."""
    user = request.user
    allowed = City.objects.order_by("name__city_name") if access.can_manage(user) else access.cities_for(user)
    cities = city_choices(allowed)
    city = chosen_city(request, cities, first=False)
    start, end = day_from(request.GET.get("start")), day_from(request.GET.get("end"))
    if start and end and start > end:
        start, end = end, start
    filters = usage.Filters(start=start, end=end, city_id=city["id"] if city else None, user_id=whole(request.GET.get("person")))
    states = {key: found for key, title, found in STATE_FILTERS}
    state = request.GET.get("state", "")
    rows = changes.overview(filters, user, now)
    if state in states:
        rows = rows.filter(state__in=states[state])
    wanted = whole(request.GET.get("slum"))
    slum = slum_shown(user, wanted) if wanted else None
    return {"filters": filters, "cities": cities, "city": city, "state": state if state in states else "", "slum": slum,
            "in_every_slum": rows, "rows": rows.filter(slum=slum) if slum else rows}


def people_choices(user, now):
    """People with a change this user may see."""
    rows = changes.overview(usage.Filters(), user, now).filter(user__isnull=False)
    return [{"id": pk, "username": name} for name, pk in sorted(set(rows.order_by().values_list("user__username", "user_id")))]


def slum_choices(rows):
    """[{"id", "name", "city", "houses"}] of the slums with a change, by city and name."""
    found = rows.order_by().values("slum_id", "slum__name", "slum__" + CITY_NAME).annotate(houses=Count("house_no", distinct=True))
    slums = [{"id": row["slum_id"], "name": row["slum__name"], "city": row["slum__" + CITY_NAME] or "", "houses": row["houses"]}
             for row in found]
    return sorted(slums, key=lambda slum: (slum["city"], slum["name"]))


def shown_change(row):
    """A ChangeRequest as the table and the list beside the map show it."""
    return {
        "row": row, "state": row.state, "title": STATE_TITLES.get(row.state, row.state), "sheet": sheet_link(row.slum_id, row.house_no),
        "answered_by": row.answered_by.username if row.answered_by_id else "",
    }


def lead(rows, slums):
    """The first sentence of the page."""
    figures = rows.order_by().aggregate(changes=Count("id"), people=Count("username", distinct=True))
    if not figures["changes"]:
        return ""
    return "{} asked for in {} of {}, by {}.".format(
        counted(figures["changes"], "change"), counted(sum(slum["houses"] for slum in slums), "house"), counted(len(slums), "slum"),
        counted(figures["people"], "person", "people"))


def legend(states):
    """The states that occur, each with its meaning and how often it occurs."""
    found = Counter(states)
    return [{"key": key, "title": STATE_TITLES[key], "meaning": meaning, "number": found[key]} for key, meaning in LEGEND if found[key]]


def map_card(slum, rows):
    """The slum's houses for the page's script, and the changed ones as a list that says the same in words."""
    asked = list(rows.order_by("-sent_on", "-pk"))
    drawn = changes.map_data(slum, rows)
    on_map = {house["no"] for house in drawn["houses"]}
    houses = {}
    for row in asked:
        houses.setdefault(row.house_no, []).append(shown_change(row))
    return {
        "name": slum.name, "drawable": bool(drawn["bounds"] and (on_map or drawn["outline"])), "data": {"map": drawn, "titles": STATE_TITLES},
        "houses": [{"no": number, "drawn": number in on_map, "changes": houses[number]} for number in sorted(houses, key=in_order)],
        "states": legend(row.state for row in asked),
    }


def date_links(request, filters):
    """The usual spans of the Usage tab, with "All dates" in front."""
    kept = request.GET.copy()
    for name in ("page", "start", "end"):
        kept.pop(name, None)
    every = {"title": "All dates", "query": kept.urlencode(), "current": not (filters.start or filters.end)}
    return [every] + periods(request, filters)


def changes_tab(request):
    now = timezone.now()
    user, found = request.user, picked(request, now)
    slum, manages = found["slum"], access.can_manage(user)
    context = {"covers_none": not manages and not found["cities"], "cities": found["cities"], "city": found["city"]}
    if context["covers_none"]:
        return context
    rows = with_places(found["rows"])
    slums = slum_choices(found["in_every_slum"])
    page, people = page_of(request, rows), people_choices(user, now)
    without_slum = request.GET.copy()
    for name in ("page", "slum"):
        without_slum.pop(name, None)
    return dict(
        context, filters=found["filters"], state=found["state"], states=[(key, title) for key, title, kept in STATE_FILTERS],
        slum=slum, slums=slums, slum_listed=bool(slum) and slum.pk in [one["id"] for one in slums],
        people=people, person_listed=found["filters"].user_id in [one["id"] for one in people], periods=date_links(request, found["filters"]),
        page=page, changes=[shown_change(row) for row in page],
        lead=lead(found["rows"], slum_choices(found["rows"]) if slum else slums),
        counts=legend(found["rows"].order_by().values_list("state", flat=True)),
        map=map_card(slum, rows) if slum else None, other_slums=without_slum.urlencode(),
        excel=reverse("qgis:changes_excel") + "?" + page.query, sees_usage=access.can_see_usage(user),
    )


def in_words(found, user):
    """The filters as the Excel file names them."""
    filters = found["filters"]
    person = changes.overview(usage.Filters(user_id=filters.user_id), user, timezone.now()).first() if filters.user_id else None
    return [
        ("From", filters.start.isoformat() if filters.start else "the start"),
        ("To", filters.end.isoformat() if filters.end else "now"),
        ("City", found["city"]["name"] if found["city"] else "All" if access.can_manage(user) else "All own cities"),
        ("Slum", found["slum"].name if found["slum"] else "All"),
        ("Person", (person.username if person else "Nobody") if filters.user_id else "Everyone"),
        ("State", dict((key, title) for key, title, kept in STATE_FILTERS).get(found["state"], "Every state")),
    ]


@require_GET
@guarded("changes")
def changes_excel(request):
    now = timezone.now()
    found = picked(request, now)
    return attachment(*changes_workbook(with_places(found["rows"]), in_words(found, request.user), now))
