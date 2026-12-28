"""Proposals for the invoices masters, from the old bills and the AVNI form cache, for a person to confirm."""

import datetime
import difflib
import re
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import openpyxl
from dateutil.relativedelta import relativedelta
from django.db import connection, transaction

from avni.models import AvniFormQuestion
from invoices.models import (CHALLAN_FROM, AvniCount, AvniSponsorName, AvniVendorName, CitySetting, KitItem, Material,
                             Vendor, VendorRate, clean_gstin)
from invoices.money import to_decimal
from invoices.sources import answer_names
from master.models import City
from mastersheet.models import InvoiceItems, MaterialType
from mastersheet.models import Vendor as OldVendor
from sponsor.models import Sponsor
from survey.models import Answer

SHEETS = (
    ("Vendors", ("old_vendor_id", "name", "city", "gstin", "old_gstin", "gst_mode", "gst_note", "active", "lines_with_gst",
                 "lines_without_gst", "last_bill_date")),
    ("Materials", ("old_material_id", "name", "unit", "phase", "display_order", "active", "looks_like")),
    ("AVNI vendors", ("avni_name", "seen_in", "answers", "old_vendor_id", "vendor_name", "score", "ok")),
    ("AVNI sponsors", ("avni_name", "answers", "sponsor_id", "sponsor_name", "score", "ok")),
    ("AVNI counts", ("question", "city", "old_material_id", "material_name")),
    ("Kits", ("city", "kit_type", "phase", "old_material_id", "material_name", "qty_per_house", "valid_from", "based_on")),
    ("Rates", ("old_vendor_id", "vendor_name", "old_material_id", "material_name", "rate", "gst_percent", "valid_from",
               "taken_from", "other_rates_in_month", "bills_at_this_rate", "check", "ok")),
    ("Cities", ("city", "stage", "challan_from")),
)
READ_ME = (
    ("Vendors", "One row per old vendor. Edit gst_mode (added / none), active (yes / no), gstin. gst_mode follows most "
                "lines of the last 24 months; gst_note names vendors that billed both ways. old_gstin shows a number from "
                "the old screen that fails the GST number check."),
    ("Materials", "One row per old material. Edit unit (1 Tempo/Piago, 2 Bags, 3 Nos), phase (p1, p2, st, p3), active. "
                  "looks_like names materials that may be the same item; only one of them may be active in a phase."),
    ("AVNI vendors", "Vendor names picked in AVNI. old_vendor_id is the vendor it stands for; blank means not mapped. "
                     "Only rows with ok = yes are used: check each match, then write yes."),
    ("AVNI sponsors", "Sponsor names picked in AVNI. sponsor_id is the sponsor it stands for. Only rows with ok = yes are used."),
    ("AVNI counts", "AVNI count questions and the material they give the quantity of; blank takes the question out."),
    ("Kits", "Quantity per house of items AVNI does not count, per city, kit type and phase. A quantity of 0 takes an item out."),
    ("Rates", "Each vendor's rate and GST % per material from valid_from. taken_from says which bills it came from; "
              "check says what needs a look (older bills, two rates in a month, a jump of more than 10%, the same rate as "
              "another material). Only rows with ok = yes are loaded."),
    ("Cities", "Stage: blank = same as the bill entry switch (Admin), or 0 new page off, 1 old only with the new page on "
               "trial, 2 both live, 3 new only. And the day from which a challan is needed."),
)
GST_RATES = tuple(Decimal(rate) for rate in ("0", "0.1", "0.25", "1", "1.5", "3", "5", "6", "7.5", "12", "18", "28"))
JUMP = Decimal("0.10")
RATE_PLACES, PERCENT_PLACES, QUANTITY_PLACES = Decimal("0.0001"), Decimal("0.01"), Decimal("0.001")
TRADE_WORDS = {"enterprises", "enterprise", "traders", "trader", "trading", "suppliers", "supplier", "and", "pvt", "ltd",
               "limited", "mr", "ms", "the", "co", "company", "india", "interprises"}
