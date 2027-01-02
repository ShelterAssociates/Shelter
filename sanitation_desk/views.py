"""The sanitation desk: pages and JSON endpoints. Internal only; nothing here is public.

Every view needs a login and the data team's groups; saving needs the AVNI
write group. A slum is always checked against the user's cities on the server,
whatever the browser sent.
"""

import csv
import json
import logging
import math
import re

import requests

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import DatabaseError
from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET, require_POST

from avni.client import AvniError, client
from avni_console.services.locks import TRACKING as TRACKING_FORM_UUID
from master.models import Slum
from survey.models import Record
from mastersheet.sheet_views import place, slum_index
from sanitation_desk import permissions
from sanitation_desk.models import (MIN_REASON_LENGTH, REASON_CATEGORIES, RECORD_STATUSES, SET_STATUSES, SOURCES,
                                    ChangeSet, FormRuleSnapshot, HouseholdNote, RecordChange, ShiftedChallan, SlumSync)
from avni import paths
from avni_console.services import payload
from avni.models import AvniForm
from utils import day_range
from utils.asked import as_id, plain_text
from verification.services import list_files
from sanitation_desk.services import (batching, budget, copy_sync, daily_rules, days, entries, live, old_date, old_date_upload,
                                      register, rule_history, safe_write, shifted_challans, slum_view, tracking, tracking_plan,
                                      visibility)

logger = logging.getLogger(__name__)

LOGIN = "/accounts/login/"
PAGE_SIZE = 30
RECENT = 8
UUID = re.compile(r"^[0-9A-Za-z-]{1,100}$")
FORMULA_STARTS = ("=", "+", "-", "@")


# -- helpers --------------------------------------------------------------------

def api():
    return budget.Api(client())


def permitted_slum(request, slum_id):
    slum = get_object_or_404(Slum.objects.select_related("electoral_ward__administrative_ward__city__name"), pk=slum_id)
    if not permissions.slum_allowed(request.user, slum):
        raise PermissionDenied
    return slum


def allowed_slum_ids(user):
    """None for a superuser (every slum); otherwise the ids of the slums in the user's cities."""
    if user.is_superuser:
        return None
    return [row["id"] for row in slum_index(user)]


def visible_sets(user):
    rows = ChangeSet.objects.exclude(status="draft").select_related("user", "slum")
    ids = allowed_slum_ids(user)
    return rows if ids is None else rows.filter(slum_id__in=ids)


def body_of(request):
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        data = {}
    return data if isinstance(data, dict) else {}


def problem(message, status, **extra):
    return JsonResponse(dict({"error": message}, **extra), status=status)


