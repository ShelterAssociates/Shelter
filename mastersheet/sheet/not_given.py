"""Completed houses whose material was not given: one rule for the new mastersheet, the Accounts overview and the bill page.

A whole phase is missing when the toilet has a completion date but no date for the phase, neither on the toilet row nor on
the house's newest toilet form in the synced copy, and no challan for it. A Phase 3 (door) of the same day as Phase 1 means
that everything came at once (as checks.date_flags has it): Phase 2 is not missing then. A single item (bricks, cement, sand, pan, tiles) is looked at only on houses saved from the Tracking form: on older forms a blank
item may just not have been filled in. The septic tank is not every house's, so it is never named."""

import re
from collections import defaultdict, namedtuple

from django.conf import settings
from django.db.models import Q

from mastersheet.extra_material import AWAY_QUESTIONS, DELIVERIES, SHIFTED_COLUMNS, deliveries, shifted_away
from mastersheet.models import InvoiceItems, ToiletConstruction, household_key, household_list
from mastersheet.sheet import visits
from mastersheet.sheet.challans import INVOICE_PHASES, PHASE_NAMES, REGISTER_PHASES, houses_of_subjects
from mastersheet.sheet.legacy import normalize_household_number
from mastersheet.sheet.select import house_number_key
from survey.models import Record, SlumDataVersion
from survey.versions import current_version

CANCELLED, WRITTEN_OFF = "2", "7"
PHASE_DATES = {"p1": "phase_one_material_date", "p2": "phase_two_material_date", "p3": "phase_three_material_date"}
ITEM_QUESTIONS = {"p1": "Phase 1 items given", "p2": "Phase 2 items given"}
# The dates of a phase on the toilet forms: Tracking has one, Daily Reporting one for each material.
FORM_DATES = {
    "p1": ("Phase 1 delivery date (latest)", "Date on which bricks are given", "Date on which sand is given",
           "Date on which fine sand is given",
           "Date on which crush sand is given", "Date on which river sand is given", "Date on which cement is given",
           "Date on which Pre mix plaster are given ?", "Date on which Sanala are given ?"),
    "p2": ("Phase 2 delivery date (latest)", "Date on which other hardware items are given", "Date on which pan is given",
           "Date on which Tiles are given"),
    "p3": ("Date on which door is given",),
}
# {phase: (label, how the AVNI answer or the bill's material is named)}; any kind of sand counts as sand.
ITEMS = {
    "p1": (("Bricks", re.compile(r"^bricks?\b", re.I)), ("Cement", re.compile(r"^cement\b", re.I)),
           ("Sand", re.compile(r"\bsand\b", re.I))),
    "p2": (("Pan", re.compile(r"^pan\b", re.I)), ("Tiles", re.compile(r"\btiles?\b", re.I))),
}
PHASE_OF = {PHASE_NAMES[phase]: phase for phase in PHASE_DATES}
PHASE_OF.update({label: phase for phase, items in ITEMS.items() for label, _ in items})
NAMED = {label: pattern for items in ITEMS.values() for label, pattern in items}
SEPTIC = re.compile(r"septic", re.I)  # old bills keep the septic tank under Phase 1
NO_BILL = re.compile(r"^\s*no bill", re.I)     # typed in the old screen where there was no bill at all
NO_VENDOR = "no vendor"
Forms = namedtuple("Forms", "dates answers")
NOTHING = Forms({}, {})
TOILET_FIELDS = ("household_number", "completion_date", "agreement_cancelled", "status", "source_form", "comment") + tuple(
    PHASE_DATES.values()) + tuple(SHIFTED_COLUMNS.values())


def missing(completed, cancelled, written_off, given, shifted_to, items=None, at_once=False):
    """[label] of what a completed house did not get.

    given: the phases given; shifted_to: {phase: house} of the phases moved to another house; items: {phase: [names
    ticked]} of a Tracking house, None for others; at_once: Phase 1 and the door came on one day. A phase with nothing
    ticked says nothing about its items."""
    if not completed or cancelled or written_off:
        return []
    found = []
    for phase in PHASE_DATES:
        if shifted_to.get(phase):
            continue
        if phase not in given:
            if not (phase == "p2" and at_once):
                found.append(PHASE_NAMES[phase])
            continue
        ticked = (items or {}).get(phase)
        if ticked:
            found += [label for label, pattern in ITEMS.get(phase, ()) if not any(pattern.search(str(name)) for name in ticked)]
    return found


