"""The donor card's numbers, counted from the synced records.

Every figure is a running total up to the end of the card's month, counted again from the start each time: never last
month's card plus this month's work. A house counts for the project it belongs to (project_houses); mobilization
activities and cups carry no donor, so they are counted per slum from the project's first month, and only when no other
donor project works in that slum in the period. Every date is the day in India.

Nothing is written unless settings.DONOR_CARD_AUTOFILL is True, and a number a person typed is never replaced.
The rules have not been compared with real cards yet: `manage.py donor_card_compare` does that and writes nothing.
"""

import calendar
import datetime
from collections import Counter, defaultdict

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from graphs.models import HouseholdData
from invoices import sources
from master.home_insights import household_codes
from mastersheet.models import ToiletConstruction, household_key
from mastersheet.sheet import mhm, visits
from reports.models import (
    MonthlyFigure,
    SponsorProjectMonthlyReportDetails,
    SponsorProjectReportDetails,
)
from reports.services import donor_card, donor_figures, donor_history, donor_readings
from reports.services.donor_figures import ROWS
from reports.services.monthly_report_service import (
    initialize_beneficiary_values,
    initialize_deliverables,
    initialize_monthly_work_progress,
)
from sponsor.models import SponsorProject, SponsorProjectDetails
from survey.models import Answer
from verification.services import facts
from verification.services.facts import FACTSHEET_FORM

MOBILIZATION = "New_Mobilization_Form"
MOBILIZATION_DAY = "Date of Survey"
ATTENDANCE = "Daily Mobilization Activity"
ATTENDANCE_DAY = "Date of the activity conducted"
PRESENT = ("Number of Men present", "Number of Women present", "Number of Other gender members present",
           "Number of Girls present", "Number of Boys present")
COMPLETED_STATUS, WRITTEN_OFF_STATUS = "6", "7"
SHIFTED, LEFT_THE_SLUM = "Is the material is shifted ?", "Yes, Outside the Slum"
# The factsheet answers that hold each figure; over 60 is stored under two spellings.
PEOPLE = {
    "individuals": ("group_im2th52/Total_family_members",),
    "male": ("group_im2th52/Number_of_Male_members",),
    "female": ("group_im2th52/Number_of_Female_members",),
    "disabled": ("group_im2th52/Number_of_disabled_members",),
    "under_5": ("group_im2th52/Number_of_Children_under_5_years_of_age",),
    "over_60": ("group_im2th52/Number_of_members_over_60_years_of_age",
                "group_im2th52Number_of_members_over_60_years_of_age"),
}
PEOPLE_ANSWERS = [name for names in PEOPLE.values() for name in names]
SLUM_RULES = ("activities", "attended", "cups")
SHARED = "More than one donor project works in this slum, and the records do not say whose this is."
NO_RECORDS = "This slum has no synced household records."
TOO_LARGE = "The records add up to %d, more than the %d a card holds. Look for a wrong entry in AVNI."
CHECK_ATTENDANCE = "Compare with the attendance sheet: the form may hold one activity more than once."


def month_end(first):
    return first.replace(day=calendar.monthrange(first.year, first.month)[1])


def by(day, end):
    return day is not None and day <= end


def whole(value):
    try:
        return max(0, int(float(str(value).strip())))
    except (TypeError, ValueError, OverflowError):
        return None


def earliest(*days):
    days = [day for day in days if day]
    return min(days) if days else None


def merged(house, again):
    """One house registered twice in AVNI: the first known day of each step, and cancelled only when both say so."""
    one, two = house["toilet"], again["toilet"]
    return dict(house, uuids=house["uuids"] | again["uuids"], sponsor=house["sponsor"] or again["sponsor"],
                left=house["left"] and again["left"], toilet={
                    "agreement": earliest(one["agreement"], two["agreement"]),
                    "completed": earliest(one["completed"], two["completed"]),
                    "dates": {"p1": earliest(one["dates"].get("p1"), two["dates"].get("p1"))},
                    "cancelled": max(one["cancelled"], two["cancelled"]) if one["cancelled"] and two["cancelled"] else None,
                    "is_cancelled": one["is_cancelled"] and two["is_cancelled"]})


