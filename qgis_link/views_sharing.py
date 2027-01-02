"""Sharing profiles, and which data checks the GIS team sees."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count
from django.shortcuts import get_object_or_404

from qgis_link import activity, checks, columns
from qgis_link.forms import ProfileForm
from qgis_link.models import Profile
from qgis_link.views_base import back, button_of, confirm, confirmed, counted, guarded, show_tab, whole


def values_of(profile):
    if profile is None:
        return {"name": "", "groups": [], "columns": [], "personal": [], "may_make_maps": False, "may_get_latest": False,
                "latest_gap_minutes": 60, "latest_daily_limit": 5}
    return {name: getattr(profile, name) for name in (
        "name", "groups", "columns", "personal", "may_make_maps", "may_get_latest", "latest_gap_minutes", "latest_daily_limit")}


def values_sent(form):
    """What the browser sent, to show the form again after a mistake."""
    sent = form.data
    return {"name": sent.get("name", ""), "groups": sent.getlist("groups"), "columns": sent.getlist("columns"),
            "personal": sent.getlist("personal"), "may_make_maps": bool(sent.get("may_make_maps")), "may_get_latest": bool(sent.get("may_get_latest")),
            "latest_gap_minutes": sent.get("latest_gap_minutes", ""), "latest_daily_limit": sent.get("latest_daily_limit", "")}


def may_edit(user, profile):
    """Only a superuser changes a profile that shares personal details."""
    return user.is_superuser or not (profile and profile.personal)


def editor(request, profile, form=None):
    values = values_sent(form) if form is not None else values_of(profile)
    ticked = {name: set(values[name]) for name in ("groups", "columns", "personal")}
    groups = [
        dict(group, ticked=group["key"] in ticked["groups"], count=len(group["columns"]),
             shared=sum(1 for column in group["columns"] if column["key"] in ticked["columns"]),
             columns=[dict(column, ticked=column["key"] in ticked["columns"]) for column in group["columns"]])
        for group in columns.page_groups()
    ]
    personal = [dict(column, ticked=column["key"] in ticked["personal"]) for column in columns.personal_columns()]
    cups = [dict(column, ticked=column["key"] in ticked["personal"]) for column in columns.cup_columns()]
    return {"profile": profile, "values": values, "groups": groups, "personal": personal, "cups": cups, "may_edit": may_edit(request.user, profile),
            "superuser": request.user.is_superuser,
            "errors": [error for errors in form.errors.values() for error in errors] if form is not None else []}


def sharing_tab(request, form=None, profile=None):
    """The list of profiles, and below it the chosen one (?profile=<id>, or ?profile=new)."""
    profiles = Profile.objects.annotate(people=Count("users"))
    wanted = request.GET.get("profile", "")
    if form is None and whole(wanted):
        profile = get_object_or_404(Profile, pk=whole(wanted))
    return {
        "profiles": [{"profile": row, "people": counted(row.people, "person", "people"), "groups": len(row.groups or []),
                      "columns": len(row.columns or []), "personal": len(row.personal or []), "may_edit": may_edit(request.user, row),
                      "current": bool(profile and row.pk == profile.pk)} for row in profiles],
        "editor": editor(request, profile, form) if form is not None or profile or wanted == "new" else None,
    }


@guarded("manage")
@button_of("sharing")
def profile_start(request):
    """The suggested first profile, only while there is none."""
    if not Profile.objects.exists():
        columns.starting_profile()
        messages.success(request, "The starting profile is made. Look it over, then give it to people.")
    first = Profile.objects.order_by("id").first()
    return back("sharing", profile=first.pk if first else "")


@guarded("manage")
@button_of("sharing")
def profile_save(request, pk=None):
    profile = get_object_or_404(Profile, pk=pk) if pk else None
    if not may_edit(request.user, profile):
        raise PermissionDenied
    form = ProfileForm(request.POST, by=request.user, profile=profile)
    if not form.is_valid():
        return show_tab(request, "sharing", sharing_tab(request, form, profile), status=400)
    with transaction.atomic():
        saved = form.save()
        activity.note("sharing", request.user, detail={"profile": saved.name, "act": "changed" if pk else "made"})
    messages.success(request, "{} is saved. Laptops follow at their next update.".format(saved.name))
    return back("sharing", profile=saved.pk)


def switch_maps(profile, on, user):
    """Map making on or off for everybody with this profile, from the Sharing tab and from the admin."""
    with transaction.atomic():
        profile.may_make_maps = on
        profile.save(update_fields=["may_make_maps", "changed_on"])
        activity.note("sharing", user, detail={"profile": profile.name, "act": "maps on" if on else "maps off"})


@guarded("manage")
@button_of("sharing")
def profile_maps(request, pk):
    profile, on = get_object_or_404(Profile, pk=pk), request.POST.get("on") == "1"
    if not may_edit(request.user, profile):
        raise PermissionDenied
    switch_maps(profile, on, request.user)
    messages.success(request, "Map making is {} for {}. Laptops follow at their next check, within an hour.".format("on" if on else "off", profile.name))
    return back("sharing")


@guarded("manage")
@button_of("sharing")
def profile_delete(request, pk):
    profile = get_object_or_404(Profile, pk=pk)
    people = profile.users.count()
    if not confirmed(request):
        return confirm(
            request, "sharing", "Delete the profile {}?".format(profile.name),
            "{} can no longer sign in to the plugin, and their laptops delete their Shelter data the next time QGIS is online.".format(
                counted(people, "person", "people")) if people else "Nobody has this profile.", "Delete the profile", profile=profile.pk)
    with transaction.atomic():
        activity.note("sharing", request.user, detail={"profile": profile.name, "act": "deleted"})
        profile.delete()
    messages.success(request, "The profile is deleted.")
    return back("sharing")


def checks_tab(request):
    return {"rows": checks.rows()}


@guarded("manage")
@button_of("checks")
def checks_save(request):
    """Every known check is saved. A key the browser made up is not among them."""
    show, care = set(request.POST.getlist("show")), set(request.POST.getlist("care"))
    checks.save({row["key"]: (row["key"] in show, row["key"] in care) for row in checks.rows()}, request.user)
    messages.success(request, "Data checks are saved. Laptops follow at their next update.")
    return back("checks")
