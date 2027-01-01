"""The donor card's numbers beside a second, separate count over the raw rows.

The counter below shares no code with reports/services/autofill.py: it reads the stored records in plain Python loops, over
a few hundred random houses (fixed seed; PROBE_SEED tries another), and every figure of every slum and month must be the
same. What each rule counts, for one project and slum, up to the last day (India) of the card's month:

agreements   its houses with an agreement signed by then and not cancelled by then
material     its houses whose first phase 1 delivery was by then, on any slum's register or the tracking form
completed    its houses whose toilet was completed by then
building     material given by then, toilet not completed
factsheets   its houses with a family factsheet filled by then; one with no visit date counts with its toilet
individuals, male, female, disabled, over_60, under_5   the people on the factsheets of the houses in `completed`
activities   mobilization activities from the project's first day to then; attended: the people at them; cups: women given
             their first cup in that time. By hand when another donor works in the slum, or nothing is synced
Houses written off, or whose material left the slum, are in none of them.
A house is the project's by its household list (SBM Toilets is no donor), else by AVNI's donor when its agreement or first
material, or its completion when neither is known, falls in the project's period.
"""

import calendar
import collections
import csv
import datetime
import io
import json
import os
import random
from html.parser import HTMLParser

from django.apps import apps
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from graphs.models import HouseholdData
from invoices.models import AvniSponsorName
from mastersheet.models import ToiletConstruction
from reports.models import (
    RULE_CHOICES, BeneficiaryIndicator, Deliverable, SponsorProjectDeliverable, SponsorProjectMonthlyReportDetails,
    SponsorProjectReportDetails,
    WorkProgressParameter,
)
from reports.services import autofill, donor_figures
from reports.services.donor_card import (
    card_data, card_html, carry_forward, month_state, ready_check, save_draft, seen_mark,
)
from sponsor.models import Sponsor, SponsorProject, SponsorProjectDetails
from survey.models import Answer, Concept, Record
from survey.store import parse_moment
from verification.tests.support import NOW, Case, make_slum

D = datetime.date
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
UTC = datetime.timezone.utc
START, END = D(2026, 4, 1), D(2026, 11, 1)
WORK_RULES = ["agreements", "material", "completed", "building", "factsheets", "activities", "attended", "cups"]
PEOPLE_RULES = ["individuals", "male", "female", "disabled", "over_60", "under_5"]
FF = {"individuals": "group_im2th52/Total_family_members", "male": "group_im2th52/Number_of_Male_members",
      "female": "group_im2th52/Number_of_Female_members", "disabled": "group_im2th52/Number_of_disabled_members",
      "under_5": "group_im2th52/Number_of_Children_under_5_years_of_age"}
OLD60 = ("group_im2th52Number_of_members_over_60_years_of_age", "group_im2th52/Number_of_members_over_60_years_of_age")
TRACKING, SHEET = "Toilet Material & Construction Tracking", "Family factsheet"
MOBI, ATT = "New_Mobilization_Form", "Daily Mobilization Activity"
Q = {"agreement": "Date of agreement", "cancelled": "Date on which agreement is cancelled",
     "completed": "Date on which toilet construction is complete", "p1": "Phase 1 delivery date (latest)",
     "p2": "Phase 2 delivery date (latest)"}


def last_day(first):
    return first.replace(day=calendar.monthrange(first.year, first.month)[1])


def key_of(number):
    return str(number).strip().upper().lstrip("0") or "0"


class Data(Case):
    """Writes rows the way the sync stores them."""

    def setUp(self):
        super().setUp()
        self.boss = User.objects.create_superuser("boss", "b@example.org", "x")
        self.concepts = {}

    def ask(self, record, question, value, is_date=False, group=None):
        concept = self.concepts.get(question)
        if concept is None:
            concept, _ = Concept.objects.get_or_create(key=question.lower().replace(" ", "-")[:120], defaults={"name": question})
            self.concepts[question] = concept
        row = Answer(record=record, question=concept, value_text=str(value), position=record.answers.count())
        if is_date:
            row.value_date = parse_moment(value)
        elif isinstance(value, (int, float)):
            row.value_number = value
        row.save()

    def rec(self, slum, kind, uuid, when, subject="", subject_type="Household", encounter_type="", number="", voided=False,
            program="", cancelled=None):
        return Record.objects.create(
            provider="avni", kind=kind, external_id=uuid, subject_external_id=subject or uuid, subject_type=subject_type,
            encounter_type=encounter_type, slum=slum, city=self.city, household_number=number, record_datetime=when,
            created_at=when or NOW, last_modified_at=when or NOW, is_voided=voided, program=program, cancel_datetime=cancelled)

    def donor(self, name, avni=True):
        sponsor = Sponsor.objects.create(organization_name=name, address="Pune", user=self.boss)
        if avni:
            AvniSponsorName.objects.create(avni_name=name, sponsor=sponsor, confirmed_by=self.boss, confirmed_on=NOW)
        return sponsor

    def sponsor_project(self, sponsor, name, start=START, end=D(2027, 3, 31)):
        return SponsorProject.objects.create(name=name, project_type="1", funds_sponsored=1, status="2", created_by=self.boss,
                                             sponsor=sponsor, start_date=start, end_date=end)

    def lines(self):
        self.goal = Deliverable.objects.create(name="Homes", rule="completed")
        self.work = {rule: WorkProgressParameter.objects.create(name=rule, rule=rule) for rule in WORK_RULES}
        self.people = {rule: BeneficiaryIndicator.objects.create(name=rule, rule=rule) for rule in PEOPLE_RULES}

    def card(self, sponsor_project, slums, start=START, end=END):
        project = SponsorProjectReportDetails.objects.create(sponsor_project=sponsor_project, start_month=start, end_month=end)
        SponsorProjectDeliverable.objects.create(project_report=project, deliverable=self.goal, target_value=100)
        project.project_locations.add(*slums)
        return project


