"""Everything the new mastersheet shows for one slum, built in one pass and cached briefly."""

import datetime
import re
import threading
import time
from collections import OrderedDict
from collections import defaultdict

from django.conf import settings
from django.core.cache import caches
from django.db.models import Max
from django.utils import timezone

from graphs.models import MemberData, MemberProgramData
from mastersheet.extra_material import shifted_away
from mastersheet.models import (
    ActivityType,
    CommunityMobilization,
    CommunityMobilizationActivityAttendance,
    MaterialType,
    ToiletConstruction,
)
from mastersheet.sheet import challans, checks, columns, mhm, monitoring, not_given, shifted, visits
from mastersheet.sheet.legacy import household_rows, is_delayed, normalize_household_number
from mastersheet.writeoff import WRITTEN_OFF
from survey.models import Record
from verification.models import Event, Gap
from verification.services import readiness

CACHE_SECONDS = 600
ISO_MOMENT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
TOILET_FORMS = {"daily_reporting": "Daily Reporting", "tracking": checks.TRACKING_FORM}
PHASE_DATES = {
    "p1": "phase_one_material_date", "p2": "phase_two_material_date",
    "st": "septic_tank_date", "p3": "phase_three_material_date",
}
TRACKING_QUESTIONS = (
    "Phase 1 vendors", "Phase 2 vendors", "Phase 3 vendors", "Is the material is shifted ?",
    "House number(s) material shifted to", "Date material shifted", "After completion - tick all that apply",
    "Phase 1 items given", "Phase 2 items given",
) + shifted.QUESTIONS
LADDER = (
    ("agreement", "Agreement"), ("p1", "Phase 1"), ("p2", "Phase 2"), ("st", "Septic tank"),
    ("p3", "Phase 3 (door)"), ("completed", "Completed"), ("in_use", "In use"), ("monitored", "Monitored"),
)


def generation(slum_id):
    return caches["mastersheet"].get("generation:{}".format(slum_id), 0)


def renew(slum_id):
    """Every process rebuilds this slum on its next request (after an upload, a sync or a reload)."""
    caches["mastersheet"].set("generation:{}".format(slum_id), generation(slum_id) + 1)


def cache_key(slum_id):
    newest = Record.objects.filter(slum_id=slum_id).aggregate(newest=Max("synced_on"))["newest"]
    toilets = ToiletConstruction.objects.filter(slum_id=slum_id).aggregate(newest=Max("id"))["newest"]
    checked = "{}-{}".format(Event.objects.filter(item__slum_id=slum_id).aggregate(newest=Max("id"))["newest"],
                             Gap.objects.filter(slum_id=slum_id).aggregate(newest=Max("closed_on"))["newest"])
    return "mastersheet-sheet:{}:{}:{}:{}:{}".format(
        slum_id, newest.isoformat() if newest else "", toilets or "", checked or "", generation(slum_id))


def sheet(slum_id, fresh=False):
    """A slum's built sheet, kept ready in this process's memory for CACHE_SECONDS.

    Memory only, on purpose: the rows carry personal data (mobile, Aadhaar), so they are never written to a
    shared or disk cache. Each process builds a slum once and then answers from memory."""
    if fresh:
        renew(slum_id)
    key = cache_key(slum_id)
    data = None if fresh else memory.get(key)
    if data is None:
        data = build(slum_id)
        data["key"] = key
        data["slum_id"] = slum_id
        memory.put(key, data)
    return data


class Recent(object):
    """A small thread-safe store of the most recent entries, each kept for `seconds`."""

    def __init__(self, size, seconds):
        self.size, self.seconds = size, seconds
        self.entries = OrderedDict()
        self.lock = threading.Lock()

    def get(self, key):
        with self.lock:
            entry = self.entries.get(key)
            if entry is None or time.time() - entry[0] > self.seconds:
                self.entries.pop(key, None)
                return None
            self.entries.move_to_end(key)
            return entry[1]

    def put(self, key, value):
        with self.lock:
            self.entries[key] = (time.time(), value)
            self.entries.move_to_end(key)
            while len(self.entries) > self.size:
                self.entries.popitem(last=False)


MEMORY_SLUMS = 2
memory = Recent(MEMORY_SLUMS, CACHE_SECONDS)


