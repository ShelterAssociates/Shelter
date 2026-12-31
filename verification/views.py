"""Pages and JSON of data verification. Internal only: every route needs a login and the mastersheet permission."""

import csv
import json
import logging

from django.core.paginator import Paginator
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from master.models import City, Slum
from mastersheet.sheet.challans import PHASE_NAMES
from mastersheet.sheet.legacy import normalize_household_number
from monitoring import cycles
from monitoring.services import build
from notification.models import JobRun
from verification.models import (
    AGREEMENT, CHALLAN, CHALLAN_HOUSE, EVENT_NAMES, EXCEPTION_CATEGORIES, FACTSHEET, KIND_NAMES, MONITORING, OPEN_STATUSES,
    REJECTED, WITHDRAWN, Clearance, Event, Gap, Item, MonitoringLink,
)
from verification.permissions import city_ids, in_cities, view_required
from verification.services import missing as missing_list
from verification.services import all_challans, decide, figures, monitoring, photos, present, queue, readiness, refresh, report, scope, steps
from verification.services.gaps import IN_DAILY, SHOWN_KINDS, in_daily, still_missing

logger = logging.getLogger(__name__)
DECISIONS = ("verified", "verified_exception", "rejected", "reopened")
MOST_AT_ONCE = 200


def body(request):
    """The JSON body of a POST; {} when it is too long (200 KB), unreadable or too deeply nested."""
    if len(request.body) > 200 * 1024:
        return {}
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError, RecursionError):
        data = {}
    return data if isinstance(data, dict) else {}


def refused(error):
    return JsonResponse({"error": str(error)}, status=error.status)


def freshness():
    """When the copy of AVNI these pages read was last brought up to date."""
    run = JobRun.objects.filter(job_key="avni_daily_sync", status__in=("success", "partial")).order_by("-started_on").first()
    return present.shown_moment(run.finished_on or run.started_on) if run else ""


def cities_for(user):
    allowed = city_ids(user)
    rows = City.objects.filter(verification_setting__is_on=True).select_related("name")
    return [{"id": city.id, "name": city.name.city_name} for city in rows if allowed is None or city.id in allowed]


def item_for(user, pk):
    item = get_object_or_404(in_cities(Item.objects.select_related("slum"), user), pk=pk)
    return item


def page_context(request, active, trail=()):
    return {
        "missing_count": still_missing(in_cities(Gap.objects.filter(closed_on__isnull=True), request.user)).order_by().values(
            "slum_id", "household_number").distinct().count(),
        "check_count": in_cities(Item.objects.filter(status__in=OPEN_STATUSES), request.user).count(),
        "active": active,
        "trail": trail,
        "cities": cities_for(request.user),
        "categories": EXCEPTION_CATEGORIES,
        "fresh": freshness(),
        "can_decide": steps.accepts_gaps(request.user),
        "holds_a_level": bool(steps.my_steps(request.user)),
    }


# -- workbench ----------------------------------------------------------------

@view_required
@require_GET
def workbench(request):
    return render(request, "verification/workbench.html", dict(page_context(request, "workbench"), phases=PHASE_NAMES.items()))


@view_required
@require_GET
def queue_json(request):
    tab = request.GET.get("tab")
    tab = tab if tab in queue.TABS else CHALLAN
    filters = {key: request.GET.get(key, "") for key in ("city", "slum", "phase", "status", "q", "page")}
    for key in ("city", "slum", "page"):
        if filters[key] and not filters[key].isdigit():
            filters[key] = ""
    if filters["phase"] not in PHASE_NAMES:
        filters["phase"] = ""
    data = queue.build(request.user, tab, filters)
    data.update(tab=tab, fresh=freshness())
    return JsonResponse(data)


def household_block(uuid, own, user, cache, points, ready):
    """One household as a tile: its line on the challan, agreement, factsheet, monitoring visits and what is missing."""
    by_kind = {item.kind: item for item in own if item.kind not in (CHALLAN_HOUSE, MONITORING)}
    first = own[0]
    entry = ready.get(uuid)
    return {
        "uuid": uuid,
        "number": first.household_number,
        "head": next((item.facts.get("head") for item in own if item.facts.get("head")), ""),
        "agreement": present.item(by_kind[AGREEMENT], user, cache, points) if AGREEMENT in by_kind else None,
        "factsheet": present.item(by_kind[FACTSHEET], user, cache, points) if FACTSHEET in by_kind else None,
        "monitoring": [present.item(item, user, cache, points) for item in own if item.kind == MONITORING],
        "ready": entry["ready"] if entry else None,
        "lines": entry["lines"] if entry else [],
    }