MATCH_AT = 0.75
SURE_AT = 0.9
SURE_LENGTH = 4
OLD_PHASES = {"1": "p1", "2": "p2", "3": "p3"}
PHASE_IN_NAME = re.compile(r"phase[\s-]*([123])", re.I)
SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*\"?\s*x\s*(\d+(?:\.\d+)?)", re.I)
MEASURE = re.compile(r"(\d+(?:\.\d+)?)\s*(\"|mm\b|ft\b)", re.I)
UNIT_WORDS = re.compile(r"\b(bags?|kg|ml|ft|mm|pcs|nos)\b")
VENDOR_QUESTION = re.compile(r"^Phase [123] vendors$")
COUNT_QUESTION = re.compile(r"^Number of .* given")
SPONSOR_QUESTION = "Select Sponsor Details"
COUNT_WORDS = (
    ("crush sand", ("crush sand",), ()),
    ("fine sand", (), ()),
    ("river sand", ("sand",), ("crush",)),
    ("sand bags", ("sand",), ("crush",)),
    ("bricks", ("brick",), ()),
    ("cement bags", ("cement",), ("white", "sheet", "patara")),
    ("tile boxes", ("tiles",), ()),
    ("pre mix plaster", ("plaster",), ()),
    ("sanala", ("sanla",), ()),
)


PHASE_TEXT = re.compile(r"\s*\bphase\s*-?\s*\d\b", re.I)
SIZE_TEXT = re.compile(r"-\s*(\d+\s*(?:kg|g|ml|ltr|l))$", re.I)
COUNT_TEXT = re.compile(r"-\s*(?:\d{2,}|\d+\s*bags?)$", re.I)


def tidy_name(name):
    """The old screen's material name without the phase and the Case 1 count: Bricks-230 Phase-1 -> Bricks."""
    tidy = PHASE_TEXT.sub("", name or "").strip()
    tidy = SIZE_TEXT.sub(r" (\1)", tidy)
    tidy = COUNT_TEXT.sub("", tidy)
    tidy = re.sub(r"\s*/\s*", "/", tidy)
    return " ".join(tidy.split()) or (name or "").strip()


def months_before(day, months):
    return day - relativedelta(months=months)


def normalise_name(text):
    words = re.sub(r"[^a-z0-9 ]+", " ", str(text).lower()).split()
    return "".join(word for word in words if word not in TRADE_WORDS and len(word) > 1)


def compact(text):
    """A name for matching: without trade words, or its bare letters and digits when nothing else is left."""
    return normalise_name(text) or re.sub(r"[^a-z0-9]+", "", str(text).lower())


def best_match(name, candidates):
    """(id, score) of the candidate closest to name; (None, 0.0) below MATCH_AT, or when two candidates tie at the top."""
    wanted = compact(name)
    scored = sorted(((difflib.SequenceMatcher(None, wanted, compact(text)).ratio(), key) for key, text in candidates.items()),
                    key=lambda pair: pair[0], reverse=True)
    if not scored or not wanted or scored[0][0] < MATCH_AT or (len(scored) > 1 and scored[1][0] == scored[0][0]):
        return None, 0.0
    return scored[0][1], round(scored[0][0], 2)


def sure(name, score):
    """A match taken as confirmed before a person looks: 0.9 or better (best_match already refuses ties), and a name
    long enough to mean something."""
    return "yes" if score >= SURE_AT and len(compact(name)) >= SURE_LENGTH else ""


def old_lines(since=None):
    lines = InvoiceItems.objects.select_related("invoice", "invoice__vendor", "invoice__vendor__city__name", "material_type")
    if since:
        lines = lines.filter(invoice__invoice_date__gte=since)
    return lines.exclude(invoice__invoice_date=None)


def material_stem(name):
    """What a material name is without its phase, counts and units, keeping sizes: Cement-4 Bags Phase-1 → cement."""
    name = PHASE_IN_NAME.sub(" ", str(name).lower())
    sizes = ["{}x{}".format(*found) for found in SIZE.findall(name)]
    name = SIZE.sub(" ", name)
    sizes += ["{}{}".format(number, "in" if mark == '"' else mark.lower()) for number, mark in MEASURE.findall(name)]
    letters = re.sub(r"[^a-z]+", "", UNIT_WORDS.sub(" ", MEASURE.sub(" ", name)))
    return letters + "".join(sizes)


def places(value, step):
    return to_decimal(value).quantize(step, rounding=ROUND_HALF_UP)


