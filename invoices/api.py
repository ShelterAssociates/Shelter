"""JSON for the invoice page. Every answer is built by bills, compose and suggest; nothing here decides money."""

import datetime
from collections import Counter, OrderedDict

from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from invoices import bills, checks, compose, dashboard, money, periods, requests, saved, sources, suggest
from invoices.money import house_order
from invoices.access import accounts_required, as_id, body, city_of
from invoices.models import CASES, CheckRequest, Invoice, Vendor
from master.models import Slum
from mastersheet.sheet.challans import PHASE_NAMES
from verification.models import REJECTED, Item
from verification.services import steps
from verification.services.present import person


def day_text(day):
    return day.strftime("%d-%b-%Y") if day else ""


def amount(value):
    return None if value is None else str(money.round2(value))


def refused(problem):
    return JsonResponse({"error": problem.message, "remarks": [remark_json(r) for r in problem.remarks]}, status=problem.status)


def remark_json(remark):
    return {"code": remark.code, "kind": remark.kind, "text": remark.text, "where": remark.where}


PAPER_KINDS = {"A3": "challan", "A4": "challan_house", "A38": "agreement"}


def waiting_papers(group, ids, asked=None, desk=None):
    """The verification papers a waiting group needs: [{id, kind, label, house, visit, asked, ask}]; ask: the data team has
    still to verify it. asked: {(item id, kind): (day, name)} of the open requests."""
    found, seen = [], set()
    challan = group["challan"] or {}
    for problem in compose.reasons(group):
        kind = PAPER_KINDS.get(problem.code)
        house = problem.where.get("house", "")
        key = {"challan": (kind, challan.get("uuid", ""), ""), "challan_house": (kind, challan.get("uuid", ""), house),
               "agreement": (kind, house, house)}.get(kind)
        asks = "paper"
        if problem.code == "A31":
            kind, asks, key = "monitoring", "monitoring", ("challan_house", challan.get("uuid", ""), house)
        if key and key in ids and (ids[key], asks) not in seen:
            seen.add((ids[key], asks))
            visit = problem.where.get("visit")
            waits_at = visit or (None if kind == "monitoring" else ids[key])
            found.append({"id": ids[key], "kind": kind, "asks": asks, "label": problem.text,
                          "house": problem.where.get("number", ""), "visit": visit,
                          "asked": (ids[key], asks) in (asked or {}),
                          "ask": desk is not None and (waits_at is None or desk.data_team_checks(waits_at))})
    return found


ASK_ORDER = ("challan", "challan_house", "agreement", "monitoring")


def ask_rows(group, papers, asked, desk):
    """What can be asked of the data team, one row for papers that stand the same:
    [{text, short, sent_back, asked_on, asked_by, papers: [{item, kind}]}]."""
    rows, challan = OrderedDict(), next((paper["id"] for paper in papers if paper["kind"] == "challan"), None)
    for paper in sorted(papers, key=lambda paper: ASK_ORDER.index(paper["kind"])):
        if not paper["ask"]:
            continue
        kind = requests.VISIT if paper["visit"] else paper["asks"]
        sent_back = desk.sent_back(paper["visit"] or paper["id"]) or (desk.sent_back(challan) if paper["kind"] == "challan_house" else "")
        day, name = (asked or {}).get((paper["id"], paper["asks"]), (None, ""))
        rows.setdefault((requests.asked_words(kind, paper["kind"], group["phase"]), sent_back, day_text(day), name), []).append(paper)
    found = []
    for (words, sent_back, day, name), listed in rows.items():
        numbers = sorted({paper["house"] for paper in listed if paper["house"]}, key=house_order)
        if listed[0]["kind"] == "challan_house" and len(listed) > 1:
            words = words.replace("house on", "houses on")
        found.append({"text": words + (": house{} {}".format("" if len(numbers) == 1 else "s", ", ".join(numbers)) if numbers else ""),
                      "short": words, "sent_back": sent_back, "asked_on": day, "asked_by": name,
                      "papers": [{"item": paper["id"], "kind": paper["asks"]} for paper in listed]})
    return found


