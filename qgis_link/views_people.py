"""People and laptops, and the list of downloads."""

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Count, Prefetch
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateformat import format as date_text

from master.models import City
from qgis_link import access, activity, changes, columns, keys, laptops
from qgis_link.forms import PersonProfileForm
from qgis_link.models import ChangeAccess, DayLift, Download, Laptop, PluginRelease, Profile, SignIn
from qgis_link.usage import Filters, between
from qgis_link.views_base import (back, button_of, change_period, chosen_city, city_choices, confirm, confirmed, counted,
                                  first_error, guarded, in_cities, page_of, plugin_people, version_key, whole, with_places)
from qgis_link.views_usage import day_from


def clock(moment):
    return date_text(timezone.localtime(moment), "j M Y, g:i A")


def name_of(user):
    return user.get_full_name() or user.get_username()


def sees_households(people):
    """Ids of those whose account may see household data, in one query for the whole list."""
    allowed = User.objects.with_perm("mastersheet.can_view_mastersheet", backend="django.contrib.auth.backends.ModelBackend")
    return set(allowed.filter(pk__in=[person.pk for person in people]).values_list("pk", flat=True))


def slums_today(now):
    """{user id: different slums whose household data was downloaded today}, the figure the daily limit uses."""
    start = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = Download.objects.filter(kind="data", created_on__gte=start).order_by().values("sign_in__user").annotate(
        slums=Count("slum", distinct=True))
    return {row["sign_in__user"]: row["slums"] for row in rows}


def newest_release():
    """The newest version offered to everyone, or ''."""
    versions = PluginRelease.objects.filter(stage="everyone").values_list("version", flat=True)
    return max(versions, key=version_key, default="")


def laptop_row(laptop, newest):
    sign_ins = laptop.live_sign_ins
    version = sign_ins[0].plugin_version if sign_ins else ""
    return {
        "laptop": laptop, "sign_ins": sign_ins, "version": version,
        "behind": bool(version and newest and version_key(version) < version_key(newest)),
    }


def people_tab(request):
    now, today = timezone.now(), timezone.localdate()
    newest = newest_release()
    live = SignIn.objects.filter(ended_on__isnull=True, expires_on__gt=now).order_by("-last_used_on")
    kept = {}
    decided = Laptop.objects.exclude(state="waiting").prefetch_related(Prefetch("sign_ins", queryset=live, to_attr="live_sign_ins"))
    for laptop in decided:
        kept.setdefault(laptop.user_id, []).append(laptop_row(laptop, newest))
    switched_on = {found.user_id: found for found in ChangeAccess.objects.filter(ended_on__isnull=True, ends_on__gt=now).order_by("given_on")}
    lifted = set(DayLift.objects.filter(day=today).values_list("user_id", flat=True))
    taken = slums_today(now)
    rows, people = [], list(plugin_people().prefetch_related("qgis_profiles"))
    sees = sees_households(people)
    for person in people:
        profiles = sorted(person.qgis_profiles.all(), key=lambda profile: profile.pk)
        own = kept.get(person.pk, [])
        if not profiles and not any(row["laptop"].state == "approved" for row in own):
            continue
        used = [sign_in.last_used_on for row in own for sign_in in row["sign_ins"]]
        rows.append({
            "person": person, "name": name_of(person), "profile": profiles[0] if profiles else None, "laptops": own,
            "approved": sum(1 for row in own if row["laptop"].state == "approved"), "last_used": max(used) if used else None,
            "access": switched_on.get(person.pk), "slums": taken.get(person.pk, 0), "lifted": person.pk in lifted,
            "stopped": taken.get(person.pk, 0) >= settings.QGIS_SLUMS_A_DAY and person.pk not in lifted,
            "shared": access.is_shared(person), "sees": person.pk in sees,
        })
    waiting = []
    for laptop in laptops.waiting():
        others = [row["laptop"] for row in kept.get(laptop.user_id, []) if row["laptop"].state == "approved"]
        waiting.append({"laptop": laptop, "person": laptop.user, "name": name_of(laptop.user), "others": others})
    without = [person for person in User.objects.filter(is_active=True, qgis_profiles__isnull=True).order_by("username")
               if not access.is_shared(person)]
    return {
        "waiting": waiting, "rows": rows,
        "without": [{"id": person.pk, "username": person.username, "name": person.get_full_name()} for person in without],
        "profiles": Profile.objects.all(), "newest": newest, "period": change_period(), "limit": settings.QGIS_SLUMS_A_DAY,
    }


@guarded("manage")
@button_of("people")
def person_profile(request):
    """Give a person a profile, or take it away (after a question, because their laptop then clears its data)."""
    form = PersonProfileForm(request.POST, by=request.user)
    if not form.is_valid():
        messages.error(request, first_error(form))
        return back("people")
    person, profile = form.cleaned_data["user"], form.cleaned_data["profile"]
    before = person.qgis_profiles.order_by("id").first()
    if profile is None:
        if before is None:
            return back("people")
        if not confirmed(request):
            return confirm(
                request, "people", "Take the profile away from {}?".format(name_of(person)),
                "{} can no longer sign in to the plugin. The next time QGIS is online, their laptop deletes its Shelter data.".format(
                    name_of(person)), "Take the profile away")
    with transaction.atomic():
        person.qgis_profiles.set([profile] if profile else [])
        activity.note("sharing", person, detail={"profile": (profile or before).name, "act": "given" if profile else "taken away",
                                                "by": request.user.pk})
    messages.success(request, "{} now has the profile {}.".format(name_of(person), profile.name) if profile
                     else "{} no longer has a profile.".format(name_of(person)))
    return back("people", "person-{}".format(person.pk))