def vendor_rows(today):
    since = months_before(today, 24)
    with_gst, without_gst, recent_with, recent_without, last = Counter(), Counter(), Counter(), Counter(), {}
    for vendor_id, tax, day in old_lines().values_list("invoice__vendor_id", "tax", "invoice__invoice_date"):
        (with_gst if tax else without_gst)[vendor_id] += 1
        if day >= since:
            (recent_with if tax else recent_without)[vendor_id] += 1
        last[vendor_id] = max(last.get(vendor_id, day), day)
    rows = []
    for vendor in OldVendor.objects.select_related("city__name").order_by("city__name__city_name", "name"):
        added, plain = recent_with[vendor.pk], recent_without[vendor.pk]
        if not added and not plain:
            added, plain = with_gst[vendor.pk], without_gst[vendor.pk]
        mixed = recent_with[vendor.pk] and recent_without[vendor.pk]
        gstin = clean_gstin(vendor.gst_number)
        rows.append({
            "old_vendor_id": vendor.pk, "name": vendor.name.strip(), "city": str(vendor.city), "gstin": gstin,
            "old_gstin": "" if gstin else (vendor.gst_number or "").strip(),
            "gst_mode": "added" if added and added >= plain else "none",
            "gst_note": "mixed: {} lines with GST, {} without in 24 months".format(added, plain) if mixed else "",
            "active": "yes" if last.get(vendor.pk) and last[vendor.pk] >= since else "no",
            "lines_with_gst": with_gst[vendor.pk], "lines_without_gst": without_gst[vendor.pk],
            "last_bill_date": last.get(vendor.pk),
        })
    return rows


def material_phase(name, old_phases):
    found = PHASE_IN_NAME.search(name)
    if "septic" in name.lower():
        return "st"
    if found:
        return "p" + found.group(1)
    common = old_phases.most_common(1)
    return OLD_PHASES.get(common[0][0], "") if common else ""


def material_rows(today):
    """One row per old material; of look-alikes in one phase only the one billed last stays active."""
    since = months_before(today, 24)
    phases, units, last = defaultdict(Counter), defaultdict(Counter), {}
    for material_id, phase, unit, day in old_lines().values_list("material_type_id", "phase", "unit", "invoice__invoice_date"):
        if phase:
            phases[material_id][phase] += 1
        if unit:
            units[material_id][unit] += 1
        last[material_id] = max(last.get(material_id, day), day)
    materials = list(MaterialType.objects.order_by("display_order", "name"))
    stems = defaultdict(list)
    for material in materials:
        stems[material_stem(material.name)].append(material.name.strip())
    rows = []
    for material in materials:
        common_unit = units[material.pk].most_common(1)
        rows.append({
            "old_material_id": material.pk, "name": material.name.strip(),
            "unit": common_unit[0][0] if common_unit else "3",
            "phase": material_phase(material.name, phases[material.pk]),
            "display_order": int(material.display_order or 0),
            "active": "yes" if last.get(material.pk) and last[material.pk] >= since else "no",
            "looks_like": ", ".join(name for name in stems[material_stem(material.name)] if name != material.name.strip()),
        })
    alike = defaultdict(list)
    for row in rows:
        if row["active"] == "yes":
            alike[(material_stem(row["name"]), row["phase"])].append(row)
    for group in alike.values():
        for row in sorted(group, key=lambda row: last[row["old_material_id"]], reverse=True)[1:]:
            row["active"] = "no"
    return rows


def form_questions():
    """[(concept name, answer list)] of the cached AVNI questions; only these two columns are read."""
    return list(AvniFormQuestion.objects.filter(is_active=True).values_list("concept_name", "answers"))


def form_answers(questions, pattern):
    """{answer name: set of concept names} of the questions whose concept matches pattern."""
    found = defaultdict(set)
    for concept, answers in questions:
        if pattern(concept):
            for answer in answers or []:
                name = "" if answer is None else str(answer).strip()
                if name:
                    found[name].add(concept)
    return found


def avni_vendor_rows(questions=None):
    questions = form_questions() if questions is None else questions
    names = defaultdict(set)
    for name in form_answers(questions, lambda concept: bool(VENDOR_QUESTION.match(concept))):
        names[name].add("tracking")
    for name in form_answers(questions, lambda concept: concept.lower().startswith("vendor name")):
        names[name].add("daily reporting")
    counts = Counter()
    answers = Answer.objects.exclude(answer=None).filter(question__name__iregex=r"^(vendor name|phase [123] vendors$)")
    for question, name in answer_names(answers.values_list("question__name", "answer__name")):
        if name:
            counts[name] += 1
            names[name].add("tracking" if VENDOR_QUESTION.match(question) else "daily reporting")
    candidates = {vendor.pk: vendor.name for vendor in OldVendor.objects.all()}
    rows = []
    for name in sorted(names, key=str.lower):
        vendor_id, score = best_match(name, candidates)
        rows.append({
            "avni_name": name, "seen_in": ", ".join(place for place in ("tracking", "daily reporting") if place in names[name]),
            "answers": counts[name], "old_vendor_id": vendor_id, "vendor_name": candidates.get(vendor_id, ""),
            "score": score, "ok": sure(name, score),
        })
    return rows