def ticked(answers):
    """{phase: [items]} ticked on a Tracking visit. An item that came as extra material counts as given."""
    found = {}
    for phase, question in ITEM_QUESTIONS.items():
        items = [str(item) for item in answers.get(question) or []]
        if items:
            for text in answers.get(DELIVERIES[phase]) or []:
                items += [item for delivery in deliveries(text) for item in delivery["items"]]
        found[phase] = items
    return found


def same_day(one, other):
    return bool(one and other) and str(one)[:10] == str(other)[:10]


def of_toilet(toilet, challan_phases=(), answers=None, form_dates=None):
    """The labels of one house from its ToiletConstruction values (TOILET_FIELDS), the phases its challans cover, the
    answers of its newest Tracking visit and the phase dates of its newest toilet form."""
    status = str(toilet.get("status") or "").strip()
    tracking = toilet.get("source_form") == ToiletConstruction.FORM_TRACKING
    dates = {phase: toilet.get(field) or (form_dates or {}).get(phase) for phase, field in PHASE_DATES.items()}
    return missing(
        toilet.get("completion_date"), bool(toilet.get("agreement_cancelled")) or status == CANCELLED, status == WRITTEN_OFF,
        {phase for phase, day in dates.items() if day or phase in challan_phases},
        shifted_away(answers or {}, toilet),
        ticked(answers or {}) if tracking else None, same_day(dates["p1"], dates["p3"]))


def in_current_version(rows):
    """The rows of each slum's current data version."""
    starts = {row["slum_id"]: [] for row in rows}
    for slum_id, started_on, version in SlumDataVersion.objects.filter(slum_id__in=list(starts)).order_by(
            "started_on").values_list("slum_id", "started_on", "version"):
        starts[slum_id].append((started_on, version))
    current = {slum_id: current_version(slum_id, starts) for slum_id in starts}
    return [row for row in rows if row["version"] == current[row["slum_id"]]]


def toilet_forms(wanted):
    """{(slum id, house): Forms} of the wanted houses: the phase dates of the newest toilet form that holds any (either form;
    a later one may give only the completion) and the item answers of the newest Tracking visit. A few queries, however many
    slums."""
    records = in_current_version(list(Record.objects.filter(
        slum_id__in={slum_id for slum_id, house in wanted}, is_voided=False, cancel_datetime=None, record_datetime__isnull=False,
        encounter_type__in=(visits.TRACKING, visits.DAILY_REPORTING)).order_by("-record_datetime", "-id").values(
        "id", "slum_id", "version", "household_number", "encounter_type")))
    own = defaultdict(list)
    for row in records:
        key = (row["slum_id"], normalize_household_number(row["household_number"]))
        if key in wanted:
            own[key].append(row)
    questions = [question for listed in FORM_DATES.values() for question in listed]
    questions += list(ITEM_QUESTIONS.values()) + list(DELIVERIES.values()) + list(AWAY_QUESTIONS)
    answers = visits.answers([row["id"] for rows in own.values() for row in rows], questions)
    return {key: Forms(next((dates for dates in (phase_dates(answers[row["id"]]) for row in rows) if dates), {}),
                       next((answers[row["id"]] for row in rows if row["encounter_type"] == visits.TRACKING), {}))
            for key, rows in own.items()}


def phase_dates(answers):
    found = {phase: next((day for question in questions for day in answers.get(question, []) if day), None)
             for phase, questions in FORM_DATES.items()}
    return {phase: day for phase, day in found.items() if day}


def challan_phases(slum_ids):
    """{(slum id, house): {phases its challans cover}} of the Material Delivery Register. A few queries for all slums."""
    records = in_current_version(list(Record.objects.filter(
        slum_id__in=slum_ids, kind="subject", is_voided=False, subject_type=visits.DELIVERY_REGISTER).values(
        "id", "slum_id", "version")))
    answers = visits.answers([row["id"] for row in records], ("Material phase", "Households served"))
    houses = houses_of_subjects({uuid for found in answers.values() for uuid in found.get("Households served", [])})
    covered = defaultdict(set)
    for row in records:
        phase = REGISTER_PHASES.get(visits.first(answers[row["id"]].get("Material phase", [])))
        for uuid in answers[row["id"]].get("Households served", []):
            if phase and uuid in houses:
                covered[(row["slum_id"], houses[uuid])].add(phase)
    return covered


def comment_of(text):
    """The comment as typed; "nan" is what an old upload wrote into an empty one."""
    text = (text or "").strip()
    return "" if text.lower() == "nan" else text


