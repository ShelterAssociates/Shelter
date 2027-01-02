"""The invoices pages: server-rendered shells; the page asks api.py for everything else."""

import datetime
import json
import re

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponseForbidden, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.http import require_GET, require_POST

from invoices import bills, compose, requests
from invoices.access import accounts_required, as_id, cities_for
from invoices.api import invoice_json, not_given_asked
from invoices.models import PHASE_NAMES, PHASES, ChangeRequest, Invoice
from invoices.seeding import GST_RATES
from master.models import Slum
from verification.permissions import city_ids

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
    """Accounts' own requests: open ones first, then answered ones of the last 60 days (or of the chosen dates)."""
    from datetime import timedelta

    from django.utils import timezone
    from utils import day_range
    from verification.permissions import city_ids

    rows = ChangeRequest.objects.select_related("slum", "invoice", "invoice__vendor", "material", "answered_by")
    allowed = city_ids(request.user)
    if allowed is not None:
        rows = rows.filter(slum__electoral_ward__administrative_ward__city_id__in=allowed)
    context = tab_context(request, "requests")
    context.update(day_range.context(request.GET))
    chosen = context["day_range"]
    if not chosen["dates"]:
        chosen = {"since": timezone.localdate() - timedelta(days=60), "until": None}
    rows = day_range.narrow(rows, "asked_on__date", context["day_range"])
    context.update({
        "open": rows.filter(status__in=requests.OPEN).order_by("asked_on"),
        "answered": day_range.narrow(rows, "asked_on__date", chosen).exclude(status__in=requests.OPEN).order_by("-answered_on", "-asked_on"),
    })
    context["checks"] = [row for row in requests.open_checks_for(request.user) if day_range.holds(context["day_range"], row.asked_on)]
    if request.GET.get("format") == "xlsx":
        return requests_file(context)
    return render(request, "invoices/requests.html", context)


def requests_file(context):
    from verification.services import list_files
    from verification.services.present import person, shown_moment

    columns = (("Slum", 30), ("House", 10), ("What", 22), ("Material", 22), ("AVNI says", 18), ("Asked for", 18), ("Note", 40), ("Bill", 18),
               ("Vendor", 30), ("Asked on", 18), ("State", 30))

    def lines(rows, answered):
        for row in rows:
            state = row.get_status_display() if answered else (
                "Corrected in AVNI, waiting for the sync" if row.status == "corrected" else "With the data team")
            yield [row.slum.name, row.household_number, row.get_what_display(), row.material.name if row.material else "", row.current_value,
                   row.asked_value, row.note, row.invoice.bill_number if row.invoice else "", row.invoice.vendor.name if row.invoice else "",
                   shown_moment(row.asked_on), state] + ([row.answer_note, person(row.answered_by) if row.answered_by else "",
                                                          shown_moment(row.answered_on)] if answered else [])

    return list_files.answer("requests", [
        ("Open", columns, lines(context["open"], False)),
        ("Answered", columns + (("Answer", 40), ("By", 20), ("Answered on", 18)), lines(context["answered"], True)),
        ("Papers asked for", list_files.CHECKS, list_files.checks(context["checks"])),
    ], [["Asked on", context["day_range"]["dates"] or "Open: every date. Answered: the last 60 days"]])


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
    from invoices import list_files, rates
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
    if list_files.wanted(request) and city is not None:
        return list_files.kits_file(city, KitItem.objects.filter(city=city).select_related("city__name", "material", "created_by").order_by(
            "kit_type", "phase", "material__display_order", "-valid_from", "-id"))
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

    from invoices import list_files, setup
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
        if list_files.wanted(request):
            return list_files.vendors_file(city, context["vendors"], context["waiting_names"])
    context["gst_modes"] = GST_MODES
    return render(request, "invoices/vendors.html", context)


VENDOR_TABS = (("rates", "Rates"), ("details", "Details"), ("names", "AVNI names"), ("bills", "Bills"), ("history", "History"))


