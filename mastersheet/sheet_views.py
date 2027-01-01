"""The new mastersheet page (/mastersheet/sheet/) and its JSON and Excel endpoints. Internal only."""

import datetime
import io
import json
import logging
from collections import OrderedDict
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied
from django.core.serializers.json import DjangoJSONEncoder
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST
from openpyxl import Workbook

from graphs.models import MemberData, MemberEncounterData, MemberProgramData
from master.models import Slum
from mastersheet.forms import SponsorForm
from mastersheet.sheet import build, challans, checks, columns, forms, mhm, monitoring, select, visits
from mastersheet.sheet.legacy import normalize_household_number
from photos.utils import household_number_variants
from utils.utils_permission import apply_permissions_ajax

logger = logging.getLogger(__name__)

VIEW = "mastersheet.can_view_mastersheet"
MEMBERS = "mastersheet.can_view_mastersheet_members"
EXPORT = "mastersheet.can_export_mastersheet_report"
# The old Progress tracking page let people with this older permission download; it still sits on many accounts.
LEGACY_EXPORT = "mastersheet.can_export_mastersheet"
GENDERS = {"1": "Male", "2": "Female", "3": "Other"}


def is_accounts(user):
    return user.is_superuser or user.groups.filter(name="Account").exists()


def can_export(user):
    """Downloads: the new export permission or the one the old Progress tracking page checked."""
    return user.has_perm(EXPORT) or user.has_perm(LEGACY_EXPORT)


def permitted_slum(request, params=None):
    """The slum asked for, or 403 when the user's city groups do not cover it."""
    params = request.GET if params is None else params
    try:
        slum_id = int(params.get("slum") or request.POST.get("slum") or 0)
    except (TypeError, ValueError):
        raise PermissionDenied
    slum = get_object_or_404(Slum.objects.select_related(
        "electoral_ward__administrative_ward__city__name"), pk=slum_id)
    if not slum.has_permission(request.user):
        raise PermissionDenied
    return slum


def slum_index(user):
    """[{id, name, city, aw, ew}] of the slums the user may open, for the search box."""
    slums = Slum.objects.order_by("name")
    if not user.is_superuser:
        names = [name.split(":")[-1].strip() for name in user.groups.values_list("name", flat=True)]
        slums = slums.filter(electoral_ward__administrative_ward__city__name__city_name__in=names)
    rows = slums.values_list(
        "id", "name", "electoral_ward__name", "electoral_ward__administrative_ward__name",
        "electoral_ward__administrative_ward__city__name__city_name",
    )
    return [{"id": pk, "name": name, "ew": ew or "", "aw": aw or "", "city": city or ""}
            for pk, name, ew, aw, city in rows]


def place(slum):
    ward = slum.electoral_ward
    return {
        "id": slum.id,
        "name": slum.name,
        "ew": ward.name if ward else "",
        "aw": ward.administrative_ward.name if ward else "",
        "city": ward.administrative_ward.city.name.city_name if ward else "",
    }


def as_json(data):
    return HttpResponse(json.dumps(data, cls=DjangoJSONEncoder), content_type="application/json")


@login_required(login_url="/accounts/login/")
@permission_required(VIEW, raise_exception=True)
def sheet_page(request):
    user = request.user
    allowed = {
        "upload": user.has_perm("mastersheet.can_upload_mastersheet"),
        "sync": user.has_perm("mastersheet.can_sync_toilet_status"),
        "export": can_export(user),
        "accounts": is_accounts(user),
        "members": user.has_perm(MEMBERS),
        "sponsor": user.is_superuser,
        "gis": user.is_superuser or user.groups.filter(name__in=("GIS", "Data")).exists(),
        "reports": user.has_perm("mastersheet.can_view_mastersheet_report"),
        "add_toilet": user.has_perm("mastersheet.add_toiletconstruction"),
        "add_sbm": user.has_perm("mastersheet.add_sbmupload"),
        "add_mobilisation": user.has_perm("mastersheet.add_communitymobilization"),
        "add_invoice": user.has_perm("mastersheet.add_invoice"),
    }
    return render(request, "mastersheet/sheet.html", {
        "title": "Mastersheet",
        "allowed": allowed,
        "page_config": {
            "allowed": allowed,
            "tabs": [{"key": key, "title": title, "groups": groups} for key, title, groups in columns.TABS],
            "repeats": list(columns.REPEATS),
            "check_sections": [{"key": key, "title": title, "checks": list(keys)} for key, title, keys in checks.SECTIONS],
            "max_forms": forms.MAX_FORMS,
            "urls": {
                "data": reverse("sheet_data"),
                "rows": reverse("sheet_rows"),
                "household": reverse("sheet_household"),
                "accounts": reverse("sheet_accounts"),
                "members": reverse("sheet_members"),
                "export": reverse("sheet_export"),
                "form": reverse("sheet_form"),
                "upload": reverse("file_ops"),
                "sync": reverse("sync_kobo_data"),
                "sponsor": "/mastersheet/addSponsor/",
                "projects": reverse("sponsorprojectList"),
                "photo": reverse("photos:photo_redirect"),
            },
        },
        "slum_index": slum_index(user),
        "form_sponsor": SponsorForm() if user.is_superuser else None,
    })