def avni_sponsor_rows(questions=None):
    questions = form_questions() if questions is None else questions
    names = set(form_answers(questions, lambda concept: concept == SPONSOR_QUESTION))
    answers = Answer.objects.filter(question__name=SPONSOR_QUESTION).exclude(answer=None)
    counts = Counter(name for question, name in answer_names(answers.values_list("question__name", "answer__name")) if name)
    names.update(counts)
    candidates = {sponsor.pk: sponsor.organization_name for sponsor in Sponsor.objects.all()}
    rows = []
    for name in sorted(names, key=str.lower):
        sponsor_id, score = best_match(name, candidates)
        rows.append({"avni_name": name, "answers": counts[name], "sponsor_id": sponsor_id,
                     "sponsor_name": candidates.get(sponsor_id, ""), "score": score, "ok": sure(name, score)})
    return rows


def count_rows(today, questions=None):
    questions = form_questions() if questions is None else questions
    recent = Counter(old_lines(months_before(today, 12)).values_list("material_type_id", flat=True))
    materials = list(MaterialType.objects.only("id", "name"))
    rows = []
    for question in sorted({concept for concept, answers in questions if COUNT_QUESTION.match(concept)}):
        text = question.lower()
        chosen = None
        for words, needs, refuses in COUNT_WORDS:
            if words in text:
                found = [m for m in materials if needs and all(n in m.name.lower() for n in needs)
                         and not any(r in m.name.lower() for r in refuses)]
                if words in ("river sand", "sand bags"):
                    found = [m for m in found if m.name.lower().startswith("sand")]
                chosen = max(found, key=lambda m: (recent[m.pk], -m.pk)) if found else None
                break
        rows.append({"question": question, "city": "", "old_material_id": chosen.pk if chosen else None,
                     "material_name": chosen.name.strip() if chosen else ""})
    return rows


def kit_rows(today, counted_material_ids, phases=None):
    if phases is None:
        phases = {row["old_material_id"]: row["phase"] for row in material_rows(today)}
    quantities = defaultdict(Counter)
    names = {}
    for line in old_lines(months_before(today, 12)):
        if line.material_type_id in counted_material_ids or not phases.get(line.material_type_id):
            continue
        key = (str(line.invoice.vendor.city), phases[line.material_type_id], line.material_type_id)
        quantities[key][places(line.quantity, QUANTITY_PLACES)] += 1
        names[line.material_type_id] = line.material_type.name.strip()
    rows = []
    for (city, phase, material_id), counted in sorted(quantities.items(), key=lambda pair: (pair[0][0], pair[0][1], names[pair[0][2]])):
        quantity, times = counted.most_common(1)[0]
        total = sum(counted.values())
        based_on = "{} lines, {}% at this quantity".format(total, round(100 * times / total))
        for kit_type in ("A", "B", "C", "D"):
            rows.append({"city": city, "kit_type": kit_type, "phase": phase, "old_material_id": material_id,
                         "material_name": names[material_id], "qty_per_house": quantity, "valid_from": CHALLAN_FROM,
                         "based_on": based_on})
    return rows


def month_of(day, back):
    """(label, first day, last day) of the month `back` months before day's month."""
    first = day.replace(day=1) - relativedelta(months=back)
    return first.strftime("%b %Y"), first, first + relativedelta(months=1) - datetime.timedelta(days=1)