def vendor_bills(user, vendor):
    """(the vendor's bills in the user's cities, [(another of these cities, its number of bills)])."""
    from django.db.models import Count

    from invoices.models import InvoiceLine

    city, lines = "slum__electoral_ward__administrative_ward__city", InvoiceLine.objects.filter(invoice__vendor=vendor).order_by()
    allowed, rows = city_ids(user), vendor.bills.order_by("-bill_date", "-id")
    if allowed is not None:
        here = Q(pk__in=lines.filter(**{city + "__in": allowed}).values("invoice"))
        rows = rows.filter(here | ~Q(pk__in=lines.values("invoice")) if vendor.city_id in allowed else here)
    counts = dict(lines.values_list(city).annotate(Count("invoice", distinct=True)))
    return rows, [(item, counts[item.pk]) for item in cities_for(user) if item.pk in counts and item.pk != vendor.city_id]


@accounts_required
def vendor_page(request, pk, default_tab="rates"):
    """Everything about one vendor, in tabs: its rates (versions, Excel, add a material), details and on/off, the AVNI
    names that stand for it, its bills, and the history of changes."""
    from invoices import list_files, setup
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
    if list_files.wanted(request) and tab == "rates":
        return list_files.rates_file(vendor, datetime.date.today())
    if list_files.wanted(request) and tab == "bills":
        return list_files.bills_file(("bills", vendor.name), vendor_bills(request.user, vendor)[0], [("Vendor", vendor.name)])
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
        rows, context["other_cities"] = vendor_bills(request.user, vendor)
        context["vendor_bills"] = rows[:100]
    else:
        context["history"] = SetupChange.objects.filter(kind__in=("vendor", "rate"), object_id=vendor.pk).select_related("user")[:200]
    return render(request, "invoices/vendor.html", context)


@accounts_required
def materials_page(request, pk=None):
    """Every material by phase with its AVNI count question; a new material; one material's edit form."""
    from invoices import list_files, setup
    from invoices.models import PHASES, AvniCount, KitItem, Material, SetupChange, VendorRate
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
    for material_id, name in VendorRate.objects.filter(vendor__city__in=context["cities"]).values_list("material_id", "vendor__name").distinct():
        suppliers.setdefault(material_id, set()).add(name)
    rows = [{"material": item, "count": ", ".join(counts.get(item.pk, [])), "vendors": sorted(suppliers.get(item.pk, ()))}
            for item in Material.objects.order_by("-is_active", "phase", "display_order", "name")]
    if list_files.wanted(request):
        return list_files.materials_file(rows, KitItem.objects.filter(city__in=context["cities"]).select_related(
            "city__name", "material", "created_by").order_by("city__name__city_name", "kit_type", "phase", "material__display_order",
                                                             "-valid_from", "-id"))
    context.update({"rows": rows, "material": material, "units": UNITS, "phases": PHASES, "can_change": setup.every_city(request.user),
                    "questions": setup.count_questions(), "chosen_counts": counts.get(material.pk, []) if material else [],
                    "history": SetupChange.objects.filter(kind__in=("material", "count")).select_related("user")[:50]})
    if material is not None:
        context["crumbs"] = trail(("Materials and kits", reverse("invoices:materials")), (material.name, ""))
    return render(request, "invoices/materials.html", context)


TABS = (("dashboard", "Overview"), ("bills", "All bills"), ("to_bill", "Houses to bill"), ("requests", "Requests"),
        ("vendors", "Vendors"), ("materials", "Materials and kits"))


