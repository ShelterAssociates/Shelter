"""The All challans page: every challan in one list, its status, search and filters."""

from django.contrib.auth.models import User
from django.db import connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from invoices.models import AvniVendorName, Invoice, InvoiceLine, Material, Vendor
from survey.models import Record
from verification.models import CHALLAN
from verification.services.all_challans import name_other_phases
from verification.tests.qa_support import Base
from verification.tests.support import DAY, NOW, make_city, make_slum


class AllChallansTests(Base):
    def setUp(self):
        super().setUp()
        toilet = Record.objects.get(external_id="toilet-hh-42")
        self.answer(toilet, "Select Sponsor Details", "Asha Trust")
        self.answer(toilet, "Phase 1 vendors", "Navkar hardware")
        self.household("hh-43", "43")
        self.challan("ch-2", "900", day=DAY(2026, 12, 9), phase="Phase 2", houses=("hh-43",))
        self.challan("ch-old", "77", day=DAY(2026, 10, 3), houses=("hh-42", "gone"))
        self.refresh()

    def page(self, **query):
        response = self.client.get(reverse("verification:challans"), query)
        self.assertEqual(response.status_code, 200, query)
        return response

    def rows(self, **query):
        return list(self.page(**query).context["pager"])

    def numbers(self, **query):
        return [row["number"] for row in self.rows(**query)]

    def bill(self, status="entered", **fields):
        vendor = Vendor.objects.create(name="Navkar", city=self.city)
        bill = Invoice.objects.create(vendor=vendor, bill_number="B-9", bill_key="B9", bill_date=DAY(2026, 12, 10),
                                      status=status, created_by=self.data, modified_by=self.data, **fields)
        material = Material.objects.create(name="Bricks")
        InvoiceLine.objects.create(invoice=bill, material=material, slum=self.slum, phase="p1", source="challan",
                                   challan_uuid="ch-1", challan_number="351", rate=1, gst_percent=0)
        return bill

    def test_every_challan_newest_first_with_its_details(self):
        self.assertEqual(self.numbers(), ["900", "351", "77"])
        new, first, old = self.rows()
        self.assertEqual((first["houses"], first["sponsors"], first["vendors"]), (["42"], ["Asha Trust"], ["Navkar hardware"]))
        self.assertEqual((first["check"]["key"], first["houses_verified"], first["houses_checked"]), ("unchecked", 0, 1))
        self.assertEqual((new["sponsors"], new["vendors"]), ([], []))
        self.assertEqual((old["check"]["key"], old["item"], old["unknown_houses"]), ("outside", None, 1))

    def test_one_challan_entered_for_two_phases_names_the_other_and_shows_the_comment(self):
        # 2026-12-24: one paper challan with two phases is entered once per phase, with the same number
        self.challan("ch-3", "0351", day=DAY(2026, 12, 9), phase="Phase 2", houses=("hh-42",), comment="P1 and P2 on one challan")
        rows = {row["uuid"]: row for row in self.rows()}
        self.assertEqual((rows["ch-1"]["also_for"], rows["ch-3"]["also_for"], rows["ch-2"]["also_for"]), (["Phase 2"], ["Phase 1"], []))
        self.assertEqual((rows["ch-3"]["comment"], rows["ch-1"]["comment"]), ("P1 and P2 on one challan", ""))
        html = self.page().content.decode()
        self.assertIn("also entered for Phase 2", html)
        self.assertIn("P1 and P2 on one challan", html)

    def test_search_and_each_filter(self):
        self.assertEqual(self.numbers(q="35"), ["351"])
        self.assertEqual(self.numbers(slum=self.slum.name[:4].lower()), ["900", "351", "77"])
        self.assertEqual(self.numbers(slum="nowhere"), [])
        self.assertEqual(self.numbers(sponsor="Asha Trust"), ["351", "77"])
        self.assertEqual(self.numbers(sponsor="none"), ["900", "77"], "one house of 77 has no sponsor")
        self.assertEqual(self.numbers(vendor="Navkar hardware", q="351"), ["351"])
        self.assertEqual(self.numbers(vendor="none"), ["900"])
        self.assertEqual(self.numbers(phase="p2"), ["900"])
        self.assertEqual(self.numbers(check="outside"), ["77"])
        self.assertEqual(self.numbers(city=str(self.city.id)), ["900", "351", "77"])
        self.assertEqual(self.numbers(city="²", page="abc"), [])

    def test_status_follows_the_check(self):
        self.decide(self.item(CHALLAN, "ch-1"), seen=[])
        self.assertEqual(self.numbers(check="next_level"), ["351"])
        self.assertEqual(self.numbers(check="unchecked"), ["900"])

    def test_mapped_vendor_shows_our_name(self):
        vendor = Vendor.objects.create(name="Navkar Hardware Stores", city=self.city)
        AvniVendorName.objects.create(avni_name="Navkar hardware", vendor=vendor, confirmed_by=self.data, confirmed_on=NOW)
        self.assertEqual(self.numbers(vendor="Navkar Hardware Stores"), ["351", "77"])

    def test_vendor_matched_in_another_city_keeps_the_avni_name(self):
        vendor = Vendor.objects.create(name="Navkar Pune", city=make_city("Pune"))
        AvniVendorName.objects.create(avni_name="Navkar hardware", vendor=vendor, confirmed_by=self.data, confirmed_on=NOW)
        self.assertEqual(self.numbers(vendor="Navkar hardware"), ["351", "77"])

    def test_bill_and_its_filter(self):
        bill = self.bill()
        self.assertEqual(self.numbers(bill="bill"), ["351"])
        self.assertEqual(self.numbers(bill="none"), ["900", "77"])
        link = reverse("invoices:invoice", args=[bill.pk])
        self.assertNotContains(self.page(), link)
        self.as_user(self.accounts)
        self.assertContains(self.page(), link)

    def test_trial_bills_do_not_count(self):
        self.bill(is_practice=True)
        self.assertEqual(self.numbers(bill="bill"), [])

    def test_voided_and_other_cities_are_left_out(self):
        Record.objects.filter(external_id="ch-2").update(is_voided=True)
        pune = make_city("Pune")
        far = make_slum(pune, name="Far Nagar", code="FN1")
        self.challan("ch-far", "5000")
        Record.objects.filter(external_id="ch-far").update(slum=far, city=pune)
        response = self.page()
        self.assertEqual([row["number"] for row in response.context["pager"]], ["351", "77"])
        self.assertNotContains(response, "Far Nagar")

    def test_names_are_escaped(self):
        toilet = Record.objects.get(external_id="toilet-hh-42")
        self.replace(toilet, "Phase 1 vendors", "<script>x</script>")
        self.assertNotContains(self.page(), "<script>x</script>")

    def test_access(self):
        address = reverse("verification:challans")
        self.client.logout()
        self.assertEqual(self.client.get(address).status_code, 302)
        self.as_user(User.objects.create_user("plain", password="pw"))
        self.assertEqual(self.client.get(address).status_code, 403)

    def test_queries_do_not_grow_with_the_list(self):
        with CaptureQueriesContext(connection) as few:
            self.page()
        for index in range(6):
            self.household("hh-x{}".format(index), str(600 + index))
            self.challan("ch-x{}".format(index), str(600 + index), houses=("hh-x{}".format(index),))
        self.refresh()
        with CaptureQueriesContext(connection) as many:
            self.page()
        self.assertLessEqual(len(many), len(few) + 2)


