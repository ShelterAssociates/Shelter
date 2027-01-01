"""The invoices pages: server-rendered shells; the page asks api.py for everything else."""

import datetime
import json

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponseForbidden, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from invoices import bills, compose, requests
from invoices.access import accounts_required, as_id, cities_for
from invoices.api import invoice_json, not_given_asked
from invoices.models import PHASE_NAMES, PHASES, ChangeRequest, Invoice
from invoices.seeding import GST_RATES
from master.models import Slum

ESCAPES = {"<": "\\u003c", ">": "\\u003e", "&": "\\u0026"}


def page_json(value):
    """JSON safe inside a script block."""
    text = json.dumps(value, cls=DjangoJSONEncoder)
    for char, escaped in ESCAPES.items():
        text = text.replace(char, escaped)
    return text


def slums_of(cities):
    found = {}
    for slum_id, name, city_id in Slum.objects.filter(
            electoral_ward__administrative_ward__city__in=cities).order_by("name").values_list(
            "id", "name", "electoral_ward__administrative_ward__city_id"):
        found.setdefault(str(city_id), []).append([slum_id, name])
    return found


@accounts_required
@require_GET
def invoice_page(request, pk):
    return worksheet_page(request, pk=pk)


@require_POST
def answer_request(request, pk):
    """The data team's answer from Data verification's From Accounts tab; back to that tab with a message."""
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    change = get_object_or_404(ChangeRequest, pk=pk)
    try:
        requests.answer(request.user, change, request.POST.get("action", ""), request.POST.get("note", ""))
        messages.success(request, "Request on house {} answered.".format(change.household_number))
    except bills.Refused as problem:
        if problem.status == 403:
            return HttpResponseForbidden(problem.message)
        messages.error(request, problem.message)
    return redirect(reverse("verification:tasks") + "?tab=accounts")


@accounts_required
@require_GET
def requests_page(request):
    """Accounts' own requests: open ones first, then answered ones of the last 60 days."""
    from datetime import timedelta

    from django.utils import timezone
    from verification.permissions import city_ids

    rows = ChangeRequest.objects.select_related("slum", "invoice", "invoice__vendor", "material", "answered_by")
    allowed = city_ids(request.user)
    if allowed is not None:
        rows = rows.filter(slum__electoral_ward__administrative_ward__city_id__in=allowed)
    recent = timezone.now() - timedelta(days=60)
    context = tab_context(request, "requests")
    context.update({
        "open": rows.filter(status__in=requests.OPEN).order_by("asked_on"),
        "answered": rows.exclude(status__in=requests.OPEN).filter(asked_on__gte=recent).order_by("-answered_on", "-asked_on"),
    })
    return render(request, "invoices/requests.html", context)


@accounts_required
@require_POST
def request_action(request, pk, action):
    """Withdraw an open request, or accept AVNI as it is after the data team rejected one."""
    change = get_object_or_404(ChangeRequest, pk=pk)
    try:
        with transaction.atomic():
            if action == "withdraw":
                requests.withdraw(request.user, change, request.POST.get("reason", ""))
                messages.success(request, "Request withdrawn.")
            else:
                requests.accept_avni(request.user, change)
                messages.success(request, "AVNI accepted as it is; the bill is no longer held by this request.")
    except bills.Refused as problem:
        messages.error(request, problem.message)
    return redirect(reverse("invoices:requests"))


UPLOAD_KEY = "invoices_rate_upload_{}"
RATE_DONE = {"add": "Rate added.", "change": "New rate saved; the earlier one stays in the history.", "reuse": "Earlier rate used again.",
             "stop": "Stopped.", "edit": "Rate corrected.", "remove": "Rate removed."}


@accounts_required
def rates_page(request, vendor_id=None):
    """Old address of the rates: the vendor's Rates tab (or the vendor list)."""
    if vendor_id is None:
        return redirect(reverse("invoices:vendors"))
    return vendor_page(request, vendor_id, default_tab="rates")


