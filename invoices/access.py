"""Who may use the invoices pages, and the cities they cover."""

import json
from functools import wraps

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.db import ProgrammingError
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse

from master.models import City
from verification.permissions import city_ids

ACCOUNTS = "Account"
NOT_SET_UP = ("Invoices are not set up on this server yet: its database tables are missing. "
              "Ask the developer to run the migrations for invoices.")
MAX_BODY = 200 * 1024


def is_accounts(user):
    return getattr(user, "is_authenticated", False) and user.is_active and (
        user.is_superuser or user.groups.filter(name=ACCOUNTS).exists())


SANITATION_FORMS = ("Daily Reporting", "Toilet Material & Construction Tracking")


def sanitation_city_ids():
    """Cities where the sanitation programme runs: AVNI daily reporting or tracking forms, or toilet construction data."""
    from django.core.cache import caches

    from mastersheet.models import ToiletConstruction
    from survey.models import Record

    cache = caches["invoices"]
    found = cache.get("invoices-sanitation-cities")
    if found is None:
        found = set(Record.objects.filter(encounter_type__in=SANITATION_FORMS, city__isnull=False).order_by().values_list(
            "city_id", flat=True).distinct())
        found |= set(ToiletConstruction.objects.order_by().values_list(
            "slum__electoral_ward__administrative_ward__city_id", flat=True).distinct())
        cache.set("invoices-sanitation-cities", found, 600)
    return found


def cities_for(user):
    """The user's cities where the sanitation programme runs, for every city choice in Invoices."""
    allowed = city_ids(user)
    cities = City.objects.select_related("name").filter(pk__in=sanitation_city_ids()).order_by("name__city_name")
    return list(cities if allowed is None else cities.filter(pk__in=allowed))


def accounts_required(view):
    """Signed in and in the Account group (or an administrator); JSON routes answer problems as JSON."""
    @wraps(view)
    def guarded(request, *args, **kwargs):
        wants_json = request.path.endswith(".json")
        if not request.user.is_authenticated:
            if wants_json:
                return JsonResponse({"error": "You have been signed out. Reload the page and sign in again."}, status=401)
            return redirect_to_login(request.get_full_path())
        if not is_accounts(request.user):
            if wants_json:
                return JsonResponse({"error": "Only the accounts team uses invoices."}, status=403)
            return HttpResponseForbidden("Only the accounts team uses invoices.")
        try:
            response = view(request, *args, **kwargs)
        except ProgrammingError:
            if wants_json:
                return JsonResponse({"error": NOT_SET_UP}, status=503)
            return HttpResponse(NOT_SET_UP, status=503, content_type="text/plain; charset=utf-8")
        remember(request, response)
        return response
    return guarded


REMEMBER_FOR = 365 * 24 * 60 * 60


def remember(request, response):
    """Keeps the last city and list filters in cookies, so the next visit (even after signing in again) opens on them."""
    for name, value in getattr(request, "invoices_remember", {}).items():
        if value:
            response.set_cookie(name, value, max_age=REMEMBER_FOR, secure=settings.SESSION_COOKIE_SECURE, httponly=True,
                                samesite="Lax")
        else:
            response.delete_cookie(name)


def as_id(value):
    """A positive whole number typed in plain digits 0-9, or None."""
    text = str(value if value is not None else "").strip()
    return int(text) if text and len(text) <= 18 and all("0" <= char <= "9" for char in text) else None


def body(request):
    """The JSON body of a POST, or None when it is missing, too long or not JSON."""
    if len(request.body) > MAX_BODY:
        return None
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def city_of(request, user):
    """The city asked for, when the user covers it."""
    value = as_id(request.GET.get("city"))
    return next((city for city in cities_for(user) if city.id == value), None) if value else None