def bundle(item, user):
    """An item with its history and, around it, the household(s) it concerns."""
    cache, points = steps.chains(), present.points_by_kind()
    sent_back = steps.sent_back_challans([item.record_uuid])
    data = {"item": present.item(item, user, cache, points, history=True, sent_back=sent_back), "houses": []}
    siblings = Item.objects.filter(slum_id=item.slum_id).exclude(status=WITHDRAWN).select_related("slum")
    if item.kind == CHALLAN:
        lines = list(siblings.filter(kind=CHALLAN_HOUSE, record_uuid=item.record_uuid).order_by("household_number", "id"))
        uuids = [line.household_uuid for line in lines]
    else:
        lines, uuids = [], [item.household_uuid]
    papers = list(siblings.filter(kind__in=(AGREEMENT, FACTSHEET, MONITORING), household_uuid__in=uuids).order_by("id"))
    ready = readiness.households(item.slum_id, set(uuids))
    for uuid in uuids:
        own = [line for line in lines if line.household_uuid == uuid] + [paper for paper in papers if paper.household_uuid == uuid]
        if not own:
            continue
        block = household_block(uuid, own, user, cache, points, ready)
        line = next((entry for entry in own if entry.kind == CHALLAN_HOUSE), None)
        block["line"] = present.item(line, user, cache, points, sent_back=sent_back) if line else None
        data["houses"].append(block)
    return data


@view_required
@require_GET
def item_json(request, pk):
    return JsonResponse(bundle(item_for(request.user, pk), request.user))


@view_required
@require_POST
def decide_json(request, pk):
    item = item_for(request.user, pk)
    data = body(request)
    action = data.get("action")
    seen = [str(code) for code in data.get("seen") or [] if isinstance(code, str)]
    wrong = [str(code) for code in data.get("points") or [] if isinstance(code, str)]
    common = (request.user, item.pk, str(data.get("fingerprint") or ""), data.get("step_order") or 0)
    try:
        if not str(common[3]).isdigit():
            raise decide.Refused("The page is out of date. Reload it.", 409)
        if action == "verify":
            decide.verify(*common, seen=seen, comment=str(data.get("comment") or ""))
        elif action == "exception":
            decide.verify_with_exception(*common, category=str(data.get("category") or ""),
                                         reason=str(data.get("comment") or ""))
        elif action == "reject":
            decide.reject(*common, points=wrong, comment=str(data.get("comment") or ""))
        else:
            raise decide.Refused("Unknown action")
    except decide.Refused as error:
        answer = {"error": str(error)}
        if error.status == 409:
            answer["item"] = present.item(item_for(request.user, pk), request.user, history=True)
        return JsonResponse(answer, status=error.status)
    return JsonResponse({"item": present.item(item_for(request.user, pk), request.user, history=True)})


@view_required
@require_GET
def direct_check_json(request, pk):
    """Why Accounts cannot verify this challan directly right now (empty when they can); nothing is decided."""
    return JsonResponse({"blockers": decide.direct_blockers(request.user, item_for(request.user, pk))})


@view_required
@require_POST
def verify_direct_json(request, pk):
    """Accounts verify a challan and its houses directly (from the invoice page's Check now)."""
    item = item_for(request.user, pk)
    data = body(request)
    seen = [str(code) for code in data.get("seen") if isinstance(code, str)] if isinstance(data.get("seen"), list) else []
    try:
        result = decide.verify_direct(request.user, item.pk, str(data.get("fingerprint") or ""), seen=seen,
                                      comment=str(data.get("comment") or ""))
    except decide.Refused as error:
        return JsonResponse({"error": str(error)}, status=error.status)
    return JsonResponse({"item": present.item(item_for(request.user, pk), request.user, history=True),
                         "left": [line.household_number for line in result["left"]]})


@view_required
@require_POST
def verify_json(request):
    """Verify several papers in one click: the houses of a challan, or everything on it. Each one is decided
    and recorded on its own, so one that is refused does not hold back the others."""
    data, results = body(request), []
    rows = [row for row in data.get("items") or [] if isinstance(row, dict) and str(row.get("id", "")).isdigit()]
    if not rows or len(rows) > MOST_AT_ONCE:
        return JsonResponse({"error": "Nothing to verify."}, status=400)
    reachable = {item.pk: item for item in in_cities(Item.objects.select_related("slum"), request.user).filter(
        pk__in=[int(row["id"]) for row in rows])}
    for row in rows:
        item, error = reachable.get(int(row["id"])), ""
        if item is None:
            results.append({"id": int(row["id"]), "error": "This is no longer there, or it is outside your cities.", "item": None})
            continue
        step = str(row.get("step_order") or "")
        try:
            decide.verify(request.user, item.pk, str(row.get("fingerprint") or ""), int(step) if step.isdigit() else 0,
                          seen=[str(code) for code in row.get("seen") or []], comment=str(data.get("comment") or ""))
        except decide.Refused as refusal:
            error = str(refusal)
        except Exception:  # noqa: BLE001 - this paper is reported, the others still go through
            logger.exception("Data verification: verifying item %s failed", item.pk)
            error = "Not saved: something went wrong on the server."
        results.append({"id": item.pk, "error": error,
                        "item": present.item(item_for(request.user, item.pk), request.user, history=True)})
    return JsonResponse({"results": results})