def rates_post(request, vendor):
    """Add, change, correct, remove or reuse a rate, stop supplying, lock the card: then back to the Rates tab."""
    from invoices import rates, setup
    from invoices.models import Material

    action, row = request.POST.get("action") or "add", None
    done = RATE_DONE.get(action)
    try:
        if action == "lock":
            done = "Locked as Version {}.".format(rates.lock_card(request.user, vendor, request.POST.get("seen")).number)
        elif action == "remove":
            rates.remove_rate(request.user, vendor, request.POST)
        elif action == "edit":
            row = rates.edit_rate(request.user, vendor, request.POST)
        elif action == "stop":
            material = get_object_or_404(Material, pk=as_id(request.POST.get("material")) or 0)
            setup.stop_rate(request.user, vendor, material, request.POST)
        elif action == "reuse":
            row = setup.reuse_rate(request.user, vendor, request.POST)
        else:
            row = rates.add_rate(request.user, vendor, request.POST)
        after = rates.next_row(row) if row is not None else None
        if after is not None:
            done += " It counts for bills dated {} to {}; the next entry starts on {}.".format(
                rates.day_text(row.valid_from), rates.day_text(after.valid_from - datetime.timedelta(days=1)),
                rates.day_text(after.valid_from))
        messages.success(request, done)
    except bills.Refused as problem:
        messages.error(request, problem.message)
    return redirect(reverse("invoices:rates_vendor", args=[vendor.pk]))


def rates_context(request, vendor):
    from invoices import rates
    from invoices.models import Material

    today = datetime.date.today()
    items = rates.versions(vendor, today)
    locked = rates.card_versions(vendor)
    in_use = [item for item in items if item["state"] == "in_use"]
    taken = {item["material"].pk for item in in_use}
    found = {
        "in_use": in_use, "stopped": [item for item in items if item["state"] == "stopped"],
        "later": [item for item in items if item["later"]],
        "new_materials": Material.objects.filter(is_active=True).exclude(pk__in=taken).order_by("phase", "display_order", "name"),
        "card_versions": locked, "open_count": rates.open_rows(vendor).count(), "open_stamp": rates.open_stamp(vendor),
        "next_version": locked[0]["version"].number + 1 if locked else 1,
        "today": today, "gst_rates": GST_RATES, "welcome": request.GET.get("added") == "1",
    }
    if request.session.get(UPLOAD_KEY.format(vendor.pk)):
        from invoices import rate_upload

        kept = request.session[UPLOAD_KEY.format(vendor.pk)]
        plan = rate_upload.check(vendor, kept["rows"], today)
        found["upload"] = {"name": kept["name"], "plan": plan, "problems": sum(1 for entry in plan if entry["problem"]),
                           "saving": sum(1 for entry in plan if not entry["problem"] and entry["action"] != "same"),
                           "same": sum(1 for entry in plan if entry["action"] == "same")}
    return found


def vendor_city(vendor):
    """A vendor's pages show the vendor's city in the header, whatever city was chosen last."""
    from invoices import switch

    return {"city": vendor.city, "mode_banner": switch.banner(vendor.city)}


def rates_upload(request, vendor):
    """POST upload (read and check the file, keep its rows for the check), upload_save, upload_cancel."""
    from django.core.exceptions import ValidationError

    from invoices import rate_upload
    from utils.uploads import file_extension, validate_spreadsheet

    key, action = UPLOAD_KEY.format(vendor.pk), request.POST.get("action")
    back = redirect(reverse("invoices:rates_vendor", args=[vendor.pk]))
    if not bills.can_bill(request.user, vendor.city):
        return HttpResponseForbidden("You do not keep rates for this vendor's city.")
    if action == "upload_cancel":
        request.session.pop(key, None)
        return back
    if action == "upload_save":
        kept = request.session.get(key)
        if not kept:
            messages.error(request, "Upload the file again: nothing is waiting to be saved.")
            return back
        try:
            added, same = rate_upload.save(request.user, vendor, kept["rows"], datetime.date.today())
        except bills.Refused as problem:
            messages.error(request, problem.message)
            return back
        request.session.pop(key, None)
        messages.success(request, "{} rate{} saved from {}{}.".format(added, "" if added == 1 else "s", kept["name"],
                                                                     ", {} without change".format(same) if same else ""))
        return back
    upload = request.FILES.get("file")
    try:
        validate_spreadsheet(upload)
        if file_extension(upload.name) != "xlsx":
            raise ValidationError("Save the file as .xlsx (Excel workbook) and upload it again.")
        rows = rate_upload.read(upload)
    except ValidationError as error:
        messages.error(request, error.messages[0])
        return back
    except bills.Refused as problem:
        messages.error(request, problem.message)
        return back
    request.session[key] = {"name": upload.name[:100], "rows": rows}
    return back