class Desk:
    """What one user may do with the papers that hold a vendor's challans."""

    def __init__(self, user, groups, ids):
        self.user, self.chains = user, steps.chains()
        self.accounts = requests.accounts_levels(self.chains)
        wanted = set()
        for group in groups:
            if group["state"] != "ready":
                found = ids[group["slum_id"]]
                wanted.update(problem.where["visit"] for problem in compose.reasons(group) if problem.where.get("visit"))
                wanted.update(paper["id"] for paper in waiting_papers(group, found))
        self.items = {item.pk: item for item in Item.objects.filter(pk__in=wanted).select_related("slum").defer(
            "facts", "info", "findings")}

    def data_team_checks(self, pk):
        return pk in self.items and requests.waits_for_data(self.items[pk], self.chains)

    def sent_back(self, pk):
        """The day a paper that is with the field team was sent back to it, else ""."""
        item = self.items.get(pk)
        return day_text(timezone.localtime(item.rejected_on)) if item is not None and item.status == REJECTED and item.rejected_on else ""

    def check(self, pk):
        """(the user may check this challan now, why not when it waits at a level of theirs)."""
        item = self.items.get(pk)
        step = steps.due_step(item, self.chains) if item is not None and item.is_open else None
        if step is None or not steps.holds(self.user, step):
            return False, ""
        return steps.may_decide(self.user, item, self.chains)


def first_big(text):
    return text[:1].upper() + text[1:]


CHECKS = (
    ("A3", "Challan: {}", "Challan: {}"), ("A4", "1 house line on the challan: {1}", "{0} house lines on the challan: {1}"),
    ("A38", "Agreement of 1 house: {1}", "Agreements of {0} houses: {1}"),
)
VISITS = (
    ("", "No monitoring visit for 1 house", "No monitoring visit for {} houses",
     "Ask the data team: they link a visit or accept it without one on the household page"),
    ("sent back", "Monitoring visit of 1 house was sent back", "Monitoring visits of {} houses were sent back",
     "The field team visits again; or the data team accepts it without one on the household page"),
    ("not checked", "Monitoring visit of 1 house is not checked yet", "Monitoring visits of {} houses are not checked yet",
     "Ask the data team to check the visit"),
)
WHO_CORRECTS = {
    sources.SENT_BACK: "The field team corrects this in AVNI; then it is checked again",
    sources.WITH_CHALLAN: "The field team corrects the challan in AVNI first",
    sources.NO_PHASE: "The city team corrects the phase in AVNI",
    sources.NOT_THERE: "It comes to data verification after the next sync",
}


def who_checks(words, mine, accounts=()):
    """Who acts on an unverified paper: words as sources.papers says them; mine: the user can check it on this page;
    accounts: the names of the levels Accounts hold, which are not asked."""
    if mine:
        return "Check now", "you"
    level = words.split("waiting for ", 1)[-1]
    if level == words:
        return WHO_CORRECTS.get(words, "An administrator sets who checks it"), "data"
    return ("{} checks it in Data verification".format(first_big(level)) if level in accounts
            else "Ask {} to check it first".format(level)), "data"


def check_blocks(stops, can_check, accounts=()):
    """The lines of blocks for the four checks before a bill: challan, houses on it, agreement, monitoring."""
    found = []
    mine = next((stop.where.get("waits") for stop in stops if stop.code == "A3"), None) if can_check else None
    for code, one, many in CHECKS:
        for words, number in sorted(Counter(stop.where.get("waits") or sources.NO_PHASE for stop in stops if stop.code == code).items()):
            who, team = who_checks(words, code != "A38" and words == mine, accounts)
            text = one.format(words) if code == "A3" else (one if number == 1 else many).format(number, words)
            found.append({"text": text, "who": who, "team": team})
    visits = Counter(stop.where.get("waits", "") for stop in stops if stop.code == "A31")
    return found + [{"text": one if visits[words] == 1 else many.format(visits[words]), "who": who, "team": "data"}
                    for words, one, many, who in VISITS if visits.get(words)]