@view_required
@require_POST
def reopen_json(request, pk):
    item = item_for(request.user, pk)
    try:
        decide.reopen(request.user, item.pk, str(body(request).get("reason") or ""))
    except decide.Refused as error:
        return refused(error)
    return JsonResponse({"item": present.item(item_for(request.user, pk), request.user, history=True)})


@view_required
@require_POST
def note_json(request, pk):
    item = item_for(request.user, pk)
    try:
        decide.note(request.user, item.pk, str(body(request).get("text") or ""))
    except decide.Refused as error:
        return refused(error)
    return JsonResponse({"item": present.item(item_for(request.user, pk), request.user, history=True)})


@view_required
@require_POST
def gap_accept_json(request, pk):
    gap = get_object_or_404(in_cities(Gap.objects.all(), request.user), pk=pk)
    data = body(request)
    try:
        gap = decide.accept_gap(request.user, gap.pk, str(data.get("category") or ""), str(data.get("reason") or ""))
    except decide.Refused as error:
        return refused(error)
    return JsonResponse({"gap": present.gap(gap)})


@view_required
@require_GET
def records_json(request):
    """{records: {AVNI id: paper}} for challans shown elsewhere (the Sanitation desk): state, photos, whether it waits
    for this user. An id with no paper (before the start day, another kind) is left out."""
    uuids = [uuid for uuid in request.GET.get("uuids", "").split(",") if uuid][:200]
    cache, points = steps.chains(), present.points_by_kind()
    found = {}
    for item in in_cities(Item.objects.filter(kind=CHALLAN, record_uuid__in=uuids).exclude(status=WITHDRAWN)
                          .select_related("slum"), request.user):
        row = present.item(item, request.user, cache, points)
        found[item.record_uuid] = {key: row[key] for key in (
            "id", "label", "status", "status_name", "exception", "photos", "level", "can")}
    return JsonResponse({"records": found})


@view_required
@require_GET
def photo_json(request):
    """A fresh link to one photo of one item the user may see."""
    pk, url = request.GET.get("item", ""), request.GET.get("u", "")
    if not pk.isdigit():
        return JsonResponse({"error": "Unknown item."}, status=400)
    item = item_for(request.user, int(pk))
    if not photos.belongs(item, url):
        return JsonResponse({"error": "This photo does not belong to this item."}, status=403)
    try:
        signed = photos.sign(url)
    except photos.Busy as error:
        return JsonResponse({"error": str(error)}, status=429)
    if not signed:
        return JsonResponse({"error": "AVNI gave no link for this photo. Try again."}, status=502)
    return JsonResponse({"url": signed})


@view_required
@require_POST
def refresh_json(request):
    """Read the synced copy again for one slum. Makes no AVNI call."""
    value = str(body(request).get("slum") or "")
    slum = get_object_or_404(Slum, pk=int(value) if value.isdigit() else 0)
    if not slum.has_permission(request.user):
        return JsonResponse({"error": "This slum is outside your cities."}, status=403)
    counts = refresh.run(slum_ids=[slum.id])
    return JsonResponse({"counts": dict(counts)})


# -- household file -----------------------------------------------------------

