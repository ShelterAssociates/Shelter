"""Who may open the sanitation desk, who may save to AVNI, and for which slums."""

from functools import wraps

from django.http import HttpResponseForbidden, JsonResponse

from avni_console.permissions import can_use_console, can_write_avni

READ_ONLY = "Saving to AVNI is limited to the AVNI write group."


def can_open(user):
    """Superusers and members of the AVNI sync or write groups."""
    return can_use_console(user)


def can_save(user):
    """Superusers and members of the AVNI write group."""
    return can_write_avni(user)


def slum_allowed(user, slum):
    """The user's city groups cover this slum (superusers: every slum)."""
    return bool(slum is not None and slum.has_permission(user))


def wants_json(request):
    return request.path.endswith(".json") or "application/json" in request.META.get("HTTP_ACCEPT", "") \
        or request.META.get("HTTP_X_REQUESTED_WITH") == "XMLHttpRequest"


def refuse(request, message):
    if wants_json(request):
        return JsonResponse({"error": message}, status=403)
    return HttpResponseForbidden(message)


def desk_required(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        if not can_open(request.user):
            return refuse(request, "The sanitation desk is limited to the data team.")
        return view(request, *args, **kwargs)
    return guarded


def save_required(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        if not can_save(request.user):
            return refuse(request, READ_ONLY)
        return view(request, *args, **kwargs)
    return guarded