@accounts_required
@require_GET
def rates_format(request, vendor_id):
    """The Excel format for a vendor's rates, filled with the rates in use today."""
    from django.http import HttpResponse

    from invoices import rate_upload
    from invoices.models import Vendor

    vendor = get_object_or_404(Vendor, pk=vendor_id)
    if not bills.can_bill(request.user, vendor.city):
        return HttpResponseForbidden("You do not keep rates for this vendor's city.")
    name, data = rate_upload.template(vendor, datetime.date.today())
    response = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="{}"'.format(name)
    response["Cache-Control"] = "private, no-store"
    return response


@accounts_required
def kits_page(request, city_id=None):
    from invoices import rates
    from invoices.models import KitItem, Material

    cities = cities_for(request.user)
    city = next((item for item in cities if str(item.id) == str(city_id)), None) if city_id else None
    if city_id and city is None:
        return HttpResponseForbidden("You do not keep kits for this city.")
    if city is not None and request.method == "POST":
        try:
            rates.add_kit(request.user, city, request.POST)
            messages.success(request, "New kit row saved.")
            return redirect(reverse("invoices:kits_city", args=[city.pk]))
        except bills.Refused as problem:
            messages.error(request, problem.message)
    context = tab_context(request, "kits")
    context.update({
        "kit_cities": cities, "kit_city": city, "today": datetime.date.today(), "materials": Material.objects.filter(is_active=True),
        "rows": KitItem.objects.filter(city=city).select_related("material", "created_by").order_by(
            "kit_type", "phase", "material__display_order", "-valid_from", "-id") if city else [],
    })
    return render(request, "invoices/kits.html", context)


@accounts_required
def vendors_page(request):
    """The chosen city's vendors; + Add vendor; the AVNI vendor names not matched yet."""
    from django.db.models import Count, Max

    from invoices import setup
    from invoices.models import GST_MODES, Vendor

    context = tab_context(request, "vendors")
    city = context["city"]
    if city is not None and request.method == "POST":
        try:
            vendor = setup.add_vendor(request.user, city, request.POST)
            messages.success(request, "{} added.".format(vendor.name))
            return redirect(reverse("invoices:rates_vendor", args=[vendor.pk]) + "?added=1")
        except bills.Refused as problem:
            messages.error(request, problem.message)
            context["typed"] = request.POST
    if city is not None:
        context["vendors"] = Vendor.objects.filter(city=city).annotate(
            names=Count("avni_names", distinct=True), rates_count=Count("rates", distinct=True),
            last_bill=Max("bills__bill_date")).order_by("-is_active", "name")
        context["waiting_names"] = setup.avni_names_waiting(city)
    context["gst_modes"] = GST_MODES
    return render(request, "invoices/vendors.html", context)


VENDOR_TABS = (("rates", "Rates"), ("details", "Details"), ("names", "AVNI names"), ("bills", "Bills"), ("history", "History"))