def served_slums():
    """{household uuid: ids of the slums on whose registers a challan serves it}. Read whole and matched here: an older
    PostgreSQL compares every answer with every household of a slum one by one."""
    served = defaultdict(set)
    for uuid, slum_id in Answer.objects.filter(question__name=facts.SERVED, record__is_voided=False).exclude(
            record__slum=None).order_by().values_list("value_text", "record__slum_id").iterator():
        served[uuid].add(slum_id)
    return dict(served)


class SlumRecords(object):
    """Everything one slum's records say, read once and counted for as many months as asked."""

    def __init__(self, slum_id, served=None):
        """`served` is served_slums(), read once when many slums are counted."""
        self.slum_id = slum_id
        self.served = served
        self.houses = {}
        found = [house for house in sources.houses(slum_id).values() if house["number"]]
        left = self.left_the_slum([house["record_uuid"] for house in found if house["record_uuid"]])
        for house in found:
            key = household_key(house["number"])
            house = {"sponsor": house["sponsor"], "uuids": {house["uuid"]}, "toilet": house["toilet"],
                     "left": house["record_uuid"] in left}
            self.houses[key] = merged(self.houses[key], house) if key in self.houses else house
        self.undated, self.written_off = set(), set()
        for row in ToiletConstruction.objects.filter(slum_id=slum_id):
            key = household_key(row.household_number)
            # Older houses that are only in the table the Mastersheet uses (Kobo, uploads)
            if key not in self.houses:
                self.houses[key] = {"sponsor": None, "uuids": set(), "left": False, "toilet": {
                    "agreement": row.agreement_date, "cancelled": None, "is_cancelled": bool(row.agreement_cancelled),
                    "completed": row.completion_date, "dates": {"p1": row.phase_one_material_date}}}
            if row.status == COMPLETED_STATUS and self.houses[key]["toilet"]["completed"] is None:
                self.undated.add(key)
            if row.status == WRITTEN_OFF_STATUS:
                self.written_off.add(key)
        self.first_delivery = self.first_deliveries()
        self.sheet_day = {}
        for row in visits.done(visits.live(slum_id, encounter_type=FACTSHEET_FORM)):
            if row["house"]:
                key, day = household_key(row["house"]), visits.visit_day(row["record_datetime"])
                self.sheet_day[key] = min(day, self.sheet_day.get(key, day))
        self.sheet = {
            household_key(number): {name: data[name] for name in PEOPLE_ANSWERS if name in data}
            for number, data in HouseholdData.objects.filter(slum_id=slum_id).exclude(ff_data=None).values_list(
                "household_number", "ff_data") if isinstance(data, dict)}
        self.activity_days = [day for day, _ in self.dated(MOBILIZATION_DAY, (), kind="subject",
                                                           subject_type=MOBILIZATION)]
        self.present = self.dated(ATTENDANCE_DAY, PRESENT, encounter_type=ATTENDANCE)
        self.cup_days = self.first_cups()

    @staticmethod
    def left_the_slum(record_uuids):
        """The tracking forms that say the material went to another slum: no toilet was built with it here."""
        return set(Answer.objects.filter(
            record__external_id__in=record_uuids, record__is_voided=False, question__name=SHIFTED,
            value_text=LEFT_THE_SLUM).values_list("record__external_id", flat=True))

    def first_deliveries(self):
        """{household uuid: day of its first phase 1 challan}, on whichever slum's register the challan was entered."""
        uuids = {uuid for house in self.houses.values() for uuid in house["uuids"]}
        served = served_slums() if self.served is None else self.served
        slum_ids = {slum_id for uuid in uuids for slum_id in served.get(uuid, ())}
        first = {}
        for challan in sources.challans(sorted(slum_ids)):
            if challan["phase"] == "p1" and challan["day"]:
                for uuid in uuids.intersection(challan["house_uuids"]):
                    first[uuid] = min(challan["day"], first.get(uuid, challan["day"]))
        return first

    @staticmethod
    def india_day(answers, question):
        """The day in India of a date answer; dates that came as text are read as written."""
        return facts.day_of(answers, question) or mhm.as_day(facts.text(answers, question))

    def dated(self, day_question, numbers, **filters):
        """[(day, sum of the number answers)] of the slum's live records of one form."""
        rows = [row for row in visits.live(self.slum_id, **filters) if row["cancel_datetime"] is None]
        ids = [row["id"] for row in rows]
        days = facts.read(ids, (day_question,))
        found = visits.answers(ids, numbers) if numbers else {}
        dated = []
        for row in rows:
            day = self.india_day(days[row["id"]], day_question) or visits.visit_day(row["record_datetime"])
            if day:
                answers = found.get(row["id"], {})
                dated.append((day, sum(whole(value) or 0 for name in numbers for value in answers.get(name, [])[:1])))
        return dated

    def first_cups(self):
        """The day each woman got her first cup."""
        rows = [row for row in visits.live(self.slum_id, subject_type=mhm.MEMBER, program=mhm.PROGRAM, kind="enrolment")
                if row["cancel_datetime"] is None]
        answers = facts.read([row["id"] for row in rows], (mhm.CUP_GIVEN,))
        first = {}
        for row in rows:
            day, member = self.india_day(answers[row["id"]], mhm.CUP_GIVEN), row["subject_external_id"]
            if day:
                first[member] = min(day, first.get(member, day))
        return list(first.values())

    @property
    def is_synced(self):
        return bool(self.houses or self.activity_days or self.present or self.cup_days)

    def phase_one(self, house):
        """The first phase 1 delivery: the tracking form keeps only the latest date, the challans keep them all."""
        return earliest(house["toilet"]["dates"].get("p1"), *[self.first_delivery.get(uuid) for uuid in house["uuids"]])

    def work_days(self, house):
        """The days that say when work on a house began: agreement and first material, else its completion."""
        days = [day for day in (house["toilet"]["agreement"], self.phase_one(house)) if day]
        return days or [day for day in (house["toilet"]["completed"],) if day]

    def count(self, keys, start, end):
        """(Counter of the figures, Counter of what a person should look at) from `start` up to and including `end`."""
        found, notes = Counter(), Counter()
        for key in keys:
            house = self.houses.get(key)
            if house is None:
                notes["missing"] += 1
                continue
            if key in self.written_off or house["left"]:
                notes["written_off" if key in self.written_off else "left"] += 1
                continue
            toilet = house["toilet"]
            phase_one, completed = self.phase_one(house), toilet["completed"]
            is_completed = by(completed, end)
            cancelled = by(toilet["cancelled"], end) or (toilet["is_cancelled"] and toilet["cancelled"] is None)
            if cancelled and not is_completed:
                continue
            undated = key in self.undated
            found["agreements"] += by(toilet["agreement"], end)
            found["material"] += by(phase_one, end)
            found["completed"] += is_completed
            found["building"] += by(phase_one, end) and not is_completed and not undated
            sheet, sheet_day = self.sheet.get(key), self.sheet_day.get(key)
            # A factsheet with no dated visit counts with its toilet: its people are counted then too.
            found["factsheets"] += by(sheet_day, end) or (sheet_day is None and sheet is not None and is_completed)
            notes["undated_sheet"] += sheet_day is None and sheet is not None and not is_completed
            notes["undated"] += undated
            notes["early"] += completed is not None and completed < start
            if is_completed:
                notes["no_factsheet"] += sheet is None
                for figure, names in PEOPLE.items():
                    values = [value for value in (whole((sheet or {}).get(name)) for name in names) if value is not None]
                    found[figure] += max(values or [0])
                    notes["no_answer", figure] += sheet is not None and not values
        found["activities"] = sum(1 for day in self.activity_days if start <= day <= end)
        found["attended"] = sum(people for day, people in self.present if start <= day <= end)
        found["cups"] = sum(1 for day in self.cup_days if start <= day <= end)
        return found, notes