@view_required
@require_GET
def household(request, slum_id, house):
    slum = get_object_or_404(Slum, pk=slum_id)
    if not slum.has_permission(request.user):
        raise Http404()
    key = normalize_household_number(house)
    items = [item for item in Item.objects.filter(slum=slum).exclude(household_uuid="").exclude(status=WITHDRAWN)
             .select_related("slum").order_by("-first_seen", "-id") if normalize_household_number(item.household_number) == key]
    if not items:
        raise Http404("Nothing of this household is being checked")
    uuid = items[0].household_uuid
    items = [item for item in items if item.household_uuid == uuid]
    cache, points = steps.chains(), present.points_by_kind()
    challans = {item.record_uuid: item for item in Item.objects.filter(
        slum=slum, kind=CHALLAN, record_uuid__in=[item.record_uuid for item in items if item.kind == CHALLAN_HOUSE]
    ).select_related("slum")}
    order = {AGREEMENT: 0, CHALLAN_HOUSE: 1, MONITORING: 2, FACTSHEET: 3}
    shown = []
    for item in sorted(items, key=lambda entry: (order[entry.kind], entry.phase, entry.pk)):
        row = present.item(item, request.user, cache, points)
        challan = challans.get(item.record_uuid) if item.kind == CHALLAN_HOUSE else None
        row["challan"] = present.item(challan, request.user, cache, points) if challan else None
        shown.append(row)
    entry = readiness.households(slum.id, {uuid}).get(uuid, {"lines": [], "ready": False, "exception": False})
    gaps = present.gaps(Gap.objects.filter(slum=slum, household_uuid=uuid).order_by("closed_on", "-first_seen"))
    texts = present.point_texts()
    ids = [item.pk for item in items] + [challan.pk for challan in challans.values()]
    history = [dict(present.event(event, texts), label=event.item.label)
               for event in Event.objects.filter(item_id__in=ids).select_related("user", "item").order_by("-id")]
    context = page_context(request, "household", [
        (slum.name, reverse("verification:slum", args=[slum.id])), ("House {}".format(items[0].household_number), "")])
    city_id = slum.electoral_ward.administrative_ward.city_id
    setting = scope.setting_for(city_id)
    phases = monitoring.by_household(slum.id, setting.verify_from if setting else None, {uuid}).get(uuid, {})
    watched = [dict(entry, phase=phase, detail=monitoring.detail(entry),
                    visit_item=present.item(entry["visit"], request.user, cache, points) if entry["visit"] else None)
               for phase, entry in sorted(phases.items())]
    context.update(
        desk_notes=desk_notes(uuid, slum.id), desk_link=present.desk_url(items[0], request.user) if items else "",
        watched=watched, household_uuid=uuid, can_link=decide.may_link(request.user, slum, city_id),
        links=MonitoringLink.objects.filter(household_uuid=uuid).select_related("user", "removed_by"),
        slum=slum, house=items[0].household_number, head=next((item.facts.get("head") for item in items if item.facts.get("head")), ""),
        items=shown, entry=entry, gaps=gaps, history=history,
        clearances=Clearance.objects.filter(slum=slum, household_number__in=[house, items[0].household_number]).select_related("sponsor_project", "user"),
    )
    return render(request, "verification/household.html", context)


def desk_notes(household_uuid, slum_id):
    """The Sanitation desk's notes on this household made in this slum, open ones first; none when the desk is not
    installed. Kept to the slum, so a note never shows in a city it was not written for."""
    try:
        from sanitation_desk.models import HouseholdNote
    except ImportError:
        return []
    return sorted(HouseholdNote.objects.filter(household_uuid=household_uuid, slum_id=slum_id).select_related("author", "closed_by"),
                  key=lambda note: (note.status != "open", -note.created_on.timestamp()))


@view_required
@require_GET
def visits_json(request, slum_id):
    """The slum's toilet monitoring visits, to pick one to link: this house's first."""
    from survey.models import Record
    from verification.services import facts as reader

    slum = get_object_or_404(Slum, pk=slum_id)
    if not slum.has_permission(request.user):
        raise Http404()
    house = normalize_household_number(request.GET.get("house", ""))
    rows = list(Record.objects.filter(slum=slum, kind="encounter", encounter_type=reader.MONITORING_FORM, is_voided=False)
                .order_by("-record_datetime").values("id", "external_id", "household_number", "record_datetime")[:400])
    answers = reader.read([row["id"] for row in rows], (reader.MONITOR_PROJECT, reader.MONITOR_PHASES, reader.MONITOR_PHOTO))
    found = []
    for row in rows:
        own = answers[row["id"]]
        if reader.text(own, reader.MONITOR_PROJECT) == "MHM":
            continue
        number = normalize_household_number(row["household_number"]) or ""
        found.append({
            "uuid": row["external_id"], "house": number, "this_house": number == house,
            "day": present.shown_moment(row["record_datetime"])[:10],
            "phases": [reader.MONITOR_TICKS[value] for value in reader.texts(own, reader.MONITOR_PHASES) if value in reader.MONITOR_TICKS],
            "photos": len(reader.texts(own, reader.MONITOR_PHOTO)),
        })
    found.sort(key=lambda visit: not visit["this_house"])
    return JsonResponse({"visits": found})


@view_required
@require_POST
def link_json(request, slum_id):
    slum = get_object_or_404(Slum, pk=slum_id)
    if not slum.has_permission(request.user):
        raise Http404()
    data = body(request)
    try:
        decide.link_visit(request.user, slum, str(data.get("household") or ""), str(data.get("visit") or ""),
                          [str(phase) for phase in data.get("phases") or [] if isinstance(phase, str)], str(data.get("comment") or ""))
    except decide.Refused as error:
        return refused(error)
    return JsonResponse({"ok": True})


@view_required
@require_POST
def unlink_json(request, pk):
    link = get_object_or_404(in_cities(MonitoringLink.objects.all(), request.user), pk=pk)
    try:
        decide.unlink_visit(request.user, link.pk, str(body(request).get("reason") or ""))
    except decide.Refused as error:
        return refused(error)
    return JsonResponse({"ok": True})


# -- slum register ------------------------------------------------------------