RULES = dict.fromkeys(("neighbour_challan",), True)
RULES.update(dict.fromkeys(("utc_day", "begun_agreement_first", "undated_is_building", "written_off_counts", "sbm_is_donor",
                            "no_start_date_is_no_donor", "outside_slum_counts", "late_completion_uncancels", "old_sheet_ignored",
                            "one_record_per_number"), False))


class Counter(object):
    """Reads raw rows once; counts by the rules with some beliefs switched."""

    def __init__(self, sbm_id):
        self.sbm_id = sbm_id
        self.records = list(Record.objects.filter(is_voided=False).order_by("id").values())
        self.answers = collections.defaultdict(lambda: collections.defaultdict(list))
        for record_id, name, text, number, moment in Answer.objects.order_by("record_id", "position", "id").values_list(
                "record_id", "question__name", "value_text", "value_number", "value_date"):
            self.answers[record_id][name].append((text, number, moment))
        self.toilets = list(ToiletConstruction.objects.order_by("id").values())
        self.sheets = {(row["slum_id"], key_of(row["household_number"])): row["ff_data"]
                       for row in HouseholdData.objects.order_by("id").values() if row["ff_data"] is not None}
        self.lists = list(SponsorProjectDetails.objects.values("sponsor_project_id", "sponsor_id", "slum_id", "household_code"))
        self.sponsor_projects = {row["id"]: row for row in SponsorProject.objects.values()}
        self.cards = [(p.id, p.sponsor_project_id, p.start_month, p.end_month, set(p.project_locations.values_list("id", flat=True)))
                      for p in SponsorProjectReportDetails.objects.all()]
        self.donor_names = {row.avni_name: row.sponsor_id for row in AvniSponsorName.objects.all() if row.confirmed_on}

    def india(self, moment):
        return moment.astimezone(IST).date() if moment else None

    def date(self, record, name, utc=False):
        for text, number, moment in self.answers[record["id"]].get(name, []):
            if moment:
                return moment.astimezone(UTC if utc else IST).date()
        return None

    def houses(self, slum_id, b):
        found = {}
        regs = [r for r in self.records if r["kind"] == "subject" and r["slum_id"] == slum_id and r["subject_type"] == "Household"]
        track = collections.defaultdict(list)
        for r in self.records:
            if r["kind"] == "program_encounter" and r["encounter_type"] == TRACKING:
                track[r["subject_external_id"]].append(r)
        table = collections.defaultdict(list)
        for row in self.toilets:
            if row["slum_id"] == slum_id:
                table[key_of(row["household_number"])].append(row)
        first = {}
        for r in self.records:
            if r["kind"] == "subject" and r["subject_type"] == "Material Delivery Register" and (
                    b["neighbour_challan"] or r["slum_id"] == slum_id):
                if self.answers[r["id"]]["Material phase"][0][0] == "Phase 1":
                    day = self.date(r, "Delivery date")
                    for text, _, _ in self.answers[r["id"]]["Households served"]:
                        first[text] = min(day, first.get(text, day))
        for reg in regs:
            key = key_of(reg["household_number"])
            forms = [r for r in track[reg["external_id"]] if r["cancel_datetime"] is None]
            newest = max(forms, key=lambda r: (r["record_datetime"], r["id"])) if forms else None
            old = table[key][0] if table[key] else {}
            facts = {name: self.date(newest, question) if newest else None for name, question in Q.items()}
            facts["agreement"] = facts["agreement"] or old.get("agreement_date")
            facts["completed"] = facts["completed"] or old.get("completion_date")
            p1 = facts["p1"] or old.get("phase_one_material_date")
            days = [d for d in (p1, first.get(reg["external_id"])) if d]
            facts["p1"] = min(days) if days else None
            facts["flag"] = bool(old.get("agreement_cancelled"))
            facts["status"] = old.get("status")
            named = self.answers[newest["id"]].get("Select Sponsor Details") if newest else None
            facts["donor"] = self.donor_names.get(named[0][0]) if named else None
            shifted = self.answers[newest["id"]].get("Is the material is shifted ?") if newest else None
            facts["outside"] = bool(shifted) and shifted[0][0] == "Yes, Outside the Slum"
            if key in found and not b["one_record_per_number"]:
                was = found[key]    # one house registered twice: the earliest known date of each step
                for name in ("agreement", "p1", "completed"):
                    both = [d for d in (was[name], facts[name]) if d]
                    facts[name] = min(both) if both else None
                facts["donor"] = facts["donor"] or was["donor"]
                facts["cancelled"] = facts["cancelled"] and was["cancelled"]
            found[key] = facts
        for key, rows in table.items():
            if key not in found and rows:
                old = rows[0]
                found[key] = {"agreement": old["agreement_date"], "completed": old["completion_date"], "cancelled": None,
                              "p1": old["phase_one_material_date"], "flag": bool(old["agreement_cancelled"]), "status": old["status"],
                              "donor": None, "outside": False}
        return found

    def mine(self, card, slum_id, houses, b):
        project_id = card.sponsor_project_id
        listed = collections.defaultdict(set)
        others = set()
        for row in self.lists:
            if row["slum_id"] != slum_id or (row["sponsor_id"] == self.sbm_id and not b["sbm_is_donor"]):
                continue
            codes = row["household_code"]
            for code in (json.loads(codes) if isinstance(codes, str) else codes or []):
                listed[key_of(code)].add(row["sponsor_project_id"])
            if row["sponsor_id"] == card.sponsor_project.sponsor_id and row["sponsor_project_id"] != project_id:
                others.add(row["sponsor_project_id"])
        own = {key for key, projects in listed.items() if projects == {project_id}}
        first, last = card.start_month, last_day(card.end_month)
        for key, house in houses.items():
            if listed.get(key) or house["donor"] != card.sponsor_project.sponsor_id or house["donor"] is None or others:
                continue
            days = [d for d in (house["agreement"], house["p1"]) if d] or [d for d in (house["completed"],) if d]
            if b["begun_agreement_first"]:
                days = days[:1]
            if any(first <= d <= last for d in days):
                own.add(key)
        return own

    def shared(self, card, slum_id, end, b):
        for pk, sponsor_project_id, start, finish, slums in self.cards:
            if sponsor_project_id != card.sponsor_project_id and slum_id in slums and start <= end and finish >= card.start_month:
                return True
        for row in self.lists:
            if row["slum_id"] != slum_id or row["sponsor_project_id"] == card.sponsor_project_id:
                continue
            if row["sponsor_id"] == self.sbm_id and not b["sbm_is_donor"]:
                continue
            other = self.sponsor_projects[row["sponsor_project_id"]]
            if other["start_date"] is None:
                if not b["no_start_date_is_no_donor"]:
                    return True
                continue
            if other["start_date"] <= end and (other["end_date"] is None or other["end_date"] >= card.start_month):
                return True
        return False

    def number(self, value):
        try:
            return max(0, int(float(str(value).strip())))
        except (TypeError, ValueError, OverflowError):
            return 0

    def count(self, card, slum_id, month, b, cache):
        end, start = last_day(month), card.start_month
        spot = (slum_id, tuple(sorted(b.items())))
        if spot not in cache:
            cache[spot] = self.houses(slum_id, b)
        houses = cache[spot]
        total = collections.Counter()
        dated = collections.defaultdict(list)
        numbers = {r["external_id"]: r["household_number"] for r in self.records if r["kind"] == "subject"}
        for r in self.records:
            if r["encounter_type"] == SHEET and r["slum_id"] == slum_id and r["cancel_datetime"] is None and r["record_datetime"]:
                dated[key_of(r["household_number"] or numbers.get(r["subject_external_id"], ""))].append(self.india(r["record_datetime"]))
        for key in self.mine(card, slum_id, houses, b):
            house = houses.get(key)
            if house is None:
                continue
            done = house["completed"] is not None and house["completed"] <= end
            gone = (house["cancelled"] is not None and house["cancelled"] <= end) or (house["flag"] and house["cancelled"] is None)
            if gone and not (done or (b["late_completion_uncancels"] and house["completed"])):
                continue
            if house["status"] == "7" and not b["written_off_counts"]:
                continue
            if house["outside"] and not b["outside_slum_counts"]:
                continue
            given = house["p1"] is not None and house["p1"] <= end
            finished_undated = house["status"] == "6" and house["completed"] is None
            total["agreements"] += house["agreement"] is not None and house["agreement"] <= end
            total["material"] += given
            total["completed"] += done
            total["building"] += given and not done and not (finished_undated and not b["undated_is_building"])
            sheet = self.sheets.get((slum_id, key))
            total["factsheets"] += any(d <= end for d in dated[key]) or (
                not dated[key] and sheet is not None and done and not b["old_sheet_ignored"])
            if done and isinstance(sheet, dict):
                for rule, name in FF.items():
                    total[rule] += self.number(sheet.get(name))
                total["over_60"] += max(self.number(sheet.get(name)) for name in OLD60)
        if self.shared(card, slum_id, end, b):
            total["activities"] = total["attended"] = total["cups"] = "by hand"
            return total
        members = {}
        for r in self.records:
            if r["slum_id"] != slum_id or r["cancel_datetime"] is not None:
                continue
            if r["subject_type"] == MOBI:
                day = self.date(r, "Date of Survey", b["utc_day"]) or self.india(r["record_datetime"])
                total["activities"] += day is not None and start <= day <= end
            elif r["encounter_type"] == ATT:
                day = self.date(r, "Date of the activity conducted", b["utc_day"]) or self.india(r["record_datetime"])
                if day and start <= day <= end:
                    for who in ("Men", "Women", "Other gender members", "Girls", "Boys"):
                        for text, number, _ in self.answers[r["id"]].get("Number of %s present" % who, [])[:1]:
                            total["attended"] += self.number(number if number is not None else text)
            elif r["kind"] == "enrolment" and r["program"] == "Menstrual hygiene":
                day = self.date(r, "Date of menstrual cup giving", b["utc_day"])
                if day:
                    who = r["subject_external_id"]
                    members[who] = min(day, members.get(who, day))
        total["cups"] = sum(start <= day <= end for day in members.values())
        return total


