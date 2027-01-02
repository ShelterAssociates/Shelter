"""Who may open the verification pages, and which cities they cover."""

import logging
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.db import DatabaseError
from django.http import Http404, HttpResponseForbidden, JsonResponse

from master.models import City

VIEW = "mastersheet.can_view_mastersheet"
logger = logging.getLogger(__name__)


def can_view(user):
    """Mastersheet readers, and anyone in the team of a verification level or chosen for one (an accounts checker, say)."""
    if not (getattr(user, "is_authenticated", False) and user.is_active):
        return False
    if user.has_perm(VIEW):
        return True
    from verification.models import Step

    levels = Step.objects.filter(is_active=True)
    return levels.filter(group__in=user.groups.all()).exists() or levels.filter(people=user).exists()


def city_ids(user):
    """Ids of the cities a user covers, by the group-name rule of Slum.has_permission. None means every city."""
    if user.is_superuser:
        return None
    names = {name.split(":")[-1].strip() for name in user.groups.values_list("name", flat=True)}
    return {city.id for city in City.objects.select_related("name") if city.name.city_name.strip() in names}


def in_cities(rows, user):
    """Narrow items, gaps or clearances to the user's cities."""
    allowed = city_ids(user)
    return rows if allowed is None else rows.filter(city_id__in=allowed)


def view_required(view):
    """Signed in and allowed in. A JSON route answers every problem as JSON with a plain message, never a page."""
    @wraps(view)
    def guarded(request, *args, **kwargs):
        wants_json = request.path.endswith(".json")
        if not request.user.is_authenticated:
            if wants_json:
                return JsonResponse({"error": "You have been signed out. Reload the page and sign in again."}, status=401)
            return redirect_to_login(request.get_full_path())
        if not can_view(request.user):
            if wants_json:
                return JsonResponse({"error": "You cannot open data verification."}, status=403)
            return HttpResponseForbidden("Data verification is limited to staff who can see the mastersheet.")
        if not wants_json:
            return view(request, *args, **kwargs)
        try:
            return view(request, *args, **kwargs)
        except Http404:
            return JsonResponse({"error": "This is no longer there, or it is outside your cities. Reload the list."}, status=404)
        except DatabaseError:
            logger.exception("Data verification: database error on %s", request.path)
            return JsonResponse({"error": "The database is busy or unreachable. Nothing was saved. Try again in a minute."}, status=503)
        except Exception:  # noqa: BLE001 - logged in full; the browser gets a fixed message, never the exception text
            logger.exception("Data verification: unexpected error on %s", request.path)
            return JsonResponse({"error": "Something went wrong on the server. Nothing was saved. If it happens again, tell the developer."}, status=500)
    return guarded
