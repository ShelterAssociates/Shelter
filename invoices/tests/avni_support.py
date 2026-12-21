"""AVNI records and answers written the way the sync stores them, plus vendors, rates and verification papers."""

import datetime
import hashlib
from decimal import Decimal
from unittest import mock

from django.utils import timezone

from invoices.models import AvniCount, AvniSponsorName, AvniVendorName, CitySetting
from invoices.tests.support import NOW, Case, add_kit, add_rate, make_material, make_vendor
from mastersheet.models import ToiletConstruction
from sponsor.models import Sponsor, SponsorProject, SponsorProjectDetails
from survey.models import Answer, Concept, ConceptAlias, Record
from verification.models import Item

DAY = datetime.date


def moment(day):
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(12, 0)))


class AvniCase(Case):
    """Navi Mumbai, slum LN1, vendors Krupa (GST added) and Navkar (no GST), bricks, cement, pan and trap."""

    monitoring_done = True  # the A31 check is tested on its own (test_monitoring_hold); elsewhere every house is monitored

    def setUp(self):
        super().setUp()
        if self.monitoring_done:
            patcher = mock.patch("invoices.compose.Picture.unmonitored", return_value=False)
            patcher.start()
            self.addCleanup(patcher.stop)
        CitySetting.objects.create(city=self.city)
        self.navkar = make_vendor(self.city, "Navkar Hardware and Trading", "none")
        self.cement = make_material("Cement-4 Bags Phase-1", "p1", "2", 4)
        AvniVendorName.objects.create(avni_name="Shree Sai Krupa Enterprises", vendor=self.vendor,
                                      confirmed_by=self.admin, confirmed_on=NOW)
        AvniVendorName.objects.create(avni_name="Navkar hardware", vendor=self.navkar, confirmed_by=self.admin,
                                      confirmed_on=NOW)
        AvniCount.objects.create(question="Number of bricks given", material=self.bricks)
        AvniCount.objects.create(question="Number of cement bags given", material=self.cement)
        self.hdfc = Sponsor.objects.create(organization_name="HDFCLife", address="Mumbai", user=self.admin)
        self.project = SponsorProject.objects.create(name="HDFC 2026", project_type="1", funds_sponsored=Decimal("1"),
                                                     status="2", created_by=self.admin, sponsor=self.hdfc)
        SponsorProjectDetails.objects.create(sponsor=self.hdfc, sponsor_project=self.project, slum=self.slum,
                                             household_code=[])
        AvniSponsorName.objects.create(avni_name="HDFCLife", sponsor=self.hdfc, confirmed_by=self.admin, confirmed_on=NOW)
        for material, rate, gst in ((self.bricks, "8.50", "5"), (self.cement, "340", "18"), (self.pan, "500", "18")):
            add_rate(self.vendor, material, rate, gst, DAY(2026, 11, 1), self.admin)
        add_rate(self.navkar, self.pan, "570", "0", DAY(2026, 11, 1), self.admin)
        add_rate(self.navkar, self.trap, "80", "0", DAY(2026, 11, 1), self.admin)
        for kit_type in ("A", "B", "C", "D"):
            add_kit(self.city, kit_type, "p2", self.pan, "1", DAY(2026, 12, 1), self.admin)
            add_kit(self.city, kit_type, "p2", self.trap, "1", DAY(2026, 12, 1), self.admin)

    def record(self, kind, uuid, subject="", subject_type="Household", encounter_type="", number="", when=None, slum=None):
        when = moment(when or DAY(2026, 12, 5))
        return Record.objects.create(
            provider="avni", kind=kind, external_id=uuid, subject_external_id=subject or uuid, subject_type=subject_type,
            encounter_type=encounter_type, slum=slum or self.slum, city=self.city, household_number=number,
            record_datetime=when, created_at=when, last_modified_at=when, created_by="asha", last_modified_by="asha",
        )

    def concept(self, name):
        return Concept.objects.get_or_create(key=name.lower().replace(" ", "-")[:120], defaults={"name": name})[0]

    def answer(self, record, question, text="", number=None, day=None, coded=None, alias=False):
        """coded: the answer's name; alias=True stores it the old way, under an AVNI uuid read through ConceptAlias."""
        answer = None
        if coded and alias:
            digest = hashlib.md5(coded.encode("utf-8")).hexdigest()
            code = "{}-{}-{}-{}-{}".format(digest[:8], digest[8:12], digest[12:16], digest[16:20], digest[20:32])
            answer = Concept.objects.get_or_create(key=code.replace("-", "_"), defaults={"name": code})[0]
            named = self.concept(coded)
            ConceptAlias.objects.get_or_create(concept=named, provider="avni", external_id=code,
                                               defaults={"external_name": coded})
            text = code
        elif coded:
            answer = self.concept(coded)
            text = coded
        Answer.objects.create(record=record, question=self.concept(question), answer=answer, value_text=text,
                              value_number=number, value_date=moment(day) if day else None,
                              position=record.answers.count())

    def household(self, uuid, number, slum=None):
        return self.record("subject", uuid, number=number, slum=slum)

    def tracking(self, house, when=DAY(2026, 12, 5), kit="Type A - 3 walls and 1 door wall", bricks=230, cement=4,
                 p1_vendors=("Shree Sai Krupa Enterprises",), p2_vendors=(), sponsor="HDFCLife", p1_day=DAY(2026, 12, 5),
                 p2_day=None, uuid=None):
        entry = self.record("program_encounter", uuid or "tr-" + house, subject=house,
                            encounter_type="Toilet Material & Construction Tracking", when=when)
        if kit:
            self.answer(entry, "Type of material support provided", coded=kit)
        if bricks is not None:
            self.answer(entry, "Number of bricks given", number=bricks)
        if cement is not None:
            self.answer(entry, "Number of cement bags given", number=cement)
        for name in p1_vendors:
            self.answer(entry, "Phase 1 vendors", coded=name)
        for name in p2_vendors:
            self.answer(entry, "Phase 2 vendors", coded=name)
        if sponsor:
            self.answer(entry, "Select Sponsor Details", coded=sponsor)
        self.answer(entry, "Date of agreement", day=DAY(2026, 11, 20))
        if p1_day:
            self.answer(entry, "Phase 1 delivery date (latest)", day=p1_day)
        if p2_day:
            self.answer(entry, "Phase 2 delivery date (latest)", day=p2_day)
        return entry

    def daily(self, house, vendors, when=DAY(2026, 10, 5), p1_day=DAY(2026, 10, 5), p2_day=None):
        """vendors: {material word: AVNI name}, stored the old way (AVNI uuid + ConceptAlias)."""
        entry = self.record("program_encounter", "dr-" + house, subject=house, encounter_type="Daily Reporting", when=when)
        for word, name in vendors.items():
            self.answer(entry, "Vendor name for NMMC for " + word, coded=name, alias=True)
        if p1_day:
            self.answer(entry, "Phase 1 delivery date (latest)", day=p1_day)
        if p2_day:
            self.answer(entry, "Phase 2 delivery date (latest)", day=p2_day)
        return entry

    def challan(self, uuid, number, houses, phase="Phase 1", day=DAY(2026, 12, 5), slum=None):
        entry = self.record("subject", uuid, subject_type="Material Delivery Register", when=day, slum=slum)
        self.answer(entry, "First name", text=number)
        self.answer(entry, "Delivery date", day=day)
        self.answer(entry, "Material phase", text=phase)
        for house in houses:
            self.answer(entry, "Households served", text=house)
        return entry

    def paper(self, kind, record_uuid, household_uuid="", status="verified", exception=False, number=""):
        return Item.objects.create(kind=kind, slum=self.slum, city=self.city, record_uuid=record_uuid,
                                   household_uuid=household_uuid, household_number=number, status=status,
                                   exception=exception, fingerprint="f")

    def toilet_row(self, number, **fields):
        return ToiletConstruction.objects.create(slum=self.slum, household_number=number, **fields)

    def verified_house(self, uuid, number, challan_uuid):
        """A house with its challan line and agreement verified."""
        self.paper("challan_house", challan_uuid, uuid, number=number)
        self.paper("agreement", uuid, uuid, number=number)