@override_settings(DONOR_CARD_AUTOFILL=True)
class RecountTests(Data):
    SEED = int(os.environ.get("PROBE_SEED", 20261222))

    def some_day(self, rng):
        month = rng.randrange(1, 14)     # Jan 2026 to Jan 2027: before the start and after the last month
        first = D(2026 + (month - 1) // 12, (month - 1) % 12 + 1, 1)
        return rng.choice([first, last_day(first), first + datetime.timedelta(days=rng.randrange(27))])

    def written(self, rng, day):
        """The day as AVNI sends it: the app's India midnight in UTC, a bare day, or an instant near India midnight."""
        midnight = datetime.datetime(day.year, day.month, day.day, tzinfo=IST)
        return rng.choice([midnight.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z"), day.isoformat(),
                           (midnight + datetime.timedelta(minutes=1)).isoformat(),
                           (midnight + datetime.timedelta(hours=23, minutes=55)).isoformat()])

    def build(self):
        rng = random.Random(self.SEED)
        self.lines()
        slums = [self.slum] + [make_slum(self.city, name, code) for name, code in (
            ("Shastri Nagar", "SN1"), ("Gholai Nagar", "GN1"), ("Ambedkar Nagar", "AN1"))]
        donors = [self.donor(name) for name in ("Azim", "Bank", "HDFC")]
        self.sbm = self.donor("SBM Toilets", avni=False)
        plans = [self.sponsor_project(donors[0], "Azim 2026"), self.sponsor_project(donors[1], "Bank 2026", D(2026, 7, 1)),
                 self.sponsor_project(donors[2], "HDFC 2026"), self.sponsor_project(donors[2], "HDFC extra", None, None)]
        sbm = self.sponsor_project(self.sbm, "SBM", D(2018, 1, 1), None)
        self.cards = [self.card(plans[0], [slums[0], slums[1]]), self.card(plans[1], [slums[1]], D(2026, 7, 1)),
                      self.card(plans[2], [slums[2], slums[3], slums[0]] )]
        lists = collections.defaultdict(list)
        self.made = 0
        for s, slum in enumerate(slums):
            allowed = {0: [0, 2], 1: [0, 1], 2: [2], 3: [2]}[s]
            for n in range(1, 111):
                self.house(rng, slum, s, n, allowed, plans, donors, sbm, lists)
            for n in range(40):
                self.slum_work(rng, slum, s, n)
        lists[(3, 3)].append("999")   # HDFC extra: a second project of the donor, no start date, in slum 3
        for (slum_index, plan), codes in lists.items():
            project = (plans + [sbm])[plan]
            SponsorProjectDetails.objects.create(sponsor=project.sponsor, sponsor_project=project, slum=slums[slum_index],
                                                 household_code=codes)

    def house(self, rng, slum, s, n, allowed, plans, donors, sbm, lists):
        uuid = "hh-%d-%d" % (s, n)
        plain = str(n) + (rng.choice("aB") if rng.random() < .1 else "")
        typed = rng.choice([plain, plain, plain.zfill(4), plain + " ", " " + plain])
        old_only = rng.random() < .07
        voided = rng.random() < .04
        sheet = None
        if rng.random() < .6:
            sheet = {FF[rule]: rng.choice([str(rng.randrange(0, 9)), rng.randrange(0, 9), "", "five", "3.0", None]) for rule in FF}
            sheet[rng.choice(OLD60)] = rng.choice(["1", 2, "", "two"])
        HouseholdData.objects.create(household_number=typed[:6], slum=slum, city=self.city, submission_date=NOW,
                                     rhs_data={"x": 1}, ff_data=sheet)
        chosen = rng.choice(allowed)
        spelt = rng.choice([plain, plain.zfill(4), int(plain) if plain.isdigit() else plain.upper()])
        way = rng.random()
        if way < .45:
            lists[(s, chosen)].append(spelt)
        if way < .06:
            lists[(s, rng.choice(allowed))].append(spelt)
        if rng.random() < .08 and s < 2:
            lists[(s, 4)].append(plain)          # also on the SBM Toilets pseudo funder's list, which the admin allows
        named = None
        if way > .4:
            named = rng.choice([donors[chosen].organization_name, donors[chosen].organization_name, "Not mapped", None])
        elif way > .33:
            named = rng.choice(["Azim", "Bank", "HDFC"])    # conflicts with the list
        days = sorted(self.some_day(rng) for _ in range(3))
        facts = {"agreement": days[0], "p1": days[1], "completed": days[2]}
        if rng.random() < .4:
            facts.pop("completed")
        if rng.random() < .2:
            facts.pop("p1")
        if rng.random() < .15:
            facts.pop("agreement")
        if rng.random() < .12:
            facts["cancelled"] = self.some_day(rng)
        self.made += 1
        extra = {}
        if old_only:
            row = ToiletConstruction.objects.create(
                slum=slum, household_number=typed.strip()[:5], agreement_date=facts.get("agreement"),
                phase_one_material_date=facts.get("p1"), completion_date=facts.get("completed"),
                agreement_cancelled="cancelled" in facts)
        else:
            self.rec(slum, "subject", uuid, NOW, number=typed)
            if rng.random() < .05:      # the same house registered twice under another spelling
                twin = plain.zfill(5)
                if twin != typed:
                    self.rec(slum, "subject", uuid + "-twin", NOW, number=twin)
            entries = rng.choice([1, 1, 2])
            for e in range(entries):
                form = self.rec(slum, "program_encounter", "%s-t%d" % (uuid, e), NOW + datetime.timedelta(days=e), subject=uuid,
                                encounter_type=TRACKING, voided=voided and e == entries - 1)
                for name, day in facts.items():
                    if e or entries == 1 or rng.random() < .5:
                        self.ask(form, Q[name], self.written(rng, day), True)
                if named:
                    self.ask(form, "Select Sponsor Details", named)
                if rng.random() < .04:
                    self.ask(form, "Is the material is shifted ?", "Yes, Outside the Slum")
            if rng.random() < .5:
                row = ToiletConstruction.objects.create(
                    slum=slum, household_number=typed.strip()[:5], agreement_date=facts.get("agreement"),
                    phase_one_material_date=facts.get("p1"), completion_date=facts.get("completed"),
                    agreement_cancelled="cancelled" in facts)
                roll = rng.random()
                if roll < .1:
                    extra = {"status": "7", "written_off_uuid": "entry"}      # only an AVNI entry can write a house off
                elif roll < .25 and "completed" not in facts:
                    extra = {"status": "6"}
                ToiletConstruction.objects.filter(pk=row.pk).update(**extra) if extra else None
            if facts.get("p1") and rng.random() < .4:
                where = slum if rng.random() < .7 else self.slum
                early = facts["p1"] - datetime.timedelta(days=rng.choice([0, 1, 30]))
                ch = self.rec(where, "subject", "ch-" + uuid, NOW, subject_type="Material Delivery Register")
                self.ask(ch, "Delivery date", self.written(rng, early), True)
                self.ask(ch, "Material phase", rng.choice(["Phase 1", "Phase 1", "Phase 2"]))
                self.ask(ch, "Households served", uuid)
        if sheet is not None and rng.random() < .85:
            for e in range(rng.choice([1, 1, 2])):
                day = self.some_day(rng)
                when = datetime.datetime(day.year, day.month, day.day, tzinfo=IST) + datetime.timedelta(
                    minutes=rng.choice([1, 600, 1439]))
                self.rec(slum, "program_encounter", "ff-%s-%d" % (uuid, e), when, subject=uuid, encounter_type=SHEET, number=typed,
                         voided=rng.random() < .05, cancelled=when if rng.random() < .05 else None)

    def slum_work(self, rng, slum, s, n):
        day, void = self.some_day(rng), rng.random() < .05
        when = rng.choice([NOW, datetime.datetime(day.year, day.month, day.day, tzinfo=IST)])
        entry = self.rec(slum, "subject", "mob-%d-%d" % (s, n), when, subject_type=MOBI, voided=void)
        self.ask(entry, "Date of Survey", self.written(rng, day), True)
        entry = self.rec(slum, "encounter", "att-%d-%d" % (s, n), when, subject="hh-%d-%d" % (s, n), encounter_type=ATT, voided=void)
        self.ask(entry, "Date of the activity conducted", self.written(rng, day), True)
        for who in ("Men", "Women", "Other gender members", "Girls", "Boys"):
            if rng.random() < .8:
                self.ask(entry, "Number of %s present" % who, rng.choice([rng.randrange(0, 12), str(rng.randrange(0, 12)), "many"]))
        entry = self.rec(slum, "enrolment", "enr-%d-%d" % (s, n), NOW, subject="mem-%d-%d" % (s, n % 35), subject_type="Family Member",
                         number="1", program="Menstrual hygiene", voided=void)
        if rng.random() < .8:
            self.ask(entry, "Date of menstrual cup giving", self.written(rng, day), True)

    def test_every_figure_is_the_second_counts_figure(self):
        self.build()
        mine, cache, compared, wrong = Counter(self.sbm.id), {}, 0, []
        for project in self.cards:
            records = autofill.ProjectRecords(project)
            for step in range(8):
                month = D(2026, 4 + step, 1)
                if month < project.start_month:
                    continue
                shared = autofill.shared_slums(project, last_day(month), records.owners)
                for slum_id, (got, _) in records.count(month).items():
                    second = mine.count(project, slum_id, month, RULES, cache)
                    for rule, _ in RULE_CHOICES:
                        compared += 1
                        figure = "by hand" if rule in autofill.SLUM_RULES and slum_id in shared else got[rule]
                        if figure != second[rule]:
                            wrong.append((str(project), slum_id, month, rule, figure, second[rule]))
        self.assertGreater(compared, 500)
        self.assertEqual(wrong, [])


class Table(HTMLParser):
    """Every row of the drawn work table, and every data-field number, as text."""

    def __init__(self, html):
        super().__init__()
        self.rows, self.fields, self.cell, self.field = [], {}, None, None
        self.percents, self.in_percent = [], False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th"):
            self.cell = ""
        self.field = attrs.get("data-field", self.field if tag == "br" else None)
        self.in_percent = attrs.get("class") == "progress-text"

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.rows[-1].append(self.cell.strip())
            self.cell = None
        self.field, self.in_percent = None, False

    def handle_data(self, data):
        if self.cell is not None:
            self.cell += data
        if self.field:
            self.fields[self.field] = data.strip()
        if self.in_percent:
            self.percents.append(data.strip())


@override_settings(DONOR_CARD_AUTOFILL=True)
class CountingRuleTests(Data):
    """One test for each rule that was once counted wrong."""

    def setUp(self):
        super().setUp()
        self.lines()
        self.hand = WorkProgressParameter.objects.create(name="No rule")
        self.azim = self.donor("Azim")
        self.plan = self.sponsor_project(self.azim, "Azim 2026")
        self.other = make_slum(self.city, "Shastri Nagar", "SN1")
        self.project = self.card(self.plan, [self.slum])
        self.listed = SponsorProjectDetails.objects.create(sponsor=self.azim, sponsor_project=self.plan, slum=self.slum,
                                                           household_code=[])

    def month(self, number, project=None):
        return (project or self.project).monthly_reports.get(month=D(2026, number, 1))

    def home(self, number, listed=True, donor=None, sheet=None, slum=None, **facts):
        slum = slum or self.slum
        uuid = "h-%d-%s" % (slum.id, number)
        HouseholdData.objects.create(household_number=number, slum=slum, city=self.city, submission_date=NOW, rhs_data={"x": 1},
                                     ff_data=sheet)
        self.rec(slum, "subject", uuid, NOW, number=number)
        form = self.rec(slum, "program_encounter", uuid + "-t", NOW, subject=uuid, encounter_type=TRACKING)
        for name, day in facts.items():
            self.ask(form, Q[name], day.isoformat(), True)
        if donor:
            self.ask(form, "Select Sponsor Details", donor)
        if listed:
            row = SponsorProjectDetails.objects.get_or_create(sponsor=self.azim, sponsor_project=self.plan, slum=slum,
                                                              defaults={"household_code": []})[0]
            row.household_code = row.household_code + [number]
            row.save()
        return form

    def said(self, rule, number=11, project=None):
        project = project or self.project
        lines = autofill.month_lines(self.month(number, project), autofill.ProjectRecords(project))
        records = lines["work:%d" % self.work[rule].id]["records"]
        return sum(records["cells"].values()) if records["cells"] else "by hand", records["notes"] + sum(records["gaps"].values(), [])

    def mobilization(self, uuid, day, slum=None):
        entry = self.rec(slum or self.slum, "subject", uuid, NOW, subject_type=MOBI)
        self.ask(entry, "Date of Survey", day.isoformat(), True)

    def fill(self, *numbers, project=None):
        project = SponsorProjectReportDetails.objects.get(pk=(project or self.project).pk)
        return autofill.fill_project(project, months=[self.month(n, project) for n in numbers])

    def typed(self, month, rule, value, user=None):
        month = SponsorProjectMonthlyReportDetails.objects.get(pk=month.pk)
        row = month.work_progress.filter(parameter=self.work[rule]).first()
        return save_draft(month, {"values": {"work:%d" % row.id: value}}, seen_mark(month), user or self.boss)

    def on_card(self, rule, number=11):
        return self.month(number).work_progress.filter(parameter=self.work[rule]).first().value

    # -- counting ------------------------------------------------------------------------------------

    def test_activity_on_the_first_day_of_a_month_is_counted_in_that_month(self):
        self.home("1")
        self.mobilization("a", D(2026, 4, 1))      # the project's first day
        self.mobilization("b", D(2026, 11, 1))
        self.assertEqual([self.said("activities", n)[0] for n in (4, 10, 11)], [1, 1, 2])

    def test_cup_and_attendance_on_the_first_day(self):
        self.home("1")
        entry = self.rec(self.slum, "enrolment", "e1", NOW, subject="m1", subject_type="Family Member", number="1",
                         program="Menstrual hygiene")
        self.ask(entry, "Date of menstrual cup giving", "2026-11-01", True)
        entry = self.rec(self.slum, "encounter", "e2", NOW, subject="x", encounter_type=ATT)
        self.ask(entry, "Date of the activity conducted", "2026-11-01", True)
        self.ask(entry, "Number of Men present", 7)
        self.assertEqual([(self.said("cups", n)[0], self.said("attended", n)[0]) for n in (10, 11)], [(0, 0), (1, 7)])

    def test_sbm_list_is_not_a_second_donor(self):
        self.home("1", completed=D(2026, 10, 5))
        self.mobilization("a", D(2026, 10, 5))
        sbm = self.donor("SBM Toilets", avni=False)
        SponsorProjectDetails.objects.create(sponsor=sbm, sponsor_project=self.sponsor_project(sbm, "SBM", D(2018, 1, 1), None),
                                             slum=self.slum, household_code=["1"])
        self.assertEqual((self.said("completed")[0], self.said("activities")[0]), (1, 1))

    def test_phase_one_in_the_project_after_an_earlier_agreement(self):
        self.home("1", listed=False, donor="Azim", agreement=D(2026, 3, 28), p1=D(2026, 4, 5), completed=D(2026, 5, 5))
        number, notes = self.said("completed")
        self.assertTrue(number == 1 or notes, "not counted and not mentioned: %s %s" % (number, notes))

    def test_listed_elsewhere_but_ours_in_avni_is_mentioned(self):
        self.home("1", listed=False, donor="Azim", completed=D(2026, 5, 5), agreement=D(2026, 4, 5))
        bank = self.donor("Bank")
        SponsorProjectDetails.objects.create(sponsor=bank, sponsor_project=self.sponsor_project(bank, "Bank"), slum=self.slum,
                                             household_code=["1"])
        self.assertTrue(self.said("completed")[1])

    def test_completion_only_house_of_ours_is_counted_or_mentioned(self):
        self.home("1", listed=False, donor="Azim", completed=D(2026, 5, 5))
        number, notes = self.said("completed")
        self.assertTrue(number == 1 or notes)

    def test_no_donor_note_speaks_of_the_cards_month(self):
        self.home("1", listed=False, agreement=D(2026, 11, 5))
        self.assertEqual(self.said("agreements", 4)[1], [])

    def test_a_challan_of_the_next_slums_register_counts(self):
        self.home("1", agreement=D(2026, 5, 1), p1=D(2026, 10, 9))
        entry = self.rec(self.other, "subject", "ch", NOW, subject_type="Material Delivery Register")
        self.ask(entry, "Delivery date", "2026-06-01", True)
        self.ask(entry, "Material phase", "Phase 1")
        self.ask(entry, "Households served", "h-%d-1" % self.slum.id)
        self.assertEqual(self.said("material", 6)[0], 1)

    def status(self, number, status, **facts):
        row = ToiletConstruction.objects.create(slum=self.slum, household_number=number, status=status, **facts)
        ToiletConstruction.objects.filter(pk=row.pk).update(status=status)

    def test_a_completed_toilet_without_a_date_is_not_under_construction(self):
        self.home("1", p1=D(2026, 6, 1))
        self.status("1", "6")
        self.assertEqual(self.said("building")[0], 0)

    def test_a_written_off_house_is_not_under_construction(self):
        self.home("1", agreement=D(2026, 5, 1), p1=D(2026, 6, 1))
        self.status("1", "7")
        self.assertEqual(self.said("building")[0], 0)

    def test_material_that_left_the_slum(self):
        form = self.home("1", agreement=D(2026, 5, 1), p1=D(2026, 6, 1))
        self.ask(form, "Is the material is shifted ?", "Yes, Outside the Slum")
        self.assertEqual((self.said("material")[0], self.said("building")[0]), (0, 0))

    def test_another_donor_without_a_start_date_shares_the_slum(self):
        self.home("1")
        self.mobilization("a", D(2026, 10, 5))
        bank = self.donor("Bank")
        SponsorProjectDetails.objects.create(sponsor=bank, slum=self.slum, household_code=["9"],
                                             sponsor_project=self.sponsor_project(bank, "Bank", None, None))
        self.assertEqual(self.said("activities")[0], "by hand")

    def persons(self, rule, number=11):
        lines = autofill.month_lines(self.month(number), autofill.ProjectRecords(self.project))
        records = lines["beneficiary:%d" % self.people_of(rule)]["records"]
        return sum(records["cells"].values()), records["notes"] + sum(records["gaps"].values(), [])

    def people_of(self, rule):
        return BeneficiaryIndicator.objects.get(rule=rule).id

    def test_a_factsheet_whose_answer_is_blank_or_text_is_mentioned(self):
        self.home("1", completed=D(2026, 10, 5), sheet={FF["individuals"]: ""})
        self.home("2", completed=D(2026, 10, 5), sheet={FF["individuals"]: "five"})
        number, notes = self.persons("individuals")
        self.assertTrue(notes, "0 people from 2 homes, no note")

    def test_a_factsheet_without_a_dated_visit_is_counted_or_mentioned(self):
        self.home("1", completed=D(2026, 10, 5), sheet={FF["individuals"]: "5"})
        self.assertEqual(self.persons("individuals")[0], 5)
        number, notes = self.said("factsheets")
        self.assertTrue(number == 1 or notes, "5 people are counted from a factsheet, factsheets says 0, no note")

    def test_a_slum_with_no_synced_forms_has_no_silent_zero_activities(self):
        self.assertEqual(self.said("agreements")[0], "by hand")
        self.assertEqual(self.said("activities")[0], "by hand")

    # -- filling, carrying over, checking ------------------------------------------------------------

    def test_lines_without_a_rule_still_start_from_last_month_after_the_job(self):
        self.home("1", agreement=D(2026, 5, 1))
        october, november = self.month(10), self.month(11)
        october.work_progress.filter(parameter=self.hand).update(value=50)
        self.fill(10, 11)
        brought = carry_forward(november, self.boss)
        self.assertEqual((november.work_progress.get(parameter=self.hand).value), 50, "brought=%r" % brought)

    def shared_month(self):
        self.home("1", agreement=D(2026, 5, 1))
        bank = self.donor("Bank")
        self.card(self.sponsor_project(bank, "Bank"), [self.slum])
        self.month(10).work_progress.filter(parameter=self.work["activities"]).update(value=12)
        self.fill(11)

    def test_a_line_the_records_cannot_fill_is_not_ticked_at_zero(self):
        self.shared_month()
        november = self.month(11)
        carry_forward(november, self.boss)
        self.assertEqual(self.on_card("activities"), 12)   # October's total, brought forward
        row = [r for r in donor_figures.check_rows(november, card_data(november)) if r["name"] == "activities"][0]
        self.assertTrue(row["to_decide"] and not row["by_hand"][0]["typed"], row)

    def test_a_line_that_becomes_shared_after_filling_does_not_keep_the_old_count_unmarked(self):
        self.home("1", agreement=D(2026, 5, 1))
        self.mobilization("a", D(2026, 10, 5))
        self.fill(11)
        self.assertEqual(self.on_card("activities"), 1)
        self.card(self.sponsor_project(self.donor("Bank"), "Bank"), [self.slum])
        self.fill(11)
        card = card_data(self.month(11))
        row = [r for r in donor_figures.check_rows(self.month(11), card) if r["name"] == "activities"][0]
        self.assertTrue(row["to_decide"] and not row["by_hand"][0]["typed"], row)

    def test_a_correction_in_one_month_is_not_lost_unseen_in_the_next(self):
        for n in range(1, 4):
            self.home(str(n), agreement=D(2026, 5, 1))
        self.fill(10)
        self.typed(self.month(10), "agreements", 44)
        self.fill(10, 11)
        self.assertEqual((self.on_card("agreements", 10)), 44)
        rows = donor_figures.check_rows(self.month(11), card_data(self.month(11)))
        row = [r for r in rows if r["name"] == "agreements"][0]
        self.assertTrue(row["card"] >= 44 or "44" in json.dumps(row), "October's card says 44; November: %s" % row)

    def test_a_corrected_slum_number_reaches_the_achieved_total(self):
        self.home("1", completed=D(2026, 10, 5))
        self.fill(11)
        self.typed(self.month(11), "completed", 7)
        self.fill(11)
        november = self.month(11)
        card = card_data(november)
        for line, name in donor_figures.shown_lines(card):
            figure = november.figures.filter(line=line).first()
            if figure:
                donor_figures.tick(november, line, name, self.boss, "one reason")
        work = [r for r in card["work"]["rows"] if r["name"] == "completed"][0]["cells"][0]["value"]
        told = [p["message"] for p in ready_check(november) if "omplete" in p["message"] or "Homes" in p["message"]]
        self.assertTrue(work == card["deliverables"][0]["value"] or [m for m in told if "icon" not in m],
                        "Toilets completed %s, achieved %s, nothing said: %s" % (work, card["deliverables"][0]["value"], told))

    def test_a_number_changed_in_the_admin_takes_the_tick_off(self):
        self.home("1", agreement=D(2026, 5, 1))
        self.fill(11)
        november = self.month(11)
        line = "work:%d" % self.work["agreements"].id
        donor_figures.tick(november, line, "agreements", self.boss)
        row = november.work_progress.get(parameter=self.work["agreements"])
        self.client.force_login(self.boss)
        url = reverse("admin:reports_sponsorprojectmonthlyworkprogress_change", args=[row.id])
        body = {"monthly_report": november.id, "location": self.slum.id, "parameter": row.parameter_id, "value": 99}
        self.assertEqual(self.client.post(url, body).status_code, 302)
        self.assertEqual(self.on_card("agreements"), 99)
        self.assertFalse(november.figures.get(line=line).is_checked, "99 on the card, still ticked as 1")

    # -- things that should hold ---------------------------------------------------------------------

    def test_ok_typed_ticked_finished(self):
        self.home("1", agreement=D(2026, 5, 1), completed=D(2026, 9, 1))
        self.fill(11)
        self.typed(self.month(11), "agreements", 44)
        self.typed(self.month(11), "completed", 0)
        self.home("2", agreement=D(2026, 5, 1), completed=D(2026, 9, 1))
        self.fill(11)
        self.fill(11)
        self.assertEqual((self.on_card("agreements"), self.on_card("completed")), (44, 0))
        november = self.month(11)
        line = "work:%d" % self.work["agreements"].id
        with self.assertRaises(donor_figures.NotChecked):
            donor_figures.tick(november, line, "agreements", self.boss)
        donor_figures.tick(november, line, "agreements", self.boss, "why")
        self.home("3", agreement=D(2026, 5, 1))
        self.fill(11)
        self.assertFalse(november.figures.get(line=line).is_checked)
        self.assertEqual(self.on_card("agreements"), 44)
        for each, name in donor_figures.shown_lines(card_data(november)):
            if november.figures.filter(line=each).exists():
                donor_figures.tick(november, each, name, self.boss, "why")
        SponsorProjectMonthlyReportDetails.objects.filter(pk=november.pk).update(status="completed")
        november.refresh_from_db()
        november.versions.create(number=1, snapshot=json.loads(json.dumps(card_data(november))), created_by=self.boss)
        was, seen = json.dumps(card_data(november)), seen_mark(november)
        self.home("4", agreement=D(2026, 5, 1), completed=D(2026, 9, 1))
        self.fill(11)
        november = self.month(11)
        self.assertEqual((json.dumps(card_data(november)), seen_mark(november), november.status), (was, seen, "completed"))
        self.assertIn("changed since", month_state(november)[1])

    def test_ok_drawn_card_adds_up(self):
        """4 slums, 7 rows, every number in the drawn HTML against my own counter; the percentages and the Total row."""
        slums = [self.slum, self.other, make_slum(self.city, "Gholai Nagar", "GN1"), make_slum(self.city, "Ambedkar Nagar", "AN1")]
        self.project.project_locations.set(slums)
        rng = random.Random(5)
        for slum in slums:
            for n in range(1, 26):
                days = sorted(D(2026, 1, 1) + datetime.timedelta(days=rng.randrange(330)) for _ in range(3))
                self.home(str(n), slum=slum, agreement=days[0], p1=days[1], **({"completed": days[2]} if n % 3 else {}),
                          sheet={FF[rule]: str(rng.randrange(9)) for rule in FF})
        mine, last, differences = Counter(None), {}, []
        for number in range(4, 12):
            self.fill(number)
            month = self.month(number)
            card = card_data(month)
            drawn = Table(card_html(card))
            right = {slum.id: mine.count(self.project, slum.id, month.month, RULES, {}) for slum in slums}
            total = [r for r in drawn.rows if r and r[0] == "Total"][0]
            for i, row in enumerate(card["work"]["rows"], start=1):
                rule = row["name"]
                shown = [int(r[i]) for r in drawn.rows if r and r[0] in [s.name for s in slums]]
                if rule in ("factsheets", "No rule"):
                    continue
                expected = [right[s.id][rule] for s in sorted(slums, key=lambda s: s.id)]
                if shown != expected or int(total[i]) != sum(expected):
                    differences.append((number, rule, shown, expected, total[i]))
                if rule != "building" and sum(shown) < last.get(rule, 0):
                    differences.append((number, rule, "falls"))
                last[rule] = sum(shown)
            done = sum(right[s.id]["completed"] for s in slums)
            goal = card["deliverables"][0]
            if drawn.fields["deliverable:%d" % goal["id"]] != str(done) or drawn.percents != ["%d%%" % round(done)]:
                differences.append((number, "goal", goal["value"], done, drawn.percents))
            for item in card["beneficiaries"]:
                if int(drawn.fields["beneficiary:%d" % item["id"]]) != sum(right[s.id][item["name"]] for s in slums):
                    differences.append((number, item["name"], item["value"]))
        self.assertGreater(last["completed"], 40)
        self.assertEqual(differences, [])

    def test_percent_never_says_100_before_the_target(self):
        from reports.services.donor_card import percent_of
        self.assertEqual([percent_of(299, 300), percent_of(300, 300), percent_of(0, 300)], [99, 100, 0])

    def everything(self):
        return {model._meta.label: list(model.objects.order_by("pk").values_list()) for model in apps.get_models()
                if model._meta.managed and model._meta.app_label in (
                    "reports", "sponsor", "survey", "mastersheet", "graphs", "invoices", "notification", "admin", "verification")}

    def test_ok_compare_prints_the_records_and_writes_nothing(self):
        self.project.project_locations.add(self.other)
        for n in range(1, 4):
            self.home(str(n), agreement=D(2026, 5, 1))
        self.home("9", agreement=D(2026, 11, 3))
        self.home("5", slum=self.other, agreement=D(2026, 11, 3))
        november = self.month(11)
        november.work_progress.filter(parameter=self.work["agreements"], location=self.slum).update(value=1)
        before = self.everything()
        out, notes = io.StringIO(), io.StringIO()
        with override_settings(DONOR_CARD_AUTOFILL=False):
            call_command("donor_card_compare", stdout=out, stderr=notes)
        self.assertEqual(before, self.everything())
        rows = [r for r in csv.DictReader(io.StringIO(out.getvalue())) if r["Line"] == "agreements"]
        found = {r["Slum"]: (r["Typed"], r["Records, total so far"], r["Records, this month only"], r["Typed matches"]) for r in rows}
        self.assertEqual({name: values[:2] for name, values in found.items()}, {self.slum.name: ("1", "4"), "Shastri Nagar": ("0", "1")})
        self.assertEqual(found[self.slum.name][2:], ("1", "this month only"), found)