FLAG_KEYS = (
    "Household_number", "no_rhs_flag", "delay_flag", "status", "a_missing", "p1_missing", "p2_missing", "p3_missing",
    "a_amb", "p1_amb", "p2_amb", "p3_amb", "c_amb", "incorrect_cpod", "material_shifts", "assign_status", "checks",
)
remembered = build.Recent(256, build.CACHE_SECONDS)


def remember(key, work):
    """Work done once per built sheet and request shape (journey counts, a grid view's order, side rows)."""
    found = remembered.get(key)
    if found is None:
        found = work()
        remembered.put(key, found)
    return found


def posted(request):
    """The JSON a grid posts: page, search, order, filters and the page's scope."""
    try:
        found = json.loads(request.body.decode("utf-8") or "{}")
    except ValueError:
        found = {}
    return found if isinstance(found, dict) else {}


def form_keys(params):
    """The AVNI form sections asked for (`forms`: a list, or newline separated text from the export form)."""
    asked = params.get("forms") or []
    if isinstance(asked, str):
        asked = asked.split("\n")
    found = []
    for key in asked if isinstance(asked, (list, tuple)) else []:
        key = str(key).strip()
        if key and key not in found:
            found.append(key)
    return found[:forms.MAX_FORMS]


def form_catalog(data, slum_id, user=None):
    """The slum's AVNI forms; for a user without the members permission, only the forms filled on households."""
    found = remember("forms:" + data["key"], lambda: forms.catalog(slum_id))
    if user is not None and not user.has_perm(MEMBERS):
        found = [item for item in found if forms.for_household(item)]
    return found


def permitted_forms(user, data, slum_id, params):
    """`params` with only the AVNI forms this user may see, before anything reads them."""
    allowed = {item["key"] for item in form_catalog(data, slum_id, user)}
    params["forms"] = [key for key in form_keys(params) if key in allowed]
    return params


def form_sections(data, params):
    """[section] of the asked forms that the slum has, each built once per built sheet."""
    if not form_keys(params):
        return []
    slum_id = data.get("slum_id")
    catalog = {item["key"]: item for item in form_catalog(data, slum_id)}
    return [remember("form:" + data["key"] + ":" + key, lambda item=catalog[key]: forms.section(slum_id, item))
            for key in form_keys(params) if key in catalog]


def base_rows(data, params):
    """The slum's rows, with the cells of any AVNI form section asked for."""
    sections = form_sections(data, params)
    if not sections:
        return data["rows"]

    def merge():
        rows = []
        for row in data["rows"]:
            extra = {}
            for item in sections:
                extra.update(item["values"].get(row["Household_number"], {}))
            rows.append(dict(row, **extra) if extra else row)
        return rows
    return remember("merged:" + data["key"] + select.signature(sorted(form_keys(params))), merge)


def scoped(data, params):
    """The slum's rows inside the agreement window and the household numbers asked for."""
    return remember("scope:" + data["key"] + select.signature([params.get(k) for k in select.SCOPE_KEYS],
                                                               form_keys(params)),
                    lambda: select.scope(base_rows(data, params), params))