BLOCKS = (
    ("A6", "Toilet data date differs from the challan for 1 house", "Toilet data date differs from the challan for {} houses",
     "The data team corrects the date in AVNI; it shows after the sync", "data"),
    ("A9", "Toilet data does not mark the phase given for 1 house", "Toilet data does not mark the phase given for {} houses",
     "The data team corrects AVNI; it shows after the sync", "data"),
    ("A2", "Challan missing in AVNI", "{} challans missing in AVNI", "The city team enters the challan in AVNI", "data"),
    ("A8", "House not in AVNI", "{} houses not in AVNI", "The data team checks the house in AVNI", "data"),
    ("A11", "AVNI name not matched", "{} AVNI names not matched", "Match it on the vendor's AVNI names tab", "you"),
    ("A29", "Houses of more than one sponsor on this challan", "Houses of more than one sponsor on this challan",
     "The data team corrects the sponsors in AVNI; or an administrator lets this city's challans mix sponsors", "data"),
    ("A22", "No sponsor in AVNI for 1 house", "No sponsor in AVNI for {} houses",
     "The data team picks the sponsor in AVNI's tracking form; it shows after the sync", "data"),
    ("A32", "AVNI count missing for 1 Type A-D house item", "AVNI counts missing for {} Type A-D house items",
     "Bricks, cement and sand are always given to Type A-D: the data team fills the count in AVNI", "data"),
    ("A33", "No count in AVNI for any house of this vendor's items", "No count in AVNI for any house of this vendor's items",
     "The data team checks the counts in AVNI; if nothing was given, nothing is billed", "data"),
    ("A35", "Extra or shifted material to check for 1 house item", "Extra or shifted material to check for {} house items",
     "Open the reasons: the deliveries, their dates or an older bill must be put right first", "data"),
    ("A14", "No quantity for 1 house item", "No quantity for {} house items",
     "Add the kit under Materials and kits; an AVNI count is filled by the data team", "you"),
)


def blocks(stops, can_check=False, accounts=()):
    """What stops a waiting challan, one line per kind with counts, and who acts: [{text, who, team}]. stops: its remarks."""
    counted = Counter(stop.code for stop in stops if stop.code not in checks.CHECKED_FIRST)
    found = check_blocks(stops, can_check, accounts) + [{"text": one if counted[code] == 1 else many.format(counted[code]), "who": who, "team": team}
             for code, one, many, who, team in BLOCKS if counted.get(code)]
    others = sum(number for code, number in counted.items() if code not in {row[0] for row in BLOCKS})
    if others:
        found.append({"text": "{} other check{}".format(others, "" if others == 1 else "s"),
                      "who": "See All reasons", "team": "you"})
    return found


WAITS_FOR = (("A3", "challan check", "challan check"), ("A4", "house line on the challan", "{} house lines on the challan"),
             ("A38", "agreement check", "{} agreement checks"), ("A5", "cancelled agreement", "{} cancelled agreements"), ("A6", "toilet data of 1 house", "toilet data of {} houses"),
             ("A2", "challan missing", "{} challans missing"), ("A9", "toilet data date", "{} toilet data dates"),
             ("A8", "house not in AVNI", "{} houses not in AVNI"), ("A11", "AVNI name not matched", "{} AVNI names not matched"),
             ("A14", "a quantity (AVNI count or kit)", "{} quantities (AVNI count or kit)"),
             ("A31", "a monitoring visit", "{} monitoring visits"), ("A32", "an AVNI count", "{} AVNI counts"),
             ("A33", "AVNI counts", "AVNI counts"),
             ("A35", "extra or shifted material to check", "{} extra or shifted items to check"))


