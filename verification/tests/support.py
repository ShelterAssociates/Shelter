"""Fixtures: a city, a slum, the seeded levels and helpers that write records the way the sync stores them."""

import datetime

from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase
from django.utils import timezone

from avni.tests.support import make_city, make_slum  # noqa: F401 (make_slum re-exported for tests)
from graphs.models import HouseholdData
from mastersheet.models import ToiletConstruction
from sponsor.models import Sponsor, SponsorProject
from survey.models import Answer, Concept, Record
from verification.management.commands.seed_verification import seed
from verification.models import Item
from verification.services import facts, refresh

DAY = datetime.date
NOW = timezone.make_aware(datetime.datetime(2026, 12, 18, 10, 0))


def moment(day):
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))


class Case(TestCase):
    def setUp(self):
        self.city = make_city("Thane")
        self.slum = make_slum(self.city)
        seed()
        self.data = self.user("data", "Data", "Thane")
        self.accounts = self.user("accounts", "Account", "Thane")

    def user(self, name, *groups, superuser=False):
        person = User.objects.create_user(name, email=name + "@shelter-associates.org", password="pw", is_superuser=superuser)
        for group in groups:
            person.groups.add(Group.objects.get_or_create(name=group)[0])
        person.user_permissions.add(Permission.objects.get(codename="can_view_mastersheet"))
        return person

    def record(self, kind, uuid, subject="", subject_type="Household", encounter_type="", number="", when=None,
               by="asha@shelter", household=None, modified=None):
        return Record.objects.create(
            provider="avni", kind=kind, external_id=uuid, subject_external_id=subject or uuid,
            subject_type=subject_type, encounter_type=encounter_type, slum=self.slum, city=self.city,
            household_number=number, record_datetime=when or NOW, created_at=when or NOW,
            last_modified_at=modified or when or NOW, created_by=by, last_modified_by=by, household=household,
        )

    def answer(self, record, question, text, day=None):
        concept, _ = Concept.objects.get_or_create(key=question.lower().replace(" ", "-")[:120], defaults={"name": question})
        position = record.answers.count()
        Answer.objects.create(record=record, question=concept, value_text=text, position=position,
                              value_date=moment(day) if day else None)

    def household(self, uuid="hh-42", number="42", head="Sunita Pawar"):
        row = HouseholdData.objects.create(
            household_number=number, slum=self.slum, city=self.city, submission_date=NOW,
            rhs_data={facts.HEAD_KEY: head},
        )
        return self.record("subject", uuid, number=number, household=row)

    def toilet(self, house="hh-42", uuid=None, agreement=DAY(2026, 12, 2), photos=("front", "back"), form=facts.TRACKING,
               **dates):
        entry = self.record("program_encounter", uuid or "toilet-" + house, subject=house, encounter_type=form)
        if agreement:
            self.answer(entry, facts.AGREEMENT_DATE, agreement.isoformat(), agreement)
        names = {"front": "Photo of Agreement - Front", "back": "Photo of Agreement - Back"}
        for side in photos:
            self.answer(entry, names[side], "https://s3.ap-south-1.amazonaws.com/media/{}-{}.jpg".format(house, side))
        questions = dict(facts.PHASE_DATES, completed=facts.COMPLETED_DATE, cancelled=facts.CANCELLED_DATE)
        for key, day in dates.items():
            self.answer(entry, questions[key], day.isoformat(), day)
        return entry

    def challan(self, uuid="ch-1", number="351", day=DAY(2026, 12, 5), phase="Phase 1", houses=("hh-42",),
                photos=("a",), comment=""):
        entry = self.record("subject", uuid, subject_type=facts.REGISTER, when=moment(day))
        self.answer(entry, facts.NUMBER, number)
        self.answer(entry, facts.DELIVERY_DATE, day.isoformat(), day)
        if phase:
            self.answer(entry, facts.PHASE, phase)
        for house in houses:
            self.answer(entry, facts.SERVED, house)
        for name in photos:
            self.answer(entry, facts.CHALLAN_PHOTO, "https://s3.ap-south-1.amazonaws.com/media/{}-{}.jpg".format(uuid, name))
        if comment:
            self.answer(entry, facts.CHALLAN_COMMENT, comment)
        return entry

    def daily_house(self, number, photo_phases=()):
        """A house on Daily Reporting with Phase 1 and Phase 2 given, no register challan, and these challan photos."""
        house = "hh-" + number
        self.household(house, number)
        entry = self.toilet(house, form=facts.DAILY)
        self.toilet_row(number, agreement_date=DAY(2026, 12, 2), phase_one_material_date=DAY(2026, 12, 5),
                        phase_two_material_date=DAY(2026, 12, 9))
        names = {"p1": "Chalan Photo(s) Phase 1",
                 "p2": "Chalan Photo(s) Phase 2– Upload multiple photos if there are multiple chalans."}
        for phase in photo_phases:
            self.answer(entry, names[phase], "https://s3.ap-south-1.amazonaws.com/media/{}-{}.jpg".format(house, phase))
        return entry

    def factsheet(self, house="hh-42", head="Sunita Pawar", number="42", photos=facts.FACTSHEET_PHOTOS):
        entry = self.record("program_encounter", "ff-" + house, subject=house, encounter_type=facts.FACTSHEET_FORM)
        self.answer(entry, facts.FACTSHEET_HEAD, head)
        self.answer(entry, facts.FACTSHEET_NUMBER, number)
        for name in photos:
            self.answer(entry, name, "https://s3.ap-south-1.amazonaws.com/media/{}-{}.jpg".format(house, name.split()[0].lower()))
        return entry

    def replace(self, record, question, text, day=None):
        record.answers.filter(question__name=question).delete()
        self.answer(record, question, text, day)

    def refresh(self, now=NOW):
        return refresh.run(now=now)

    def item(self, kind, record_uuid=None, household_uuid=None):
        rows = Item.objects.filter(kind=kind)
        if record_uuid is not None:
            rows = rows.filter(record_uuid=record_uuid)
        if household_uuid is not None:
            rows = rows.filter(household_uuid=household_uuid)
        return rows.get()

    def codes(self, item):
        return {finding["code"] for finding in item.findings}

    def project(self, name="Project"):
        owner = self.user("funder-" + name.lower())
        sponsor = Sponsor.objects.create(organization_name="Funder", user=owner)
        return SponsorProject.objects.create(name=name, sponsor=sponsor, funds_sponsored=0, project_type="1",
                                             status="1", created_by=owner)

    def toilet_row(self, number="42", **fields):
        return ToiletConstruction.objects.create(slum=self.slum, household_number=number, **fields)


def monitoring_visit(case, house="hh-42", uuid=None, day=DAY(2026, 12, 12), phases=("1st phase",), photo=True, project="OHOT",
                     **answers):
    """A Monitoring Form visit as the sync stores it."""
    entry = case.record("encounter", uuid or "mon-{}-{}".format(house, day.isoformat()), subject=house,
                        encounter_type="Monitoring Form", when=moment(day), number=house.replace("hh-", ""))
    case.answer(entry, "Project type", project)
    for phase in phases:
        case.answer(entry, "If yes, how many phases of material have been provided?", phase)
    if photo:
        case.answer(entry, "Photos", "https://s3.ap-south-1.amazonaws.com/media/{}.jpg".format(entry.external_id))
    for name, value in answers.items():
        case.answer(entry, name.replace("_", " "), value)
    return entry
