"""Who may open the monitoring pages, and which cities they cover."""

import logging
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.db import DatabaseError
from django.http import Http404, HttpResponseForbidden, JsonResponse

logger = logging.getLogger(__name__)


def in_group(user, name):
    return user.groups.filter(name__iexact=name).exists()


def is_team_leader(user):
    return in_group(user, "Team leader")


def is_data(user):
    """Superusers and the Data group: they see every city and slum."""
    if not (getattr(user, "is_authenticated", False) and user.is_active):
        return False
    return user.is_superuser or in_group(user, "Data")


def can_view_monitoring(user):
    """Superusers, the Data group and team leaders."""
    if not (getattr(user, "is_authenticated", False) and user.is_active):
        return False
    return is_data(user) or is_team_leader(user)


def city_ids(user):
    """None for the data team (every city); for a team leader the ids of the cities assigned to them."""
    if is_data(user):
        return None
    from monitoring.models import TeamCity

    return set(TeamCity.objects.filter(user=user).values_list("city_id", flat=True))


def data_only(view):
    """Under view_required: refuses everyone but the data team."""
    @wraps(view)
    def guarded(request, *args, **kwargs):
        if not is_data(request.user):
            return JsonResponse({"error": "Only the data team can open this."}, status=403)
        return view(request, *args, **kwargs)
    return guarded


def view_required(view):
    """Signed in and allowed in. A JSON route answers every problem as JSON with a plain message, never a page."""
    @wraps(view)
    def guarded(request, *args, **kwargs):
        wants_json = request.path.endswith(".json") or request.method == "POST"
        if not request.user.is_authenticated:
            if wants_json:
                return JsonResponse({"error": "You have been signed out. Reload the page and sign in again."}, status=401)
            return redirect_to_login(request.get_full_path())
        if not can_view_monitoring(request.user):
            if wants_json:
                return JsonResponse({"error": "You cannot open monitoring."}, status=403)
            return HttpResponseForbidden("Monitoring is limited to the data team and team leaders.")
        if not wants_json:
            return view(request, *args, **kwargs)
        try:
            return view(request, *args, **kwargs)
        except Http404:
            return JsonResponse({"error": "This is no longer there, or it is outside your cities. Reload the list."}, status=404)
        except DatabaseError:
            logger.exception("Monitoring: database error on %s", request.path)
            return JsonResponse({"error": "The database is busy or unreachable. Try again in a minute."}, status=503)
        except Exception:  # noqa: BLE001 - logged in full; the browser gets a fixed message, never the exception text
            logger.exception("Monitoring: unexpected error on %s", request.path)
            return JsonResponse({"error": "Something went wrong on the server. If it happens again, tell the developer."}, status=500)
    return guarded