DEFAULT_CITY = "pune"
BILL_DATES = ("cycle", "from", "to", "month", "fy")      # month and fy: links from before the shared date filter
BILL_FILTERS = ("status", "source", "vendor", "q", "paper", "payment", "shifted") + BILL_DATES
BILL_FROM = (("new", "New form, with trial"), ("page", "New form, without trial"), ("trial", "Trial only"), ("copied", "Old screen"))
BILL_PAPER = (("yes", "Collected"), ("no", "Not collected"))
BILL_SHIFTED = (("yes", "House changed"), ("waits", "Waits for someone"))
BILL_PAYMENT = (("given", "Date given"), ("none", "Date not given"), ("undated", "Paid without a date"))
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
    from invoices import marks, shifted_bills, switch
    from invoices.models import QuantityReason
    from utils import day_range

    cities = cities_for(request.user)
    if invoice is None:
        title = "New invoice"
        crumbs = trail(("New invoice", reverse("invoices:new") + "?city={}".format(vendor.city_id)), (vendor.name, ""))
    else:
        title = "Bill {}".format(invoice.bill_number) if invoice.bill_number else "Draft bill"
        crumbs = trail(("All bills", reverse("invoices:bills") + "?city={}".format(vendor.city_id)),
                       ("{}, {}".format(vendor.name, "bill " + invoice.bill_number if invoice.bill_number else "draft bill"), ""))
    days = day_range.context(request.GET)
    return render(request, "invoices/worksheet.html", {
        "title": title, "crumbs": crumbs, "ranges_json": page_json(day_range.ranges(days["day_range_options"])),
        "day_range": days["day_range"], "day_range_options": days["day_range_options"],
        "vendor": vendor, "city": vendor.city, "invoice": invoice, "shifts": shifted_bills.shown(invoice) if invoice else [],
        "slums_json": page_json(slums_of([vendor.city])),
        "marks_json": page_json({"id": invoice.pk, "status": invoice.status, "marks": marks.panel(invoice)} if invoice else None),
        "invoice_json": page_json(invoice_json(invoice) if invoice else None), "cities": cities,
        "vendor_name_json": page_json(vendor.name), "phases": PHASES, "mode_banner": switch.banner(vendor.city),
        "mode": switch.mode_for(vendor.city), "one_sponsor": compose.one_sponsor(vendor.city), "quantity_reasons_json": page_json(QuantityReason.offered()),
    })