def register_rows(slum):
    """One row per household in scope: agreement, each phase's challan, factsheet, each phase's monitoring, ready or not."""
    rows = []
    for entry in readiness.households(slum.id).values():
        cells = {line["key"]: line for line in entry["lines"] if line["key"] != "gap"}
        rows.append({
            "uuid": entry["uuid"], "number": entry["number"], "ready": entry["ready"], "exception": entry["exception"],
            "cells": [cells.get(key) for key in ("agreement", "p1", "p2", "p3", "st", "factsheet") + MONITOR_KEYS],
            "gaps": [line for line in entry["lines"] if line["key"] == "gap"],
        })
    return sorted(rows, key=lambda row: (len(row["number"]), row["number"]))


@view_required
@require_GET
def slum_register(request, slum_id):
    slum = get_object_or_404(Slum, pk=slum_id)
    if not slum.has_permission(request.user):
        raise Http404()
    rows = register_rows(slum)
    show = request.GET.get("show", "")
    if show == "not_ready":
        rows = [row for row in rows if not row["ready"]]
    elif show == "gaps":
        rows = [row for row in rows if row["gaps"] or any(cell and cell["state"] == "missing" for cell in row["cells"])]
    elif show == "rejected":
        rows = [row for row in rows if any(cell and cell["state"] == REJECTED for cell in row["cells"])]
    elif show == "monitoring":
        rows = [row for row in rows if any(cell and cell["key"] in MONITOR_KEYS and cell["state"] not in ("ok", "exception")
                                           for cell in row["cells"])]
    if request.GET.get("format") == "csv":
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="verification-slum-{}.csv"'.format(slum.id)
        writer = csv.writer(response)
        writer.writerow(["House", "Agreement", "Phase 1", "Phase 2", "Door", "Septic tank", "Factsheet"] + list(MONITOR_NAMES) + ["Ready for donor"])
        for row in rows:
            writer.writerow([cell(value) for value in [row["number"]] + [present_state(entry) for entry in row["cells"]] + ["Yes" if row["ready"] else "No"]])
        return response
    context = page_context(request, "register", [(slum.name, "")])
    context.update(slum=slum, rows=rows, show=show, phases=("Agreement", "Phase 1", "Phase 2", "Door", "Septic tank", "Factsheet") + MONITOR_NAMES)
    return render(request, "verification/slum.html", context)


MONITOR_KEYS = ("m_p1", "m_p2", "m_p3")
MONITOR_NAMES = ("Phase 1 monitoring", "Phase 2 monitoring", "Door monitoring")


def present_state(cell):
    if cell is None:
        return "Not due"
    name = readiness.STATE_NAMES.get(cell["state"], cell["state"])
    return "{}{}".format(name, " ({})".format(cell["detail"]) if cell["detail"] else "")


# -- tasks and history --------------------------------------------------------

def challan_key(item):
    return item.record_uuid if item.kind in (CHALLAN, CHALLAN_HOUSE) else None


def task_rows(items, user, cache, one, extra=lambda item: {}):
    """One row per paper; unless `one`, a challan and the houses on it share one row, with the houses listed. When
    only houses matched the list (the challan itself did not), the row's state is theirs, not the challan's."""
    sent_back = steps.sent_back_challans()

    def shown(item):
        return dict(present.item(item, user, cache, {}, sent_back=sent_back), houses=[], **extra(item))

    if one:
        return [shown(item) for item in items]
    keys = {challan_key(item) for item in items} - {None}
    heads = {row.record_uuid: row for row in in_cities(
        Item.objects.filter(kind=CHALLAN, record_uuid__in=keys).exclude(status=WITHDRAWN).select_related("slum"), user)}
    rows, groups = [], {}
    for item in items:
        key = challan_key(item)
        if key not in heads:
            rows.append(shown(item))
            continue
        group = groups.get(key)
        if group is None:
            group = groups[key] = dict(present.item(heads[key], user, cache, {}, sent_back=sent_back), houses=[],
                                       matched=[], own=False)
            rows.append(group)
        for name, value in extra(item).items():
            group[name] = group.get(name) or value
        if item.kind == CHALLAN:
            group["own"] = True
        else:
            group["matched"].append(item)
            group["houses"].append({"house": item.household_number or "?", "status": item.status,
                                    "status_name": present.SHOWN_STATUS[item.status]})
    for group in groups.values():
        matched = group.pop("matched")
        if not group.pop("own") and matched:
            first = present.item(matched[0], user, cache, {}, sent_back=sent_back)
            for name in ("status", "status_name", "exception", "level", "can", "waiting_days"):
                group[name] = first[name]
            group["rejected_on"] = present.shown_moment(max(
                (item.rejected_on for item in matched if item.status == REJECTED and item.rejected_on), default=None))
    return rows


JOINED = ("verified", "verified_exception")