@accounts_required
def vendor_page(request, pk, default_tab="rates"):
    """Everything about one vendor, in tabs: its rates (versions, Excel, add a material), details and on/off, the AVNI
    names that stand for it, its bills, and the history of changes."""
    from invoices import setup
    from invoices.models import GST_MODES, AvniVendorName, SetupChange, Vendor

    vendor = get_object_or_404(Vendor.objects.select_related("city"), pk=pk)
    if not bills.can_bill(request.user, vendor.city):
        return HttpResponseForbidden("You do not keep vendors of this city.")
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action.startswith("upload"):
            return rates_upload(request, vendor)
        if action in RATE_DONE or action in ("lock", ""):
            return rates_post(request, vendor)
        tab = "names" if action in ("map", "unmap") else "details"
        try:
            if action == "map":
                setup.map_name(request.user, vendor, request.POST.get("avni_name"))
                messages.success(request, "AVNI name matched to {}.".format(vendor.name))
            elif action == "unmap":
                row = get_object_or_404(AvniVendorName, pk=as_id(request.POST.get("name_id")) or 0, vendor=vendor)
                setup.unmap_name(request.user, row)
                messages.success(request, "{} no longer stands for {}.".format(row.avni_name, vendor.name))
            else:
                setup.change_vendor(request.user, vendor, request.POST)
                messages.success(request, "{} saved.".format(vendor.name))
        except bills.Refused as problem:
            messages.error(request, problem.message)
        return redirect(reverse("invoices:vendor", args=[vendor.pk]) + "?tab=" + tab)
    tab = request.GET.get("tab") or default_tab
    if tab not in dict(VENDOR_TABS):
        tab = default_tab
    context = tab_context(request, "vendors")
    context.update(vendor_city(vendor))
    context.update({"vendor": vendor, "tab": tab, "vendor_tabs": VENDOR_TABS, "title": vendor.name,
                    "crumbs": trail(("Vendors", reverse("invoices:vendors") + "?city={}".format(vendor.city_id)), (vendor.name, ""))})
    if tab == "rates":
        context.update(rates_context(request, vendor))
    elif tab == "details":
        context["gst_modes"] = GST_MODES
    elif tab == "names":
        context.update(names=AvniVendorName.objects.filter(vendor=vendor).order_by("avni_name"),
                       waiting_names=setup.avni_names_waiting(vendor.city))
    elif tab == "bills":
        context["vendor_bills"] = vendor.bills.order_by("-bill_date", "-id")[:100]
    else:
        context["history"] = SetupChange.objects.filter(kind__in=("vendor", "rate"), object_id=vendor.pk).select_related("user")[:200]
    return render(request, "invoices/vendor.html", context)


@accounts_required
def materials_page(request, pk=None):
    """Every material by phase with its AVNI count question; a new material; one material's edit form."""
    from invoices import setup
    from invoices.models import PHASES, AvniCount, Material, SetupChange, VendorRate
    from mastersheet.models import UNITS

    material = get_object_or_404(Material, pk=pk) if pk else None
    if request.method == "POST" and request.POST.get("action") in ("switch_on", "switch_off"):
        try:
            count = setup.switch_materials(request.user, request.POST.getlist("material"), request.POST["action"] == "switch_on")
            messages.success(request, "{} material{} switched {}.".format(count, "" if count == 1 else "s",
                                                                          "on" if request.POST["action"] == "switch_on" else "off"))
        except bills.Refused as problem:
            messages.error(request, problem.message)
        return redirect(reverse("invoices:materials"))
    if request.method == "POST":
        try:
            if material is None:
                made = setup.add_material(request.user, request.POST)
                messages.success(request, "{} added.".format(made.name))
            else:
                setup.change_material(request.user, material, request.POST)
                messages.success(request, "{} saved.".format(material.name))
            return redirect(reverse("invoices:materials"))
        except bills.Refused as problem:
            messages.error(request, problem.message)
            if material is not None:
                material.refresh_from_db()
    context = tab_context(request, "materials")
    counts = {}
    for material_id, question in AvniCount.objects.filter(city=None).order_by("question").values_list("material_id", "question"):
        counts.setdefault(material_id, []).append(question)
    suppliers = {}
    for material_id, name in VendorRate.objects.values_list("material_id", "vendor__name").distinct():
        suppliers.setdefault(material_id, set()).add(name)
    rows = [{"material": item, "count": ", ".join(counts.get(item.pk, [])), "vendors": sorted(suppliers.get(item.pk, ()))}
            for item in Material.objects.order_by("-is_active", "phase", "display_order", "name")]
    context.update({"rows": rows, "material": material, "units": UNITS, "phases": PHASES, "can_change": setup.every_city(request.user),
                    "questions": setup.count_questions(), "chosen_counts": counts.get(material.pk, []) if material else [],
                    "history": SetupChange.objects.filter(kind__in=("material", "count")).select_related("user")[:50]})
    if material is not None:
        context["crumbs"] = trail(("Materials and kits", reverse("invoices:materials")), (material.name, ""))
    return render(request, "invoices/materials.html", context)