def rate_rows(today):
    """Per vendor and material: the rate of last month's bills, else the month before, else the latest older one."""
    months = (month_of(today, 1), month_of(today, 2))
    history = defaultdict(list)
    for line in old_lines(months_before(today, 24)).order_by("invoice__invoice_date", "id"):
        history[(line.invoice.vendor_id, line.material_type_id)].append(
            (line.invoice.invoice_date, to_decimal(line.rate), to_decimal(line.tax), line))
    rows = []
    for (vendor_id, material_id), bills in history.items():
        chosen, taken_from, others = None, "older", []
        for label, first, last in months:
            inside = [bill for bill in bills if first <= bill[0] <= last]
            if inside:
                chosen, taken_from = inside[-1], label
                others = sorted({(bill[1], bill[2]) for bill in inside} - {(chosen[1], chosen[2])})
                break
        chosen = chosen or bills[-1]
        upto = bills.index(chosen)
        run = 0
        for bill in reversed(bills[:upto + 1]):
            if (bill[1], bill[2]) != (chosen[1], chosen[2]):
                break
            run += 1
        before = bills[upto - run][1] if upto - run >= 0 else None
        checks = []
        if taken_from == "older":
            checks.append("rate from older bills")
        if others:
            checks.append("other rates billed that month")
        if before and abs(chosen[1] - before) > before * JUMP:
            checks.append("{} {}% on the rate before ({})".format(
                "up" if chosen[1] > before else "down", round(abs(chosen[1] - before) * 100 / before), before))
        line = chosen[3]
        rows.append({
            "old_vendor_id": vendor_id, "vendor_name": line.invoice.vendor.name.strip(), "old_material_id": material_id,
            "material_name": line.material_type.name.strip(), "rate": places(chosen[1], RATE_PLACES),
            "gst_percent": places(chosen[2], PERCENT_PLACES), "valid_from": bills[upto - run + 1][0],
            "taken_from": taken_from, "other_rates_in_month": "; ".join("{} @ {}%".format(rate, gst) for rate, gst in others),
            "bills_at_this_rate": run, "checks": checks, "changed": before is not None,
        })
    same = defaultdict(list)
    for row in rows:
        same[(row["old_vendor_id"], row["rate"])].append(row["material_name"])
    for row in rows:
        twins = [name for name in same[(row["old_vendor_id"], row["rate"])] if name != row["material_name"]]
        if twins and row.pop("changed"):
            row["checks"].append("same rate as " + ", ".join(sorted(twins)))
        row.pop("changed", None)
        row["check"] = "; ".join(row.pop("checks"))
        row["ok"] = "" if row["check"] else "yes"
    return sorted(rows, key=lambda row: (row["vendor_name"].lower(), row["material_name"].lower()))


def city_rows():
    cities = City.objects.filter(pk__in=OldVendor.objects.values("city")).select_related("name")
    return [{"city": str(city), "stage": "", "challan_from": CHALLAN_FROM} for city in sorted(cities, key=str)]


def propose(today):
    questions = form_questions()
    counts = count_rows(today, questions)
    counted = {row["old_material_id"] for row in counts if row["old_material_id"]}
    materials = material_rows(today)
    phases = {row["old_material_id"]: row["phase"] for row in materials}
    return {
        "Vendors": vendor_rows(today), "Materials": materials, "AVNI vendors": avni_vendor_rows(questions),
        "AVNI sponsors": avni_sponsor_rows(questions), "AVNI counts": counts, "Kits": kit_rows(today, counted, phases),
        "Rates": rate_rows(today), "Cities": city_rows(),
    }


CHOICES = {
    "gst_mode": ("added", "none"), "active": ("yes", "no"), "unit": ("1", "2", "3"), "phase": ("p1", "p2", "st", "p3"),
    "kit_type": ("A", "B", "C", "D"),
}
PLACES = {"rate": 4, "gst_percent": 2, "qty_per_house": 3}
KEYS = {
    "Vendors": ("old_vendor_id",), "Materials": ("old_material_id",), "AVNI vendors": ("avni_name",),
    "AVNI sponsors": ("avni_name",), "AVNI counts": ("question", "city"),
    "Kits": ("city", "kit_type", "phase", "old_material_id", "valid_from"),
    "Rates": ("old_vendor_id", "old_material_id", "valid_from"), "Cities": ("city",),
}
REQUIRED = {
    "Vendors": ("old_vendor_id", "name", "city", "gst_mode", "active"),
    "Materials": ("old_material_id", "name", "unit", "phase", "active"),
    "AVNI vendors": ("avni_name",),
    "AVNI sponsors": ("avni_name",),
    "AVNI counts": ("question",),
    "Kits": ("city", "kit_type", "phase", "old_material_id", "qty_per_house", "valid_from"),
    "Rates": ("old_vendor_id", "old_material_id", "rate", "gst_percent", "valid_from"),
    "Cities": ("city", "challan_from"),
}
TARGETS = {"AVNI vendors": "old_vendor_id", "AVNI sponsors": "sponsor_id"}


def text(value):
    if value is None:
        return ""
    if isinstance(value, float) and value == value and value not in (float("inf"), float("-inf")) and value == int(value):
        value = int(value)
    return str(value).strip()