def for_slums(slum_ids, since=None):
    """[row] of the slums' completed houses with material not given, completed on or after `since`, by slum and house:
    slum_id, slum, house, completed, not_given (labels), phases (their codes), comment."""
    toilets = ToiletConstruction.objects.filter(slum_id__in=list(slum_ids), completion_date__isnull=False).filter(
        Q(phase_one_material_date=None) | Q(phase_two_material_date=None) | Q(phase_three_material_date=None)
        | Q(source_form=ToiletConstruction.FORM_TRACKING))
    if since is not None:
        toilets = toilets.filter(completion_date__gte=since)
    houses = [dict(toilet, house=normalize_household_number(toilet["household_number"]))
              for toilet in toilets.values("slum_id", "slum__name", *TOILET_FIELDS)
              if of_toilet(toilet) or toilet["source_form"] == ToiletConstruction.FORM_TRACKING]
    if not houses:
        return []
    covered = challan_phases({toilet["slum_id"] for toilet in houses})
    forms = toilet_forms({(toilet["slum_id"], toilet["house"]) for toilet in houses})
    rows = []
    for toilet in houses:
        key = (toilet["slum_id"], toilet["house"])
        form = forms.get(key, NOTHING)
        labels = of_toilet(toilet, covered.get(key, ()), form.answers, form.dates)
        if labels:
            rows.append({
                "slum_id": toilet["slum_id"], "slum": toilet["slum__name"], "house": toilet["house"],
                "completed": toilet["completion_date"], "not_given": labels,
                "phases": sorted({PHASE_OF[label] for label in labels}), "comment": comment_of(toilet["comment"])})
    return sorted(rows, key=lambda row: (row["slum"], row["slum_id"], house_number_key(row["house"])))


def bill_lines(slum_ids):
    """{(slum id, house key): [(phase, material name, bill number, new bill id or None)]} of the entered and paid bills.

    Bills entered on the invoices page always count. While the mastersheet still reads the old bill tables, an old bill
    that has not been copied to the new ones counts too. A placeholder ("No Vendor", "No bill...") is not a bill."""
    from invoices.models import Invoice, InvoiceHouse

    found = defaultdict(list)
    for slum_id, key, phase, material, number, bill, vendor in InvoiceHouse.objects.filter(
            slum_id__in=slum_ids, is_active=True, line__invoice__status__in=("entered", "paid"),
            line__invoice__is_practice=False).values_list(
            "slum_id", "household_key", "phase", "material__name", "line__invoice__bill_number", "line__invoice_id",
            "line__invoice__vendor__name"):
        if is_placeholder(number, vendor):
            continue
        found[(slum_id, key)].append((phase, material, number, bill))
    if not settings.INVOICES_READ_NEW:
        copied = Invoice.objects.exclude(old_invoice=None).values("old_invoice_id")
        for slum_id, houses, phase, material, number, vendor in InvoiceItems.objects.filter(slum_id__in=slum_ids).exclude(
                invoice_id__in=copied).values_list(
                "slum_id", "household_numbers", "phase", "material_type__name", "invoice__invoice_number",
                "invoice__vendor__name"):
            if is_placeholder(number, vendor):
                continue
            for house in household_list(houses):
                found[(slum_id, household_key(house))].append((INVOICE_PHASES.get(phase), material, number, None))
    return found


def is_placeholder(number, vendor):
    return bool(NO_BILL.match(number or "")) or " ".join((vendor or "").split()).lower() == NO_VENDOR


def covers(label, phase, material):
    """Whether a bill line is for the material a label names: the item itself, or anything of a whole phase."""
    if phase != PHASE_OF[label] or SEPTIC.search(material or ""):
        return False
    return label not in NAMED or bool(NAMED[label].search(material or ""))


def for_city(city, since=None):
    """The rows of for_slums for a whole city, with their bills."""
    from master.models import Slum

    return with_bills(for_slums(Slum.objects.filter(electoral_ward__administrative_ward__city=city).values_list("id", flat=True), since))


def with_bills(rows):
    """The rows with `billed` ({label: [numbers of the bills for it]}), `bills` (all of those) and `bill_ids` ({number: id of
    the bill on the invoices page})."""
    lines = bill_lines({row["slum_id"] for row in rows}) if rows else {}
    for row in rows:
        own = [line for line in lines.get((row["slum_id"], household_key(row["house"])), ()) if line[2]]
        row["billed"] = {label: sorted({number for phase, material, number, bill in own if covers(label, phase, material)})
                         for label in row["not_given"]}
        row["bills"] = sorted({number for numbers in row["billed"].values() for number in numbers})
        row["bill_ids"] = {number: bill for phase, material, number, bill in own if bill and number in row["bills"]}
    return rows