TABS = (("dashboard", "Overview"), ("bills", "All bills"), ("to_bill", "Houses to bill"), ("requests", "Requests"),
        ("vendors", "Vendors"), ("materials", "Materials and kits"))


DEFAULT_CITY = "pune"
BILL_FILTERS = ("status", "source", "vendor", "month", "q")
BILL_FROM = (("page", "This page"), ("trial", "Trial"), ("copied", "Old screen"))
CITY_COOKIE, BILLS_COOKIE = "invoices_city", "invoices_bills"


def chosen_city(request):
    cities = cities_for(request.user)
    wanted = str(request.GET.get("city") or request.session.get("invoices_city") or request.COOKIES.get(CITY_COOKIE) or "")
    first = next((city for city in cities if city.name.city_name.strip().lower() == DEFAULT_CITY), cities[0] if cities else None)
    city = next((city for city in cities if str(city.id) == wanted), first)
    if city is not None:
        request.session["invoices_city"] = city.id
        if str(city.id) != request.COOKIES.get(CITY_COOKIE):
            request.invoices_remember = dict(getattr(request, "invoices_remember", {}), **{CITY_COOKIE: str(city.id)})
    return cities, city


def chosen_month(request, today):
    try:
        month = datetime.datetime.strptime(request.GET.get("month", ""), "%Y-%m").date()
    except ValueError:
        return today.replace(day=1)
    return month if 2000 <= month.year <= 2100 else today.replace(day=1)


TITLES = {"dashboard": "Invoices overview", "bills": "All bills", "to_bill": "Houses to bill", "requests": "Requests",
          "vendors": "Vendors", "materials": "Materials and kits", "rates": "Vendor rates", "kits": "Kits",
          "downloads": "Downloads", "not_given": "Completed, material not given", "": "New invoice"}
SUB_PAGES = {"kits": "materials", "rates": "vendors", "downloads": "dashboard", "not_given": "dashboard"}


def trail(*parts):
    """The breadcrumb after Home and Accounts: Invoices, then the page's own steps [(text, address or "")]."""
    return [("Invoices", reverse("invoices:dashboard"))] + list(parts)


def tab_context(request, active):
    cities, city = chosen_city(request)
    title = TITLES.get(active, "Invoices")
    from invoices import switch

    crumbs = trail((title, "")) if active != "dashboard" else [("Invoices overview", "")]
    if active in SUB_PAGES:
        parent = SUB_PAGES[active]
        crumbs = trail((TITLES[parent], reverse("invoices:" + parent)), (title, ""))
    tabs = [(key, label, reverse("invoices:" + key)) for key, label in TABS]
    return {"tabs": tabs, "active": SUB_PAGES.get(active, active), "cities": cities, "city": city, "title": title,
            "mode_banner": switch.banner(city), "crumbs": crumbs}


@accounts_required
@require_GET
def dashboard_page(request):
    from dateutil.relativedelta import relativedelta

    from invoices import dashboard

    context = tab_context(request, "dashboard")
    today = datetime.date.today()
    month = chosen_month(request, today)
    from invoices.downloads import KINDS

    from invoices.dashboard import financial_year_start

    first = financial_year_start(today).year
    context.update(month=month, months=[today.replace(day=1) - relativedelta(months=back) for back in range(12)], kinds=KINDS,
                   years=["{}-{:02d}".format(year, (year + 1) % 100) for year in range(first - 1, max(first - 7, 2017), -1)],
                   year=request.GET.get("fy", "")[:7])
    if context["city"] is not None:
        context["figures"] = dashboard.figures(request.user, context["city"], month, today)
        from invoices import desk

        cards = desk.cards(context["city"], today)
        context["ready_cards"] = [card for card in cards if card["state"] == "ready"]
        context["waiting_cards"] = [card for card in cards if card["state"] == "waiting"]
        context["ready_houses"] = len({uuid for card in cards for uuid in card["house_ids"]})
        context["ready_amount"] = sum(card["expected"] for card in cards)
        context["waiting_houses"] = sum(card["waiting_houses"] for card in cards)
        context["waiting_challans"] = sum(card["challans_waiting"] for card in cards)
        without, since, until = dashboard.completed_not_given(context["city"], today)
        context.update(not_given_houses=len(without), not_given_billed=sum(1 for row in without if row["bills"]), not_given_since=since)
    return render(request, "invoices/dashboard.html", context)