@guarded("manage")
@button_of("people")
def laptop_decide(request, pk):
    laptop = get_object_or_404(Laptop.objects.select_related("user"), pk=pk)
    act, now = request.POST.get("act"), timezone.now()
    title = laptop.name or "this laptop"
    if act == "refuse":
        if not confirmed(request):
            return confirm(
                request, "people", "Refuse {} of {}?".format(title, name_of(laptop.user)),
                "This laptop gets no data. If it was in use, it is signed out and deletes its Shelter data the next time QGIS is online.",
                "Refuse this laptop")
        laptops.refuse(laptop, request.user, now)
        messages.success(request, "{} of {} is refused.".format(title, name_of(laptop.user)))
    elif act in ("approve", "approve_keep"):
        if access.profile_for(laptop.user) is None:
            messages.error(request, "Give {} a profile first. Without one the laptop gets no data.".format(name_of(laptop.user)))
            return back("people")
        laptops.approve(laptop, request.user, now, keep_others=act == "approve_keep")
        messages.success(request, "{} of {} is approved. They can sign in now.".format(title, name_of(laptop.user)))
    else:
        messages.error(request, "Choose approve or refuse.")
    return back("people")


@guarded("manage")
@button_of("people")
def sign_in_end(request, pk):
    sign_in = get_object_or_404(SignIn.objects.select_related("user", "laptop"), pk=pk)
    if sign_in.ended_on is None:
        keys.end(sign_in, request.user, timezone.now())
    messages.success(request, "{} is signed out on {}.".format(name_of(sign_in.user), sign_in.laptop.name or "that laptop"))
    return back("people", "person-{}".format(sign_in.user_id))


@guarded("manage")
@button_of("people")
def laptops_end(request, pk):
    person = get_object_or_404(User, pk=pk)
    if not confirmed(request):
        return confirm(
            request, "people", "End all laptops of {}?".format(name_of(person)),
            "Every laptop of {} is signed out and deletes its Shelter data the next time QGIS is online. Each one needs your approval "
            "again before it can be used.".format(name_of(person)), "End all laptops")
    laptops.end_all(person, request.user, timezone.now())
    messages.success(request, "All laptops of {} are ended.".format(name_of(person)))
    return back("people", "person-{}".format(person.pk))


@guarded("manage")
@button_of("people")
def limit_lift(request, pk):
    person = get_object_or_404(User, pk=pk)
    laptops.lift_today(person, request.user, timezone.now())
    messages.success(request, "The daily limit is lifted for {} until midnight.".format(name_of(person)))
    return back("people", "person-{}".format(person.pk))


@guarded("manage")
@button_of("people")
def access_save(request, pk):
    """The one-day switch: act=on gives or renews it, act=off ends it now."""
    person, now = get_object_or_404(User, pk=pk), timezone.now()
    act = request.POST.get("act")
    if act == "on":
        if access.profile_for(person) is None:
            messages.error(request, "Only a person with a sharing profile can be allowed to send changes.")
            return back("people")
        if not access.may_see_households(person):
            messages.error(request, "{} can't see household data, so there is nothing to change. Give the account the mastersheet "
                                    "permission first.".format(name_of(person)))
            return back("people", "person-{}".format(person.pk))
        given = changes.allow(person, request.user, now)
        messages.success(request, "{} may send changes until {}.".format(name_of(person), clock(given.ends_on)))
    elif act == "off":
        given = changes.access_of(person, now)
        if given:
            changes.end(given, request.user, now)
        messages.success(request, "{} is read only again.".format(name_of(person)))
    else:
        messages.error(request, "Choose on or off.")
    return back("people", "person-{}".format(person.pk))


def downloads_tab(request):
    """Every download, newest first, of all days when the address gives none. Read only."""
    cities = city_choices(City.objects.order_by("name__city_name"))
    city = chosen_city(request, cities, first=False)
    wanted, personal = whole(request.GET.get("person")), request.GET.get("personal") == "1"
    start, end = day_from(request.GET.get("start")), day_from(request.GET.get("end"))
    if start and end and start > end:
        start, end = end, start
    rows = with_places(Download.objects.filter(**between("created_on", Filters(start=start, end=end))).select_related(
        "sign_in__user", "sign_in__laptop"))
    if city:
        rows = in_cities(rows, [city["id"]])
    if wanted:
        rows = rows.filter(sign_in__user=wanted)
    if personal:
        rows = rows.filter(has_personal=True)
    page = page_of(request, rows)
    titles = {group["key"]: group["title"] for group in columns.page_groups()}
    return {
        "page": page, "cities": cities, "city": city, "wanted": wanted, "personal": personal, "start": start, "end": end,
        "people": plugin_people().values("id", "username"), "total": counted(page.paginator.count, "download"),
        "lines": [{"row": row, "person": row.sign_in.user, "laptop": row.sign_in.laptop.name,
                   "groups": ", ".join(titles.get(key, key) for key in row.groups or [])} for row in page],
    }
