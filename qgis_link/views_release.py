"""Plugin releases, syncs asked for from QGIS, and the page a GIS person installs the plugin from."""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_GET

from qgis_link import access, latest, releases, switch
from qgis_link.forms import ReleaseForm, StageForm
from qgis_link.models import PluginRelease, Profile, SignIn
from qgis_link.views_base import (LOGIN, back, button_of, confirm, confirmed, counted, first_error, guarded, not_found, plugin_people, private,
                                  switched_off)

LATEST_SHOWN = 50


def latest_tab(request):
    return {"rows": latest.recent(LATEST_SHOWN), "profiles": Profile.objects.filter(may_get_latest=True), "shown": LATEST_SHOWN}


def laptops_by_version():
    """{version: laptops signed in with it}."""
    live = SignIn.objects.filter(ended_on__isnull=True, expires_on__gt=timezone.now()).order_by()
    return {row["plugin_version"]: row["laptops"] for row in live.values("plugin_version").annotate(laptops=Count("laptop", distinct=True))}


def laptop_rows():
    """Each signed-in laptop with its version, those that are behind first."""
    now = timezone.now()
    live = SignIn.objects.filter(ended_on__isnull=True, expires_on__gt=now).select_related("user", "laptop").order_by("user__username", "-last_used_on")
    offers, rows, seen = {}, [], set()
    for sign_in in live:
        if sign_in.laptop_id in seen:
            continue
        seen.add(sign_in.laptop_id)
        if sign_in.user_id not in offers:
            offers[sign_in.user_id] = releases.offer_for(sign_in.user)
        offer = offers[sign_in.user_id]
        minimum = releases.minimum(sign_in.user)
        state = "current"
        if releases.older(sign_in.plugin_version, minimum):
            state = "must"
        elif offer and releases.older(sign_in.plugin_version, offer.version):
            state = "behind"
        rows.append({"sign_in": sign_in, "state": state, "wanted": offer.version if offer else ""})
    return sorted(rows, key=lambda row: ("must", "behind", "current").index(row["state"]))


def team_version(rows):
    """What the whole team is offered now, and how many of the signed-in laptops have got there."""
    everyone = list(PluginRelease.objects.filter(stage="everyone"))
    version = releases.highest([release.version for release in everyone])
    return {"version": version, "laptops": len(rows), "ready": sum(not releases.older(row["sign_in"].plugin_version, version) for row in rows) if version else 0,
            "compulsory": any(release.version == version and release.min_version for release in everyone)}


def administrators_only(request):
    """A plugin version is code that runs on every laptop, with the person's key and data."""
    if not request.user.is_superuser:
        raise PermissionDenied


def plugin_tab(request):
    running = laptops_by_version()
    rows = []
    for release in PluginRelease.objects.prefetch_related("pilot_users"):
        pilots = list(release.pilot_users.all())
        rows.append({"release": release, "laptops": running.get(release.version, 0), "pilots": [person.pk for person in pilots],
                     "names": ", ".join(person.username for person in pilots)})
    on_laptops = laptop_rows()
    return {
        "team": team_version(on_laptops), "rows": rows, "may_release": request.user.is_superuser, "people": plugin_people().filter(is_active=True, qgis_profiles__isnull=False),
        "laptop_rows": on_laptops,
    }


@guarded("manage")
@button_of("plugin")
def release_save(request):
    """A new file always starts as a pilot. Its version is read from the file itself."""
    administrators_only(request)
    form = ReleaseForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, first_error(form))
        return back("plugin")
    try:
        release = releases.save(form.cleaned_data["file"], form.cleaned_data["message"], request.user, timezone.now())
    except ValueError as problem:
        messages.error(request, str(problem))
        return back("plugin")
    messages.success(request, "Version {} is uploaded. Nobody gets it until you choose pilot people or everyone.".format(release.version))
    return back("plugin", "release-{}".format(release.pk))


@guarded("manage")
@button_of("plugin")
def release_stage(request, pk):
    """Whoever manages may withdraw a version at once. Only an administrator gives one to people."""
    release = get_object_or_404(PluginRelease, pk=pk)
    form = StageForm(request.POST)
    if not form.is_valid():
        messages.error(request, first_error(form))
        return back("plugin")
    stage, users, compulsory = form.cleaned_data["stage"], form.cleaned_data["users"], form.cleaned_data["compulsory"]
    if stage != "withdrawn":
        administrators_only(request)
    if stage == "everyone" and not confirmed(request):
        text = "Every signed-in laptop is offered this version ({} now).".format(counted(sum(laptops_by_version().values()), "laptop"))
        if compulsory:
            behind = sum(number for version, number in laptops_by_version().items() if releases.older(version, release.version))
            text += " It is compulsory: an older version gets no data and its tools stay closed until the person installs this one, " \
                    "which takes one press and a restart of QGIS. {} now on an older version.".format(counted(behind, "laptop is", "laptops are"))
        elif release.min_version:
            text = "Older versions may be used again. The new version is still offered."
        return confirm(request, "plugin", "{} version {} {}?".format(
            "Make" if release.stage == "everyone" else "Release", release.version,
            ("compulsory for everyone" if compulsory else "optional") if release.stage == "everyone"
            else "to everyone" + (", compulsory" if compulsory else "")), text, "Yes, go on")
    releases.set_stage(release, stage, list(users) if stage == "pilot" else [], request.user, timezone.now(), compulsory)
    messages.success(request, {
        "pilot": "Version {} is offered to the pilot people.",
        "everyone": "Version {} is compulsory for everyone." if compulsory else "Version {} is offered to everyone.",
        "withdrawn": "Version {} is withdrawn. No laptop is offered it any more."}[stage].format(release.version))
    return back("plugin")


def with_profile(view):
    """For the install page: any signed-in person with a sharing profile, while the switch is on. A manager may look at the
    page they send people to; the file itself still needs a profile."""

    @wraps(view)
    def inner(request, *args, **kwargs):
        if access.profile_for(request.user) is None and not access.can_manage(request.user):
            raise PermissionDenied
        if not switch.enabled():
            return switched_off(request)
        try:
            return private(view(request, *args, **kwargs))
        except Http404:
            return not_found(request)

    return login_required(inner, login_url=LOGIN)


@require_GET
@with_profile
def install(request):
    only_looking = access.profile_for(request.user) is None
    return render(request, "qgis_link/install.html", {
        "offer": None if only_looking else releases.offer_for(request.user), "only_looking": only_looking})


@require_GET
@with_profile
def install_file(request):
    if access.profile_for(request.user) is None:
        raise PermissionDenied
    offer = releases.offer_for(request.user)
    if offer is None:
        raise Http404("No plugin version is offered")
    response = FileResponse(offer.file.open("rb"), as_attachment=True, filename="shelter_qgis-{}.zip".format(offer.version),
                            content_type="application/zip")
    response["X-Content-Type-Options"] = "nosniff"
    return response