@accounts_required
@require_GET
def desk_page(request):
    from invoices import desk

    context = tab_context(request, "")
    if context["city"] is not None:
        context["cards"] = desk.cards(context["city"], datetime.date.today())
    return render(request, "invoices/desk.html", context)


@accounts_required
@require_GET
def worksheet_page(request, vendor_id=None, pk=None):
    from invoices.models import Vendor

    invoice = get_object_or_404(Invoice.objects.select_related("vendor"), pk=pk) if pk else None
    if invoice is not None and not bills.can_bill(request.user, bills.bill_city(invoice)):
        return render(request, "invoices/refused.html", {"message": "You do not bill for this city."}, status=403)
    vendor = invoice.vendor if invoice else get_object_or_404(Vendor, pk=vendor_id)
    if not bills.can_bill(request.user, vendor.city):
        return render(request, "invoices/refused.html", {"message": "You do not bill for this city."}, status=403)
    if invoice is not None and invoice.source == "copied":
        return bill_view(request, invoice)
    from invoices import switch
    from invoices.models import QuantityReason

    cities = cities_for(request.user)
    if invoice is None:
        title = "New invoice"
        crumbs = trail(("New invoice", reverse("invoices:new") + "?city={}".format(vendor.city_id)), (vendor.name, ""))
    else:
        title = "Bill {}".format(invoice.bill_number) if invoice.bill_number else "Draft bill"
        crumbs = trail(("All bills", reverse("invoices:bills") + "?city={}".format(vendor.city_id)),
                       ("{}, {}".format(vendor.name, "bill " + invoice.bill_number if invoice.bill_number else "draft bill"), ""))
    return render(request, "invoices/worksheet.html", {
        "title": title, "crumbs": crumbs,
        "vendor": vendor, "city": vendor.city, "invoice": invoice,
        "slums_json": page_json(slums_of([vendor.city])),
        "invoice_json": page_json(invoice_json(invoice) if invoice else None), "cities": cities,
        "vendor_name_json": page_json(vendor.name), "phases": PHASES, "mode_banner": switch.banner(vendor.city),
        "mode": switch.mode_for(vendor.city), "one_sponsor": compose.one_sponsor(vendor.city), "quantity_reasons_json": page_json(QuantityReason.offered()),
        "can_check": can_check_challans(request.user, vendor.city_id),
    })


def can_check_challans(user, city_id):
    """Check now (verify a challan directly) is offered only to the group of the challan's last level, Accounts."""
    from verification.services import steps

    levels = steps.chain("challan", city_id)
    return bool(levels) and steps.holds(user, levels[-1])