def sparse(row, keys):
    """The row's filled values only (most cells of the wide sheet are empty), timestamps shown as days."""
    found = {}
    for key in keys:
        value = row.get(key)
        if value is not None and value != "" and value != []:
            found[key] = shown(value)
    return found


def shown(value):
    """A stored AVNI timestamp ('2026-04-12T18:30:00.000Z') as the local day it stands for."""
    if isinstance(value, str) and ISO_MOMENT.match(value):
        try:
            moment = datetime.datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return value
        if value.endswith("Z") or "+00:00" in value:
            moment = moment + datetime.timedelta(hours=5, minutes=30)
        return moment.date().isoformat()
    return value


def iso(value):
    return value.isoformat() if isinstance(value, (datetime.date, datetime.datetime)) else value


def toilet_extras(slum_id):
    fields = ("material_support_type", "toilet_connected_to", "use_of_toilet",
              "factsheet_done", "septic_tank_date") + not_given.TOILET_FIELDS
    return {
        normalize_household_number(row["household_number"]): row
        for row in ToiletConstruction.objects.filter(slum_id=slum_id).values(*fields)
    }


def tracking_answers(slum_id):
    """{house: answers of its newest Tracking visit}, and the houses with Daily Reporting visits."""
    tracking = visits.by_house(visits.done(visits.live(slum_id, encounter_type=visits.TRACKING)))
    newest = {house: visits.latest(rows) for house, rows in tracking.items()}
    found = visits.answers([row["id"] for row in newest.values() if row], TRACKING_QUESTIONS)
    daily = set(visits.by_house(visits.live(slum_id, encounter_type=visits.DAILY_REPORTING)))
    return {house: found[row["id"]] for house, row in newest.items() if row}, daily


def household_visits(slum_id):
    """{house: {"programmes": [...], "visits": {type: (count, last day)}}} from household records."""
    rows = visits.live(slum_id, subject_type__in=visits.HOUSEHOLD_TYPES, kind__in=("enrolment", "encounter", "program_encounter"))
    houses = defaultdict(lambda: {"programmes": [], "visits": {}})
    for row in rows:
        if not row["house"]:
            continue
        entry = houses[row["house"]]
        if row["kind"] == "enrolment":
            entry["programmes"].append(row["program"] + (" (exited)" if row["exit_datetime"] else ""))
        elif row["cancel_datetime"] is None and row["record_datetime"] is not None:
            count, last = entry["visits"].get(row["encounter_type"], (0, None))
            when = visits.visit_day(row["record_datetime"])
            entry["visits"][row["encounter_type"]] = (count + 1, max(last, when) if last else when)
    return houses


def member_counts(slum_id):
    today = datetime.date.today()
    houses = defaultdict(lambda: {"members": 0, "women": 0, "girls": 0, "mhm": 0})
    members = MemberData.objects.filter(slum_id=slum_id).values_list("id", "household_number", "gender", "date_of_birth")
    house_of = {}
    for member_id, number, gender, born in members:
        if not number:
            continue
        house = normalize_household_number(number)
        house_of[member_id] = house
        entry = houses[house]
        entry["members"] += 1
        if gender == "2":
            entry["women"] += 1
            if born and (today - born).days < 18 * 365.25:
                entry["girls"] += 1
    enrolled = MemberProgramData.objects.filter(slum_id=slum_id, program_name__icontains="menstrual").values_list(
        "member_id", flat=True)
    for member_id in set(enrolled):
        if member_id in house_of:
            houses[house_of[member_id]]["mhm"] += 1
    return houses


def activity_details(slum_id):
    """{house: {"kinds": set of activity names, "last": newest activity day}} from both mobilisation tables."""
    attended = defaultdict(lambda: {"kinds": set(), "last": None})

    def note(number, name, when):
        if not number:
            return
        if isinstance(when, datetime.datetime):     # the attendance table keeps a moment, the other table a day
            when = (timezone.localtime(when) if timezone.is_aware(when) else when).date()
        entry = attended[normalize_household_number(number)]
        entry["kinds"].add(name)
        if when and (entry["last"] is None or when > entry["last"]):
            entry["last"] = when
    for name, when, numbers in CommunityMobilization.objects.filter(slum_id=slum_id).values_list(
            "activity_type__name", "activity_date", "household_number"):
        for number in numbers or []:
            note(number, name, when)
    for name, when, number in CommunityMobilizationActivityAttendance.objects.filter(slum_id=slum_id).values_list(
            "activity_type__name", "date_of_activity", "household_number"):
        note(number, name, when)
    return attended


