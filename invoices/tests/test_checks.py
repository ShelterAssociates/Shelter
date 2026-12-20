from decimal import Decimal as D

from invoices import bills, compose
from invoices.models import ChangeRequest, Invoice, InvoiceHouse, InvoiceLine
from invoices.tests.bill_support import BILL_DAY, BillCase
from invoices.tests.support import DAY, add_rate
from sponsor.models import Sponsor, SponsorProject, SponsorProjectDetails
from verification.models import Item

TODAY = DAY(2026, 12, 12)


class CheckCase(BillCase):
    def remarks(self, **fields):
        return bills.build(self.form(**fields), self.accounts_user(), today=TODAY)["remarks"]

    def accounts_user(self):
        from django.contrib.auth.models import Group

        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.city))[0])
        return self.accounts

    def codes(self, **fields):
        return {remark.code: remark for remark in self.remarks(**fields)}

    def total(self, **fields):
        return bills.build(self.form(**fields), self.accounts_user(), today=TODAY)["figures"].system_total


class CheckTests(CheckCase):
    def test_clean_draft_has_no_stops(self):
        total = self.total()
        found = self.remarks(bill_total=str(total))
        self.assertEqual([r for r in found if r.kind in ("stop", "reason", "hold")], [], found)

    def test_a1_house_billed_on_another_bill_is_left_out_and_named(self):
        bill = Invoice.objects.create(vendor=self.vendor, bill_number="SK/400", bill_date=BILL_DAY, created_by=self.admin,
                                      modified_by=self.admin, status="entered")
        line = InvoiceLine.objects.create(invoice=bill, material=self.bricks, slum=self.slum, phase="p1", source="challan",
                                          rate=D("8.5"), gst_percent=D("5"))
        InvoiceHouse.objects.create(line=line, slum=self.slum, household_number="415", material=self.bricks, phase="p1",
                                    quantity=D("230"), qty_source="avni")
        remark = self.codes()["A1"]
        self.assertEqual(remark.kind, "remark")
        self.assertIn("House 415 is already billed for Bricks-230 Phase-1 on bill SK/400 (Shree Sai Krupa Enterprises)",
                      remark.text)

    def test_a2_toilet_house_given_after_challan_from_stops(self):
        self.household("hh-8", "431")
        self.tracking("hh-8", p1_day=DAY(2026, 12, 3), uuid="tr-8")
        found = self.codes(groups=[{"slum": self.slum.id, "phase": "p1", "houses": ["hh-8"]}])
        self.assertEqual(found["A2"].kind, "stop")
        self.assertIn("needs its challan in AVNI", found["A2"].text)

    def test_a3_challan_not_verified(self):
        Item.objects.filter(kind="challan", record_uuid="ch-1").update(status="waiting")
        self.assertIn("Challan 123 of 05-Dec-2026 is not verified yet", self.codes()["A3"].text)

    def test_a4_house_line_not_verified(self):
        Item.objects.filter(kind="challan_house", household_uuid="hh-2").update(status="rejected")
        self.assertIn("House 416: its line on challan 123 is not verified", self.codes()["A4"].text)

    def test_a5_agreement_not_verified_is_a_remark_the_house_is_billed(self):
        Item.objects.filter(kind="agreement", household_uuid="hh-2").update(status="waiting")
        found = self.codes()["A5"]
        self.assertIn("House 416: agreement not verified yet", found.text)
        self.assertEqual(found.kind, "remark")
        group = compose.ready(self.city, self.vendor, DAY(2026, 12, 10))[0]
        self.assertEqual(group["state"], "ready")
        self.assertIn("416", [house["number"] for line in group["lines"] for house in line["houses"]])

    def test_a5_cancelled_agreement_stops(self):
        from survey.models import Record
        self.answer(Record.objects.get(external_id="tr-hh-2"), "Date on which agreement is cancelled", day=DAY(2026, 12, 8))
        found = self.codes()["A5"]
        self.assertIn("House 416: the agreement is cancelled", found.text)
        self.assertEqual(found.kind, "stop")

    def test_a6_toilet_date_differs_from_challan(self):
        self.household("hh-6", "440")
        self.tracking("hh-6", p1_day=DAY(2026, 12, 20), uuid="tr-6")
        self.challan("ch-6", "130", ["hh-6"])
        self.paper("challan", "ch-6")
        self.paper("challan_house", "ch-6", "hh-6", number="440")
        self.paper("agreement", "hh-6", "hh-6", number="440")
        self.assertIn("given on 20-Dec-2026 in the toilet data, challan 130 is dated 05-Dec-2026",
                      self.codes(groups=[{"challan": "ch-6"}])["A6"].text)

    def test_a7_shifted_house_is_left_out_with_a_remark(self):
        self.toilet_row("416", p1_material_shifted_to="417")
        remark = self.codes()["A7"]
        self.assertEqual(remark.kind, "remark")
        self.assertIn("left out of this bill", remark.text)

    def test_a8_house_of_another_slum_is_left_out(self):
        from invoices.tests.support import make_slum
        other = make_slum(self.city, "Sanpada", "SN1")
        self.record("subject", "hh-9", number="900", slum=other)
        self.challan("ch-9", "131", ["hh-1", "hh-9"])
        self.paper("challan", "ch-9")
        self.paper("challan_house", "ch-9", "hh-1", number="415")
        found = self.codes(groups=[{"challan": "ch-9"}])
        self.assertIn("another slum", found["A8"].text)

    def test_a9_toilet_house_not_given(self):
        self.household("hh-4", "430")
        self.daily("hh-4", {"Bricks": "Shree Sai Krupa Enterprises"}, p1_day=None)
        found = self.codes(groups=[{"slum": self.slum.id, "phase": "p1", "houses": ["hh-4"]}])
        self.assertIn("does not mark Phase 1 as given", found["A9"].text)

    def test_a10_house_of_another_vendor_is_left_out(self):
        found = self.codes(vendor=self.navkar)
        self.assertEqual(found["A10"].kind, "remark")
        self.assertIn("AVNI does not name Navkar Hardware and Trading for Phase 1", found["A10"].text)

    def test_a11_unmapped_vendor_name(self):
        self.household("hh-7", "441")
        self.tracking("hh-7", p1_vendors=("Mr. Shirish Berry",), uuid="tr-7")
        self.challan("ch-7", "132", ["hh-1", "hh-7"])
        self.assertIn("vendor name not mapped: Mr. Shirish Berry", self.codes(groups=[{"challan": "ch-7"}])["A11"].text)

    def test_a12_no_rate_card_for_the_phase(self):
        self.household("hh-2b", "450")
        self.tracking("hh-2b", p1_vendors=("Navkar hardware",), uuid="tr-2b")
        self.challan("ch-12", "133", ["hh-2b"])
        self.assertIn("No rate card of Navkar Hardware and Trading for Phase 1",
                      self.codes(vendor=self.navkar, groups=[{"challan": "ch-12"}])["A12"].text)

    def test_a13_open_change_request_holds_paying(self):
        bill, remarks = bills.save(self.form(bill_total=str(self.total())), self.accounts_user(), finish=True, today=TODAY)
        ChangeRequest.objects.create(slum=self.slum, household_number="415", invoice=bill, what="quantity",
                                     asked_by=self.accounts)
        found = {r.code: r for r in bills.build(self.form(version=bill.version), self.accounts, bill, TODAY)["remarks"]}
        self.assertEqual(found["A13"].kind, "hold")

    def test_a14_no_quantity_for_an_item(self):
        self.household("hh-5", "420")
        self.tracking("hh-5", kit="Other", p1_vendors=(), p2_vendors=("Navkar hardware",), p2_day=DAY(2026, 12, 7), uuid="tr-5")
        self.challan("ch-5", "125", ["hh-5"], phase="Phase 2", day=DAY(2026, 12, 7))
        self.paper("challan", "ch-5")
        self.paper("challan_house", "ch-5", "hh-5", number="420")
        self.paper("agreement", "hh-5", "hh-5", number="420")
        found = self.codes(vendor=self.navkar, groups=[{"challan": "ch-5"}])
        self.assertIn("House 420: no quantity for", found["A14"].text)

    def test_a16_gst_on_a_no_gst_vendor(self):
        add_rate(self.navkar, self.pan, "570", "18", DAY(2026, 12, 1), self.admin)
        self.assertIn("set to No GST added", self.codes(vendor=self.navkar, groups=[{"challan": "ch-2"}])["A16"].text)

    def test_a17_zero_rate(self):
        add_rate(self.vendor, self.bricks, "0", "5", DAY(2026, 12, 1), self.admin)
        self.assertIn("rate of 0", self.codes()["A17"].text)

    def test_a18_no_total_on_the_bill(self):
        self.assertEqual(self.codes(bill_total="")["A18"].kind, "stop")

    def test_a19_bill_total_off_needs_a_reason(self):
        found = self.codes(bill_total=str(self.total() + 5))
        self.assertEqual(found["A19"].kind, "reason")
        self.assertIn("₹5.00", found["A19"].text)
        self.assertNotIn("A19", self.codes(bill_total=str(self.total() + D("0.60"))))

    def test_a20_same_bill_number_already_entered(self):
        Invoice.objects.create(vendor=self.vendor, bill_number="sk/412 ", bill_date=BILL_DAY, created_by=self.admin,
                               modified_by=self.admin, status="entered")
        self.assertIn("already entered", self.codes()["A20"].text)

    def test_a21_future_date_stops_and_date_before_challan_needs_reason(self):
        self.assertEqual(self.codes(bill_date="2026-12-31")["A21"].kind, "stop")
        self.assertEqual(self.codes(bill_date="2026-12-01")["A21"].kind, "reason")

    def test_a22_no_sponsor_in_avni_stops_the_challan(self):
        self.tracking("hh-2", sponsor=None, uuid="tr-hh-2-b", when=DAY(2026, 12, 9))
        found = self.codes()
        self.assertEqual(found["A22"].kind, "stop")
        self.assertIn("House 416: no sponsor picked in AVNI", found["A22"].text)
        group = compose.ready(self.city, self.vendor, DAY(2026, 12, 10))[0]
        self.assertEqual(group["state"], "waiting")
        self.assertIn("A22", group["waiting_codes"])

    def test_a23_sponsor_without_a_project_in_the_slum(self):
        SponsorProjectDetails.objects.all().delete()
        self.assertIn("HDFCLife has no project in Lokmanya Nagar", self.codes()["A23"].text)

    def test_a24_avni_sponsor_differs_from_the_allocation(self):
        ikea = Sponsor.objects.create(organization_name="IKEA", address="x", user=self.admin)
        other = SponsorProject.objects.create(name="IKEA 2026", project_type="1", funds_sponsored=D("1"), status="2",
                                              created_by=self.admin, sponsor=ikea)
        SponsorProjectDetails.objects.create(sponsor=ikea, sponsor_project=other, slum=self.slum, household_code=[415])
        self.assertIn("House 415: AVNI says HDFCLife, allocated to IKEA 2026", self.codes()["A24"].text)

    def test_messages_are_plain_and_name_the_house(self):
        Item.objects.filter(kind="agreement", household_uuid="hh-1").update(status="waiting")
        text = self.codes()["A5"].text
        self.assertTrue(text.startswith("House 415"))
        self.assertNotIn("uuid", text)
        self.assertNotIn("hh-1", text)


class SaveRefusalTests(CheckCase):
    def test_vendor_of_unknown_id_is_refused(self):
        with self.assertRaises(bills.Refused) as refused:
            bills.build(dict(self.form(), vendor=99999), self.accounts_user(), today=TODAY)
        self.assertEqual(refused.exception.status, 400)

    def test_amount_with_three_decimals_is_refused(self):
        with self.assertRaises(bills.Refused):
            bills.build(self.form(transport="1.005"), self.accounts_user(), today=TODAY)

    def test_unknown_challan_is_refused(self):
        with self.assertRaises(bills.Refused):
            bills.build(self.form(groups=[{"challan": "nope"}]), self.accounts_user(), today=TODAY)
