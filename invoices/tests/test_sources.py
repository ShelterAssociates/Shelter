from decimal import Decimal as D

from django.test import SimpleTestCase

from invoices import sources
from invoices.models import AvniCount
from invoices.tests.avni_support import DAY, AvniCase
from invoices.tests.support import make_slum


class KitTypeTests(SimpleTestCase):
    def test_kit_type_from_answer(self):
        self.assertEqual([sources.kit_type_of(text) for text in (
            "Type A - 3 walls and 1 door wall", "Type B - 2 walls and 1 door wall", "Type C - 1 wall and 1 door wall",
            "Type D - door wall only", "Other", "", None)], ["A", "B", "C", "D", "", "", ""])


class HouseTests(AvniCase):
    def setUp(self):
        super().setUp()
        self.household("hh-1", "415")
        self.household("hh-2", "0416")

    def test_counts_go_through_avni_count_city_first(self):
        AvniCount.objects.create(question="Number of bricks given", city=self.city, material=self.cement)
        self.tracking("hh-1", bricks=230, cement=None)
        self.assertEqual(sources.houses(self.slum.id)["hh-1"]["counts"], {self.cement.id: D("230")})

    def test_counts_and_kit_type_from_the_tracking_form(self):
        self.tracking("hh-1")
        house = sources.houses(self.slum.id)["hh-1"]
        self.assertEqual((house["number"], house["kit_type"], house["counts"]),
                         ("415", "A", {self.bricks.id: D("230"), self.cement.id: D("4")}))

    def test_tracking_vendors_by_phase_and_unmapped_names(self):
        self.tracking("hh-1", p1_vendors=("Shree Sai Krupa Enterprises", "Mr. Shirish Berry"), p2_vendors=("Navkar hardware",))
        house = sources.houses(self.slum.id)["hh-1"]
        self.assertEqual(house["vendors"], {"p1": {self.vendor.id}, "p2": {self.navkar.id}})
        self.assertEqual(house["unmapped"], {"p1": {"Mr. Shirish Berry"}})

    def test_unconfirmed_vendor_mapping_counts_as_unmapped(self):
        name = self.navkar.avni_names.get()
        name.confirmed_on = None
        name.save()
        self.tracking("hh-1", p2_vendors=("Navkar hardware",))
        self.assertEqual(sources.houses(self.slum.id)["hh-1"]["unmapped"], {"p2": {"Navkar hardware"}})

    def test_daily_reporting_vendors_grouped_by_phase_when_no_tracking_form(self):
        self.daily("hh-2", {"Bricks": "Shree Sai Krupa Enterprises", "Pan": "Navkar hardware"})
        house = sources.houses(self.slum.id)["hh-2"]
        self.assertEqual(house["vendors"], {"p1": {self.vendor.id}, "p2": {self.navkar.id}})
        self.assertEqual(house["number"], "416")

    def test_the_door_vendor_of_the_old_form(self):
        """Daily Reporting asks it as "Third Phase Vendor <city>", without the word door."""
        entry = self.daily("hh-2", {"Bricks": "Shree Sai Krupa Enterprises"})
        self.answer(entry, "Third Phase Vendor NMMC", coded="Navkar hardware", alias=True)
        self.assertEqual(sources.houses(self.slum.id)["hh-2"]["vendors"], {"p1": {self.vendor.id}, "p3": {self.navkar.id}})

    def test_newest_tracking_record_wins(self):
        self.tracking("hh-1", when=DAY(2026, 12, 1), kit="Type B - 2 walls and 1 door wall", uuid="tr-old")
        self.tracking("hh-1", when=DAY(2026, 12, 9), kit="Type C - 1 wall and 1 door wall", uuid="tr-new")
        self.assertEqual(sources.houses(self.slum.id)["hh-1"]["kit_type"], "C")

    def test_toilet_dates_and_shifted_to_from_toilet_row(self):
        self.tracking("hh-1", p1_day=DAY(2026, 12, 5))
        self.toilet_row("415", p1_material_shifted_to="417")
        house = sources.houses(self.slum.id)["hh-1"]
        self.assertEqual((house["toilet"]["dates"]["p1"], house["shifted_to"]), (DAY(2026, 12, 5), {"p1": "417"}))

    def test_sponsor_needs_a_confirmed_mapping(self):
        self.tracking("hh-1", sponsor="HDFCLife")
        self.tracking("hh-2", sponsor="IKEA")
        found = sources.houses(self.slum.id)
        self.assertEqual((found["hh-1"]["avni_sponsor"], found["hh-1"]["sponsor"]), ("HDFCLife", self.hdfc))
        self.assertEqual((found["hh-2"]["avni_sponsor"], found["hh-2"]["sponsor"]), ("IKEA", None))

    def test_coded_answers_read_through_concept_alias(self):
        self.daily("hh-2", {"Bricks": "Shree Sai Krupa Enterprises"})
        self.assertEqual(sources.houses(self.slum.id)["hh-2"]["vendor_names"], {"p1": {"Shree Sai Krupa Enterprises"}})

    def test_only_asked_houses_are_read(self):
        self.tracking("hh-1")
        self.tracking("hh-2")
        self.assertEqual(set(sources.houses(self.slum.id, uuids={"hh-2"})), {"hh-2"})

    def test_house_without_any_form_has_empty_facts(self):
        house = sources.houses(self.slum.id)["hh-1"]
        self.assertEqual((house["kit_type"], house["counts"], house["vendors"], house["sponsor"]), ("", {}, {}, None))


class ChallanAndPaperTests(AvniCase):
    def test_challans_of_slums_with_their_houses(self):
        other = make_slum(self.city, "Sanpada", "SN1")
        self.challan("ch-1", "123", ["hh-1", "hh-2"])
        self.challan("ch-2", "124", ["hh-9"], phase="Phase 2", slum=other)
        found = {c["uuid"]: c for c in sources.challans([self.slum.id, other.id])}
        self.assertEqual((found["ch-1"]["number"], found["ch-1"]["phase"], found["ch-1"]["day"], found["ch-1"]["house_uuids"]),
                         ("123", "p1", DAY(2026, 12, 5), ["hh-1", "hh-2"]))
        self.assertEqual((found["ch-2"]["slum_id"], found["ch-2"]["phase"]), (other.id, "p2"))

    def test_paper_states_verified_exception_and_missing(self):
        self.paper("challan", "ch-1")
        self.paper("challan_house", "ch-1", "hh-1", status="rejected")
        self.paper("agreement", "hh-2", "hh-2", exception=True)
        self.paper("agreement", "hh-3", "hh-3", status="withdrawn")
        states = sources.papers(self.slum.id)[0]
        self.assertEqual(sources.paper_state(states, "challan", "ch-1"), "verified")
        self.assertEqual(sources.paper_state(states, "challan_house", "ch-1", "hh-1"), "rejected")
        self.assertEqual(sources.paper_state(states, "agreement", "hh-2", "hh-2"), "exception")
        self.assertEqual(sources.paper_state(states, "agreement", "hh-3", "hh-3"), "missing")
        self.assertEqual(sources.paper_state(states, "agreement", "hh-9", "hh-9"), "missing")

    def test_sponsor_projects_covering_the_slum(self):
        other = make_slum(self.city, "Sanpada", "SN1")
        self.assertEqual(sources.sponsor_projects(self.hdfc, self.slum), [self.project])
        self.assertEqual(sources.sponsor_projects(self.hdfc, other), [])
        self.assertEqual(sources.sponsor_projects(None, self.slum), [])