def waits_for(codes):
    """Short words for what a waiting challan needs, with counts: ["challan check", "3 house lines on the challan", ...]."""
    counted = Counter(codes)
    words = [(one if counted[code] == 1 else many.format(counted[code])) for code, one, many in WAITS_FOR if counted.get(code)]
    others = sum(number for code, number in counted.items() if code not in {row[0] for row in WAITS_FOR})
    if others:
        words.append("{} other check{}".format(others, "" if others == 1 else "s"))
    return words


def sponsors_of(group):
    """The challan's houses by AVNI sponsor: [{name, houses (numbers), uuids}], by name; "" for houses without one."""
    found = {}
    open_houses = group.get("to_bill")
    for entry in group["houses"].values():
        if open_houses is not None and entry["uuid"] not in open_houses:
            continue
        name = ((entry.get("facts") or {}).get("avni_sponsor") or "").strip()
        item = found.setdefault(name, {"name": name, "houses": [], "uuids": []})
        item["houses"].append(entry["number"])
        item["uuids"].append(entry["uuid"])
    for item in found.values():
        item["houses"].sort(key=house_order)
    return [found[name] for name in sorted(found)]


def group_json(group, ids=None, asked=None, desk=None):
    challan = group["challan"]
    papers = waiting_papers(group, ids, asked, desk) if ids is not None and group.get("state") != "ready" else []
    paper = ids.get(("challan", challan["uuid"], "")) if ids and challan else None
    can_check, check_why = desk.check(paper) if desk is not None and any(one["kind"] == "challan" for one in papers) else (False, "")
    waits = next((problem.where["waits"] for problem in group["problems"] if problem.code == "A3" and problem.where.get("waits")), "")
    return {
        "papers": papers, "asks": ask_rows(group, papers, asked, desk) if desk is not None else [],
        "blocks": ([{"text": "No rates for {}".format(PHASE_NAMES.get(group["phase"], group["phase"])),
                     "who": "Add the vendor's rates", "team": "you"}] if group.get("needs_rates")
                   else blocks(waiting_stops(group), can_check, desk.accounts if desk is not None else ())),
        "paper": paper, "can_check": can_check, "check_why": check_why, "waits_at": first_big(waits),
        "key": group["key"], "source": group["source"], "phase": group["phase"],
        "phase_name": PHASE_NAMES.get(group["phase"], group["phase"]),
        "slum": {"id": group["slum_id"], "name": group["slum"].name if group["slum"] else ""},
        "challan": {"uuid": challan["uuid"], "number": challan["number"], "day": day_text(challan["day"]),
                    "date": challan["day"].isoformat() if challan["day"] else ""} if challan else None,
        "state": group.get("state", ""), "waiting": group.get("waiting", []),
        "waits_for": (["rates for {}".format(PHASE_NAMES.get(group["phase"], group["phase"]))] if group.get("needs_rates")
                      else waits_for(group.get("waiting_codes", []))),
        "needs_rates": bool(group.get("needs_rates")),
        "houses_to_bill": group.get("houses_to_bill", 0), "house_numbers": group.get("house_numbers", []),
        "left_out": group.get("left_out", []), "questions": group.get("questions", []),
        "sponsors": sponsors_of(group),
        "houses": [{"uuid": entry["uuid"], "number": entry["number"],
                    "given": day_text(entry["facts"]["toilet"]["dates"].get(group["phase"])) if entry["facts"] else "",
                    "extra": extra_json((entry["facts"] or {}).get("delivery")),
                    "problems": [problem.text for problem in entry["problems"]]}
                   for entry in group["houses"].values()],
    }


def waiting_stops(group):
    """The remarks behind waiting_codes; a group held before its houses are worked out carries only the codes."""
    return group["stops"] if "stops" in group else [checks.remark(code, "") for code in group.get("waiting_codes", [])]


def figures_json(figures):
    return {key: amount(getattr(figures, key)) for key in figures._fields if key != "quantity"}