def bill_view(request, invoice):
    """A bill copied from the old screen, read only: every item with its houses, the totals and the history."""
    from collections import OrderedDict

    from invoices import money, switch
    from invoices.models import PHASE_NAMES

    groups = OrderedDict()
    houses = set()
    for line in invoice.lines.select_related("material", "slum").prefetch_related("houses__sponsor_project").order_by(
            "slum__name", "phase", "material__display_order", "id"):
        rows = sorted(line.houses.all(), key=lambda house: money.house_order(house.household_number))
        houses.update((house.slum_id, house.household_key) for house in rows)
        groups.setdefault((line.slum.name, PHASE_NAMES.get(line.phase, line.phase)), []).append({"line": line, "houses": rows})
    old = invoice.old_figures or {}
    lines_total = invoice.subtotal + invoice.gst_total
    try:
        old_total = money.round2(money.to_decimal(old.get("total"))) if old.get("total") not in (None, "") else None
    except Exception:
        old_total = None
    vendor = invoice.vendor
    return render(request, "invoices/bill_view.html", {
        "title": "Bill {}".format(invoice.bill_number), "invoice": invoice, "vendor": vendor, "city": vendor.city,
        "crumbs": trail(("All bills", reverse("invoices:bills") + "?city={}".format(vendor.city_id)),
                        ("{}, bill {}".format(vendor.name, invoice.bill_number), "")),
        "groups": [{"slum": slum, "phase": phase, "lines": rows} for (slum, phase), rows in groups.items()],
        "house_count": len(houses), "charges": invoice.transport + invoice.loading,
        "old_total": old_total, "lines_total": lines_total,
        "old_differs": old_total is not None and abs(old_total - lines_total) >= money.to_decimal("0.01"),
        "closed": switch.old_screen_closed(vendor.city_id),
        "old_link": reverse("admin:mastersheet_invoice_change", args=[invoice.old_invoice_id]) if invoice.old_invoice_id else "",
        "events": invoice.events.select_related("user").order_by("-id")[:50],
    })


@accounts_required
@require_POST
def bill_paid(request, pk):
    """Mark paid from the read-only view of a copied bill, once its city enters bills only on the new page."""
    invoice = get_object_or_404(Invoice.objects.select_related("vendor"), pk=pk)
    if not bills.can_bill(request.user, bills.bill_city(invoice)):
        return HttpResponseForbidden("You do not bill for this city.")
    try:
        bills.mark_paid(invoice, request.user)
        messages.success(request, "Bill {} marked paid.".format(invoice.bill_number))
    except bills.Refused as problem:
        messages.error(request, problem.message)
    return redirect(reverse("invoices:invoice", args=[invoice.pk]))


@accounts_required
@require_GET
def bills_page(request):
    from dateutil.relativedelta import relativedelta

    from invoices.dashboard import in_city
    from invoices.models import STATUSES

    saved = QueryDict(request.COOKIES.get(BILLS_COOKIE, ""))
    if not any(key in request.GET for key in BILL_FILTERS + ("page",)) and any(saved.get(key) for key in BILL_FILTERS):
        restored = QueryDict(mutable=True)
        if request.GET.get("city", "").isdecimal():
            restored["city"] = request.GET["city"]
        for key in BILL_FILTERS:
            if saved.get(key):
                restored[key] = saved[key][:100]
        return redirect(reverse("invoices:bills") + "?" + restored.urlencode())
    context = tab_context(request, "bills")
    kept = QueryDict(mutable=True)
    for key in BILL_FILTERS:
        if request.GET.get(key):
            kept[key] = request.GET[key][:100]
    if kept.urlencode() != saved.urlencode():
        request.invoices_remember = dict(getattr(request, "invoices_remember", {}), **{BILLS_COOKIE: kept.urlencode()})
    rows = Invoice.objects.none()
    if context["city"] is not None:
        rows = in_city(Invoice.objects.all(), context["city"]).select_related("vendor").order_by("-created_on", "-id")
        status, vendor, number = request.GET.get("status", ""), request.GET.get("vendor", ""), request.GET.get("q", "").strip()[:100]
        if status == "practice":
            rows = rows.filter(is_practice=True)
        elif status == "counted":
            rows = rows.filter(status__in=("entered", "paid"), is_practice=False)
        elif status in dict(STATUSES):
            rows = rows.filter(status=status, is_practice=False)
        source = request.GET.get("source", "")
        if source == "trial":
            rows = rows.filter(is_practice=True)
        elif source == "page":
            rows = rows.filter(source="page", is_practice=False)
        elif source == "copied":
            rows = rows.filter(source="copied")
        if vendor.isdecimal():
            rows = rows.filter(vendor_id=int(vendor))
        if number:
            rows = rows.filter(pk__in=Invoice.objects.filter(
                Q(bill_number__icontains=number) | Q(vendor__name__icontains=number) | Q(lines__slum__name__icontains=number)
                | Q(lines__challan_number__iexact=number) | Q(lines__houses__household_number__iexact=number)).values("pk"))
        if request.GET.get("month"):
            month = chosen_month(request, datetime.date.today())
            rows = rows.filter(bill_date__gte=month, bill_date__lt=month + relativedelta(months=1))
    from django.core.paginator import Paginator
    from invoices.models import Vendor

    trial_count = in_city(Invoice.objects.filter(is_practice=True), context["city"]).count() if context["city"] else 0
    context.update(page=Paginator(rows, 50).get_page(request.GET.get("page")), statuses=[pair for pair in STATUSES if pair[0] not in ("entered", "paid")], sources=BILL_FROM, trial_count=trial_count,
                   vendors=Vendor.objects.filter(city=context["city"]).order_by("name") if context["city"] else [],
                   query=request.GET, filtered=bool(kept))
    return render(request, "invoices/bills.html", context)