def answering_avni(view):
    """Turn AVNI being slow, down or over budget into a plain JSON message instead of a 500."""
    def guarded(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except budget.Busy as exc:
            return problem(str(exc), 429)
        except AvniError as exc:
            return problem("AVNI did not answer as expected ({}). Nothing was changed. Try again.".format(exc.status_code), 502)
        except safe_write.Refused as exc:
            return problem(str(exc), 400, redo=exc.redo)
        except Moved as exc:
            return problem(str(exc), 409)
        except AvniForm.DoesNotExist:
            return problem("The web app does not have this form from AVNI yet. Run the AVNI form cache refresh, then try again.", 503)
        except (requests.exceptions.RequestException, OSError) as exc:
            logger.warning("Sanitation desk: AVNI not reached: %s", exc)
            return problem("AVNI could not be reached from the server (no connection or no answer). "
                           "Nothing was changed. Try again in a moment.", 502)
    guarded.__name__ = view.__name__
    guarded.__doc__ = view.__doc__
    return guarded


def asked_day(asked, key):
    try:
        return parse_date(asked.get(key, "") or "")
    except ValueError:      # a real-looking date that does not exist, such as 30-02
        return None


def stamp(moment):
    """Every time on the desk is written the same way: DD-MM-YYYY HH:MM, India time."""
    return timezone.localtime(moment).strftime("%d-%m-%Y %H:%M") if moment else ""


def house_keys(numbers):
    """House or challan numbers as they are compared, blanks left out. The same rule as houseKey in match.js."""
    from mastersheet.sheet.legacy import normalize_household_number

    return {normalize_household_number("".join(str(number).split())).upper() for number in numbers if str(number or "").strip()}


def house_change_sets(text):
    """Change sets that touched a house with this number: whole numbers, so 42 is 0042 and never 142 or 420."""
    keys, found = house_keys(slum_view.split_numbers(text)), set()
    for change_set_id, numbers in RecordChange.objects.exclude(household_numbers="").values_list("change_set_id", "household_numbers"):
        if keys & house_keys(numbers.split(",")):
            found.add(change_set_id)
    return found


def set_row(change_set):
    return {
        "id": change_set.pk, "when": stamp(change_set.confirmed_on or change_set.created_on),
        "who": change_set.user.username if change_set.user else "", "source": change_set.get_source_display(),
        "slum": change_set.slum.name if change_set.slum else "", "reason": change_set.reason,
        "category": change_set.get_reason_category_display(), "status": change_set.status,
        "status_label": change_set.get_status_display(), "summary": change_set.summary, "dry_run": change_set.dry_run,
        "records": change_set.record_count, "url": reverse("sanitation_desk:change_detail", args=[change_set.pk]),
    }


def result_of(change_set):
    data = set_row(change_set)
    data["records"] = [{
        "id": record.pk, "record_uuid": record.record_uuid, "label": record.label, "status": record.status,
        "status_label": record.get_status_display(),
        "error": record.error,
    } for record in change_set.records.all()]
    return data


def note_row(note):
    return {
        "id": note.pk, "household_uuid": note.household_uuid, "household_number": note.household_number,
        "text": note.text, "author": note.author.username if note.author else "", "when": stamp(note.created_on),
        "status": note.status, "record_uuid": note.record_uuid, "change_set": note.change_set_id,
    }


def desk_config(request, slum=None):
    form = register.form() if slum is not None else None
    config = {
        "can_save": permissions.can_save(request.user),
        "writes_enabled": safe_write.writes_enabled(request.user),
        "categories": [list(pair) for pair in REASON_CATEGORIES],
        "min_reason": MIN_REASON_LENGTH,
        "phases": list(register.PHASES),
        "materials": {phase: register.materials(phase, form) for phase in register.ITEMS} if form else {},
        "inline_limit": safe_write.inline_limit(), "review_minutes": safe_write.PREVIEW_MINUTES,
        "max_records": int(getattr(settings, "SANITATION_DESK_MAX_RECORDS", 100)),
        "ranges": day_range.ranges(day_range.options()),
        "urls": {"home": reverse("sanitation_desk:home"), "confirm": reverse("sanitation_desk:confirm"),
                 "changes": reverse("sanitation_desk:changes")},
        "old_date": {"flag": old_date.FLAG, "kinds": list(old_date.KINDS), "min": old_date.MIN_DAYS, "max": old_date.MAX_DAYS,
                     "default": old_date.DEFAULT_DAYS, "category": old_date.CATEGORY},
    }
    if config["can_save"]:       # the file upload is offered only to those who can save
        config["urls"].update({"old_date": reverse("sanitation_desk:old_date"), "old_date_check": reverse("sanitation_desk:old_date_check"),
                               "old_date_apply": reverse("sanitation_desk:old_date_apply")})
    if slum is not None:
        config["slum"] = place(slum)
        config["urls"].update({
            "page": reverse("sanitation_desk:slum", args=[slum.id]),
            "challans": reverse("sanitation_desk:challans_json", args=[slum.id]),
            "challan": reverse("sanitation_desk:challan_json", args=[slum.id, "UUID"]),
            "candidates": reverse("sanitation_desk:candidates_json", args=[slum.id, "UUID"]),
            "resolve": reverse("sanitation_desk:resolve_json", args=[slum.id]),
            "preview": reverse("sanitation_desk:preview", args=[slum.id]),
            "batches": reverse("sanitation_desk:batches", args=[slum.id]),
            "notes": reverse("sanitation_desk:notes_json", args=[slum.id]),
            "note_add": reverse("sanitation_desk:note_add", args=[slum.id]),
            "note_done": reverse("sanitation_desk:note_done", args=[0]),
            "revert": reverse("sanitation_desk:revert", args=[0]),
            "sync": reverse("sanitation_desk:sync", args=[slum.id]),
            "latest": reverse("sanitation_desk:latest", args=[slum.id, "KIND", "UUID"]),
            "slum_changes": reverse("sanitation_desk:changes_json", args=[slum.id]),
            "households": reverse("sanitation_desk:households_json", args=[slum.id]),
            "entry": reverse("sanitation_desk:entry_json", args=[slum.id, "KIND", "UUID"]),
        })
    return config


# -- pages ----------------------------------------------------------------------

@login_required(login_url=LOGIN)
@permissions.desk_required
@require_GET
def home(request):
    mine = list(visible_sets(request.user).filter(user=request.user)[:40])
    recent_slums, seen = [], set()
    for change_set in mine:
        if change_set.slum_id and change_set.slum_id not in seen:
            seen.add(change_set.slum_id)
            recent_slums.append({"id": change_set.slum_id, "name": change_set.slum.name, "when": stamp(change_set.created_on)})
    notes = HouseholdNote.objects.filter(status="open").select_related("slum", "author")
    ids = allowed_slum_ids(request.user)
    if ids is not None:
        notes = notes.filter(slum_id__in=ids)
    return render(request, "sanitation_desk/home.html", {
        "slum_index": slum_index(request.user), "recent_slums": recent_slums[:RECENT],
        "recent_changes": [set_row(change_set) for change_set in mine[:RECENT]],
        "open_notes": notes[:RECENT], "config": desk_config(request), "title": "Sanitation desk",
    })


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_GET
def slum(request, slum_id):
    chosen = permitted_slum(request, slum_id)
    try:
        config = desk_config(request, chosen)
    except AvniForm.DoesNotExist:       # a new server before its first form cache refresh
        return render(request, "sanitation_desk/not_ready.html", {"title": chosen.name, "slum_index": slum_index(request.user)})
    return render(request, "sanitation_desk/slum.html", {
        "slum": chosen, "title": chosen.name, "place": place(chosen), "slum_index": slum_index(request.user),
        "config": config, "locations": slum_view.locations(chosen), "day_range_options": day_range.options(),
    })


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_GET
def changes(request):
    rows = visible_sets(request.user)
    asked = request.GET
    if as_id(asked.get("slum")):
        rows = rows.filter(slum_id=as_id(asked["slum"]))
    if as_id(asked.get("who")):
        rows = rows.filter(user_id=as_id(asked["who"]))
    if asked.get("status") in dict(SET_STATUSES):
        rows = rows.filter(status=asked["status"])
    if asked.get("source") in dict(SOURCES):
        rows = rows.filter(source=asked["source"])
    if asked.get("house", "").strip():
        rows = rows.filter(pk__in=house_change_sets(asked["house"]))
    if plain_text(asked.get("record")):
        text = plain_text(asked["record"])
        rows = rows.filter(Q(records__label__icontains=text) | Q(records__record_uuid=text))
    given = asked.copy()
    if "cycle" not in asked and (asked.get("from") or asked.get("to")):      # links saved before the cycles
        given["cycle"] = day_range.CUSTOM
    days_asked, problems = day_range.context(given), []
    start, end = days_asked["day_range"]["since"], days_asked["day_range"]["until"]
    for key in ("from", "to"):
        if given.get("cycle") == day_range.CUSTOM and asked.get(key) and asked_day(asked, key) is None:
            problems.append("“{}” is not a date. Use the date picker, or write it as YYYY-MM-DD.".format(asked[key]))
    if start:       # the day a change was saved (or reviewed, for one never saved)
        rows = rows.filter(Q(confirmed_on__date__gte=start) | Q(confirmed_on__isnull=True, created_on__date__gte=start))
    if end:
        rows = rows.filter(Q(confirmed_on__date__lte=end) | Q(confirmed_on__isnull=True, created_on__date__lte=end))
    rows = rows.distinct()
    if asked.get("format") == "csv":
        return changes_csv(rows)
    if asked.get("format") == "xlsx":
        return changes_file(request, rows, days_asked["day_range"]["dates"])
    page = Paginator(rows, PAGE_SIZE).get_page(asked.get("page"))
    query = asked.copy()
    for key in ("page", "format"):
        query.pop(key, None)
    users = get_user_model().objects.filter(pk__in=visible_sets(request.user).values("user_id")).order_by("username")
    return render(request, "sanitation_desk/changes.html", dict(days_asked, **{
        "date_problems": problems, "page": page, "rows": [set_row(change_set) for change_set in page.object_list], "asked": asked,
        "query": query.urlencode(), "users": users, "statuses": SET_STATUSES[1:], "sources": SOURCES,
        "slum_index": slum_index(request.user), "config": desk_config(request), "title": "Change log",
    }))


def changes_file(request, rows, dates):
    """The change log as its filters show it, every page."""
    asked = request.GET
    slums = {str(row["id"]): row["name"] for row in slum_index(request.user)}
    lines = [[row["id"], row["when"], row["who"], row["slum"], row["source"], row["records"], row["category"], row["reason"],
              row["status_label"] + (" (dry run)" if row["dry_run"] else ""), row["summary"]] for row in map(set_row, rows)]
    people = dict(rows.values_list("user_id", "user__username").order_by())
    used = [["Slum", slums.get(asked.get("slum"), asked.get("slum") or "All slums")], ["House number", asked.get("house", "").strip() or "Any"],
            ["Challan number or uuid", asked.get("record", "").strip() or "Any"],
            ["Who", people.get(as_id(asked.get("who")), asked["who"]) if as_id(asked.get("who")) else "Anyone"],
            ["Result", dict(SET_STATUSES).get(asked.get("status"), "Any result")],
            ["Screen", dict(SOURCES).get(asked.get("source"), "Every screen")], ["Date of the change", dates or "Every date"]]
    return list_files.answer("sanitation-desk-changes", [("Change log", CHANGE_COLUMNS, lines)], used)


CHANGE_COLUMNS = (("Change", 10), ("When", 18), ("Who", 18), ("Slum", 30), ("Screen", 24), ("Records", 10), ("Reason category", 26), ("Reason", 60),
                  ("Result", 24), ("Summary", 60))
CSV_LIMIT = 5000


def changes_csv(rows):
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="sanitation-desk-changes.csv"'
    writer = csv.writer(response)
    writer.writerow(["Change", "When", "Who", "Slum", "Screen", "Reason category", "Reason", "Dry run", "Record",
                     "Record result", "Error", "Question", "Action", "Old value", "New value", "Automatic"])
    total = rows.count()
    for change_set in rows.prefetch_related("records__fields")[:CSV_LIMIT]:
        head = [change_set.pk, stamp(change_set.confirmed_on or change_set.created_on),
                change_set.user.username if change_set.user else "", change_set.slum.name if change_set.slum else "",
                change_set.get_source_display(), change_set.get_reason_category_display(), change_set.reason,
                "yes" if change_set.dry_run else "no"]
        for record in change_set.records.all():
            fields = list(record.fields.all()) or [None]
            for field in fields:
                tail = ["", "", "", "", ""] if field is None else [
                    field.concept_name, field.get_action_display(), shown(field.old_value), shown(field.new_value),
                    "yes" if field.automatic else "no"]
                writer.writerow([safe_cell(cell) for cell in head + [record.label, record.get_status_display(), record.error] + tail])
    if total > CSV_LIMIT:
        writer.writerow(["Only the newest {} of {} changes are in this file. Narrow the filters to get the rest.".format(CSV_LIMIT, total)])
    return response


def safe_cell(cell):
    """A spreadsheet runs a cell that starts with = + - or @ as a formula; such text is quoted."""
    return "'" + cell if isinstance(cell, str) and cell.startswith(FORMULA_STARTS) else cell


def shown(value):
    """A logged value as text: a household as its number, a list comma-separated."""
    if value is None:
        return ""
    if isinstance(value, dict) and "number" in value:
        return str(value["number"])
    if isinstance(value, list):
        return ", ".join(shown(item) for item in value)
    return str(value)


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_GET
def change_detail(request, pk):
    change_set = get_object_or_404(ChangeSet.objects.exclude(status="draft").select_related("user", "slum"), pk=pk)
    if change_set.slum and not permissions.slum_allowed(request.user, change_set.slum):
        raise PermissionDenied
    if change_set.slum is None and not request.user.is_superuser and change_set.user_id != request.user.id:
        raise PermissionDenied
    records = []
    for record in change_set.records.prefetch_related("fields"):
        records.append({
            "row": record, "unknown": record.status in ("pending", "written"),
            "fields": [{"concept": field.concept_name, "action": field.get_action_display(), "old": shown(field.old_value),
                        "new": shown(field.new_value), "automatic": field.automatic, "kind": field.action}
                       for field in record.fields.all()],
        })
    return render(request, "sanitation_desk/change_detail.html", {
        "change": change_set, "title": "Change #{}".format(change_set.pk), "row": set_row(change_set), "records": records, "notes": change_set.notes.all(),
        "config": desk_config(request), "can_save": permissions.can_save(request.user),
        "slum_index": slum_index(request.user),
    })


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_GET
def rules(request):
    forms = list(FormRuleSnapshot.objects.order_by("form_name").values_list("form_uuid", "form_name").distinct())
    known = dict(forms)
    chosen = request.GET.get("form") if request.GET.get("form") in known else (
        register.FORM_UUID if register.FORM_UUID in known else (forms[0][0] if forms else ""))
    changed = []
    for place_key, versions in sorted(rule_history.history(chosen).items()) if chosen else ():
        changed.append({"label": versions[-1].label or place_key, "versions": [
            {"first": stamp(v.first_seen), "last": stamp(v.last_seen), "text": v.rule_text} for v in reversed(versions)]})
    current = rule_history.current(chosen) if chosen else []
    return render(request, "sanitation_desk/rules.html", {
        "forms": forms, "chosen": chosen, "chosen_name": known.get(chosen, ""), "changed": changed,
        "current": current, "notice": rule_history.notice(chosen) if chosen else "",
        "desk_forms": {register.FORM_UUID, TRACKING_FORM_UUID}, "config": desk_config(request), "title": "Form rules",
        "slum_index": slum_index(request.user),
    })


# -- JSON: reading ----------------------------------------------------------------

def copy_as_of(chosen, found):
    """When our copy of this slum was last compared with AVNI. A household that had not changed keeps its older
    own stamp, so the time of the sync itself is what counts."""
    moments = [SlumSync.objects.filter(slum=chosen).values_list("finished_on", flat=True).first(),
               getattr(copy_sync.last_nightly(), "started_on", None)]
    moments = [moment for moment in moments if moment]
    return stamp(max(moments) if moments else slum_view.freshness(found))


def sync_info(chosen):
    """When our copy of this slum was last brought up to date: by someone from the desk, and by the nightly sync."""
    last = SlumSync.objects.filter(slum=chosen).select_related("user").first()
    nightly = copy_sync.last_nightly()
    return {
        "slum": "{} by {}".format(stamp(last.finished_on), last.user.username if last.user else "someone") if last else "",
        "nightly": stamp(nightly.started_on) if nightly else "",       # what it read is up to when it started
    }


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_GET
def challans_json(request, slum_id):
    """The Challans tab, from our own copy: opening the page asks AVNI nothing."""
    chosen = permitted_slum(request, slum_id)
    listing = slum_view.challan_rows(chosen)
    found = listing["households"]
    missing = slum_view.missing_challans(chosen, listing["challans"], found)
    return JsonResponse({
        "rows": listing["rows"], "missing": missing[:200], "missing_total": len(missing),
        "households": len(found), "copy_synced": copy_as_of(chosen, found), "sync": sync_info(chosen),
        "rule_notice": rule_history.notice(register.FORM_UUID), "has_location": bool(slum_view.locations(chosen)),
    })


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_POST
@answering_avni
def sync(request, slum_id):
    """Bring our copy of this slum up to date from AVNI, one step per request so no request runs long."""
    chosen = permitted_slum(request, slum_id)
    spots = slum_view.locations(chosen)
    if not spots:
        return problem("This slum has no AVNI location linked in the web app, so it cannot be synced.", 400)
    body = body_of(request)
    asked = body.get("step") or copy_sync.KEYS[0]
    if asked not in copy_sync.KEYS:
        return problem("Unknown sync step.", 400)
    at = copy_sync.KEYS.index(asked)
    progress_key = "sd-sync-{}".format(chosen.id)
    done_before = request.session.get(progress_key, []) if at else []
    if done_before != copy_sync.KEYS[:at]:       # the steps run in order, from the first; a later one alone is refused
        return problem("Start the sync from the beginning: press Sync now again.", 400)
    result = copy_sync.run_step(asked, chosen, spots, api())
    request.session[progress_key] = copy_sync.KEYS[:at + 1]
    following = copy_sync.STEPS[at + 1] if at + 1 < len(copy_sync.STEPS) else None
    if following is None:
        request.session.pop(progress_key, None)
        SlumSync.objects.create(slum=chosen, user=request.user)
        try:
            shifted_challans.refresh([chosen.id])
        except DatabaseError:       # the sync itself is done; the list is made again tonight
            logger.exception("Sanitation desk: shifted houses of slum %s not listed after its sync", chosen.id)
    return JsonResponse(dict(result, done=asked, next=following[0] if following else "", next_label=following[1] if following else "",
                             position=at + 1, steps=len(copy_sync.STEPS)))


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_POST
@answering_avni
def latest(request, slum_id, kind, uuid):
    """Read one record from AVNI now and bring our copy of it up to date, so the lists agree with the editor."""
    chosen = permitted_slum(request, slum_id)
    connection = api()
    if kind == "challan":
        result = copy_sync.store("subject", [one_challan(chosen, uuid, connection)], connection)
    else:
        result = copy_sync.store("program_encounter", [one_entry(chosen, kind, uuid, connection)[1]], connection)
    if result["failed"]:
        return problem("AVNI was read, but the web app's copy could not be updated. Try again in a minute.", 502)
    return JsonResponse({"read_at": stamp(timezone.now())})


class Moved(Exception):
    """A challan the copy lists in this slum belongs to another slum in AVNI now."""


def one_challan(chosen, uuid, connection):
    fetched = live.challan(uuid, connection)
    if fetched.get("Subject type") != register.SUBJECT_TYPE:
        raise PermissionDenied
    if fetched.get("Location ID") not in slum_view.locations(chosen):
        listed_here = Record.objects.filter(external_id=uuid, slum=chosen, kind="subject").exists()
        if not listed_here:
            raise PermissionDenied
        copy_sync.store("subject", [fetched], connection)       # the copy follows AVNI: it leaves this slum's list
        raise Moved("This challan now belongs to another slum in AVNI, so it was taken off this slum's list. "
                    "Open it from that slum.")
    return fetched


def one_entry(chosen, kind, uuid, connection):
    """(profile, entry, household) as AVNI holds them now; refused when the form or the slum is not the one asked for."""
    profile = entries.PROFILES.get(kind)
    if profile is None:
        raise Http404
    fetched = connection.get_json(paths.program_encounter(uuid))
    if fetched.get("Encounter type") != profile.encounter_type:
        raise PermissionDenied
    household = live.household(str(fetched.get("Subject ID") or ""), connection)
    if household.get("Location ID") not in slum_view.locations(chosen):
        raise PermissionDenied
    return profile, fetched, household


def name_unknown_households(row, connection, chosen, limit=15):
    """Households the synced copy does not hold (registered since the last sync, voided, or of another slum) are read
    from AVNI. Only a live household of this slum counts as known; anything else says what it is."""
    spots = slum_view.locations(chosen)
    for entry in [item for item in row["households"] if not item["known"]][:limit]:
        try:
            record = live.household(entry["uuid"], connection)
        except AvniError:
            entry["reason"] = "not found in AVNI"
            continue
        entry["number"] = live.number(record) or entry["number"]
        if record.get("Voided"):
            entry["reason"] = "voided in AVNI"
        elif record.get("Location ID") not in spots:
            entry["reason"] = "belongs to another slum"
        else:
            entry["known"] = True


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_GET
@answering_avni
def challan_json(request, slum_id, uuid):
    """One challan as AVNI holds it now, and the households that could join it."""
    chosen = permitted_slum(request, slum_id)
    connection = api()
    fetched = one_challan(chosen, uuid, connection)
    if fetched.get("Voided"):
        return problem("This challan is voided in AVNI.", 404)
    # The challan itself is as AVNI holds it now; the slum's other challans come from our copy.
    others = [challan for challan in slum_view.copy_challans(chosen) if challan.get("ID") != uuid]
    listing = slum_view.challan_rows(chosen, challans=others + [fetched])
    row = next(item for item in listing["rows"] if item["uuid"] == uuid)
    name_unknown_households(row, connection, chosen)
    holder = safe_write.busy(uuid)
    history = RecordChange.objects.filter(record_uuid=uuid).exclude(change_set__status="draft").select_related(
        "change_set__user").order_by("-id")[:10]
    return JsonResponse({
        "challan": row, "candidates": slum_view.candidates(chosen, fetched, listing["challans"], found=listing["households"]),
        "busy": holder.username if holder else "", "copy_synced": copy_as_of(chosen, listing["households"]),
        "read_at": stamp(timezone.now()),
        "history": [dict(set_row(item.change_set), result=item.get_status_display()) for item in history],
    })


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_GET
@answering_avni
def candidates_json(request, slum_id, uuid):
    """The same split, under the phase, materials and date being typed in the editor."""
    chosen = permitted_slum(request, slum_id)
    connection = api()
    fetched = one_challan(chosen, uuid, connection)
    challans = [challan for challan in slum_view.copy_challans(chosen) if challan.get("ID") != uuid] + [fetched]
    materials = [item for item in request.GET.get("materials", "").split("|") if item] if "materials" in request.GET else None
    return JsonResponse(slum_view.candidates(chosen, fetched, challans, phase=request.GET.get("phase") or None,
                                             materials=materials, day=request.GET.get("date") if "date" in request.GET else None))


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_POST
def resolve_json(request, slum_id):
    chosen = permitted_slum(request, slum_id)
    return JsonResponse(slum_view.resolve_numbers(chosen, body_of(request).get("text", "")))


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_GET
def changes_json(request, slum_id):
    chosen = permitted_slum(request, slum_id)
    rows = visible_sets(request.user).filter(slum=chosen)[:20]
    return JsonResponse({"rows": [set_row(change_set) for change_set in rows]})


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_GET
def households_json(request, slum_id):
    """The Households tab: every household with its newest entry of each form, from the synced copy."""
    chosen = permitted_slum(request, slum_id)
    found = slum_view.households(chosen)
    open_notes = {}
    for uuid in HouseholdNote.objects.filter(slum=chosen, status="open").values_list("household_uuid", flat=True):
        open_notes[uuid] = open_notes.get(uuid, 0) + 1
    forms = {}
    for profile in entries.available():       # a form the cache does not hold yet is simply not offered
        form = AvniForm.objects.get(uuid=profile.form_uuid)
        forms[profile.key] = {"label": profile.title, "questions": tracking.questions(form), "phases": daily_rules.open_phases(profile.phases)}
    return JsonResponse({"rows": slum_view.household_rows(chosen, found, open_notes), "forms": forms,
                         "order": [profile.key for profile in entries.available()],
                         "questions": forms.get("tracking", {}).get("questions", []),
                         "copy_synced": copy_as_of(chosen, found)})


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_GET
@answering_avni
def entry_json(request, slum_id, kind, uuid):
    """One household entry (tracking, daily reporting or factsheet) as AVNI holds it now, ready for the editor."""
    chosen = permitted_slum(request, slum_id)
    connection = api()
    profile, fetched, household = one_entry(chosen, kind, uuid, connection)
    form = AvniForm.objects.get(uuid=profile.form_uuid)
    questions = tracking.questions(form)
    names = [row["name"] for row in questions if row["type"] != "QuestionGroup"]
    current = payload.current_values(form, fetched, names)
    values = {}
    for row in questions:
        value = current.get(row["name"])
        if value is None or row["type"] == "QuestionGroup":
            continue
        if row["repeated"]:
            values[row["name"]] = {"value": True, "shown": "asked in several places of this form: see it in the app"}
            continue
        if row["type"] not in tracking.EDITABLE_TYPES:
            values[row["name"]] = {"value": True, "shown": "on record"}       # photos and files: their addresses stay on the server
            continue
        values[row["name"]] = {"value": days.iso(value) if row["type"] == "Date" else value,
                               "shown": days.show(value) if row["type"] == "Date" else value}
    grouped = dict(current)
    tracking_plan.mark_groups(payload.QuestionMap(form), fetched, {row["name"]: row for row in questions}, grouped)
    holder = safe_write.busy(uuid)
    history = RecordChange.objects.filter(record_uuid=uuid).exclude(change_set__status="draft").select_related(
        "change_set__user").order_by("-id")[:10]
    return JsonResponse({
        "uuid": uuid, "kind": kind, "read_at": stamp(timezone.now()), "household": {"uuid": household.get("ID"), "number": live.number(household)},
        "hidden": sorted(visibility.hidden(profile, form, grouped)),
        "values": values, "modified": live.modified(fetched), "modified_shown": days.show(live.modified(fetched)),
        "modified_by": live.modified_by(fetched), "voided": bool(fetched.get("Voided")),
        "cancelled": bool(fetched.get("Cancel date time")), "busy": holder.username if holder else "",
        "history": [dict(set_row(item.change_set), result=item.get_status_display()) for item in history],
        "old_date": old_date.state(fetched) if kind in old_date.KINDS else None, "today": days.today().isoformat(),
    })


# -- JSON: saving -----------------------------------------------------------------

def clean_item(item, source="challan"):
    """One record's request, exactly as the desk sends it. Anything else raises ValueError.

    Uuids are written into AVNI as they are, so they must be plain uuids and nothing more.
    """
    def text(value):
        if not isinstance(value, str):
            raise ValueError
        return value

    def uuid(value):
        if not UUID.match(text(value)):
            raise ValueError
        return value

    def listed(value, each):
        if not isinstance(value, list):
            raise ValueError
        return [each(entry) for entry in value]

    if not isinstance(item, dict) or not isinstance(item.get("wanted"), dict):
        raise ValueError
    def answers(value):
        """{question: text | number | [text]} for a tracking entry."""
        if not isinstance(value, dict):
            raise ValueError
        if len(value) > 300:
            raise ValueError
        for name, answer in value.items():
            plain = isinstance(answer, (str, int, float)) and not isinstance(answer, bool)
            if isinstance(answer, float) and not math.isfinite(answer):
                raise ValueError
            if (isinstance(answer, str) and len(answer) > 4000) or (isinstance(answer, list) and len(answer) > 200):
                raise ValueError
            if not isinstance(name, str) or not (plain or (isinstance(answer, list) and all(isinstance(a, str) for a in answer))):
                raise ValueError
        return value

    def flag(value):
        if value is not True:
            raise ValueError
        return True

    readers = {"number": text, "date": text, "phase": text, "materials": lambda v: listed(v, text),
               "add": lambda v: listed(v, uuid), "remove": lambda v: listed(v, uuid), "void": flag}
    if source != "challan":
        readers = {"set": answers, "clear": lambda v: listed(v, text)}
    wanted = {}
    for key, value in item["wanted"].items():
        if key not in readers:
            raise ValueError
        if value is not None:
            wanted[key] = readers[key](value)
    cleaned = {"uuid": uuid(item.get("uuid")), "wanted": wanted}
    if item.get("seen"):
        cleaned["seen"] = text(item["seen"])
    return cleaned


def requested_items(data):
    """(source, cleaned items) of a review request; ValueError when it is not what the desk sends."""
    source = data.get("source") or "challan"
    if not isinstance(source, str) or source not in safe_write.HANDLERS or not isinstance(data.get("items") or [], list):
        raise ValueError
    return source, [clean_item(item, source) for item in data.get("items") or []]


@login_required(login_url=LOGIN)
@permissions.save_required
@require_POST
def batches_json(request, slum_id):
    """How a large save is split: batches that each fit about a minute of AVNI calls. Reads the copy only."""
    chosen = permitted_slum(request, slum_id)
    try:
        source, items = requested_items(body_of(request))
    except ValueError:
        return problem("This request is not in the form the desk sends. Reload the page and try again.", 400)
    if len(items) > int(getattr(settings, "SANITATION_DESK_MAX_RECORDS", 100)):
        return problem("Too many records for one save.", 400)
    return JsonResponse(batching.batches(source, chosen, items, most=safe_write.inline_limit()))


@login_required(login_url=LOGIN)
@permissions.save_required
@require_POST
@answering_avni
def preview(request, slum_id):
    chosen = permitted_slum(request, slum_id)
    data = body_of(request)
    try:
        source, items = requested_items(data)
    except ValueError:
        return problem("This request is not in the form the desk sends. Reload the page and try again.", 400)
    if not items:
        return problem("Nothing to review: no change was made.", 400)
    return JsonResponse(safe_write.preview(request.user, chosen, source, items, api=api()))


@login_required(login_url=LOGIN)
@permissions.save_required
@require_POST
@answering_avni
def confirm(request):
    data = body_of(request)
    acknowledged = data.get("acknowledged") or []
    if not isinstance(acknowledged, list) or not all(isinstance(key, str) for key in acknowledged):
        return problem("This request is not in the form the desk sends. Reload the page and try again.", 400)
    change_set = safe_write.confirm(
        request.user, str(data.get("token") or ""), acknowledged, str(data.get("category") or ""),
        str(data.get("reason") or ""), note=str(data.get("note") or ""), api=api(),
    )
    return JsonResponse(result_of(change_set))


@login_required(login_url=LOGIN)
@permissions.save_required
@require_POST
@answering_avni
def revert(request, pk):
    """A review of the opposite of one saved change. Nothing is written until it is confirmed like any other."""
    record = get_object_or_404(RecordChange.objects.select_related("change_set__slum", "change_set__user"), pk=pk)
    chosen = record.change_set.slum
    if chosen is None or not permissions.slum_allowed(request.user, chosen):
        raise PermissionDenied
    source, item = safe_write.revert_item(record)
    data = safe_write.preview(request.user, chosen, source, [item], api=api())
    data.update({"source": source, "undo_of": record.change_set_id, "label": record.label,
                 "slum_url": reverse("sanitation_desk:slum", args=[chosen.id])})
    return JsonResponse(data)


@login_required(login_url=LOGIN)
@permissions.save_required
@require_POST
@answering_avni
def recheck(request, pk):
    record = get_object_or_404(RecordChange.objects.select_related("change_set__slum"), pk=pk)
    if record.change_set.slum and not permissions.slum_allowed(request.user, record.change_set.slum):
        raise PermissionDenied
    status = safe_write.recheck(record, api=api())
    return JsonResponse({"status": status, "status_label": dict(RECORD_STATUSES).get(status, status), "error": record.error})


# -- JSON: notes ------------------------------------------------------------------

@login_required(login_url=LOGIN)
@permissions.desk_required
@require_GET
def notes_json(request, slum_id):
    chosen = permitted_slum(request, slum_id)
    notes = HouseholdNote.objects.filter(slum=chosen).select_related("author")
    if request.GET.get("household"):
        notes = notes.filter(household_uuid__in=request.GET["household"].split(","))
    if request.GET.get("status") in ("open", "done"):
        notes = notes.filter(status=request.GET["status"])
    # open notes first, newest first; the count of open ones is the server's, not the page's
    rows = sorted(notes.order_by("-created_on")[:500], key=lambda note: note.status != "open")[:200]
    return JsonResponse({"notes": [note_row(note) for note in rows], "open": notes.filter(status="open").count()})


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_POST
def note_add(request, slum_id):
    chosen = permitted_slum(request, slum_id)
    data = body_of(request)
    text, household = str(data.get("text") or "").strip(), str(data.get("household_uuid") or "").strip()
    if not text or not household:
        return problem("Write the note, and say which household it is about.", 400)
    note = HouseholdNote.objects.create(
        slum=chosen, household_uuid=household[:100], household_number=str(data.get("household_number") or "")[:30],
        author=request.user, text=text[:4000], record_uuid=str(data.get("record_uuid") or "")[:100],
    )
    return JsonResponse({"note": note_row(note)})


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_POST
def note_done(request, pk):
    note = get_object_or_404(HouseholdNote.objects.select_related("slum"), pk=pk)
    if note.slum and not permissions.slum_allowed(request.user, note.slum):
        raise PermissionDenied
    if note.status != "done":
        note.status, note.closed_by, note.closed_on = "done", request.user, timezone.now()
        note.save(update_fields=["status", "closed_by", "closed_on"])
    return JsonResponse({"note": note_row(note)})


# -- shifted houses on challans --------------------------------------------------------------

@login_required(login_url=LOGIN)
@permissions.desk_required
@require_GET
def shifted_page(request):
    """Challans that still name a house whose material was shifted to another house."""
    config = desk_config(request)
    config["urls"].update({"shifted_rows": reverse("sanitation_desk:shifted_rows"), "shifted_check": reverse("sanitation_desk:shifted_check"),
                           "shifted_apply": reverse("sanitation_desk:shifted_apply")})
    dates = day_range.context(request.GET)
    if request.GET.get("format") == "xlsx":
        return shifted_file(request, dates["day_range"])
    config["ranges"] = day_range.ranges(dates["day_range_options"])
    return render(request, "sanitation_desk/shifted.html", {
        "slum_index": slum_index(request.user), "config": config, "title": "Shifted houses",
        "tolerance": shifted_challans.tolerance(), **dates,
    })


def shifted_lines(user):
    """The stored lines of the user's slums: those that can be changed first, then by slum and house."""
    rows = ShiftedChallan.objects.select_related("slum")
    ids = allowed_slum_ids(user)
    if ids is not None:
        rows = rows.filter(slum_id__in=ids)
    return sorted(rows, key=lambda row: (row.reason != "", row.slum.name, slum_view.natural(row.giver_number), row.phase, row.challan_number))


def shifted_list(request):
    rows = shifted_lines(request.user)
    return JsonResponse({"rows": [{
        "stamp": row.stamp, "slum_id": row.slum_id, "slum": row.slum.name, "challan_uuid": row.challan_uuid,
        "challan": row.challan_number, "day_shown": days.show(row.challan_day), "day": row.challan_day.isoformat() if row.challan_day else "",
        "phase": row.phase, "giver": row.giver_number,
        "receivers": [house["number"] for house in row.receivers], "shifted_on": days.show(row.shifted_on), "reason": row.reason,
        "slum_url": reverse("sanitation_desk:slum", args=[row.slum_id]),
        "change_url": reverse("sanitation_desk:change_detail", args=[row.change_set_id]) if row.change_set_id else "",
    } for row in rows], "listed_on": stamp(max((row.listed_on for row in rows), default=None)),
        "nightly": sync_info(None)["nightly"]})


def answering_list(view):
    """The list's table is made by `migrate`; until then the page says so instead of failing."""
    def guarded(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except DatabaseError:
            logger.exception("Sanitation desk: the list of shifted houses could not be read")
            return problem("The list of shifted houses could not be read. The developer can check that the web app's tables are up to date.", 503)
    guarded.__name__, guarded.__doc__ = view.__name__, view.__doc__
    return guarded


SHIFTED_COLUMNS = (("Slum", 30), ("Challan", 12), ("Delivered", 12), ("Phase", 16), ("House", 10), ("Shifted to", 20), ("Shifted on", 12),
                   ("What to do", 70))
SHIFTED_SHOWS = {"ready": "Can be changed", "person": "Need a person to look"}


@answering_list
def shifted_file(request, dates):
    """The lines the page's filters show, by the same rules as shiftedShown in desk.js."""
    rows, asked = shifted_lines(request.user), request.GET
    slums = {str(row.slum_id): row.slum.name for row in rows}
    slum_id, show, keys = asked.get("slum"), asked.get("show"), house_keys(slum_view.split_numbers(asked.get("q")))
    if slum_id in slums:
        rows = [row for row in rows if str(row.slum_id) == slum_id]
    if show in SHIFTED_SHOWS:
        rows = [row for row in rows if (show == "ready") == (not row.reason)]
    if keys:
        rows = [row for row in rows if keys & house_keys([row.giver_number, row.challan_number] + [house["number"] for house in row.receivers])]
    lines = [[row.slum.name, row.challan_number or ("(no number)" if row.challan_uuid else ""), days.show(row.challan_day), row.phase, row.giver_number,
              ", ".join(str(house["number"]) for house in row.receivers) or "outside the slum", days.show(row.shifted_on),
              row.reason or "Can be changed by button"] for row in rows if day_range.holds(dates, row.challan_day)]
    return list_files.answer("shifted-houses", [("Shifted houses", SHIFTED_COLUMNS, lines)], [
        ["House or challan numbers", asked.get("q", "").strip() or "Any"], ["Lines", SHIFTED_SHOWS.get(show, "All lines")],
        ["Slum", slums.get(slum_id, "All slums")], ["Delivery date", dates["dates"] or "Every date"]])


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_GET
@answering_list
def shifted_rows(request):
    return shifted_list(request)


@login_required(login_url=LOGIN)
@permissions.desk_required
@require_POST
@answering_list
def shifted_check(request):
    """Make the list again from the web app's copy, for the user's slums. AVNI is not asked anything."""
    shifted_challans.refresh(allowed_slum_ids(request.user))
    return shifted_list(request)


@login_required(login_url=LOGIN)
@permissions.save_required
@require_POST
@answering_avni
def shifted_apply(request):
    """Change the challan of one line, exactly as the user saw it."""
    asked = body_of(request).get("stamp")
    if not isinstance(asked, str) or not asked:
        return problem("This request is not in the form the desk sends. Reload the page and try again.", 400)
    row = ShiftedChallan.objects.filter(stamp=asked).select_related("slum").first()
    if row is None:
        return problem(shifted_challans.CHANGED_SINCE, 409)
    if not permissions.slum_allowed(request.user, row.slum):
        raise PermissionDenied
    return JsonResponse(shifted_challans.apply(request.user, row.slum, asked, api=api()))


# -- old-date corrections from a file ----------------------------------------------------

@login_required(login_url=LOGIN)
@permissions.save_required
@require_GET
def old_date_page(request):
    """Allow old-date corrections for many entries at once: upload, preview every row, then apply."""
    return render(request, "sanitation_desk/old_date.html", {
        "slum_index": slum_index(request.user), "config": dict(desk_config(request), apply_batch=old_date_upload.APPLY_BATCH),
        "title": "Old-date corrections", "max_rows": old_date_upload.MAX_ROWS, "min_days": old_date.MIN_DAYS,
        "max_days": old_date.MAX_DAYS, "min_reason": MIN_REASON_LENGTH,
    })


@login_required(login_url=LOGIN)
@permissions.save_required
@require_POST
def old_date_check(request):
    """Every row of the uploaded file with what was found for it. Reads the web app's copy only; writes nothing."""
    upload = request.FILES.get("file")
    if upload is None:
        return problem("Choose a CSV or XLSX file.", 400)
    if upload.size > old_date_upload.MAX_BYTES:
        return problem("This file is larger than 2 MB. Split it into smaller files.", 400)
    try:
        rows = old_date_upload.read_upload(upload.name, upload.read())
    except ValueError as exc:
        return problem(str(exc), 400)
    checked = old_date_upload.check(request.user, rows)
    return JsonResponse({"rows": checked, "counts": old_date_upload.counts(checked), "dry_run": not safe_write.writes_enabled(request.user)})


@login_required(login_url=LOGIN)
@permissions.save_required
@require_POST
@answering_avni
def old_date_apply(request):
    """Check a few rows again and save each ready one as its own logged change (the page sends the file in batches)."""
    rows = body_of(request).get("rows")
    try:
        if not isinstance(rows, list) or not rows:
            raise ValueError
        cleaned = [old_date_upload.clean_raw(row) for row in rows]
    except ValueError:
        return problem("This request is not in the form the desk sends. Reload the page and try again.", 400)
    if len(cleaned) > old_date_upload.APPLY_BATCH:
        return problem("At most {} rows are applied in one request.".format(old_date_upload.APPLY_BATCH), 400)
    done = old_date_upload.apply(request.user, cleaned, api=api())
    return JsonResponse({"rows": done, "dry_run": not safe_write.writes_enabled(request.user)})