def cases(houses, phase):
    """Phase 1 houses grouped by the case of their material support (Type A-D in AVNI): [["Case 1", ["415"]], ...]."""
    if phase != "p1" or not any(house["kit_type"] or house.get("kit_other") for house in houses):
        return []
    grouped = {}
    for house in houses:
        name = CASES.get(house["kit_type"]) or ("Other" if house.get("kit_other") else "Case not set")
        grouped.setdefault(name, []).append(str(house["number"]))
    order = list(CASES.values()) + ["Other", "Case not set"]
    return [[name, sorted(grouped[name], key=lambda number: (int(number) if number.isdigit() else 10 ** 9, number))]
            for name in order if name in grouped]


def extra_json(delivery, part=(), period=None):
    """{key, short, text} of what a house row is for: an extra delivery, what came from some of its giving houses, or what it got
    in one of several agreements. None for its normal material."""
    key, when = bills.delivery_key(delivery, part, period), "a" + periods.label(period)[1:] if period else ""
    if delivery:
        return {"key": key, "short": "extra", "text": "extra of " + day_text(delivery["day"]) + (", " + when if when else "")}
    text = ", ".join(one for one in ("from house " + ", ".join(part) if part else "", when) if one)
    return {"key": key, "short": text, "text": text} if text else None


def line_json(line):
    figures = line["figures"]
    return {
        "key": line["key"], "material": {"id": line["material"].id, "name": line["material"].name,
                                         "unit": line["material"].get_unit_display()},
        "slum": line["slum_id"], "phase": line["phase"], "phase_name": PHASE_NAMES.get(line["phase"], line["phase"]),
        "group": line["group"]["key"],
        "challan_number": (line["challan"] or {}).get("number", ""), "rate": str(line["rate"]),
        "rate_source": line["rate_source"], "gst_percent": requests.plain_number(line["gst_percent"]),
        "quantity": requests.plain_number(figures.quantity), "figures": figures_json(figures),
        "editable": not line.get("counted", True),
        "cases": cases(line["houses"], line["phase"]),
        "houses": [{
            "uuid": house["uuid"], "key": house["key"], "number": house["number"], "extra": extra_json(house["extra"], house["part"], house["period"]),
            "quantity": None if house["quantity"] is None else requests.plain_number(house["quantity"]),
            "qty_source": house["qty_source"], "kit_type": house["kit_type"],
            "case": CASES.get(house["kit_type"], ""), "shifted_from": house["shifted_from"],
            "sponsor": str(house["sponsor"]) if house["sponsor"] else "", "avni_sponsor": house["avni_sponsor"],
            "sponsor_projects": [{"id": p.id, "name": p.name} for p in house["sponsor_projects"]],
            "sponsor_project": house["sponsor_project"].id if house["sponsor_project"] else None,
            "eligible": house["eligible"], "missing_papers": house["missing_papers"],
            "kit_quantity": requests.plain_number(house.get("kit_quantity")) if house.get("kit_quantity") is not None else None,
            "change_reason": house.get("change_reason", ""), "compulsory": bool(house.get("compulsory")),
        } for house in line["houses"]],
    }


def draft_json(draft, invoice=None):
    figures = draft["figures"]
    return {
        "lines": [line_json(line) for line in draft["lines"]],
        "figures": figures_json(figures),
        "rupees": {key: money.rupees(getattr(figures, key)) for key in ("subtotal", "gst_total", "transport", "loading",
                                                                       "system_total")},
        "remarks": [remark_json(remark) for remark in draft["remarks"]],
        "hints": [] if draft.get("saved") else suggest.difference_hints(draft), "drift": "" if draft.get("saved") else saved.drift(draft, invoice),
        "transport_hint": "" if draft.get("saved") else suggest.transport_hint(draft["vendor"], draft["city"], invoice),
        "practice": draft["practice"],
        "typed": draft["typed"], "moved": [{name: change[name] for name in ("key", "challan", "houses")} for change in draft["moved"]],
        "gst_mode": draft.get("gst_mode") or draft["vendor"].gst_mode,
        "asked": sorted(set(invoice.change_requests.filter(status__in=requests.OPEN).values_list("household_uuid", flat=True)))
        if invoice is not None else [],
    }