class Owners(object):
    """Which sponsor project each household is allocated to, over all projects.

    HOME_EXCLUDED_FUNDERS ("SBM Toilets") is a record of government help and no second donor, so it counts only for its
    own projects, as in the Mastersheet and the sponsor admin."""

    def __init__(self):
        self.houses = defaultdict(lambda: defaultdict(set))
        self.projects = defaultdict(set)
        self._served = None
        self.no_donor = set(SponsorProject.objects.filter(
            sponsor__organization_name__in=settings.HOME_EXCLUDED_FUNDERS).values_list("id", flat=True))
        for project_id, sponsor_id, slum_id, codes in SponsorProjectDetails.objects.values_list(
                "sponsor_project_id", "sponsor_id", "slum_id", "household_code"):
            self.projects[(sponsor_id, slum_id)].add(project_id)
            for code in household_codes(codes):
                self.houses[slum_id][household_key(code)].add(project_id)

    @property
    def served(self):
        """served_slums(), read once for a whole run."""
        if self._served is None:
            self._served = served_slums()
        return self._served

    def listed(self, slum_id, own_id):
        """{household key: ids of the donor projects whose list holds it} of one slum."""
        aside = self.no_donor - {own_id}
        return {key: projects - aside for key, projects in self.houses[slum_id].items() if projects - aside}