@accounts_required
@require_GET
def to_bill_page(request):
    from invoices import desk

    context = tab_context(request, "to_bill")
    groups = []
    if context["city"] is not None:
        today = datetime.date.today()
        for card in desk.cards(context["city"], today):
            for group in card["groups"]:
                groups.append({"vendor": card["vendor"], "group": group, "phase": PHASE_NAMES.get(group["phase"], group["phase"]),
                               "waiting_days": (today - group["challan"]["day"]).days if group["challan"]["day"] else None})
    context["groups"] = groups
    return render(request, "invoices/to_bill.html", context)


@accounts_required
@require_GET
def not_given_page(request):
    """The filters and an empty table; not_given.js asks api.not_given_json for the houses."""
    from invoices.dashboard import NOT_GIVEN_YEARS_FROM, financial_year_start

    context = tab_context(request, "not_given")
    first = financial_year_start(datetime.date.today()).year
    context.update(asked=not_given_asked(request), phase_choices=[pair for pair in PHASES if pair[0] != "st"],
                   years=["{}-{:02d}".format(year, (year + 1) % 100) for year in range(first, NOT_GIVEN_YEARS_FROM - 1, -1)])
    return render(request, "invoices/not_given.html", context)


@accounts_required
@require_GET
def downloads_page(request):
    from invoices.downloads import KINDS

    from invoices.dashboard import financial_year_start

    context = tab_context(request, "downloads")
    first = financial_year_start(datetime.date.today()).year
    context.update(kinds=KINDS, years=["{}-{:02d}".format(year, (year + 1) % 100) for year in range(first, max(first - 6, 2017), -1)],
                   year=request.GET.get("fy", ""))
    return render(request, "invoices/downloads.html", context)


@accounts_required
@require_GET
def download(request, kind):
    from django.http import Http404, HttpResponse

    from invoices import downloads
    from invoices.dashboard import financial_year

    if kind not in downloads.BUILDERS and kind != downloads.NOT_GIVEN:
        raise Http404()
    cities, city = chosen_city(request)
    if city is None:
        return HttpResponseForbidden("You do not cover any city.")
    since, until = financial_year(request.GET.get("fy"))
    name, data = downloads.workbook(kind, city, datetime.date.today(), since, until, not_given_asked(request))
    response = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="{}"'.format(name)
    response["Cache-Control"] = "private, no-store"
    return response


@accounts_required
@require_POST
def delete_trials(request):
    """All trial bills of the chosen city, deleted (superusers only)."""
    city = next((item for item in cities_for(request.user) if str(item.id) == request.POST.get("city", "")), None)
    if city is None:
        return HttpResponseForbidden("You do not cover this city.")
    try:
        count = bills.delete_all_trial(city, request.user)
    except bills.Refused as problem:
        return HttpResponseForbidden(problem.message)
    messages.success(request, "{} trial bill{} of {} deleted.".format(count, "" if count == 1 else "s", city))
    return redirect(reverse("invoices:bills") + "?city={}&status=practice".format(city.id))