def grid_keys(data, params=None):
    keys = [col["data"] for group in data["groups"] for col in group["columns"]]
    for item in form_sections(data, params or {}):
        keys += [col["data"] for col in item["group"]["columns"]]
    return list(OrderedDict.fromkeys(keys))


def view_rows(data, params):
    """Rows of a grid view: scope, journey stage or fact or check, legend, column filters, search and order."""
    shape = select.signature([params.get(k) for k in select.VIEW_KEYS], form_keys(params))
    return remember("view:" + data["key"] + shape,
                    lambda: select.ordered(select.narrowed(scoped(data, params), params), params,
                                           grid_keys(data, params)))


@require_GET
@apply_permissions_ajax(VIEW)
def sheet_data(request):
    """Column layout and journey counts of a slum; the rows come page by page from sheet_rows."""
    slum = permitted_slum(request)
    data = build.sheet(slum.id, fresh=request.GET.get("fresh") == "1")
    rows = scoped(data, request.GET)
    summary = remember("summary:" + data["key"] + select.signature([request.GET.get(k) for k in select.SCOPE_KEYS]),
                       lambda: select.summary(rows, data["checks"]))
    return as_json({
        "slum": place(slum),
        "groups": data["groups"],
        "summary": summary,
        "total": len(data["rows"]),
        "scoped": len(rows),
        "first_monitoring": data["first_monitoring"],
        "monitoring_from": data["monitoring_from"],
        "built": data["built"],
        "avni": settings.AVNI_URL,
        "forms": [{key: item[key] for key in ("key", "name", "visits", "houses")}
                  for item in form_catalog(data, slum.id, request.user)],
    })


@require_GET
@apply_permissions_ajax(VIEW)
def sheet_form(request):
    """The columns of one AVNI form section, so the page can add it to the grid."""
    slum = permitted_slum(request)
    data = build.sheet(slum.id)
    found = form_sections(data, permitted_forms(request.user, data, slum.id, {"forms": [request.GET.get("key", "")]}))
    if not found:
        return JsonResponse({"error": "This slum has no visits on that form."}, status=404)
    item = found[0]
    return as_json({"group": item["group"], "houses": len(item["values"])})


@require_POST
@apply_permissions_ajax(VIEW)
def sheet_rows(request):
    """One page of the household grid. The page posts a small JSON request; the answer carries only the columns
    on screen (`keys`) plus the flags the highlights need."""
    params = posted(request)
    slum = permitted_slum(request, params)
    data = build.sheet(slum.id)
    permitted_forms(request.user, data, slum.id, params)
    rows = view_rows(data, params)
    start, length = select.window(params)
    every = set(grid_keys(data, params))
    keys = [key for key in params.get("keys") or [] if key in every] + list(FLAG_KEYS)
    return as_json({
        "draw": whole(params.get("draw")),
        "recordsTotal": len(scoped(data, params)),
        "recordsFiltered": len(rows),
        "data": [{key: row[key] for key in keys if key in row} for row in rows[start:start + length]],
        "houses": [row["Household_number"] for row in rows] if start == 0 else None,
        "monitor": select.monitor_counts(scoped(data, params), params),
    })