def read_workbook(path):
    """{sheet: [(row number, {column: value})]}; raises ValueError when a sheet or a column is missing."""
    book = openpyxl.load_workbook(path, data_only=True)
    sheets = {}
    for name, columns in SHEETS:
        if name not in book.sheetnames:
            raise ValueError("The sheet '{}' is missing.".format(name))
        rows = list(book[name].iter_rows(values_only=True))
        header = [text(cell) for cell in rows[0]] if rows else []
        missing = [column for column in columns if column not in header]
        if missing:
            raise ValueError("The sheet '{}' has no column {}.".format(name, ", ".join(missing)))
        sheets[name] = []
        for number, row in enumerate(rows[1:], start=2):
            values = dict(zip(header, row))
            if any(text(values.get(column)) for column in columns):
                sheets[name].append((number, {column: values.get(column) for column in columns}))
    return sheets


def as_decimal(value):
    """Decimal of a cell, or None when it is not a number (TRUE/FALSE, NaN and infinity included)."""
    if isinstance(value, bool):
        return None
    try:
        number = to_decimal(value) if isinstance(value, (int, float)) else to_decimal(text(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def as_date(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    try:
        return datetime.datetime.strptime(text(value), "%Y-%m-%d").date()
    except ValueError:
        return None


def as_id(value):
    value = text(value)
    return int(value) if value.isdecimal() else None


def is_yes(value):
    return text(value).lower() == "yes"


def city_names():
    return {str(city): city for city in City.objects.select_related("name")}


class Known:
    """What a workbook's ids and names are checked against."""

    def __init__(self, sheets):
        self.cities = city_names()
        self.old_vendors = set(OldVendor.objects.values_list("pk", flat=True))
        self.old_materials = set(MaterialType.objects.values_list("pk", flat=True))
        self.sponsors = set(Sponsor.objects.values_list("pk", flat=True))
        self.sheet_vendors = {as_id(row["old_vendor_id"]) for number, row in sheets["Vendors"]}
        self.sheet_materials = {as_id(row["old_material_id"]): row for number, row in sheets["Materials"]}


def cell_problem(sheet, column, row, known):
    """The problem of one filled cell, or None."""
    raw, value = row[column], text(row[column])
    if column in CHOICES and sheet != "AVNI counts" and value not in CHOICES[column]:
        return "{} '{}' is not one of {}".format(column, value, ", ".join(CHOICES[column]))
    if column == "city" and value not in known.cities:
        return "unknown city '{}'".format(value)
    if column in ("valid_from", "challan_from") and as_date(raw) is None:
        return "{} '{}' is not a date".format(column, value)
    if column in PLACES:
        number = as_decimal(raw)
        if number is None:
            return "{} '{}' is not a number".format(column, value)
        if number < 0:
            return "{} is below 0".format(column)
        if -number.as_tuple().exponent > PLACES[column]:
            return "{} '{}' has more than {} decimals".format(column, value, PLACES[column])
        if column == "gst_percent" and number not in GST_RATES:
            return "gst_percent '{}' is not a GST rate ({})".format(value, ", ".join(str(rate) for rate in GST_RATES))
    if column == "gstin" and not clean_gstin(value):
        return "gstin '{}' does not look like a GST number".format(value)
    if column == "stage" and value not in ("0", "1", "2", "3"):
        return "stage '{}' is not one of 0, 1, 2, 3".format(value)
    if column == "display_order" and (as_decimal(raw) is None or as_decimal(raw) < 0 or as_decimal(raw) != int(as_decimal(raw))):
        return "display_order '{}' is not a whole number of 0 or more".format(value)
    if column == "ok" and value.lower() != "yes":
        return "ok '{}' should be yes or blank".format(value)
    if column == "old_vendor_id" and as_id(raw) not in (known.old_vendors if sheet == "Vendors" else known.sheet_vendors):
        return "unknown old vendor {}".format(value)
    if column == "old_material_id" and as_id(raw) not in (known.old_materials if sheet == "Materials" else known.sheet_materials):
        return "unknown old material {}".format(value)
    if column == "sponsor_id" and as_id(raw) not in known.sponsors:
        return "unknown sponsor {}".format(value)
    return None


def row_problems(sheet, row, known):
    """Problems that need more than one cell of the row."""
    problems = []
    target = TARGETS.get(sheet)
    if target and is_yes(row["ok"]) and not text(row[target]):
        problems.append("ok is yes but {} is blank".format(target))
    if sheet == "Kits":
        material = known.sheet_materials.get(as_id(row["old_material_id"]))
        if material and text(material["phase"]) and text(row["phase"]) and text(material["phase"]) != text(row["phase"]):
            problems.append("phase {} is not the phase of {} ({})".format(text(row["phase"]), text(material["name"]),
                                                                            text(material["phase"])))
    return problems


def validate(sheets):
    """Every problem of the workbook as "<sheet> row <n>: <problem>"; an empty list means it can be loaded."""
    known = Known(sheets)
    messages = []
    for name, columns in SHEETS:
        seen, alike = {}, {}
        for number, row in sheets[name]:
            problems = []
            key = tuple(as_date(row[k]) or text(row[k]) if k == "valid_from" else text(row[k]) for k in KEYS[name])
            if key in seen:
                problems.append("same as row {}".format(seen[key]))
            seen.setdefault(key, number)
            problems.extend("{} is blank".format(column) for column in REQUIRED[name] if not text(row[column]))
            problems.extend(problem for problem in (cell_problem(name, column, row, known) for column in columns
                                                    if text(row[column])) if problem)
            problems.extend(row_problems(name, row, known))
            if name == "Materials" and text(row["active"]) == "yes":
                twin = (material_stem(text(row["name"])), text(row["phase"]))
                if twin in alike:
                    problems.append("looks like {} (row {}), also active in this phase: keep one active".format(*alike[twin]))
                alike.setdefault(twin, (text(row["name"]), number))
            messages.extend("{} row {}: {}".format(name, number, problem) for problem in problems)
    return messages


def changed(obj, values):
    """Set the values that differ on obj; True when any did."""
    differ = {key: value for key, value in values.items() if getattr(obj, key) != value}
    for key, value in differ.items():
        setattr(obj, key, value)
    return bool(differ)


def upsert(model, lookup, values, existing=None):
    """((created, updated) as 0/1, row) after creating or updating the one row that matches lookup."""
    obj = existing if existing is not None else model.objects.filter(**lookup).first()
    if obj is None:
        return (1, 0), model.objects.create(**lookup, **values)
    if changed(obj, values):
        obj.save()
        return (0, 1), obj
    return (0, 0), obj


def add_counts(total, pair):
    return total[0] + pair[0], total[1] + pair[1]


def load_vendors(rows, cities):
    old = OldVendor.objects.in_bulk([as_id(row["old_vendor_id"]) for number, row in rows])
    current = {vendor.old_vendor_id: vendor for vendor in Vendor.objects.filter(old_vendor_id__in=list(old))}
    total, vendors = (0, 0), {}
    for number, row in rows:
        source = old[as_id(row["old_vendor_id"])]
        values = {"name": text(row["name"]), "city": cities[text(row["city"])], "gstin": clean_gstin(text(row["gstin"])),
                  "gst_mode": text(row["gst_mode"]), "is_active": text(row["active"]) == "yes"}
        if source.pk not in current:
            values.update(phone=(source.phone_number or "")[:15], email=source.email_address or "")
        pair, vendors[source.pk] = upsert(Vendor, {"old_vendor": source}, values, current.get(source.pk))
        total = add_counts(total, pair)
    return total, vendors


def load_materials(rows):
    old = MaterialType.objects.in_bulk([as_id(row["old_material_id"]) for number, row in rows])
    current = {material.old_material_id: material for material in Material.objects.filter(old_material_id__in=list(old))}
    total, materials = (0, 0), {}
    for number, row in rows:
        source = old[as_id(row["old_material_id"])]
        values = {"name": text(row["name"]), "unit": text(row["unit"]), "phase": text(row["phase"]),
                  "display_order": as_id(row["display_order"]) or 0, "is_active": text(row["active"]) == "yes"}
        pair, materials[source.pk] = upsert(Material, {"old_material": source}, values, current.get(source.pk))
        total = add_counts(total, pair)
    return total, materials


def row_to_load(rows, field, target):
    """The row of an AVNI name to load a target into. A vendor name has a row per city, so another city's is left alone;
    a blank target clears the name only while it stands in one place."""
    if field != "vendor" or target is None:
        return rows[0] if rows else None
    same_city = [row for row in rows if row.vendor is not None and row.vendor.city_id == target.city_id]
    return next(iter(same_city or [row for row in rows if row.vendor is None]), None)


def load_mapping(model, field, rows, user, now):
    """rows of (AVNI name, target or None, ok); a mapping counts as confirmed only when it has a target and ok."""
    current = defaultdict(list)
    for obj in model.objects.order_by("id"):
        current[obj.avni_name].append(obj)
    total = (0, 0)
    for name, target, ok in rows:
        confirm = target is not None and ok
        if target is None and len(current[name]) > 1:
            continue
        obj = row_to_load(current[name], field, target)
        if obj is None:
            model.objects.create(avni_name=name, **{field: target}, confirmed_by=user if confirm else None,
                                 confirmed_on=now if confirm else None)
            total = add_counts(total, (1, 0))
        elif getattr(obj, field) != target or (obj.confirmed_on is not None) != confirm:
            setattr(obj, field, target)
            obj.confirmed_by, obj.confirmed_on = (user, now) if confirm else (None, None)
            obj.save()
            total = add_counts(total, (0, 1))
    return total


def load_counts(rows, cities, materials):
    """A filled row maps the question; a blank one takes an earlier mapping out."""
    total = (0, 0)
    for number, row in rows:
        lookup = {"question": text(row["question"]), "city": cities.get(text(row["city"]))}
        material = materials.get(as_id(row["old_material_id"]))
        if material:
            pair, obj = upsert(AvniCount, lookup, {"material": material})
            total = add_counts(total, pair)
        elif AvniCount.objects.filter(**lookup).exists():
            AvniCount.objects.filter(**lookup).delete()
            total = add_counts(total, (0, 1))
    return total


def load_kits(rows, cities, materials, user, now):
    added = 0
    for number, row in rows:
        city, material, day = cities[text(row["city"])], materials[as_id(row["old_material_id"])], as_date(row["valid_from"])
        kit_type, phase, quantity = text(row["kit_type"]), text(row["phase"]), as_decimal(row["qty_per_house"])
        if KitItem.kit_for(city, kit_type, phase, day).get(material, 0) != quantity:
            KitItem.objects.create(city=city, kit_type=kit_type, phase=phase, material=material,
                                   qty_per_house=quantity, valid_from=day, created_by=user, created_on=now)
            added += 1
    return added


def load_rates(rows, vendors, materials, user, now):
    """Only rows with ok = yes; a row is added only when it differs from the rate card on its day."""
    added = 0
    for number, row in rows:
        if not is_yes(row["ok"]):
            continue
        vendor, material = vendors[as_id(row["old_vendor_id"])], materials[as_id(row["old_material_id"])]
        day, rate, gst = as_date(row["valid_from"]), as_decimal(row["rate"]), as_decimal(row["gst_percent"])
        current = VendorRate.on(vendor, material, day)
        if current is None or (current.rate, current.gst_percent) != (rate, gst):
            VendorRate.objects.create(vendor=vendor, material=material, rate=rate, gst_percent=gst, valid_from=day,
                                      created_by=user, created_on=now, source="copied")
            added += 1
    return added


def load_cities(rows, cities, user, now):
    total = (0, 0)
    for number, row in rows:
        city = cities[text(row["city"])]
        values = {"stage": int(text(row["stage"])) if text(row["stage"]) else None, "challan_from": as_date(row["challan_from"])}
        setting = CitySetting.objects.filter(city=city).first()
        if setting is not None and values["stage"] is None:
            values.pop("stage")
        if setting is None:
            CitySetting.objects.create(city=city, updated_by=user, **values)
            total = add_counts(total, (1, 0))
        elif setting.change(user, values, now):
            total = add_counts(total, (0, 1))
    return total


def load(sheets, user, apply, now):
    """Write the checked workbook; with apply False everything is rolled back and only the counts are returned.

    One load at a time: a second one waits for the first to finish.
    """
    cities = city_names()
    counts = {}
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('invoices.seed_invoices'))")
        counts["vendors"], vendors = load_vendors(sheets["Vendors"], cities)
        counts["materials"], materials = load_materials(sheets["Materials"])
        counts["avni vendors"] = load_mapping(AvniVendorName, "vendor", [
            (text(row["avni_name"]), vendors.get(as_id(row["old_vendor_id"])), is_yes(row["ok"]))
            for number, row in sheets["AVNI vendors"]], user, now)
        sponsors = Sponsor.objects.in_bulk([as_id(row["sponsor_id"]) for number, row in sheets["AVNI sponsors"]
                                            if as_id(row["sponsor_id"])])
        counts["avni sponsors"] = load_mapping(AvniSponsorName, "sponsor", [
            (text(row["avni_name"]), sponsors.get(as_id(row["sponsor_id"])), is_yes(row["ok"]))
            for number, row in sheets["AVNI sponsors"]], user, now)
        counts["avni counts"] = load_counts(sheets["AVNI counts"], cities, materials)
        counts["kits"] = load_kits(sheets["Kits"], cities, materials, user, now)
        counts["rates"] = load_rates(sheets["Rates"], vendors, materials, user, now)
        counts["cities"] = load_cities(sheets["Cities"], cities, user, now)
        if not apply:
            transaction.set_rollback(True)
    return counts
