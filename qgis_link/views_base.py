"""What every page of the control page shares: who may open it, the tabs, and small helpers."""

from functools import wraps
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from qgis_link import access, switch
from qgis_link.answers import Refused
from qgis_link.models import Activity, ChangeRequest, Laptop, ProblemReport

LOGIN = "/accounts/login/"
PAGE_SIZE = 50


def can_see_changes(user):
    """Old and new values: the developer and the data team, and nobody who only sees the usage."""
    return access.can_manage(user) or access.can_review(user)


MAY = {"manage": access.can_manage, "review": access.can_review, "usage": access.can_see_usage, "changes": can_see_changes}
TABS = (
    ("usage", "Usage", "usage"),
    ("changes", "Changes", "changes"),
    ("sharing", "Sharing", "manage"),
    ("people", "People and laptops", "manage"),
    ("downloads", "Downloads", "manage"),
    ("checks", "Data checks", "manage"),
    ("houses", "Houses and households", "review"),
    ("verdicts", "Slum verdicts", "review"),
    ("reports", "Reports and requests", "review"),
    ("latest", "Fresh data", "manage"),
    ("plugin", "Plugin", "manage"),
)
CITY_NAME = "electoral_ward__administrative_ward__city__name__city_name"


def private(response):
    response["Cache-Control"] = "private, no-store"
    return response


def switched_off(request):
    return private(render(request, "qgis_link/switched_off.html"))


def refusal(request, refused):
    """A service's Refused as a web page answer: 404, 403, or a message on the control page."""
    if refused.status_code == 404:
        raise Http404("Not found")
    if refused.status_code in (401, 403):
        raise PermissionDenied
    messages.error(request, "This could not be done now. Try again in a moment.")
    return HttpResponseRedirect(reverse("qgis:control"))


def not_found(request):
    return private(render(request, "qgis_link/not_found.html", {"tabs": tabs_for(request.user)}, status=404))


def button_of(tab):
    """For the address of a button, below `guarded`: opened as a page it changes nothing and goes to the button's tab. That happens
    after a sign-in, when the session ran out before the button was pressed."""

    def wrap(view):
        @wraps(view)
        def inner(request, *args, **kwargs):
            if request.method == "POST":
                return view(request, *args, **kwargs)
            messages.info(request, "Nothing was changed. Press the button here once more.")
            return back(tab)

        return inner

    return wrap


def guarded(need=""):
    """Signed in, one of the three permissions, the switch on, and then the permission this page needs."""

    def wrap(view):
        @wraps(view)
        def inner(request, *args, **kwargs):
            if not any(may(request.user) for may in MAY.values()):
                raise PermissionDenied
            if not switch.enabled():
                return switched_off(request)
            if need and not MAY[need](request.user):
                raise PermissionDenied
            try:
                try:
                    return private(view(request, *args, **kwargs))
                except Refused as refused:
                    return refusal(request, refused)
            except Http404:
                return not_found(request)

        return login_required(inner, login_url=LOGIN)

    return wrap


def tabs_for(user, current=""):
    waiting = {}
    if access.can_manage(user):
        waiting["people"] = Laptop.objects.filter(state="waiting").count()
    if access.can_review(user):
        cities = access.cities_for(user).order_by().values("pk")
        waiting["reports"] = (
            in_cities(ProblemReport.objects.filter(status="open"), cities).count()
            + in_cities(ChangeRequest.objects.filter(state__in=("waiting", "data_changed")), cities).count()
        )
    return [
        {"key": key, "title": title, "url": reverse("qgis:tab", args=[key]), "waiting": waiting.get(key, 0), "current": key == current}
        for key, title, need in TABS if MAY[need](user)
    ]


def show_tab(request, tab, context, status=200):
    context = dict(context, tabs=tabs_for(request.user, tab), tab=tab, manages=access.can_manage(request.user),
                   reviews=access.can_review(request.user))
    return render(request, "qgis_link/tabs/{}.html".format(tab), context, status=status)


def confirm(request, tab, title, text, button, **params):
    """The question before an act that takes something away. The same form comes back with confirmed=1."""
    fields = [(name, value) for name, values in request.POST.lists() for value in values
              if name not in ("csrfmiddlewaretoken", "confirmed")]
    return render(request, "qgis_link/confirm.html", {
        "tabs": tabs_for(request.user, tab), "tab": tab, "title": title, "text": text, "button": button, "fields": fields,
        "back": tab_url(tab, **params),
    })


def confirmed(request):
    return request.POST.get("confirmed") == "1"


def tab_url(tab, anchor="", **params):
    kept = [(name, value) for name, value in sorted(params.items()) if value not in (None, "")]
    return reverse("qgis:tab", args=[tab]) + ("?" + urlencode(kept) if kept else "") + ("#" + anchor if anchor else "")


def back(tab, anchor="", **params):
    """Always one of the control page's own addresses, never one a request brought along."""
    return HttpResponseRedirect(tab_url(tab, anchor, **params))


def first_error(form):
    for errors in form.errors.values():
        return errors[0]
    return "Check the form and try again."


def whole(text):
    """A record number from an address or form, or None. Only the digits 0 to 9 count."""
    text = str(text or "")
    return int(text) if text and len(text) < 10 and all(letter in "0123456789" for letter in text) else None


def page_of(request, rows, size=PAGE_SIZE, name="page"):
    """One page of the rows. `name` is its number in the address, for a tab with more than one list."""
    page = Paginator(rows, size).get_page(request.GET.get(name))
    kept = request.GET.copy()
    kept.pop(name, None)
    page.name, page.query = name, kept.urlencode()
    return page


def grouped(number):
    """1234567 as 12,34,567."""
    text = str(int(number or 0))
    head, tail = text[:-3], text[-3:]
    parts = []
    while head:
        parts.insert(0, head[-2:])
        head = head[:-2]
    return ",".join(parts + [tail])


def counted(number, one, many=""):
    return "{} {}".format(grouped(number), one if number == 1 else many or one + "s")


def in_cities(rows, cities):
    """Rows with a slum in one of these cities (a list of ids or a query of them)."""
    return rows.filter(slum__electoral_ward__administrative_ward__city__in=cities)


def with_places(rows):
    """Adds the slum's and city's names, so no slum outline is read."""
    return rows.annotate(slum_title=F("slum__name"), city_title=F("slum__" + CITY_NAME))


def city_choices(cities):
    return [{"id": pk, "name": name} for pk, name in cities.values_list("id", "name__city_name")]


def chosen_city(request, choices, first=True):
    """The city in the address, 403 when it is not one of this person's; else the first one, or None for all."""
    if request.GET.get("city"):
        wanted = whole(request.GET["city"])
        for city in choices:
            if city["id"] == wanted:
                return city
        raise PermissionDenied
    return choices[0] if first and choices else None


def plugin_people():
    """Everyone who has, or ever had, something to do with the plugin."""
    return User.objects.filter(
        Q(pk__in=Laptop.objects.order_by().values("user")) | Q(qgis_profiles__isnull=False)
        | Q(pk__in=Activity.objects.filter(user__isnull=False).order_by().values("user"))
    ).distinct().order_by("username")


def version_key(text):
    """(1, 10, 0) for '1.10.0'; an odd version sorts first."""
    parts = [whole(part) for part in (text or "").split(".")]
    return () if None in parts else tuple(parts)


def change_period():
    hours = settings.QGIS_CHANGE_HOURS
    if hours % 24:
        return counted(hours, "hour")
    return counted(hours // 24, "day")