def whole(value):
    """DataTables' draw counter, 0 when it is not a number."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def paged(request, cols, rows, name):
    """One page of a side grid (accounts, challans, members), its order remembered per request shape."""
    params = posted(request)
    keys = [col["data"] for col in cols]
    every = remember("side:" + select.signature(name, [params.get(k) for k in select.SCOPE_KEYS]), rows)
    shape = select.signature(name, [params.get(k) for k in select.VIEW_KEYS])
    found = remember("side-view:" + shape, lambda: select.ordered(every, params, keys))
    start, length = select.window(params)
    return {
        "draw": whole(params.get("draw")),
        "recordsTotal": len(every),
        "recordsFiltered": len(found),
        "data": found[start:start + length],
        "columns": cols,
    }


def media(values):
    return [value for value in values if isinstance(value, str) and value.startswith("http")]


def timeline(slum_id, house):
    """Every live AVNI record of the household, newest first, with its answers."""
    numbers = list(household_number_variants(house))
    records = [row for row in visits.live(slum_id, household_number__in=numbers) if row["house"] == house]
    found = visits.answers([row["id"] for row in records])
    items = []
    for row in records:
        answers = found[row["id"]]
        photos = []
        fields = []
        for question, values in answers.items():
            if media(values):
                photos.extend(media(values))
            else:
                fields.append([question, ", ".join(str(value) for value in values)])
        items.append({
            "kind": row["kind"],
            "title": row["encounter_type"] or row["program"] or row["subject_type"],
            "subject_type": row["subject_type"],
            "date": visits.visit_day(row["record_datetime"]),
            "cancelled": row["cancel_datetime"] is not None,
            "scheduled": row["record_datetime"] is None,
            "uuid": row["external_id"],
            "fields": fields,
            "photos": photos,
        })
    items.sort(key=lambda item: (item["date"] is not None, item["date"]), reverse=True)
    return items


def household_members(slum_id, house):
    members = MemberData.objects.filter(slum_id=slum_id, household_number__in=list(household_number_variants(house))).order_by("member_first_name")
    programmes = {}
    for member_id, name, enrolled, exited in MemberProgramData.objects.filter(member__in=members).values_list(
            "member_id", "program_name", "created_date", "program_exit_date"):
        programmes.setdefault(member_id, []).append(name + (" (exited)" if exited else ""))
    encounters = {}
    for member_id, name, when in MemberEncounterData.objects.filter(member__in=members).values_list(
            "member_id", "encounter_name", "created_date"):
        encounters.setdefault(member_id, []).append("{} {}".format(name or "", when or "").strip())
    return [{
        "name": " ".join(part for part in (m.member_first_name, m.member_last_name) if part),
        "gender": GENDERS.get(m.gender, ""),
        "age": m.age if m.date_of_birth else "",
        "programmes": ", ".join(programmes.get(m.id, [])),
        "visits": ", ".join(encounters.get(m.id, [])),
    } for m in members]


def phases_of(row):
    """A household's phases (delivery, challans, invoices, payment, monitoring) read back from its row."""
    found, received = {}, (row.get("received_phases") or "").split(", ")
    for phase in challans.PHASES:
        paid = row.get(phase + "_paid")
        found[phase] = {
            "delivered": row.get(phase + "_delivered"),
            "vendors": row.get(phase + "_vendors", ""),
            "challans": row.get(phase + "_challans") or 0,
            "challan_dates": row.get(phase + "_challan_dates", ""),
            "invoices": [n for n in (row.get(phase + "_invoices") or "").split(", ") if n],
            "amount": row.get(phase + "_amount") or 0,
            "paid": None if not paid else paid == "Paid",
            "monitoring": row.get(phase + "_monitoring", ""),
            "monitored_on": row.get(phase + "_monitored_on"),
            "received": phase in received,
        }
    return found


def house_index(data):
    return remember("houses:" + data["key"], lambda: {row["Household_number"]: row for row in data["rows"]})


def admin_links(row):
    links = []
    if row.get("Household_id"):
        links.append(["Registration (admin)", reverse("admin:graphs_householddata_change", args=[row["Household_id"]])])
    if row.get("tc_id"):
        links.append(["Toilet progress (admin)", reverse("admin:mastersheet_toiletconstruction_change", args=[row["tc_id"]])])
    if row.get("sbm_id"):
        links.append(["SBM (admin)", reverse("admin:mastersheet_sbmupload_change", args=[row["sbm_id"]])])
    return links


def desk_links(user, slum, house):
    """A link to this household on the Sanitation desk, for those who can open the desk."""
    from sanitation_desk.permissions import can_open

    if not can_open(user):
        return []
    return [["Correct in the Sanitation desk",
             "{}?tab=households&hq={}".format(reverse("sanitation_desk:slum", args=[slum.id]), quote(str(house)))]]