class PhaseFilterTests(Base):
    def test_the_check_list_filters_by_phase(self):
        self.challan("ch-2", "900", day=DAY(2026, 12, 9), phase="Phase 2")
        self.refresh()
        self.assertEqual([row["label"] for row in self.rows(status="all", phase="p1")], ["Challan 351"])
        self.assertEqual([row["label"] for row in self.rows(status="all", phase="p2")], ["Challan 900"])
        self.assertEqual(len(self.rows(status="all", phase="nonsense")), 2)
        self.assertEqual(len(self.rows("monitoring", status="all", phase="p1")), 1)
        self.assertEqual(self.rows("monitoring", status="all", phase="p2"), [])
        self.assertEqual(self.rows("agreement", status="all", phase="p2"), self.rows("agreement", status="all"))
        self.assertContains(self.client.get(reverse("verification:workbench")), 'id="vf-phase"')


class OtherPhasesTests(SimpleTestCase):
    @staticmethod
    def named(*rows):
        rows = [{"slum_id": slum, "number": number, "phase_name": phase} for slum, number, phase in rows]
        name_other_phases(rows)
        return [row["also_for"] for row in rows]

    def test_the_number_is_compared_whole_in_one_slum(self):
        found = self.named((1, "0367", "Phase 1"), (1, " 367 ", "Phase 2"), (1, "3670", "Phase 2"), (2, "367", "Septic tank"))
        self.assertEqual(found, [["Phase 2"], ["Phase 1"], [], []])

    def test_a_placeholder_number_names_no_other_phase(self):
        for placeholder in ("0000", "0", "NA", "No", "-", ""):
            self.assertEqual(self.named((1, placeholder, "Phase 1"), (1, placeholder, "Phase 2")), [[], []], placeholder)