def bill_view(request, invoice):
    """A bill copied from the old screen, read only: every item with its houses, the totals and the history."""
    from collections import OrderedDict

    from invoices import marks, money, shifted_bills, switch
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
    vendor, events = invoice.vendor, list(invoice.events.select_related("user").order_by("-id")[:50])
    for event in events:
        event.text = marks.event_text(event)
    return render(request, "invoices/bill_view.html", {
        "title": "Bill {}".format(invoice.bill_number), "invoice": invoice, "shifts": shifted_bills.shown(invoice), "vendor": vendor, "city": vendor.city,
        "crumbs": trail(("All bills", reverse("invoices:bills") + "?city={}".format(vendor.city_id)),
                        ("{}, bill {}".format(vendor.name, invoice.bill_number), "")),
        "groups": [{"slum": slum, "phase": phase, "lines": rows} for (slum, phase), rows in groups.items()],
        "house_count": len(houses), "charges": invoice.transport + invoice.loading,
        "old_total": old_total, "lines_total": lines_total,
        "old_differs": old_total is not None and abs(old_total - lines_total) >= money.to_decimal("0.01"),
        "closed": switch.old_screen_closed(vendor.city_id), "gone": bills.old_gone(invoice),
        "can_cancel": invoice.status == "entered" or invoice.status == "paid" and request.user.is_superuser,
        "old_link": reverse("admin:mastersheet_invoice_change", args=[invoice.old_invoice_id]) if invoice.old_invoice_id else "",
        "events": events, "marks_json": page_json({"id": invoice.pk, "status": invoice.status, "marks": marks.panel(invoice)}),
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
@require_POST
def bill_cancel(request, pk):
    """Cancel from the read-only view of a copied bill whose old bill was deleted in the old screen."""
    invoice = get_object_or_404(Invoice.objects.select_related("vendor"), pk=pk)
    if not bills.can_bill(request.user, bills.bill_city(invoice)):
        return HttpResponseForbidden("You do not bill for this city.")
    try:
        bills.cancel(invoice, request.user, request.POST.get("reason"))
        messages.success(request, "Bill {} cancelled.".format(invoice.bill_number))
    except bills.Refused as problem:
        messages.error(request, problem.message + ".")
    return redirect(reverse("invoices:invoice", args=[invoice.pk]))


@accounts_required
@require_POST
def bill_shift(request, pk, record, action):
    """Accounts' click on a bill whose material was shifted: change the house of a paid bill, or put the first house back."""
    from invoices import shifted_bills
    from invoices.models import ShiftedBill

    found = get_object_or_404(ShiftedBill.objects.select_related("invoice__vendor"), pk=record, invoice_id=pk)
    try:
        done = (shifted_bills.confirm if action == "confirm" else shifted_bills.put_back)(found, request.user)
        messages.success(request, "Bill {} names house {} now. The amounts are the same.".format(
            found.invoice.bill_number, done.receiver_number if action == "confirm" else done.giver_number))
    except bills.Refused as problem:
        messages.error(request, problem.message + ".")
    return redirect(reverse("invoices:invoice", args=[pk]))


def bill_filters(params):
    """The filters of All bills that are set, as an address; the dates as the shared date filter writes them."""
    from utils import day_range

    kept = QueryDict(mutable=True)
    for key in BILL_FILTERS:
        if key not in BILL_DATES and params.get(key):
            kept[key] = params[key].replace("\0", "")[:100]
    if kept.get("status") == "practice":        # links from before Trial was in From
        kept.pop("status")
        kept["source"] = "trial"
    for key, value in day_range.query(day_range.read(params)).items():
        kept[key] = value
    return kept


def unknown_filters(params, kept, vendors):
    """The names of the filters whose value is not one of the choices: such an address shows no bill, never every bill."""
    from utils import day_range

    known = (("status", "Status", dict(BILL_STATUSES)), ("source", "From", dict(BILL_FROM)),
             ("vendor", "Vendor", {str(vendor.pk) for vendor in vendors}), ("paper", "Paper bill", dict(BILL_PAPER)),
             ("payment", "Payment", dict(BILL_PAYMENT)), ("shifted", "Shifted material", dict(BILL_SHIFTED)))
    found = [name for key, name, choices in known if kept.get(key) and kept[key] not in choices]
    cycle = (params.get("cycle") or "").strip()
    if cycle == day_range.CUSTOM:
        wrong = any((params.get(key) or "").strip() and not day_range.iso_day(params[key]) for key in ("from", "to"))
    else:
        wrong = not kept.get("cycle") and any((params.get(key) or "").strip() for key in ("cycle", "month", "fy"))
    return found + (["Bill date"] if wrong else [])


def bill_rows(city, asked):
    """The bills of a city the filters leave, the latest added first."""
    from invoices.dashboard import of_city
    from invoices.models import STATUSES, InvoiceHouse, InvoiceLine, ShiftedBill
    from utils import day_range

    rows = of_city(city).select_related("vendor", "collected_by").order_by("-created_on", "-id")
    status, source, number = asked.get("status", ""), asked.get("source", ""), asked.get("q", "").strip()
    if status == "counted":
        rows = rows.filter(status__in=("entered", "paid"), is_practice=False)
    elif status in ("entered", "paid"):
        rows = rows.filter(status=status)        # as the badges Not paid and Paid, trial bills too
    elif status in dict(STATUSES):
        rows = rows.filter(status=status, is_practice=False)
    if source == "new":
        rows = rows.filter(source="page")
    elif source == "trial":
        rows = rows.filter(is_practice=True)
    elif source == "page":
        rows = rows.filter(source="page", is_practice=False)
    elif source == "copied":
        rows = rows.filter(source="copied")
    paper, payment = asked.get("paper", ""), asked.get("payment", "")
    if paper == "yes":
        rows = rows.filter(status__in=("entered", "paid")).exclude(collected_on=None)
    elif paper == "no":
        rows = rows.filter(collected_on=None, status__in=("entered", "paid"))
    if payment == "given":
        rows = rows.exclude(payment_date=None)
    elif payment == "none":
        rows = rows.filter(payment_date=None, status__in=("entered", "paid"))
    elif payment == "undated":
        rows = rows.filter(payment_date=None, status="paid")
    if asked.get("shifted") in dict(BILL_SHIFTED):
        states = [ShiftedBill.CHANGED] if asked["shifted"] == "yes" else ShiftedBill.WAITING
        rows = rows.filter(pk__in=ShiftedBill.objects.filter(state__in=states).order_by().values("invoice"))
    if asked.get("vendor"):
        rows = rows.filter(vendor_id=as_id(asked["vendor"]) or 0)
    if number:
        lines, houses = InvoiceLine.objects.order_by(), InvoiceHouse.objects.order_by()
        rows = rows.filter(
            Q(bill_number__icontains=number) | Q(vendor__name__icontains=number)
            | Q(pk__in=lines.filter(Q(slum__name__icontains=number) | Q(challan_number__iexact=number)).values("invoice"))
            | Q(pk__in=houses.filter(household_number__iexact=number).values("line__invoice")))
    return day_range.narrow(rows, "bill_date", day_range.read(asked))


BILL_STATUSES = (("counted", "Entered or paid"), ("entered", "Not paid"), ("paid", "Paid"), ("draft", "Draft"), ("cancelled", "Cancelled"))


def filter_words(city, kept, vendors, unknown=()):
    """[(filter, what was chosen)] of a list of bills, for its Excel file."""
    from utils import day_range

    chosen = {"vendor": {str(vendor.pk): vendor.name for vendor in vendors}, "status": dict(BILL_STATUSES), "source": dict(BILL_FROM),
              "paper": dict(BILL_PAPER), "payment": dict(BILL_PAYMENT), "shifted": dict(BILL_SHIFTED), "q": {kept.get("q"): kept.get("q")}}
    words = [(name, chosen[key].get(kept.get(key), "")) for key, name in (
        ("status", "Status"), ("source", "From"), ("vendor", "Vendor"), ("paper", "Paper bill"), ("payment", "Payment"), ("shifted", "Shifted material"), ("q", "Search"))]
    words.insert(3, ("Bill date", day_range.read(kept)["dates"]))
    return [("City", str(city))] + [(name, "Not known, so no bill is shown" if name in unknown else value or "All") for name, value in words]


def bill_vendors(city):
    """The Vendor choice of All bills: the city's own vendors, and those of other cities with a bill here."""
    from invoices.dashboard import billed_vendors
    from invoices.models import Vendor

    if city is None:
        return []
    return list(Vendor.objects.filter(Q(city=city) | Q(pk__in=billed_vendors(city).values("pk"))).select_related("city__name").order_by("name", "id"))


@accounts_required
@require_GET
def bills_page(request):
    from django.core.paginator import Paginator

    from invoices import list_files, marks, shifted_bills
    from utils import day_range

    saved = QueryDict(request.COOKIES.get(BILLS_COOKIE, ""))
    context = tab_context(request, "bills")
    city = context["city"]
    vendors = bill_vendors(city)
    if not any(key in request.GET for key in BILL_FILTERS + ("page", "format")):
        restored = bill_filters(saved)
        if restored.get("vendor") and restored["vendor"] not in {str(vendor.pk) for vendor in vendors}:
            restored.pop("vendor")
            messages.info(request, "Bills of every vendor: the vendor chosen before has no bill in {}.".format(city))
        if restored:
            if request.GET.get("city", "").isdecimal():
                restored["city"] = request.GET["city"]
            return redirect(reverse("invoices:bills") + "?" + restored.urlencode())
    kept = bill_filters(request.GET)
    unknown = unknown_filters(request.GET, kept, vendors)
    rows = Invoice.objects.none() if unknown or city is None else bill_rows(city, kept)
    if list_files.wanted(request) and city is not None:
        return list_files.bills_file(("bills", city), rows, filter_words(city, kept, vendors, unknown))
    if not unknown and kept.urlencode() != saved.urlencode():
        request.invoices_remember = dict(getattr(request, "invoices_remember", {}), **{BILLS_COOKIE: kept.urlencode()})
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    notes = marks.notes_of([bill.pk for bill in page])
    shifted_bills.flags(list(page.object_list))
    for bill in page:
        bill.notes, bill.gap = notes.get(bill.pk, []), bills.difference(bill)
    from_all = QueryDict(kept.urlencode(), mutable=True)
    if from_all.get("source") and not unknown and not page.paginator.count:     # a vendor with old bills only
        from_all.pop("source")
        context.update(from_all=from_all.urlencode(), from_all_count=bill_rows(city, from_all).count())
    context.update(
        page=page, statuses=BILL_STATUSES, sources=BILL_FROM,
        papers=BILL_PAPER, payments=BILL_PAYMENT, shifts=BILL_SHIFTED, vendors=vendors, query=kept, filtered=bool(kept or unknown), unknown=unknown,
        trials=rows.filter(is_practice=True).count(), address=kept.urlencode(),
        trial_count=bill_rows(city, {"source": "trial"}).count() if kept.get("source") == "trial" and city is not None else 0,
        today=datetime.date.today(), **day_range.context(kept))
    return render(request, "invoices/bills.html", context)


@accounts_required
@require_POST
def bill_marks(request):
    """The ticked bills of All bills: paper bill collected or not, or one payment date; back to the same list."""
    from invoices import marks

    back = bill_filters(request.POST) or QueryDict("status=", mutable=True)
    for key in ("city", "page"):
        if as_id(request.POST.get(key)):
            back[key] = request.POST[key].strip()
    action = request.POST.get("action", "")
    try:
        changed, same, refused = marks.mark_many(request.user, request.POST.getlist("bill"), action, request.POST.get("day"))
    except bills.Refused as problem:
        messages.error(request, problem.message + ".")
    else:
        if changed or same:
            messages.success(request, "{}: {} bill{}.{}".format(
                marks.MANY[action], changed, "" if changed == 1 else "s", " {} already so.".format(same) if same else ""))
        for reason, numbers in refused.items():
            messages.error(request, "Not done for {}: {}.".format(", ".join(numbers), reason[0].lower() + reason[1:]))
    return redirect(reverse("invoices:bills") + "?" + back.urlencode())


@accounts_required
@require_GET
def to_bill_page(request):
    from invoices import desk
    from utils import day_range

    context = tab_context(request, "to_bill")
    context.update(day_range.context(request.GET))
    chosen, groups = context["day_range"], []
    if context["city"] is not None:
        today = datetime.date.today()
        for card in desk.cards(context["city"], today):
            for group in card["groups"]:
                if not day_range.holds(chosen, group["challan"]["day"]):
                    continue
                groups.append({"vendor": card["vendor"], "group": group, "phase": PHASE_NAMES.get(group["phase"], group["phase"]),
                               "waiting_days": (today - group["challan"]["day"]).days if group["challan"]["day"] else None})
    if request.GET.get("format") == "xlsx":
        return to_bill_file(context["city"], groups, request.GET.get("q", "")[:100], chosen)
    context["groups"] = groups
    return render(request, "invoices/to_bill.html", context)


TO_BILL_COLUMNS = (("Vendor", 34), ("Slum", 30), ("Phase", 16), ("Challan", 12), ("Delivered", 12), ("Houses", 8), ("House numbers", 40),
                   ("State", 10), ("What it waits for", 70), ("Days", 8))


def to_bill_file(city, groups, search, chosen):
    """The list as Excel. The search is the page's own: every word is somewhere in the row (pages.js, data-filter)."""
    from verification.services import list_files

    words, lines = re.split(r"[\s,]+", search.lower()), []
    for row in groups:
        group, day = row["group"], row["group"]["challan"]["day"]
        ready = group["state"] == "ready"
        why = (group.get("questions") if ready else group["waiting"]) or []
        line = [row["vendor"].name, str(group["slum"] or ""), str(row["phase"]), group["challan"]["number"], day.strftime("%d-%m-%Y") if day else "",
                group["houses_to_bill"], ", ".join(group.get("house_numbers") or []), "Ready" if ready else "Waiting", "; ".join(why), row["waiting_days"]]
        text = " ".join(str(part) for part in line[:4] + [day.strftime("%d-%b") if day else ""] + line[5:8] + list(why if ready else why[:3]) + [line[9]])
        if all(word in text.lower() for word in words):
            lines.append(line)
    return list_files.answer("houses-to-bill", [("Houses to bill", TO_BILL_COLUMNS, lines)], [
        ["City", str(city or "")], ["Delivery date", chosen["dates"] or "Every date"], ["Search", search]])


@accounts_required
@require_GET
def not_given_page(request):
    """The filters and an empty table; not_given.js asks api.not_given_json for the houses."""
    from utils import day_range

    context = tab_context(request, "not_given")
    asked = not_given_asked(request)
    context.update(asked=asked, phase_choices=[pair for pair in PHASES if pair[0] != "st"],
                   every="all" in (asked["cycle"], asked["fy"]), **day_range.context(asked))
    return render(request, "invoices/not_given.html", context)


PREVIEW_ROWS = 25


def old_download_links(city, address):
    """The list of old downloads with the links to the new ones, for the filters of the page."""
    from invoices import downloads

    found = []
    for old, texts in zip(downloads.OLD_DOWNLOADS, downloads.old_to_new()):
        show, file = "", reverse("invoices:download", args=[old.kind]) + "?" + address if old.kind in downloads.BUILDERS else ""
        if old.kind == downloads.PREVIEW:
            show = "#inv-report-rows"
        elif old.kind in downloads.PAGES:
            show = reverse("invoices:" + downloads.PAGES[old.kind]) + "?city={}".format(city.id)
        elif old.kind == "database":
            show = reverse("admin:app_list", args=["mastersheet"])
        elif old.pivot is not None:
            show = "?{}{}#inv-pivot".format(address, "&" + urlencode(old.pivot) if old.pivot else "")
            file = "" if old.kind == downloads.PIVOT else file
        found.append({"texts": texts, "show": show, "file": file})
    return found


@accounts_required
@require_GET
def downloads_page(request):
    """The Accounts reports: one choice of filters for every file, and what it holds before it is downloaded."""
    from django.core.paginator import Paginator

    from invoices import house_report
    from invoices.downloads import KINDS, OLD_NOTES, PIVOT
    from invoices.house_report import Cross
    from utils import day_range

    context, default = tab_context(request, "downloads"), house_report.this_year(datetime.date.today())
    if context["city"] is not None:
        asked = house_report.read(request.GET, context["city"], default)
        number = min(as_id(request.GET.get("page")) or 1, 10 ** 6)
        pivot = house_report.pivot_choice(request.GET)
        table = Cross(pivot["rows"], pivot["cols"], pivot["value"])
        sums, rows = house_report.preview(asked, number, PREVIEW_ROWS, table)
        query = QueryDict(mutable=True)
        query.update(house_report.query(asked))
        address = query.urlencode()
        context.update(
            house_report.choices(context["city"]), asked=asked, address=address, hidden=query.items(), header=house_report.HEADER, rows=rows,
            files=[kind for kind in KINDS if kind[0] in ("house_wise", "summary")],
            kinds=[kind for kind in KINDS if kind[0] not in ("house_wise", "summary")],
            sums=sums, bill_count=len(sums.bills), house_count=len(sums.houses), total=house_report.as_rupees(sums.money["total"]),
            page=Paginator(range(sums.rows), PREVIEW_ROWS).get_page(number), sources=house_report.FROM, payments=house_report.PAYMENT,
            fields=[(key, name) for key, (name, read) in house_report.FIELDS.items()], values=house_report.VALUES.items(),
            across=[(key, name) for key, (name, read) in house_report.FIELDS.items() if key not in house_report.LONG],
            pivot=pivot, pivot_kept=pivot.items() if pivot != house_report.PIVOT else (), pivot_address=urlencode(pivot),
            table=table.on_page(), pivot_kind=PIVOT, old_downloads=old_download_links(context["city"], address), old_notes=OLD_NOTES, **day_range.context(request.GET, default=default))
    return render(request, "invoices/downloads.html", context)


@accounts_required
@require_GET
def download(request, kind):
    from django.http import Http404, HttpResponse

    from invoices import downloads, house_report

    if kind not in downloads.BUILDERS and kind != downloads.NOT_GIVEN:
        raise Http404()
    cities, city = chosen_city(request)
    if city is None:
        return HttpResponseForbidden("You do not cover any city.")
    today = datetime.date.today()
    name, data = downloads.workbook(
        kind, city, today, asked=not_given_asked(request), choice=house_report.pivot_choice(request.GET),
        filters=house_report.read(request.GET, city, house_report.this_year(today)))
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
    return redirect(reverse("invoices:bills") + "?city={}&source=trial".format(city.id))