def project_houses(project, records, owners):
    """(keys of the slum's houses that belong to the project, [(note, day)] of what could not be settled).

    1. The sponsor project's household list. 2. Else the donor picked in AVNI's tracking form, when the agreement or the
    first material falls in the project's period and the donor has one project in the slum. 3. Else the house is left
    out and told in the notes from the month its work began: it is never left out quietly.
    """
    sponsor_project = project.sponsor_project
    listed = owners.listed(records.slum_id, sponsor_project.id)
    start, end = project.start_month, month_end(project.end_month)
    mine = {key for key, projects in listed.items() if projects == {sponsor_project.id}}
    notes = [("two_projects", None) for projects in listed.values()
             if sponsor_project.id in projects and len(projects) > 1]
    several = len(owners.projects[(sponsor_project.sponsor_id, records.slum_id)] | {sponsor_project.id}) > 1
    for key, house in records.houses.items():
        days = records.work_days(house)
        if not days or key in mine:
            continue
        inside = [day for day in days if start <= day <= end]
        donor = house["sponsor"]
        ours = donor is not None and donor.id == sponsor_project.sponsor_id
        if key in listed:
            if ours and inside and sponsor_project.id not in listed[key]:
                notes.append(("elsewhere", min(inside)))
        elif donor is None:
            if inside:
                notes.append(("no_donor", min(inside)))
        elif ours and several:
            if inside:
                notes.append(("which_project", min(inside)))
        elif ours and inside:
            mine.add(key)
        elif ours and max(days) < start and not (house["toilet"]["completed"] and house["toilet"]["completed"] < start):
            notes.append(("before", None))
    return mine, notes


def shared_slums(project, end, owners):
    """Ids of the project's slums where another donor project also works between its first month and `end`.

    A project with no start or end date counts as working there: its activities could be among the slum's."""
    slum_ids = list(project.project_locations.values_list("id", flat=True))
    others = [project.sponsor_project_id] + list(owners.no_donor)
    cards = SponsorProjectReportDetails.objects.exclude(sponsor_project__in=others).filter(
        start_month__lte=end, end_month__gte=project.start_month)
    shared = set(cards.filter(project_locations__in=slum_ids).values_list("project_locations", flat=True))
    running = SponsorProject.objects.exclude(id__in=others).filter(
        Q(start_date=None) | Q(start_date__lte=end)).filter(Q(end_date=None) | Q(end_date__gte=project.start_month))
    shared.update(SponsorProjectDetails.objects.filter(
        sponsor_project__in=running, slum__in=slum_ids).values_list("slum_id", flat=True))
    return shared & set(slum_ids)


class ProjectRecords(object):
    """One project's records, read once and counted for each of its months."""

    def __init__(self, project, owners=None, slums=None):
        self.owners = owners = owners or Owners()
        self.project = project
        self.slums = {}
        self.houses = {}
        self.notes = {}
        for slum_id in project.project_locations.order_by("id").values_list("id", flat=True):
            if slums is None or slum_id not in slums:
                records = SlumRecords(slum_id, owners.served)
                if slums is not None:
                    slums[slum_id] = records
            else:
                records = slums[slum_id]
            self.slums[slum_id] = records
            self.houses[slum_id], self.notes[slum_id] = project_houses(project, records, owners)

    def count(self, first):
        """{slum id: (figures, notes)} at the end of the month that starts on `first`."""
        end, counted = month_end(first), {}
        for slum_id, records in self.slums.items():
            found, notes = records.count(self.houses[slum_id], self.project.start_month, end)
            notes.update(name for name, day in self.notes[slum_id] if day is None or day <= end)
            counted[slum_id] = found, notes
        return counted


def plural(number, one, many):
    return "%d %s" % (number, one if number == 1 else many)


