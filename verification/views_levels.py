"""The Levels page: superusers build the levels every kind of paper passes (services/levels.py)."""

from functools import wraps
from urllib.parse import urlencode

from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from verification.forms import LevelForm
from verification.models import CHALLAN, KIND_NAMES, CitySetting, Step
from verification.permissions import view_required
from verification.services import levels

ACTIONS = ("up", "down", "off", "on", "own", "common")


def superuser_required(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        if not request.user.is_superuser:
            return HttpResponseForbidden("Only an administrator can change the levels.")
        return view(request, *args, **kwargs)
    return view_required(guarded)


def number(value):
    return int(value) if (value or "").isdecimal() and len(value) <= 9 else None


def chosen(data):
    """(kind, city id or None) the page is on; an unknown one falls back to challans and every city."""
    kind, city_id = data.get("kind"), number(data.get("city"))
    return (kind if kind in KIND_NAMES else CHALLAN,
            city_id if CitySetting.objects.filter(city_id=city_id, is_on=True).exists() else None)


def address(kind, city_id, **extra):
    query = dict({"kind": kind}, **dict({"city": city_id} if city_id else {}, **extra))
    return "{}?{}".format(reverse("verification:levels"), urlencode(query))


def page(request, kind, city_id, form=None, at="", status=200):
    """`at`: the level being changed (its id), or where a new one goes ("before-<id>", "end")."""
    from verification.views import page_context

    shown = levels.picture(kind, city_id)
    settings = CitySetting.objects.filter(is_on=True).select_related("city__name").order_by("city__name__city_name")
    city = next((row.city for row in settings if row.city_id == city_id), None)
    context = page_context(request, "levels", [("Levels", "")])
    context.update(
        shown, kind=kind, kinds=KIND_NAMES.items(), kind_name=KIND_NAMES[kind], city=city, form=form if shown["own"] else None, at=at,
        settings=[row for row in settings if not city_id or row.city_id == city_id], every_setting=settings,
        rules=levels.RULE_WORDS, changes=levels.changes(kind, city_id), is_challan=kind == CHALLAN)
    return render(request, "verification/levels.html", context, status=status)


@superuser_required
@require_GET
def levels_page(request):
    kind, city_id = chosen(request.GET)
    edit, add = number(request.GET.get("edit")), request.GET.get("add", "")
    if edit:
        step = Step.objects.filter(pk=edit, kind=kind, city_id=city_id, is_active=True).prefetch_related("people", "responsible__user").first()
        if step is not None:
            return page(request, kind, city_id, LevelForm(initial=LevelForm.initial_of(step), kind=kind), str(step.pk))
    if add == "end" or number(add.replace("before-", "")):
        return page(request, kind, city_id, LevelForm(kind=kind), add)
    return page(request, kind, city_id)


@superuser_required
@require_POST
def level_save(request):
    """Add a level (`at` = end or before-<id>) or change one (`at` = its id)."""
    kind, city_id = chosen(request.POST)
    at, seen = request.POST.get("at", ""), request.POST.get("seen", "")
    form = LevelForm(request.POST, kind=kind)
    if not form.is_valid():
        return page(request, kind, city_id, form, at, 400)
    try:
        if number(at):
            if levels.place_of(number(at)) != (kind, city_id):
                raise levels.Refused(levels.STALE)
            step = levels.change(request.user, number(at), form.cleaned_data, seen)
            messages.success(request, "\"{}\" is saved.".format(step.name))
        else:
            before = None if at == "end" else number(at.replace("before-", "")) or 0
            step = levels.add(request.user, kind, city_id, before, form.cleaned_data, seen)
            messages.success(request, "\"{}\" is added.".format(step.name))
    except levels.Refused as error:
        form.add_error(None, str(error))
        return page(request, kind, city_id, form, at, 400)
    return redirect(address(kind, city_id))


@superuser_required
@require_POST
def level_do(request):
    """Move, switch off or on, or give a city its own levels and take them back."""
    kind, city_id = chosen(request.POST)
    what, step_id, seen = request.POST.get("what"), number(request.POST.get("level")) or 0, request.POST.get("seen", "")
    try:
        if what not in ACTIONS or (what in ("own", "common") and not city_id):
            raise levels.Refused("Unknown action.")
        if what not in ("own", "common") and levels.place_of(step_id) != (kind, city_id):
            raise levels.Refused(levels.STALE)
        if what in ("up", "down"):
            levels.move(request.user, step_id, what == "up", seen)
            words = "The level is moved."
        elif what == "off":
            count = levels.switch_off(request.user, step_id, seen)
            words = "The level is switched off; {} paper{} moved on.".format(count, "" if count == 1 else "s")
        elif what == "on":
            words = "\"{}\" is on again.".format(levels.switch_on(request.user, step_id, seen).name)
        elif what == "own":
            levels.own_chain(request.user, kind, city_id, seen)
            words = "The city has its own levels now. Change them below."
        else:
            levels.common_chain(request.user, kind, city_id, seen)
            words = "The city uses the levels of every city again."
        messages.success(request, words)
    except levels.Refused as error:
        messages.error(request, str(error))
    return redirect(address(kind, city_id))


@superuser_required
@require_POST
def level_rules(request):
    """When a phase counts as monitored, and whether a bill needs the agreement, for the cities on the page."""
    kind, city_id = chosen(request.POST)
    rows = {}
    for name in request.POST:
        pk = number(name.replace("rule-", "")) if name.startswith("rule-") else None
        if pk:
            rows[pk] = (request.POST[name], request.POST.get("agreement-{}".format(pk)) == "1")
    try:
        done = levels.set_rules(request.user, rows)
        messages.success(request, "Rules saved for {} cit{}.".format(done, "y" if done == 1 else "ies") if done else "Nothing was changed.")
    except levels.Refused as error:
        messages.error(request, str(error))
    return redirect(address(kind, city_id))
