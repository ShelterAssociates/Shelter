"""Vendors, materials, AVNI vendor names, AVNI count questions and rate stops, kept from the invoices pages.
Accounts users change what belongs to their cities; every change is written to SetupChange."""

import datetime
import re

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from invoices import bills
from invoices.models import (GST_MODES, PHASES, AvniCount, AvniVendorName, InvoiceLine, KitItem, Material, SetupChange,
                             Vendor, VendorRate, clean_gstin, plain)
from master.models import City
from mastersheet.models import UNITS

PHONE = re.compile(r"^\+?[0-9 ]{7,15}$")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
VENDOR_FIELDS = ("name", "gstin", "gst_mode", "phone", "email", "is_active")
MATERIAL_FIELDS = ("name", "unit", "phase", "display_order", "is_active")


LABELS = {"name": "Name", "gstin": "GST number", "gst_mode": "GST", "phone": "Phone", "email": "Email", "is_active": "On",
          "city": "City", "unit": "Unit", "phase": "Phase", "display_order": "Order on the bill"}
WORDS = {"gst_mode": dict(GST_MODES), "phase": dict(PHASES), "unit": dict(UNITS)}


def shown(value, field=""):
    if value is True or value is False:
        return "yes" if value else "no"
    if value is None:
        return ""
    return str(WORDS.get(field, {}).get(value, value))[:300]


def log(user, kind, obj, before, after):
    for field, value in after.items():
        if shown(before.get(field), field) != shown(value, field):
            SetupChange.objects.create(kind=kind, object_id=obj.pk if obj is not None else None, label=str(obj)[:300],
                                       field=LABELS.get(field, field)[:40], before=shown(before.get(field), field),
                                       after=shown(value, field), user=user, at=timezone.now())


def accounts_user(user):
    return user.is_superuser or user.groups.filter(name="Account").exists()


def every_city(user):
    """Materials and AVNI count questions are shared by every city: only someone who bills for every city changes them."""
    from verification.permissions import city_ids

    return user.is_superuser or (accounts_user(user) and city_ids(user) is None)


def name_of(values, field="name", limit=200):
    name = " ".join(plain(values.get(field) or "").split())
    if not name or len(name) > limit:
        raise bills.Refused(400, "Type the name (at most {} characters)".format(limit))
    return name


def vendor_values(values, current=None):
    found = {"name": name_of(values), "gst_mode": str(values.get("gst_mode") or "")}
    if found["gst_mode"] not in dict(GST_MODES):
        raise bills.Refused(400, "Pick the GST setting")
    gstin = str(values.get("gstin") or "").strip().upper().replace(" ", "")
    if gstin and not clean_gstin(gstin):
        raise bills.Refused(400, "This does not look like a GST number (15 characters, e.g. 27AGQPD9105P1ZT)")
    found["gstin"] = gstin
    phone = str(values.get("phone") or "").strip()
    if phone and not PHONE.match(phone):
        raise bills.Refused(400, "Phone: 7 to 15 digits, spaces and a leading + allowed")
    found["phone"] = phone
    email = str(values.get("email") or "").strip()
    if email:
        try:
            validate_email(email)
        except ValidationError:
            raise bills.Refused(400, "This does not look like an email address")
    found["email"] = email
    found["is_active"] = values.get("is_active") in ("on", "1", "true", True) if current is not None else True
    return found


def same_name(model, name, exclude=None, **scope):
    rows = model.objects.filter(name__iexact=name, **scope)
    return rows.exclude(pk=exclude.pk).exists() if exclude is not None else rows.exists()


def add_vendor(user, city, values):
    if not bills.can_bill(user, city):
        raise bills.Refused(403, "You do not keep vendors of this city")
    found = vendor_values(values)
    if same_name(Vendor, found["name"], city=city):
        raise bills.Refused(409, "{} already has a vendor named {}".format(city, found["name"]))
    vendor = Vendor.objects.create(city=city, **found)
    log(user, "vendor", vendor, {}, dict(found, city=str(city)))
    return vendor


def current_gst_rates(vendor, day=None):
    from invoices.compose import rate_card

    return [row for row in rate_card(vendor, day or datetime.date.today()).values() if row.gst_percent]


def change_vendor(user, vendor, values):
    if not bills.can_bill(user, vendor.city):
        raise bills.Refused(403, "You do not keep vendors of this city")
    found = vendor_values(values, current=vendor)
    if same_name(Vendor, found["name"], exclude=vendor, city=vendor.city):
        raise bills.Refused(409, "{} already has a vendor named {}".format(vendor.city, found["name"]))
    if found["gst_mode"] == "none" and vendor.gst_mode != "none" and current_gst_rates(vendor):
        raise bills.Refused(409, "{} of its current rates carry GST. Add those rates again with GST 0 %, then switch to "
                                 "No GST added.".format(len(current_gst_rates(vendor))))
    before = {field: getattr(vendor, field) for field in VENDOR_FIELDS}
    for field, value in found.items():
        setattr(vendor, field, value)
    vendor.save()
    log(user, "vendor", vendor, before, found)
    return vendor