@require_GET
@apply_permissions_ajax(VIEW)
def sheet_household(request):
    slum = permitted_slum(request)
    house = normalize_household_number(request.GET.get("house", ""))
    data = build.sheet(slum.id)
    row = house_index(data).get(house)
    if row is None:
        return JsonResponse({"error": "No such household in this slum."}, status=404)
    accounts = is_accounts(request.user)
    phases = phases_of(row)
    if not accounts:
        row = {key: value for key, value in row.items() if key not in columns.AMOUNT_KEYS}
        for phase in phases.values():
            phase.pop("amount")
    lines = [] if not accounts else [
        dict(line, phase=challans.PHASE_NAMES.get(phase, "")) for phase in challans.PHASES + (None,)
        for line in data["lines"].get("{}|{}".format(house, phase), [])
    ]
    return as_json({
        "row": row,
        "phases": phases,
        "phase_names": challans.PHASE_NAMES,
        "timeline": timeline(slum.id, house),
        "deliveries": [item for item in data["deliveries"] if house in item["houses"]],
        "invoices": lines,
        "members": household_members(slum.id, house) if request.user.has_perm(MEMBERS) else None,
        "admin": admin_links(row) + desk_links(request.user, slum, house),
        "avni": settings.AVNI_URL,
    })


MOVED_KEYS = tuple(col["data"] for col in columns.MOVED_COLUMNS)


def accounts_rows(data, table=None):
    """One row per household with an agreement, a delivery, a challan or an invoice, or completed with material not given."""
    wanted = ("Household_number", "group_og5bx85/Full_name_of_the_head_of_the_household", "agreement_date_str",
              "material_support_type", "Funder", "status", "toilet_form", "not_given", "shifted_to") + MOVED_KEYS
    rows = []
    for row in data["rows"] if table is None else table:
        phases = phases_of(row)
        if not (row.get("agreement_date_str") or row.get("not_given") or any(
                p["delivered"] or p["challans"] or p["invoices"] for p in phases.values())):
            continue
        out = {key: row.get(key) for key in wanted}
        for phase, p in phases.items():
            out[phase + "_delivered"] = p["delivered"]
            out[phase + "_vendors"] = p["vendors"]
            out[phase + "_challans"] = p["challan_dates"]
            out[phase + "_invoices"] = ", ".join(p["invoices"])
            out[phase + "_amount"] = p["amount"] or ""
            out[phase + "_paid"] = "" if p["paid"] is None else ("Paid" if p["paid"] else "Unpaid")
            out[phase + "_monitoring"] = p["monitoring"]
            out[phase + "_monitored_on"] = p["monitored_on"]
        out["checks"] = [key for key in row.get("checks") or []
                         if key in ("no_challan", "challan_no_invoice", "invoice_no_delivery", "monitoring_due",
                                 "completed_not_given")]
        rows.append(out)
    return rows


def challan_rows(data):
    lines = {}
    for key, value in data["lines"].items():
        house, phase = key.split("|")
        lines[(house, None if phase == "None" else phase)] = value
    rows = []
    for item in data["deliveries"]:
        index = house_index(data)
        phases = [phases_of(index[house])[item["phase"]] if house in index and item["phase"] else {}
                  for house in item["houses"]]
        rows.append({
            "id": item["id"],
            "uuid": item["uuid"],
            "date": item["date"],
            "phase": item["phase_name"],
            "houses": ", ".join(item["houses"]),
            "count": len(item["houses"]),
            "unmatched": item["unmatched"],
            "photos": item["photos"],
            "invoices": ", ".join(challans.matched_invoices(item, lines)),
            "monitored": "{} of {}".format(
                sum(1 for p in phases if p.get("monitoring") == monitoring.DONE), len(item["houses"])),
            "comment": item["comment"],
        })
    return rows


ACCOUNT_COLUMNS = [
    columns.column("Household_number", "House"),
    columns.column("group_og5bx85/Full_name_of_the_head_of_the_household", "Head of household"),
    columns.column("agreement_date_str", "Agreement", "date"),
    columns.column("material_support_type", "Material support"),
    columns.column("Funder", "Funder"),
    columns.column("status", "Status"),
    columns.column("toilet_form", "Toilet form"),
    columns.column("not_given", "Not given", "flag"),
    columns.column("shifted_to", "Shifted to"),
] + columns.MOVED_COLUMNS + columns.phase_columns((
    ("delivered", "delivered", "date"), ("vendors", "vendors", ""), ("challans", "challans", ""),
    ("invoices", "invoices", ""), ("amount", "amount (₹)", "number"), ("paid", "paid", "paid"),
    ("monitoring", "monitoring", "status"), ("monitored_on", "monitored on", "date"),
))