def grouped_events(rows):
    """Verifications done together on one challan and its houses (one person, same level, within two minutes) as one
    row. Rejections, notes and everything else stay one line each, so each reason stays with its paper."""
    merged = []
    for row in rows:
        last = merged[-1] if merged else None
        if (last and row["kind"] in JOINED and row["group"] and row["user_id"] and last["group"] == row["group"]
                and last["user_id"] == row["user_id"] and last["kind"] == row["kind"] and last["level"] == row["level"]
                and abs((last["at"] - row["at"]).total_seconds()) <= 120):
            if row["house"] and row["house"] not in last["houses"]:
                last["houses"].append(row["house"])
            if row["is_challan"]:
                last["label"], last["item"] = row["label"], row["item"]
            for reason in row["wrong"]:
                if reason not in last["wrong"]:
                    last["wrong"].append(reason)
            if row["comment"] and row["comment"] not in last["comments"]:
                last["comments"].append(row["comment"])
                last["comment"] = "; ".join(last["comments"])
            for change in row["changes"]:
                if change not in last["changes"]:
                    last["changes"].append(change)
            continue
        merged.append(dict(row, label=row["challan_label"] or row["label"], houses=[row["house"]] if row["house"] else [],
                           wrong=list(row["wrong"]), changes=list(row["changes"]),
                           comments=[row["comment"]] if row["comment"] else []))
    return merged


def event_row(event, texts):
    """One line of history. A house line keeps its own label ("House 42 on challan 351") for the one-line view and
    names its challan for the grouped view."""
    item = event.item
    house = item.kind == CHALLAN_HOUSE
    return dict(present.event(event, texts), label=item.label, slum=item.slum.name, item=item.pk, at=event.created_on,
                user_id=event.user_id, group=challan_key(item), is_challan=item.kind == CHALLAN,
                house=item.household_number if house else "",
                challan_label="Challan {}".format(item.info.get("challan") or "(no number)") if house else "")


@view_required
@require_GET
def tasks(request):
    user, tab = request.user, request.GET.get("tab") or "mine"
    one = request.GET.get("one") == "1"
    cache = steps.chains()
    items = in_cities(Item.objects.exclude(status=WITHDRAWN).select_related("slum"), user)
    gaps = in_cities(Gap.objects.select_related("slum", "excepted_by"), user)
    context = page_context(request, "tasks", [("Tasks and history", "")])
    from invoices import requests as invoice_requests

    changes, checks = invoice_requests.open_for(user), invoice_requests.open_checks_for(user)
    context["accounts_count"] = len(changes) + len(checks)
    if tab == "accounts":
        return render(request, "verification/tasks_accounts.html", dict(context, tab=tab, changes=changes, checks=checks))
    if tab == "mine":
        waiting = queue.waiting_for(user, list(items.filter(status__in=OPEN_STATUSES).order_by("due_since")), cache)
        rows = task_rows(waiting, user, cache, one, lambda item: {"overdue": queue.overdue(item, cache)})
    elif tab == "sent_back":
        rows = task_rows(list(items.filter(status=REJECTED).order_by("rejected_on")), user, cache, one)
    elif tab == "exceptions":
        rows = task_rows(list(items.filter(exception=True).order_by("-decided_on")), user, cache, one)
    elif tab == "gaps":
        closed = request.GET.get("closed") == "1"
        found = gaps.filter(closed_on__isnull=not closed).order_by("first_seen")
        found = list(found if closed else still_missing(found))
        rows = [dict(view, slum=gap.slum.name, slum_id=gap.slum_id) for gap, view in zip(found, present.gaps(found))]
        context["closed"] = closed
    else:
        events = Event.objects.filter(item__in=items).select_related("user", "item", "item__slum").order_by("-id")
        if tab == "done":
            events = events.filter(user=user, kind__in=DECISIONS)
        else:
            tab = "all"
            if request.GET.get("kind") in KIND_NAMES:
                events = events.filter(item__kind=request.GET["kind"])
            if request.GET.get("what") in EVENT_NAMES:
                events = events.filter(kind=request.GET["what"])
            if (request.GET.get("city") or "").isdigit():
                events = events.filter(item__city_id=request.GET["city"])
            if request.GET.get("who"):
                events = events.filter(user__username__icontains=request.GET["who"])
        if request.GET.get("format") == "csv":
            return history_csv(events)
        texts = present.point_texts()
        context["pager"] = Paginator(events, 100).get_page(request.GET.get("page"))
        rows = [event_row(event, texts) for event in context["pager"]]
        if not one:
            rows = grouped_events(rows)
    keep = request.GET.copy()
    keep.pop("page", None)
    keep.pop("one", None)
    keep["tab"] = tab
    context.update(tab=tab, rows=rows, one=one, keep=keep.urlencode(), kinds=KIND_NAMES.items(), whats=EVENT_NAMES.items())
    return render(request, "verification/tasks.html", context)