def avni_names_waiting(city):
    """AVNI vendor names the field team picks in this city's synced AVNI data, not matched to a vendor of the city yet."""
    from invoices import sources

    named = sources.avni_vendor_names(city)
    known = set(sources.vendors_by_city().get(city.id, {}))
    return sorted((name for name in named - known if not UUID.match(name)), key=str.lower)


def map_name(user, vendor, avni_name):
    if not bills.can_bill(user, vendor.city):
        raise bills.Refused(403, "You do not keep vendors of this city")
    avni_name = " ".join(str(avni_name or "").split())
    if not avni_name or len(avni_name) > 200:
        raise bills.Refused(400, "Pick the name as AVNI has it")
    if not user.is_superuser and avni_name not in sources_names(vendor.city):
        raise bills.Refused(400, "{} is not a name AVNI uses for {}".format(avni_name, vendor.city))
    with transaction.atomic():
        City.objects.select_for_update().get(pk=vendor.city_id)
        rows = list(AvniVendorName.objects.select_for_update().filter(avni_name=avni_name).order_by("id"))
        row = next((row for row in rows if row.vendor is not None and row.vendor.city_id == vendor.city_id), None) \
            or next((row for row in rows if row.vendor is None), None) or AvniVendorName(avni_name=avni_name)
        old = row.vendor
        if old is not None and old.pk != vendor.pk and row.confirmed_on:
            raise bills.Refused(409, "{} already stands for {} ({}). Take it off there first.".format(avni_name, old, old.city))
        row.vendor, row.confirmed_by, row.confirmed_on = vendor, user, timezone.now()
        row.save()
        log(user, "vendor", vendor, {"AVNI name": ""}, {"AVNI name": avni_name})
        if old is not None and old.pk != vendor.pk:
            log(user, "vendor", old, {"AVNI name": avni_name}, {"AVNI name": ""})
    return row


def sources_names(city):
    from invoices import sources

    return sources.avni_vendor_names(city)


def unmap_name(user, row):
    if row.vendor is not None and not bills.can_bill(user, row.vendor.city):
        raise bills.Refused(403, "You do not keep vendors of this city")
    vendor = row.vendor
    row.vendor, row.confirmed_by, row.confirmed_on = None, None, None
    row.save()
    if vendor is not None:
        log(user, "vendor", vendor, {"AVNI name": row.avni_name}, {"AVNI name": ""})


def count_questions():
    """AVNI questions that count a material ("Number of … given"), from the cached form and the mappings in use."""
    from invoices import seeding

    asked = {question for question, answers in seeding.form_questions() if seeding.COUNT_QUESTION.match(question)}
    return sorted(asked | set(AvniCount.objects.values_list("question", flat=True)), key=str.lower)


def material_values(values):
    found = {"name": name_of(values), "unit": str(values.get("unit") or ""), "phase": str(values.get("phase") or "")}
    if found["unit"] not in dict(UNITS):
        raise bills.Refused(400, "Pick the unit")
    if found["phase"] not in dict(PHASES):
        raise bills.Refused(400, "Pick the phase")
    order = str(values.get("display_order") or "0").strip()
    if not order.isdecimal() or len(order) > 6:
        raise bills.Refused(400, "Order is a whole number of 0 or more")
    found["display_order"] = int(order)
    return found


def in_use(material):
    return (VendorRate.objects.filter(material=material).exists() or InvoiceLine.objects.filter(material=material).exists()
            or KitItem.objects.filter(material=material).exists())


def chosen_counts(values):
    """The ticked AVNI count questions of a material form (one or several)."""
    found = values.getlist("count_question") if hasattr(values, "getlist") else values.get("count_question")
    found = found if isinstance(found, (list, tuple)) else [found]
    return sorted({" ".join(str(question or "").split()) for question in found} - {""})


def set_counts(user, material, questions):
    """The AVNI count questions (every city) that give this material's quantity: ticked ones linked, others taken off."""
    current = {row.question: row for row in AvniCount.objects.filter(material=material, city=None)}
    known = set(count_questions())
    for question in questions:
        if question not in known:
            raise bills.Refused(400, "Pick AVNI count questions from the list")
        taken = AvniCount.objects.filter(question=question, city=None).exclude(material=material).select_related("material").first()
        if taken is not None:
            raise bills.Refused(409, "{} already gives the quantity of {}: untick it there first".format(question, taken.material))
    for question, row in current.items():
        if question not in questions:
            log(user, "count", material, {"AVNI count": question}, {"AVNI count": ""})
            row.delete()
    for question in questions:
        if question not in current:
            AvniCount.objects.create(question=question, city=None, material=material)
            log(user, "count", material, {"AVNI count": ""}, {"AVNI count": question})