def invoice_json(invoice):
    """What the page needs to open a saved bill again."""
    from invoices import marks, switch

    groups, picks = bills.stored_groups(invoice)
    mode = switch.mode_for(bills.bill_city(invoice))
    return {
        "id": invoice.id, "vendor": invoice.vendor_id, "bill_number": invoice.bill_number,
        "bill_date": invoice.bill_date.isoformat(), "bill_total": amount(invoice.bill_total),
        "transport": amount(invoice.transport), "loading": amount(invoice.loading), "groups": groups,
        "reasons": invoice.reasons, "sponsor_projects": picks, "version": invoice.version, "status": invoice.status,
        "status_name": invoice.get_status_display(), "is_practice": invoice.is_practice, "source": invoice.source,
        "city": invoice.vendor.city_id, "mode": mode, "quantities": invoice.typed_quantities or {},
        "can_make_real": invoice.is_practice and invoice.status != "cancelled" and switch.can_make_real(mode),
        "marks": marks.panel(invoice),
    }


def vendor_of(request, city):
    """The vendor asked for, of this city; a vendor switched off in admin is left out of lists but can still be billed."""
    value = as_id(request.GET.get("vendor"))
    return Vendor.objects.filter(pk=value, city=city).first() if value and city else None


def bad(message, status=400):
    return JsonResponse({"error": message}, status=status)


@accounts_required
@require_GET
def vendors_json(request):
    city = city_of(request, request.user)
    if city is None:
        return bad("Pick one of your cities")
    found = compose.vendors_with_work(city, datetime.date.today())
    listed = {vendor.id for vendor, count in found}
    others = Vendor.objects.filter(is_active=True, city=city).exclude(pk__in=listed).order_by("name")
    return JsonResponse({"vendors": [{"id": vendor.id, "name": vendor.name, "gst_mode": vendor.gst_mode,
                                      "houses_ready": count} for vendor, count in found] +
                                    [{"id": vendor.id, "name": vendor.name, "gst_mode": vendor.gst_mode, "houses_ready": 0}
                                     for vendor in others]})


@accounts_required
@require_GET
def ready_json(request):
    city = city_of(request, request.user)
    vendor = vendor_of(request, city) if city else None
    if city is None or vendor is None:
        return bad("Pick a city and a vendor")
    invoice = None
    if request.GET.get("id"):
        invoice = Invoice.objects.filter(pk=as_id(request.GET.get("id")), vendor=vendor).first()
        if invoice is None or not bills.can_bill(request.user, bills.bill_city(invoice)):
            return bad("Unknown bill", 403)
        if saved.is_locked(invoice):
            return JsonResponse({"groups": [group_json(group) for group in saved.groups(invoice)]})
    groups = compose.ready(city, vendor, datetime.date.today(), invoice=invoice)
    ids = {}
    for group in groups:
        if group["slum_id"] not in ids:
            ids[group["slum_id"]] = sources.paper_ids(group["slum_id"])
    every = {item for found in ids.values() for item in found.values()}
    asked = {(check.item_id, check.kind): (timezone.localtime(check.asked_on).date(), person(check.asked_by))
             for check in CheckRequest.objects.filter(closed_on=None, item_id__in=every).select_related("asked_by")}
    desk = Desk(request.user, groups, ids)
    return JsonResponse({"groups": [group_json(group, ids[group["slum_id"]], asked, desk) for group in groups]})


NOT_GIVEN_FILTERS = ("cycle", "from", "to", "fy", "phase", "bill", "house")


def not_given_asked(request):
    """The filters of the list of houses completed without some material, as the page sends them."""
    return {key: request.GET.get(key, "").strip()[:200] for key in NOT_GIVEN_FILTERS}