# (note, its words, whether the figure is short of these houses until someone settles it)
HOUSE_NOTES = (
    ("no_donor", " with work in the project's period not counted: no donor is known.", True),
    ("which_project", " not counted: this donor has several projects in the slum.", True),
    ("two_projects", " not counted: on the household lists of two sponsor projects.", True),
    ("elsewhere", " not counted: AVNI names this donor, but the household is on another project's list.", True),
    ("missing", " on the sponsor project's list not found in the slum's records.", True),
    ("before", " of this donor not counted: the work began before the project's first month.", False),
    ("written_off", " not counted: written off.", False),
    ("left", " not counted: the material went to another slum.", False),
)
HOUSE_LINES = ("agreements", "material", "building", "completed")


def gaps_for(rule, notes):
    """What the records leave out of a figure: until it is settled the number is only part of the truth."""
    lines = []
    if rule in HOUSE_LINES:
        lines += [plural(notes[name], "house", "houses") + words for name, words, short in HOUSE_NOTES
                  if short and notes[name]]
    if rule in ("completed", "building") and notes["undated"]:
        lines.append(plural(notes["undated"], "toilet", "toilets")
                     + " marked completed with no completion date, so not counted here.")
    if rule == "factsheets" and notes["undated_sheet"]:
        lines.append(plural(notes["undated_sheet"], "factsheet", "factsheets")
                     + " with no visit date not counted: the toilet is not completed yet.")
    if rule in PEOPLE and notes["no_factsheet"]:
        lines.append(plural(notes["no_factsheet"], "completed home has", "completed homes have")
                     + " no family factsheet, so the people there are not counted.")
    if rule in PEOPLE and notes["no_answer", rule]:
        lines.append(plural(notes["no_answer", rule], "factsheet has", "factsheets have")
                     + " no number for this, so nobody is counted there.")
    return lines


def notes_for(rule, notes, project):
    """What else a person should know before ticking a line filled by this rule."""
    lines = []
    if rule in HOUSE_LINES:
        lines += [plural(notes[name], "house", "houses") + words for name, words, short in HOUSE_NOTES
                  if not short and notes[name]]
    if rule == "completed" and notes["early"]:
        lines.append("%s completed before %s. Check that they belong to this project." % (
            plural(notes["early"], "home was", "homes were"), donor_card.month_label(project.start_month)))
    if rule == "attended":
        lines.append(CHECK_ATTENDANCE)
    return lines


def month_lines(month, project_records):
    """{line: {"rule", "records"}}: what the records say for every line of the month that has a rule."""
    project = project_records.project
    now = project_records.count(month.month)
    before = project_records.count(month.month.replace(day=1) - datetime.timedelta(days=1)) if (
        month.month > project.start_month) else {}
    shared = shared_slums(project, month_end(month.month), project_records.owners)
    notes = Counter()
    for _, found in now.values():
        notes.update(found)
    on_card = donor_figures.fields_of(month)

    def why_not(rule, slum_id):
        if slum_id not in now:
            return NO_RECORDS
        if rule in SLUM_RULES:
            return SHARED if slum_id in shared else "" if project_records.slums[slum_id].is_synced else NO_RECORDS
        return "" if project_records.slums[slum_id].houses else NO_RECORDS

    lines = {}
    for kind, (related, column) in ROWS.items():
        name = column[:-len("_id")]
        for row in getattr(month, related).select_related(name):
            rule = getattr(row, name).rule
            if not rule:
                continue
            if "%s:%d" % (kind, row.id) not in on_card.get(donor_figures.line_of(kind, row), {}):
                continue  # of a slum that was taken off the project
            line = lines.setdefault(donor_figures.line_of(kind, row), {"rule": rule, "records": {
                "cells": {}, "before": 0, "before_cells": {}, "notes": notes_for(rule, notes, project), "by_hand": {},
                "gaps": {}}})
            key = "%s:%d" % (kind, row.id)
            places = [row.location_id] if kind == "work" else list(now)
            problem = next((why_not(rule, place) for place in places if why_not(rule, place)), "") or (
                "" if places else NO_RECORDS)
            if problem:
                line["records"]["by_hand"][key] = problem
                continue
            total = sum(now[place][0][rule] for place in places)
            if total > donor_card.NUMBER_LIMIT:
                line["records"]["by_hand"][key] = TOO_LARGE % (total, donor_card.NUMBER_LIMIT)
                continue
            line["records"]["cells"][key] = total
            gaps = gaps_for(rule, sum((now[place][1] for place in places), Counter()))
            if gaps:
                line["records"]["gaps"][key] = gaps
            till_then = sum(before[place][0][rule] for place in places if place in before)
            line["records"]["before_cells"][key] = till_then
            line["records"]["before"] += till_then
    return lines