CHALLAN_COLUMNS = [
    columns.column("date", "Delivery date", "date"),
    columns.column("phase", "Phase"),
    columns.column("count", "Households", "number"),
    columns.column("houses", "Household numbers"),
    columns.column("invoices", "Matched invoices"),
    columns.column("monitored", "Monitored"),
    columns.column("photos", "Challan photos", "number"),
    columns.column("unmatched", "Households not found", "number"),
    columns.column("comment", "Comments"),
]


@require_POST
@apply_permissions_ajax(VIEW)
def sheet_accounts(request):
    if not is_accounts(request.user):
        raise PermissionDenied
    params = posted(request)
    slum = permitted_slum(request, params)
    data = build.sheet(slum.id)
    if params.get("grid") == "challans":
        return as_json(paged(request, CHALLAN_COLUMNS, lambda: challan_rows(data), "challans:" + data["key"]))
    return as_json(paged(request, ACCOUNT_COLUMNS, lambda: accounts_rows(data, scoped(data, params)),
                         "accounts:" + data["key"]))


MEMBER_COLUMNS = [
    columns.column("house", "House"),
    columns.column("name", "Name"),
    columns.column("gender", "Gender"),
    columns.column("age", "Age", "number"),
    columns.column("born", "Date of birth", "date"),
    columns.column("programmes", "Programmes"),
    columns.column("visits", "Programme visits"),
    columns.column("mhm", "In MHM programme"),
    columns.column("cup_given", "Cup given", "date"),
    columns.column("followups", "Cup follow-ups", "number"),
    columns.column("last_followup", "Last follow-up", "date"),
    columns.column("cup", "Cup used (latest answer)"),
    columns.column("cup_status", "Cup follow-up", "status"),
    columns.column("updated", "Last modified", "date"),
]


def member_rows(slum_id):
    members = list(MemberData.objects.filter(slum_id=slum_id).order_by("household_number", "member_first_name"))
    programmes, encounters = {}, {}
    for member_id, name, exited in MemberProgramData.objects.filter(slum_id=slum_id).values_list(
            "member_id", "program_name", "program_exit_date"):
        programmes.setdefault(member_id, []).append(name + (" (exited)" if exited else ""))
    for member_id, name in MemberEncounterData.objects.filter(slum_id=slum_id).values_list("member_id", "encounter_name"):
        encounters.setdefault(member_id, []).append(name or "")
    cups = mhm.members_of(slum_id)
    rows = []
    for m in members:
        cup = cups.get(m.member_uuid) or {}
        rows.append({
            "house": normalize_household_number(m.household_number) if m.household_number else "",
            "name": " ".join(part for part in (m.member_first_name, m.member_last_name) if part),
            "gender": GENDERS.get(m.gender, ""),
            "age": m.age if m.date_of_birth else "",
            "born": m.date_of_birth,
            "programmes": ", ".join(programmes.get(m.id, [])),
            "visits": ", ".join(sorted(set(encounters.get(m.id, [])))),
            "mhm": ("Left" if cup.get("exited") else "Yes") if cup.get("enrolled") else "",
            "cup_given": cup.get("cup_given"),
            "followups": len(cup.get("followups") or []) or "",
            "last_followup": cup.get("last_followup"),
            "cup": cup.get("last_answer", ""),
            "cup_status": cup.get("status", ""),
            "updated": m.submission_date,
        })
    return rows


@require_POST
@apply_permissions_ajax(MEMBERS)
def sheet_members(request):
    params = posted(request)
    slum = permitted_slum(request, params)
    key = "members:" + build.cache_key(slum.id)
    return as_json(paged(request, MEMBER_COLUMNS, lambda: cached_members(slum.id), key))


def cached_members(slum_id):
    return remember("member-rows:" + build.cache_key(slum_id), lambda: member_rows(slum_id))


def add_sheet(book, title, cols, rows):
    sheet = book.create_sheet(safe_title(title))
    sheet.append([cell(col["title"]) for col in cols])     # headings may be AVNI question names
    for row in rows:
        sheet.append([cell(row.get(col["data"])) for col in cols])


def safe_title(title):
    """An Excel sheet name: at most 31 characters, none of []:*?/\\."""
    return "".join(ch for ch in str(title) if ch not in "[]:*?/\\")[:31] or "Sheet"