def assign_status(row):
    """The Summary view's factsheet-assign rule: occupied, completed, factsheet done, and the invoice
    picture of every phase agreeing with its material date."""
    if not (row.get("Type_of_structure_occupancy") == "Occupied house" and row.get("status") == "Completed"
            and row.get("OnfieldFactsheet") == "Yes"):
        return ""
    status = ""
    for phase in ("1", "2", "3"):
        invoiced = row.get("invoice_phase_" + phase) == "Yes"
        if row.get("tc_id") is not None:
            if invoiced:
                status = "Ready To Assign"
            else:
                return "No"
        elif invoiced:
            return "No"
    if status and row.get("Funder"):
        return "Already Assign"
    return status


def joined(values):
    return ", ".join(str(value) for value in values if value not in (None, ""))


def enrich(row, extras, tracking, daily, deliveries, lines, house_visits, household, members, activities, invoiced_phases,
           required_from=None, mhm_row=None, activity_names=(), form_dates=None, received=(), away=None):
    house = row["Household_number"]
    row["tc_id"] = row.pop("tc_id_" + house, None)
    row["sbm_id"] = row.pop("sbm_id_" + house, None)
    toilet = extras.get(house, {})
    answers = tracking.get(house, {})
    cancelled = bool(toilet.get("agreement_cancelled"))
    row["toilet_form"] = TOILET_FORMS.get(toilet.get("source_form"), "")
    row["both_forms"] = "Yes" if house in daily and house in tracking else ""
    row["material_support_type"] = toilet.get("material_support_type") or ""
    row["connected_on"] = iso(toilet.get("toilet_connected_to"))
    row["in_use_on"] = iso(toilet.get("use_of_toilet"))
    ticks = answers.get("After completion - tick all that apply", [])
    row["in_use"] = "Yes" if "Toilet in use" in ticks or toilet.get("use_of_toilet") else ""
    row["sa_logo"] = "Yes" if "SA logo painted" in ticks else ""
    row["shifted"] = joined(answers.get("Is the material is shifted ?", []))
    moved = shifted.of_house(away or {}, answers, received)
    row["shifted_to"] = joined(answers.get("House number(s) material shifted to", [])) or moved["shifted_to"]
    row.update({key: moved[key] for key in shifted.SHOWN})
    row["received_phases"] = joined(sorted(moved["received"]))
    written_off = str(toilet.get("status") or "").strip() == WRITTEN_OFF
    row["shifted_on"] = joined(iso(v) for v in answers.get("Date material shifted", []))
    row["p1_items"] = joined(answers.get("Phase 1 items given", []))
    row["p2_items"] = joined(answers.get("Phase 2 items given", []))
    labels = not_given.of_toilet(toilet, [phase for phase in PHASE_DATES if deliveries.get((house, phase))], answers, form_dates)
    row["not_given"] = joined(labels)
    if labels or form_dates or written_off or not shifted.still_late(row.get("delay_flag"), moved, is_delayed):
        row["delay_flag"] = ""      # nothing is late on a written-off house, nor on a completed one whose dates are missing here
    row["late"] = checks.TITLES.get(checks.LATE.get(row.get("delay_flag")), "")
    vendors = {"p1": "Phase 1 vendors", "p2": "Phase 2 vendors", "p3": "Phase 3 vendors"}

    phases = {}
    for phase, field in PHASE_DATES.items():
        found = deliveries.get((house, phase), [])
        invoice_rows = lines.get((house, phase), [])
        delivered = toilet.get(field)
        if delivered is None and found:
            delivered = min(item["date"] for item in found if item["date"]) if any(item["date"] for item in found) else None
        status, monitored_on = monitoring.phase_status(phase, delivered, cancelled, house_visits,
                                                      datetime.date.max if written_off else required_from)
        phases[phase] = {
            "delivered": iso(delivered),
            "vendors": joined(answers.get(vendors.get(phase, ""), [])),
            "challans": len(found),
            "challan_dates": joined(iso(item["date"]) for item in found),
            "invoices": sorted({line["invoice"] for line in invoice_rows if line["invoice"]}),
            "amount": round(sum(line["amount"] for line in invoice_rows), 2),
            "paid": (all(line["paid"] for line in invoice_rows) if invoice_rows else None),
            "monitoring": status,
            "monitored_on": iso(monitored_on),
            "received": phase in moved["received"],
            "moved": phase in moved["received"] or phase in moved["gave"],
        }
        flat = phases[phase]
        row[phase + "_delivered"] = flat["delivered"]
        row[phase + "_vendors"] = flat["vendors"]
        row[phase + "_challans"] = flat["challans"] or ""
        row[phase + "_challan_dates"] = flat["challan_dates"]
        row[phase + "_invoices"] = joined(flat["invoices"])
        row[phase + "_amount"] = flat["amount"] or ""
        row[phase + "_paid"] = "" if flat["paid"] is None else ("Paid" if flat["paid"] else "Unpaid")
        row[phase + "_monitoring"] = status
        row[phase + "_monitored_on"] = flat["monitored_on"]
    row["phases"] = phases

    newest = house_visits[0] if house_visits else None
    toilet_visits = [visit for visit in house_visits if visit["project"] == "OHOT"]
    last = toilet_visits[0] if toilet_visits else newest
    row["mon_visits"] = len(house_visits) or ""
    row["mon_last"] = iso(last["date"]) if last else ""
    row["mon_stage"] = last["stage"] if last else ""
    row["mon_in_use"] = last["in_use"] if last else ""
    row["mon_satisfied"] = last["satisfied"] if last else ""
    row["mon_repair"] = last["repair"] if last else ""
    row["mon_issue"] = last["issue"] if last else ""
    if row["mon_in_use"] == "Yes":
        row["in_use"] = "Yes"

    row["programmes"] = joined(sorted(set(household["programmes"])))
    for encounter_type, (count, last_day) in household["visits"].items():
        row["visit:" + encounter_type] = "{} · {}".format(count, iso(last_day))
    row["visits_total"] = sum(count for count, _ in household["visits"].values()) or ""
    row["members"] = members["members"] or ""
    row["members_women"] = members["women"] or ""
    row["members_girls"] = members["girls"] or ""
    row["members_mhm"] = members["mhm"] or ""
    activities = activities or {}
    kinds, last = activities.get("kinds") or set(), activities.get("last")
    row["activities"] = len(kinds) or ""
    row["mob_last"] = iso(last)
    row["mob_attended"] = joined(sorted(str(name) for name in kinds if name))
    if activity_names and kinds:
        row["mob_missing"] = joined(name for name in activity_names if name not in kinds)
    row.update(mhm_row or {})
    for key in ("mhm_first_cup", "mhm_last_followup"):
        if key in row:
            row[key] = iso(row[key])
    statuses = [row.get(phase + "_monitoring") for phase in ("p1", "p2", "p3")]
    row["mon_status"] = (monitoring.DUE if monitoring.DUE in statuses
                         else monitoring.DONE if monitoring.DONE in statuses else "")

    if row["tc_id"] is not None:
        for number, phase in (("1", "p1"), ("2", "p2"), ("3", "p3")):
            if number in invoiced_phases:
                row["invoice_phase_" + number] = "Yes" if lines.get((house, phase)) else "No"
        p2 = row.get("phase_two_material_date_str")
        if p2:
            row["completion_delayed"] = "Yes" if not row.get("completion_date_str") and is_delayed(p2) else "No"
    row["assign_status"] = assign_status(row)
    row["checks"] = checks.row_checks(row)
    row["check_titles"] = joined(checks.TITLES.get(key, key) for key in row["checks"])