def cell(value):
    """A value as a spreadsheet will show it: text that starts like a formula is kept as text."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def history_csv(events):
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="verification-history.csv"'
    writer = csv.writer(response)
    writer.writerow(["When", "What", "Item", "Slum", "House", "Level", "Who", "Category", "Comment", "Points not right"])
    texts = present.point_texts()
    for event in events.iterator():
        row = present.event(event, texts)
        writer.writerow([cell(value) for value in (row["when"], row["kind_name"], event.item.label, event.item.slum.name,
                         event.item.household_number, row["level"], row["who"], row["category"], row["comment"], "; ".join(row["wrong"]))])
    return response


@view_required
@require_GET
def city_report(request, city_id):
    """The audit workbook of one city the user covers."""
    allowed = city_ids(request.user)
    city = get_object_or_404(City, pk=city_id)
    if allowed is not None and city.id not in allowed:
        raise Http404()
    name, content = report.workbook(city)
    response = HttpResponse(content, content_type=report.XLSX)
    response["Content-Disposition"] = 'attachment; filename="{}"'.format(name)
    return response


# -- overview -----------------------------------------------------------------

CHALLAN_FILTERS = ("q", "slum", "city", "phase", "sponsor", "vendor", "check", "bill")


@view_required
@require_GET
def challans(request):
    """Every challan of the user's cities with its check and bill; search by number, filters for the rest."""
    from invoices.access import is_accounts
    from sanitation_desk.permissions import can_open

    filters = {key: (request.GET.get(key) or "").strip()[:200] for key in CHALLAN_FILTERS}
    every = all_challans.rows_for(request.user)
    not_given = [(all_challans.NOT_GIVEN, "Not given")]
    city_names = City.objects.filter(pk__in={row["city_id"] for row in every}).order_by("name__city_name").values_list(
        "id", "name__city_name")
    choices = (
        ("city", "City", "Every city", [(str(pk), name) for pk, name in city_names]),
        ("phase", "Phase", "Every phase", PHASE_NAMES.items()),
        ("sponsor", "Sponsor", "Every sponsor", not_given + [(name, name) for name in sorted({n for row in every for n in row["sponsors"]})]),
        ("vendor", "Vendor", "Every vendor", not_given + [(name, name) for name in sorted({n for row in every for n in row["vendors"]})]),
        ("check", "Check", "Any status", all_challans.CHECKS),
        ("bill", "Bill", "Billed or not", all_challans.BILLS),
    )
    keep = request.GET.copy()
    keep.pop("page", None)
    context = page_context(request, "challans", [("All challans", "")])
    context.update(
        filters=filters, filtered=any(filters.values()), total=len(every), keep=keep.urlencode(),
        slum_names=sorted({row["slum"] for row in every}),
        selects=[{"name": name, "label": label, "every": blank, "options": options, "value": filters[name]}
                 for name, label, blank, options in choices],
        pager=Paginator(all_challans.narrowed(every, filters), 50).get_page(request.GET.get("page")),
        opens_bills=is_accounts(request.user), opens_desk=can_open(request.user))
    return render(request, "verification/challans.html", context)


def missing_filters(request):
    """The Missing page's filters from the address: city, slum (id or name search), house, kind, dates."""
    def value(key):
        return (request.GET.get(key) or "").strip()[:100]

    found = {"city": value("city"), "slum": value("slum"), "q": value("q"), "house": value("house"), "kind": value("kind"),
             "view": "check" if value("view") == "check" else "missing"}
    return dict(found, **missing_list.date_filter(value("cycle"), value("from"), value("to"), missing_cycles()))


def missing_cycles():
    return cycles.cycles_from(build.floor_day(), timezone.localdate())


def narrowed(rows, filters):
    if filters["city"].isdecimal() and len(filters["city"]) <= 9:
        rows = rows.filter(city_id=int(filters["city"]))
    if filters["q"]:
        rows = rows.filter(slum__name__icontains=filters["q"])
    elif filters["slum"].isdecimal() and len(filters["slum"]) <= 9:
        rows = rows.filter(slum_id=int(filters["slum"]))
    if filters["house"]:
        rows = rows.filter(household_number__iexact=filters["house"])
    return rows