def fillable(monthly_report, on_card):
    """The boxes the records may fill: never touched, last filled by the records or from the month before, or emptied
    again by a person. Whatever a person typed, or changed anywhere the history does not know of, is theirs.
    """
    last = donor_history.last_number_events(monthly_report)
    free = set()
    for cells in on_card.values():
        for key, value in cells.items():
            event = last.get(key)
            if (value == 0) if event is None or event.after == donor_history.EMPTIED else (
                    event.source in ("records", "earlier") and event.after == str(value)):
                free.add(key)
    return free


def fill_month(month, project_records, latest=None):
    """Reads the records for a month into its History and, unless the month is read only, onto its card.

    A finished month's card is left alone: what the records say now is stored, so the tab can show how many numbers
    have moved since. A read-only month (typed by hand before auto-fill) gets its readings and nothing else. Returns
    how many numbers on the card changed.
    """
    if not donor_figures.enabled():
        return 0
    latest = latest or last_ended_month(timezone.localdate())
    month_mode = donor_readings.mode(month) or donor_readings.first_mode(month, latest)
    if month_mode == donor_readings.FILLS and month.status != "completed":
        # Rows for slums, lines or deliverables added since; a read-only or finished month gets none.
        initialize_monthly_work_progress(month)
        initialize_beneficiary_values(month)
        initialize_deliverables(month)
    lines = month_lines(month, project_records)
    with transaction.atomic():
        fresh = SponsorProjectMonthlyReportDetails.objects.select_for_update().get(pk=month.pk)
        if donor_readings.record(fresh, lines, month_mode, timezone.now()) and fresh.status != "completed":
            # A draft's page drawn before this reading must reload before its tick counts.
            SponsorProjectMonthlyReportDetails.objects.filter(pk=fresh.pk).update(updated_at=timezone.now())
        if month_mode == donor_readings.READ_ONLY:
            return 0
        stored = {figure.line: figure for figure in fresh.figures.all()}
        finished = fresh.status == "completed"
        moved = set()
        for line, found in lines.items():
            figure = stored.get(line) or MonthlyFigure(monthly_report=fresh, line=line)
            # Beside what it said when it was ticked: the records may have moved while the month was finished.
            if figure.is_checked and not finished and donor_figures.seen_cells(figure) != found["records"]["cells"]:
                moved.add(line)
            if figure.pk is None or (figure.rule, figure.records) != (found["rule"], found["records"]):
                figure.rule, figure.records, figure.read_at = found["rule"], found["records"], timezone.now()
                figure.save()
        fresh.figures.update(read_at=timezone.now())
        fresh.figures.exclude(line__in=list(lines)).delete()
        if finished:
            return 0
        if moved:
            donor_figures.untick(fresh, moved, why="The records changed after it was checked", source="records")
        free = fillable(fresh, donor_figures.fields_of(fresh))
        values = {key: value for found in lines.values() for key, value in found["records"]["cells"].items()
                  if key in free}
        changed = donor_card.save_values(fresh, values, {}, source="records")
        # The lines the records cannot fill start from last month, as they do when a person opens the month.
        brought = donor_card.carry_forward(fresh)
        if changed or moved or brought:
            # An editor left open must reload before it saves over these.
            SponsorProjectMonthlyReportDetails.objects.filter(pk=fresh.pk).update(updated_at=timezone.now())
    return len(changed)


def last_ended_month(today):
    """The first day of the latest month that is over."""
    return (today.replace(day=1) - datetime.timedelta(days=1)).replace(day=1)


def months_to_fill(project, today):
    """Every month of the project that is over, read each night until the month after its last month ends."""
    latest = last_ended_month(today)
    if latest > project.end_month:
        return []
    return list(project.monthly_reports.filter(month__lte=latest).order_by("month"))


def fill_project(project, today=None, owners=None, slums=None, months=None):
    """Fills the months of one donor project that are due; returns {month label: numbers changed}."""
    months = months_to_fill(project, today or timezone.localdate()) if months is None else months
    if not months or not donor_figures.enabled():
        return {}
    records = ProjectRecords(project, owners, slums)
    latest = last_ended_month(today or timezone.localdate())
    return {donor_card.month_label(month.month): fill_month(month, records, latest) for month in months}