def impact(rows):
    """KPI tiles and the progress ladder: {key: households} plus monitoring coverage."""
    count = defaultdict(int)
    delivered = monitored = 0
    for row in rows:
        phases = row["phases"]
        if not row.get("no_rhs_flag"):
            count["households"] += 1
        if row.get("agreement_date_str") and row.get("status") not in checks.NO_AGREEMENT:
            count["agreement"] += 1
        for phase in ("p1", "p2", "st", "p3"):
            if phases[phase]["delivered"] and phases[phase]["monitoring"] != monitoring.CANCELLED:
                count[phase] += 1
        if row.get("status") == "Completed":
            count["completed"] += 1
        if row.get("in_use") == "Yes":
            count["in_use"] += 1
        for phase in ("p1", "p2", "p3"):
            if phases[phase]["monitoring"] in (monitoring.DONE, monitoring.DUE):
                delivered += 1
                monitored += phases[phase]["monitoring"] == monitoring.DONE
        if any(p["monitoring"] == monitoring.DONE for p in phases.values()):
            count["monitored"] += 1
        if any(p["monitoring"] == monitoring.DUE for p in phases.values()):
            count["monitoring_due"] += 1
        if any(p["invoices"] for p in phases.values()):
            count["invoiced"] += 1
            if all(p["paid"] is not False for p in phases.values()):
                count["paid"] += 1
    count["monitored_share"] = round(100.0 * monitored / delivered) if delivered else None
    count["phases_delivered"] = delivered
    count["phases_monitored"] = monitored
    return dict(count)