@view_required
@require_GET
def missing(request):
    """Everything missing, household by household (what the header button counts), and the papers still to check;
    filters for city, slum (search), house, kind and dates (billing cycle or custom); missing papers can be accepted as exceptions several at a time.
    `format=xlsx` downloads everything the filters show, not only the page on screen."""
    filters = missing_filters(request)
    items = narrowed(in_cities(Item.objects.filter(status__in=OPEN_STATUSES).select_related("slum", "city__name"), request.user), filters)
    gaps = narrowed(in_cities(Gap.objects.filter(closed_on__isnull=True).select_related("slum", "city__name"), request.user), filters)
    came_in_daily = in_daily(gaps)
    if filters["kind"] == IN_DAILY:
        gaps = gaps.filter(pk__in=came_in_daily)
    else:
        gaps = gaps.exclude(pk__in=came_in_daily)
        if filters["kind"] in dict(SHOWN_KINDS):
            gaps = gaps.filter(kind=filters["kind"])
    items = missing_list.within(items, missing_list.item_days, filters["start"], filters["end"])
    gaps = missing_list.within(gaps, missing_list.gap_days, filters["start"], filters["end"])
    if request.GET.get("format") == "xlsx":
        return missing_xlsx(filters, items, gaps)
    every_gap = in_cities(Gap.objects.filter(closed_on__isnull=True), request.user)
    every_item = in_cities(Item.objects.filter(status__in=OPEN_STATUSES), request.user)
    city_ids_with = set(every_gap.order_by().values_list("city_id", flat=True).distinct()) | set(
        every_item.order_by().values_list("city_id", flat=True).distinct())
    context = page_context(request, "missing", [("Missing and to check", "")])
    keep = request.GET.copy()
    keep.pop("page", None)
    keep.pop("view", None)
    filtered = keep.urlencode()
    keep["view"] = filters["view"]
    context.update(filters=filters, kinds=SHOWN_KINDS, keep=keep.urlencode(), filtered=filtered,
                   cycle_options=[(cycle.start.isoformat(), cycles.label(cycle)) for cycle in missing_cycles()],
                   city_options=City.objects.filter(pk__in=city_ids_with).select_related("name").order_by("name__city_name"),
                   slum_names=sorted(set(every_gap.values_list("slum__name", flat=True)) |
                                     set(every_item.values_list("slum__name", flat=True))),
                   missing_total=gaps.count(), check_total=items.count(), can_accept=steps.accepts_gaps(request.user), can_note=steps.notes_gaps(request.user),
                   came_in_daily=len(came_in_daily), showing_daily=filters["kind"] == IN_DAILY)
    if filters["view"] == "check":
        rows = missing_list.check_rows(items)
        context["pager"] = Paginator(rows, 100).get_page(request.GET.get("page"))
        return render(request, "verification/missing.html", context)
    rows = missing_list.missing_households(gaps)
    context["pager"] = Paginator(rows, 50).get_page(request.GET.get("page"))
    context["households_total"] = len(rows)
    return render(request, "verification/missing.html", context)


def missing_xlsx(filters, items, gaps):
    rows = missing_list.check_rows(items) if filters["view"] == "check" else missing_list.missing_households(gaps)
    chosen = filters["city"].isdecimal() and len(filters["city"]) <= 9
    city = City.objects.filter(pk=int(filters["city"])).select_related("name").first() if chosen else None
    if filters["slum"] and not filters["q"]:
        slum = Slum.objects.filter(pk=int(filters["slum"])).first() if filters["slum"].isdecimal() and len(filters["slum"]) <= 9 else None
        filters = dict(filters, q=slum.name if slum else "")
    name, content = missing_list.workbook(filters, rows, str(city) if city else "", freshness())
    response = HttpResponse(content, content_type=report.XLSX)
    response["Content-Disposition"] = 'attachment; filename="{}"'.format(name)
    return response


def for_ticked_gaps(request, act, done_words):
    """Run `act(gap id)` on every ticked missing paper, one decision each, say what was done and go back to the list."""
    from django.contrib import messages
    from django.shortcuts import redirect

    ids = [value for value in request.POST.getlist("gap") if value.isdecimal() and len(value) <= 9][:500]
    done, refusals = 0, []
    for pk in ids:
        gap = in_cities(Gap.objects.all(), request.user).filter(pk=int(pk)).first()
        if gap is None:
            continue
        try:
            act(gap.pk)
            done += 1
        except decide.Refused as error:
            refusals.append("house {}: {}".format(gap.household_number or "-", error))
    if not ids:
        messages.error(request, "Tick at least one missing paper first.")
    if done:
        messages.success(request, done_words(done))
    if refusals:
        messages.error(request, "Not saved: " + "; ".join(refusals[:5]) + (" and {} more".format(len(refusals) - 5)
                                                                           if len(refusals) > 5 else ""))
    back = request.POST.get("back", "")
    return redirect(reverse("verification:missing") + ("?" + back if back and "//" not in back and "\\" not in back else ""))


@view_required
@require_POST
def missing_accept(request):
    """Accept the ticked missing papers as exceptions, each with the same category and reason."""
    category, reason = request.POST.get("category", ""), request.POST.get("reason", "")
    return for_ticked_gaps(request, lambda pk: decide.accept_gap(request.user, pk, category, reason),
                           lambda done: "{} accepted as exception{}.".format(done, "" if done == 1 else "s"))


@view_required
@require_POST
def missing_note(request):
    """Write the same note to the city team on every ticked missing paper."""
    text = request.POST.get("reason", "")
    return for_ticked_gaps(request, lambda pk: decide.note_gap(request.user, pk, text),
                           lambda done: "Note saved on {} paper{}. It goes in the city team's next mail.".format(done, "" if done == 1 else "s"))


@view_required
@require_GET
def overview(request):
    context = page_context(request, "overview", [("Overview", "")])
    context.update(figures.overview(request.user))
    return render(request, "verification/overview.html", context)