def add_material(user, values):
    if not accounts_user(user):
        raise bills.Refused(403, "Only the accounts team keeps materials")
    found = material_values(values)
    if same_name(Material, found["name"], phase=found["phase"], is_active=True):
        raise bills.Refused(409, "{} already exists in this phase".format(found["name"]))
    with transaction.atomic():
        material = Material.objects.create(is_active=True, **found)
        log(user, "material", material, {}, found)
        set_counts(user, material, chosen_counts(values))
    counts_from_avni(user, datetime.date.today())
    return material


def change_material(user, material, values):
    if not every_city(user):
        raise bills.Refused(403, "Materials are shared by every city: ask an administrator to change {}".format(material.name))
    found = material_values(values)
    found["is_active"] = values.get("is_active") in ("on", "1", "true", True)
    if found["phase"] != material.phase and in_use(material):
        raise bills.Refused(409, "{} already has rates, kits or bills; its phase stays {}. Add a new material for the other "
                                 "phase.".format(material.name, material.get_phase_display()))
    if found["is_active"] and same_name(Material, found["name"], exclude=material, phase=found["phase"], is_active=True):
        raise bills.Refused(409, "{} already exists in this phase".format(found["name"]))
    with transaction.atomic():
        before = {field: getattr(material, field) for field in MATERIAL_FIELDS}
        for field, value in found.items():
            setattr(material, field, value)
        material.save()
        log(user, "material", material, before, found)
        set_counts(user, material, chosen_counts(values))
    return material


def stop_rate(user, vendor, material, values):
    """From a day the vendor no longer supplies the material: a new row marked as a stop (old bills keep their rates)."""
    from invoices.rates import day

    if not bills.can_bill(user, vendor.city):
        raise bills.Refused(403, "You do not keep rates for this vendor's city")
    since = day(values.get("valid_from"))
    if since < datetime.date.today():
        raise bills.Refused(400, "A stop starts today or later; bills already entered keep their rates")
    latest = VendorRate.objects.filter(vendor=vendor, material=material, valid_from__lte=since).order_by("-valid_from", "-id").first()
    if latest is None or latest.stops:
        raise bills.Refused(409, "{} has no rate for {} on that day".format(vendor.name, material.name))
    row = VendorRate.objects.create(vendor=vendor, material=material, rate=latest.rate, gst_percent=latest.gst_percent,
                                    valid_from=since, created_by=user, source="typed", stops=True)
    log(user, "rate", vendor, {material.name: "supplied"}, {material.name: "stopped from {}".format(since.strftime("%d-%b-%Y"))})
    return row


def reuse_rate(user, vendor, values):
    """An earlier version of a vendor's rate used again from a day: a new row with the same rate and GST."""
    from invoices.access import as_id
    from invoices.rates import day, put_rate

    if not bills.can_bill(user, vendor.city):
        raise bills.Refused(403, "You do not keep rates for this vendor's city")
    earlier = VendorRate.objects.filter(pk=as_id(values.get("row")) or 0, vendor=vendor, stops=False).select_related("material").first()
    if earlier is None:
        raise bills.Refused(400, "Pick one of this vendor's rates")
    if not earlier.material.is_active:
        raise bills.Refused(409, "{} is switched off under Materials".format(earlier.material.name))
    if vendor.gst_mode == "none" and earlier.gst_percent:
        raise bills.Refused(409, "{} is set to No GST added; this rate has {} % GST".format(vendor.name, earlier.gst_percent.normalize()))
    since = day(values.get("valid_from"))
    if since == earlier.valid_from:
        raise bills.Refused(409, "This rate already starts on that day")
    row = put_rate(user, vendor, earlier.material, earlier.rate, earlier.gst_percent, since, source="reused", based_on=earlier)
    log(user, "rate", vendor, {earlier.material.name: ""}, {earlier.material.name: "rate {} used again from {}".format(
        money_text(earlier.rate), since.strftime("%d-%b-%Y"))})
    return row


def money_text(value):
    from invoices.money import rupees

    return rupees(value, 2)