def build(slum_id):
    rows = household_rows(slum_id, True, True)
    extras = toilet_extras(slum_id)
    tracking, daily = tracking_answers(slum_id)
    register = challans.register(slum_id)
    deliveries = challans.by_house_phase(register)
    lines = challans.invoice_lines(slum_id)
    invoiced_phases = {number for number, phase in challans.INVOICE_PHASES.items()
                       if any(key[1] == phase for key in lines)}
    monitored = monitoring.visits_by_house(slum_id)
    household = household_visits(slum_id)
    members = member_counts(slum_id)
    activities = activity_details(slum_id)
    activity_names = list(ActivityType.objects.filter(display_flag=True).order_by("display_order")
                          .values_list("name", flat=True))
    rule = mhm.active_rule()
    mhm_houses = mhm.by_house(mhm.members_of(slum_id, rule=rule), rule)
    required_from = monitoring.compulsory_from()
    named = shifted.named_houses(tracking)
    numbers = challans.houses_of_subjects(named) if named else {}
    away = {house: shifted_away(tracking.get(house, {}), extras.get(house), numbers) for house in set(extras) | set(tracking)}
    moved = shifted.given_away(away)
    forms = not_given.toilet_forms({(slum_id, house) for house, toilet in extras.items() if not_given.of_toilet(toilet)})
    empty_household = {"programmes": [], "visits": {}}
    empty_members = {"members": 0, "women": 0, "girls": 0, "mhm": 0}
    visit_types = set()
    for row in rows:
        house = row["Household_number"]
        enrich(row, extras, tracking, daily, deliveries, lines, monitored.get(house, []),
               household.get(house, empty_household), members.get(house, empty_members),
               activities.get(house), invoiced_phases, required_from, mhm_houses.get(house), activity_names,
               forms.get((slum_id, house), not_given.NOTHING).dates, moved.get(house, ()), away.get(house))
        visit_types.update(household.get(house, empty_household)["visits"])
    if not activities:
        # A slum with no mobilisation recorded at all would flag every agreement: the check says nothing there.
        for row in rows:
            if "no_mobilisation" in row["checks"]:
                row["checks"].remove("no_mobilisation")
                row["check_titles"] = joined(checks.TITLES.get(key, key) for key in row["checks"])
    verified = readiness.by_number(slum_id)
    for row in rows:
        row["verification"] = verified.get(normalize_household_number(row["Household_number"]), "")
    counts = defaultdict(int)
    for row in rows:
        for key in row["checks"]:
            counts[key] += 1
    groups = columns.sheet_groups(
        activity_names,
        material_names(),
        sorted(visit_types),
    )
    keys = [col["data"] for group in groups for col in group["columns"]]
    listed = set(keys)
    keys += sorted({key for row in rows for key in row if key not in listed and columns.kept(key)})
    return {
        "groups": groups,
        "keys": keys,
        "rows": [sparse(row, keys) for row in rows],
        "impact": impact(rows),
        "first_monitoring": iso(min((visit["date"] for house in monitored.values() for visit in house
                                     if visit["project"] == "OHOT"), default=None)),
        "checks": [{"key": key, "title": title, "help": text, "count": counts.get(key, 0)}
                   for key, title, text in checks.CHECKS],
        "visit_types": sorted(visit_types),
        "deliveries": register,
        "lines": {"{}|{}".format(*key): value for key, value in lines.items()},
        "built": datetime.datetime.now().strftime("%d %b %Y, %H:%M"),
        "monitoring_from": required_from.isoformat(),
    }


def material_names():
    if settings.INVOICES_READ_NEW:
        from invoices import billed

        return billed.material_names()
    return [str(name) for name in MaterialType.objects.filter(display_flag=True).order_by("display_order").values_list("name", flat=True)]