@accounts_required
@require_GET
def not_given_json(request):
    """The city's completed houses with material not given, narrowed by the page's filters."""
    city = city_of(request, request.user)
    if city is None:
        return bad("Pick one of your cities")
    rows, since, until = dashboard.completed_not_given(city, datetime.date.today(), not_given_asked(request))
    return JsonResponse({
        "houses": len(rows), "billed": sum(1 for row in rows if row["bills"]),
        "rows": [{"slum": row["slum"], "house": row["house"], "completed": day_text(row["completed"]),
                  "not_given": ", ".join(row["not_given"]), "comment": row["comment"],
                  "bills": [{"number": number, "url": reverse("invoices:invoice", args=[row["bill_ids"][number]])
                             if number in row["bill_ids"] else ""} for number in row["bills"]]} for row in rows]})


@accounts_required
@require_GET
def toilet_json(request):
    city = city_of(request, request.user)
    vendor = vendor_of(request, city) if city else None
    slum_id, phase = as_id(request.GET.get("slum")), request.GET.get("phase", "")
    slum = Slum.objects.filter(pk=slum_id, electoral_ward__administrative_ward__city=city).first() \
        if city and slum_id else None
    if vendor is None or slum is None or phase not in PHASE_NAMES:
        return bad("Pick a city, a vendor, a slum and a phase")
    return JsonResponse({"group": group_json(compose.toilet_group(city, vendor, slum, phase, datetime.date.today()))})


def invoice_or_none(data):
    if data.get("id") in (None, "", 0):
        return None
    value = as_id(data.get("id"))
    if value is None:
        raise bills.Refused(400, "Unknown bill")
    return get_object_or_404(Invoice, pk=value)


@accounts_required
@require_POST
def preview_json(request):
    data = body(request)
    if data is None:
        return bad("The page sent something unreadable; reload it")
    try:
        invoice = invoice_or_none(data)
        if saved.is_locked(invoice):
            if not bills.can_bill(request.user, bills.bill_city(invoice)):
                return bad("You do not bill for this city", 403)
            return JsonResponse(draft_json(saved.draft(invoice), invoice))
        draft = bills.build(data, request.user, invoice, require_number=False)
    except bills.Refused as problem:
        return refused(problem)
    return JsonResponse(draft_json(draft, invoice))


@accounts_required
@require_POST
def save_json(request):
    data = body(request)
    if data is None:
        return bad("The page sent something unreadable; reload it")
    try:
        invoice = invoice_or_none(data)
        invoice, remarks = bills.save(data, request.user, invoice, finish=bool(data.get("finish")))
    except bills.Refused as problem:
        return refused(problem)
    return JsonResponse({"invoice": invoice_json(invoice), "remarks": [remark_json(r) for r in remarks]})


def acted(request, pk, action):
    invoice = get_object_or_404(Invoice, pk=pk)
    data = body(request) or {}
    if not bills.can_bill(request.user, bills.bill_city(invoice)):
        return bad("You do not bill for this city", 403)
    try:
        if action == "paid":
            invoice = bills.mark_paid(invoice, request.user)
        elif action == "unpaid":
            invoice = bills.take_out_of_paid(invoice, request.user, str(data.get("reason", "")))
        elif action == "cancel":
            invoice = bills.cancel(invoice, request.user, str(data.get("reason", "")))
        elif action == "real":
            invoice, remarks = bills.make_real(invoice, request.user)
        elif action == "delete":
            bills.delete_trial(invoice, request.user)
            return JsonResponse({"deleted": True, "next": reverse("invoices:bills") + "?source=trial"})
        else:
            invoice = bills.discard_draft(invoice, request.user)
    except bills.Refused as problem:
        return refused(problem)
    return JsonResponse({"invoice": invoice_json(invoice)})


@accounts_required
@require_POST
def paid_json(request, pk):
    return acted(request, pk, "paid")


@accounts_required
@require_POST
def unpaid_json(request, pk):
    return acted(request, pk, "unpaid")


@accounts_required
@require_POST
def cancel_json(request, pk):
    return acted(request, pk, "cancel")


@accounts_required
@require_POST
def discard_json(request, pk):
    return acted(request, pk, "discard")


@accounts_required
@require_POST
def real_json(request, pk):
    return acted(request, pk, "real")