def workbook(title, cols, rows):
    book = Workbook(write_only=True)
    add_sheet(book, title, cols, rows)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def cell(value):
    if isinstance(value, (list, tuple)):
        value = ", ".join(str(item) for item in value)
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, str) and value.startswith("="):
        # Excel would run a typed answer starting with "=" as a formula.
        return "'" + value
    return value


HOUSE = columns.column("Household_number", "House")
CHECKS_COLUMN = columns.column("check_titles", "Needs a look")


def unique(cols):
    """Columns with each key once, first title kept."""
    seen = OrderedDict()
    for col in cols:
        seen.setdefault(col["data"], col)
    return list(seen.values())


def section_columns(data, group_keys):
    """House first, then the columns of the given sections, each key once."""
    by_key = {group["key"]: group for group in data["groups"]}
    cols = [HOUSE]
    for key in group_keys:
        cols += by_key.get(key, {}).get("columns", [])
    return unique(cols)


def every_column(data, params):
    keys = columns.tab_groups("everything", data["groups"])
    cols = section_columns(data, keys) + [CHECKS_COLUMN]
    for item in form_sections(data, params):
        cols += item["group"]["columns"]
    return unique(cols)


def check_rows(data, rows):
    """One row per household and data check it fails, with what the check means and the section it belongs to."""
    titles = {key: (title, text) for key, title, text in checks.CHECKS}
    sections = {key: title for key, title, _ in checks.SECTIONS}
    found = []
    for row in rows:
        for key in row.get("checks") or []:
            title, text = titles.get(key, (key, ""))
            found.append({
                "Household_number": row.get("Household_number"),
                "head": row.get("group_og5bx85/Full_name_of_the_head_of_the_household", ""),
                "section": sections.get(checks.SECTION_OF.get(key), ""),
                "check": title,
                "means": text,
                "status": row.get("status", ""),
                "agreement": row.get("agreement_date_str", ""),
            })
    return found


CHECK_LIST_COLUMNS = [
    HOUSE,
    columns.column("head", "Head of household"),
    columns.column("section", "Section"),
    columns.column("check", "Needs a look"),
    columns.column("means", "What it means"),
    columns.column("status", "Toilet status"),
    columns.column("agreement", "Agreement", "date"),
]


def about_rows(slum, data, params, rows):
    """The workbook's first sheet: where the data comes from, the filters used and the numbers at a glance."""
    summary = select.summary(rows, data["checks"])
    lines = [
        ("Slum", place(slum)["name"]),
        ("Ward and city", ", ".join(part for part in (place(slum)["ew"], place(slum)["aw"], place(slum)["city"]) if part)),
        ("Built from the database", data["built"]),
        ("Downloaded", datetime.datetime.now().strftime("%d %b %Y, %H:%M")),
        ("Households in this file", len(rows)),
        ("Households in the slum", len(data["rows"])),
        ("Agreements from", params.get("from") or "any date"),
        ("Agreements to", params.get("to") or "any date"),
        ("Household numbers", params.get("houses") or "all"),
        ("", ""),
        ("Toilet journey", "households"),
    ]
    lines += [(stage["name"], stage["count"]) for stage in summary["stages"]]
    lines += [("", ""), ("At a glance", "households")]
    lines += [(fact["label"].capitalize(), fact["count"]) for fact in summary["facts"]]
    lines += [("", ""), ("Data checks", "households")]
    lines += [(check["title"] + ": " + check["help"], check["count"]) for check in summary["checks"]]
    return [{"what": what, "value": value} for what, value in lines]


ABOUT_COLUMNS = [columns.column("what", "What"), columns.column("value", "Value")]