def switch_materials(user, ids, on):
    """Switch several materials on or off at once (materials are shared by every city); the number changed."""
    from invoices.access import as_id

    if not every_city(user):
        raise bills.Refused(403, "Materials are shared by every city: ask an administrator to switch them")
    wanted = [pk for pk in (as_id(value) for value in ids) if pk]
    if not wanted:
        raise bills.Refused(400, "Tick the materials first")
    changed = 0
    with transaction.atomic():
        for material in Material.objects.select_for_update().filter(pk__in=wanted).exclude(is_active=on):
            material.is_active = on
            material.save(update_fields=["is_active"])
            log(user, "material", material, {"is_active": not on}, {"is_active": on})
            changed += 1
    if on:
        counts_from_avni(user, datetime.date.today())
    return changed


def tidy_material_names(user):
    """Drop the phase and Case 1 counts from material names; a switched-off twin of a kept name becomes "(old)". The renames."""
    from invoices import seeding

    linked = set(AvniCount.objects.values_list("material_id", flat=True))
    rated = set(VendorRate.objects.values_list("material_id", flat=True))
    materials = sorted(Material.objects.all(), key=lambda material: (
        not material.is_active, material.pk not in linked, material.pk not in rated, material.pk))
    taken, renamed = set(), []
    with transaction.atomic():
        for material in materials:
            tidy = seeding.tidy_name(material.name)
            key = (material.phase, tidy.lower())
            if key in taken:
                if material.is_active:
                    continue
                tidy = tidy + " (old)"
            taken.add(key)
            if tidy != material.name:
                log(user, "material", material, {"name": material.name}, {"name": tidy})
                renamed.append((material.name, tidy))
                material.name = tidy
                material.save(update_fields=["name"])
    return renamed


def materials_in_use(user, today, months=12):
    """Switch on the materials of old-screen bills dated in the last months (and any with a vendor rate); the names."""
    from dateutil.relativedelta import relativedelta

    from mastersheet.models import InvoiceItems

    since = today - relativedelta(months=months)
    used = set(InvoiceItems.objects.filter(invoice__invoice_date__gte=since).values_list("material_type_id", flat=True))
    rows = Material.objects.filter(is_active=False).filter(
        Q(old_material_id__in=used) | Q(pk__in=VendorRate.objects.values("material_id")))
    names = []
    with transaction.atomic():
        for material in rows:
            material.is_active = True
            material.save(update_fields=["is_active"])
            log(user, "material", material, {"is_active": False}, {"is_active": True})
            names.append(material.name)
    return sorted(names)


def count_material(question, materials, used):
    """The material an AVNI count question fills, by the same name rules as the setup workbook (seeding.COUNT_WORDS):
    among the matches, the one with vendor rates, then the most billed in the old screen lately, then switched on."""
    from invoices import seeding

    text = question.lower()
    for words, needs, refuses in seeding.COUNT_WORDS:
        if words not in text:
            continue
        found = [material for material in materials if needs and all(need in material.name.lower() for need in needs)
                 and not any(refuse in material.name.lower() for refuse in refuses)]
        if words in ("river sand", "sand bags"):
            found = [material for material in found if material.name.lower().startswith("sand")]
        if not found:
            return None
        return max(found, key=lambda material: (material.rated, used.get(material.old_material_id, 0), material.is_active,
                                                -material.pk))
    return None


def counts_from_avni(user, today):
    """Link every AVNI count question ("Number of bricks given") not linked yet to the material it counts, and switch that
    material on. Links already made, by hand or before, are kept. Runs every morning (copy job), after a copy, and when a
    material is added or switched on, so a bill always takes the house's count. [(question, material name)]."""
    from collections import Counter

    from django.db.models import Exists, OuterRef

    from invoices import seeding
    from mastersheet.models import InvoiceItems

    questions = {question for question, answers in seeding.form_questions() if seeding.COUNT_QUESTION.match(question)}
    linked = set(AvniCount.objects.filter(city=None).values_list("question", flat=True))
    waiting = sorted(questions - linked)
    if not waiting:
        return []
    materials = list(Material.objects.annotate(rated=Exists(VendorRate.objects.filter(material=OuterRef("pk")))))
    used = Counter(InvoiceItems.objects.filter(invoice__invoice_date__gte=seeding.months_before(today, 12)).values_list(
        "material_type_id", flat=True))
    made = []
    with transaction.atomic():
        for question in waiting:
            material = count_material(question, materials, used)
            if material is None or AvniCount.objects.filter(question=question, city=None).exists():
                continue
            AvniCount.objects.create(question=question, city=None, material=material)
            log(user, "count", material, {"AVNI count": ""}, {"AVNI count": question})
            if not material.is_active:
                Material.objects.filter(pk=material.pk).update(is_active=True)
                log(user, "material", material, {"is_active": False}, {"is_active": True})
                material.is_active = True
            made.append((question, material.name))
    return made