@accounts_required
@require_POST
def delete_json(request, pk):
    return acted(request, pk, "delete")


@accounts_required
@require_POST
def marks_json(request, pk):
    """Paper bill collected, payment date, a note, or out of paid: one mark on one bill."""
    from invoices import marks

    invoice, data = get_object_or_404(Invoice, pk=pk), body(request)
    if data is None:
        return bad("The page sent something unreadable; reload it")
    try:
        marks.act(invoice, request.user, data)
    except bills.Refused as problem:
        return refused(problem)
    return JsonResponse({"invoice": invoice_json(Invoice.objects.get(pk=pk))})


@accounts_required
@require_GET
def history_json(request, pk):
    from invoices import marks

    invoice = get_object_or_404(Invoice, pk=pk)
    if not bills.can_bill(request.user, bills.bill_city(invoice)):
        return bad("You do not bill for this city", 403)
    return JsonResponse({"events": [{
        "kind": event.get_kind_display(), "by": (event.user.get_full_name() or event.user.username) if event.user else "System",
        "at": timezone.localtime(event.at).strftime("%d-%b-%Y %H:%M"), "comment": marks.event_text(event), "before": event.before, "after": event.after,
    } for event in invoice.events.select_related("user").order_by("-id")]})


def request_json_of(change):
    return {"id": change.id, "house": change.household_number, "what": change.get_what_display(),
            "material": change.material.name if change.material_id else "", "current": change.current_value,
            "asked": change.asked_value, "note": change.note, "status": change.get_status_display(),
            "answer": change.answer_note}


@accounts_required
@require_POST
def request_json(request):
    """Accounts ask the data team to correct a value AVNI gave for a house of a saved bill."""
    data = body(request)
    if data is None:
        return bad("The page sent something unreadable; reload it")
    try:
        invoice = invoice_or_none(data)
        if invoice is None:
            return bad("Save the bill first")
        change = requests.ask_change(request.user, invoice, data)
    except bills.Refused as problem:
        return refused(problem)
    return JsonResponse({"request": request_json_of(change)})


@accounts_required
@require_POST
def check_request_json(request):
    """Accounts ask the data team to check a paper first, with or without a note; kind "note" only adds the note."""
    data = body(request) or {}
    if "papers" in data:
        return several_checks(request, data)
    item = as_id(data.get("item"))
    if item is None:
        return bad("Which paper?")
    try:
        check = requests.ask_check(request.user, item, invoice_or_none(data), str(data.get("kind") or "paper"),
                                   str(data.get("note") or ""))
    except bills.Refused as problem:
        return refused(problem)
    return JsonResponse({"check": {"id": check.id, "asked_on": day_text(check.asked_on.date())} if check else None})


MOST_PAPERS = 500


def several_checks(request, data):
    """One request for each of the papers ticked in the page's dialog; papers already finished are left out."""
    listed = data["papers"] if isinstance(data["papers"], list) and len(data["papers"]) <= MOST_PAPERS else []
    papers = [(as_id(row.get("item")), str(row.get("kind") or CheckRequest.PAPER)) if isinstance(row, dict) else (None, "") for row in listed]
    if not papers or any(item is None or kind not in (CheckRequest.PAPER, CheckRequest.MONITORING) for item, kind in papers):
        return bad("Which papers?")
    try:
        asked = requests.ask_checks(request.user, sorted(set(papers)), invoice_or_none(data), str(data.get("note") or ""))
    except bills.Refused as problem:
        return refused(problem)
    return JsonResponse({"asked": len(asked)})


@accounts_required
@require_POST
def request_action_json(request, pk, action):
    from invoices.models import ChangeRequest

    change = get_object_or_404(ChangeRequest, pk=pk)
    data = body(request) or {}
    try:
        if action == "withdraw":
            change = requests.withdraw(request.user, change, str(data.get("reason") or ""))
        else:
            change = requests.accept_avni(request.user, change)
    except bills.Refused as problem:
        return refused(problem)
    return JsonResponse({"request": request_json_of(change)})