def full_workbook(request, slum, data, params):
    """Every section of the slum in one file, a sheet each, as the old page's one-click Excel had it all."""
    rows = select.ordered(scoped(data, params), {"order": "Household_number"}, ["Household_number"])
    book = Workbook(write_only=True)
    add_sheet(book, "About", ABOUT_COLUMNS, about_rows(slum, data, params, rows))
    for key, title, _ in columns.TABS:
        if key == "everything":
            continue
        cols = section_columns(data, columns.tab_groups(key, data["groups"]))
        if key != "overview":
            cols = unique(cols + [CHECKS_COLUMN])
        add_sheet(book, title, cols, rows)
    for item in form_sections(data, params):
        add_sheet(book, item["group"]["title"], [HOUSE] + item["group"]["columns"],
                  [row for row in rows if row["Household_number"] in item["values"]])
    add_sheet(book, "Data checks", CHECK_LIST_COLUMNS, check_rows(data, rows))
    if is_accounts(request.user):
        add_sheet(book, "Challans", CHALLAN_COLUMNS, challan_rows(data))
        add_sheet(book, "Accounts by phase", ACCOUNT_COLUMNS, accounts_rows(data, rows))
    if request.user.has_perm(MEMBERS):
        members = cached_members(slum.id)
        if any(params.get(key) for key in select.SCOPE_KEYS):
            houses = {row["Household_number"] for row in rows}
            members = [m for m in members if m["house"] in houses]
        add_sheet(book, "Members", MEMBER_COLUMNS, members)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


EXCEL = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def download(content, slum, grid):
    name = "{}-{}-{}".format(slum.name, grid, datetime.date.today().isoformat()).replace(" ", "-")
    response = HttpResponse(content, content_type=EXCEL)
    response["Content-Disposition"] = 'attachment; filename="{}.xlsx"'.format(
        "".join(ch for ch in name if ch.isalnum() or ch in "-_"))
    return response


@require_POST
@login_required(login_url="/accounts/login/")
@permission_required(VIEW, raise_exception=True)
def sheet_export(request):
    """Excel downloads, POST so the CSRF check applies.

    grid=households  the grid as shown: visible columns, journey stage, agreement window, numbers, legend, search
    grid=flagged     every household with a data check, every column, with the checks named first
    grid=all         every household (inside the agreement window and numbers, if set), every column
    grid=workbook    one file, a sheet per section plus About, Data checks, and Accounts/Members where allowed
    grid=accounts, challans, members  the side grids"""
    slum = permitted_slum(request)
    asked = request.POST
    grid = asked.get("grid", "households")
    search = {"search": asked.get("search", "")}
    if grid in ("accounts", "challans"):
        if not is_accounts(request.user):
            raise PermissionDenied
        data = build.sheet(slum.id)
        cols, rows = ((ACCOUNT_COLUMNS, accounts_rows(data, scoped(data, asked))) if grid == "accounts"
                      else (CHALLAN_COLUMNS, challan_rows(data)))
        rows = select.ordered(rows, search, [col["data"] for col in cols])
        return download(workbook(grid, cols, rows), slum, grid)
    if grid == "members":
        if not request.user.has_perm(MEMBERS):
            raise PermissionDenied
        cols = MEMBER_COLUMNS
        rows = select.ordered(cached_members(slum.id), search, [col["data"] for col in cols])
        return download(workbook(grid, cols, rows), slum, grid)
    if not can_export(request.user):
        raise PermissionDenied
    data = build.sheet(slum.id)
    params = {key: asked.get(key, "") for key in select.VIEW_KEYS}
    params["forms"] = asked.get("forms", "")
    permitted_forms(request.user, data, slum.id, params)
    if grid == "workbook":
        return download(full_workbook(request, slum, data, params), slum, "all-sections")
    if grid == "flagged":
        rows = [row for row in select.ordered(scoped(data, params), {"order": "Household_number"},
                                              ["Household_number"]) if row.get("checks")]
        cols = unique([HOUSE, CHECKS_COLUMN] + every_column(data, params))
        return download(workbook("Flagged households", cols, rows), slum, "flagged")
    if grid == "all":
        rows = select.ordered(scoped(data, params), {"order": "Household_number"}, ["Household_number"])
        return download(workbook("All households", every_column(data, params), rows), slum, "all-columns")
    every = {}
    for col in every_column(data, params) + section_columns(data, ["overview"]):
        every.setdefault(col["data"], col)
    keys = list(OrderedDict.fromkeys(key for key in asked.get("keys", "").split("\n") if key in every))
    cols = [every[key] for key in keys] or every_column(data, params)
    return download(workbook("households", cols, view_rows(data, params)), slum, "view")
