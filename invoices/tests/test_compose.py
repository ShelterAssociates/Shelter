from decimal import Decimal as D

from invoices import compose
from invoices.models import Invoice, InvoiceHouse, InvoiceLine
from invoices.tests.bill_support import BILL_DAY, BillCase
from invoices.tests.support import DAY, make_slum
from verification.management.commands.seed_verification import seed
from verification.models import Item


def by_material(lines):
    return {line["material"].name: line for line in lines}


def houses_of(line):
    return {house["number"]: house for house in line["houses"]}


class LineTests(BillCase):
    def test_lines_take_rate_card_materials_of_the_phase_only(self):
        lines = compose.lines(self.vendor, [compose.challan_group(self.city, "ch-1")], BILL_DAY)
        self.assertEqual(sorted(by_material(lines)), ["Bricks-230 Phase-1", "Cement-4 Bags Phase-1"])
        bricks = by_material(lines)["Bricks-230 Phase-1"]
        self.assertEqual((bricks["rate"], bricks["gst_percent"], bricks["rate_source"]),
                         (D("8.5000"), D("5.00"), "Rate card from 01-Nov-2026"))

    def test_quantity_from_avni_count_else_kit(self):
        bricks = by_material(compose.lines(self.vendor, [compose.challan_group(self.city, "ch-1")], BILL_DAY))["Bricks-230 Phase-1"]
        self.assertEqual({n: (h["quantity"], h["qty_source"]) for n, h in houses_of(bricks).items()},
                         {"415": (D("230"), "avni"), "416": (D("200"), "avni")})
        self.assertEqual(bricks["figures"].quantity, D("430"))
        pan = by_material(compose.lines(self.navkar, [compose.challan_group(self.city, "ch-2")], BILL_DAY))
        self.assertEqual({n: (h["quantity"], h["qty_source"]) for n, h in houses_of(pan['Pan (16"X20") Phase-2']).items()},
                         {"415": (D("1.000"), "kit")})
        self.assertEqual(sorted(pan), ['P-Trap Phase-2', 'Pan (16"X20") Phase-2'])

    def test_kit_type_other_leaves_quantity_empty(self):
        self.household("hh-5", "420")
        self.tracking("hh-5", kit="Other", p1_vendors=(), p2_vendors=("Navkar hardware",), p2_day=DAY(2026, 12, 7), uuid="tr-5")
        self.challan("ch-5", "125", ["hh-5"], phase="Phase 2", day=DAY(2026, 12, 7))
        pan = by_material(compose.lines(self.navkar, [compose.challan_group(self.city, "ch-5")], BILL_DAY))['Pan (16"X20") Phase-2']
        self.assertEqual((houses_of(pan)["420"]["quantity"], houses_of(pan)["420"]["qty_source"]), (None, ""))

    def test_missing_avni_count_leaves_quantity_empty(self):
        self.household("hh-6", "421")
        self.tracking("hh-6", bricks=None, uuid="tr-6")
        self.challan("ch-6", "126", ["hh-6"])
        bricks = by_material(compose.lines(self.vendor, [compose.challan_group(self.city, "ch-6")], BILL_DAY))["Bricks-230 Phase-1"]
        self.assertIsNone(houses_of(bricks)["421"]["quantity"])

    def test_house_of_another_vendor_is_left_out_of_its_lines(self):
        self.household("hh-7", "422")
        self.tracking("hh-7", p1_vendors=("Navkar hardware",), uuid="tr-7")
        self.challan("ch-7", "127", ["hh-1", "hh-7"])
        bricks = by_material(compose.lines(self.vendor, [compose.challan_group(self.city, "ch-7")], BILL_DAY))["Bricks-230 Phase-1"]
        self.assertEqual(sorted(houses_of(bricks)), ["415"])

    def test_billed_houses_are_left_out(self):
        bill = Invoice.objects.create(vendor=self.vendor, bill_number="OLD", bill_date=BILL_DAY, created_by=self.admin,
                                      modified_by=self.admin, status="entered")
        line = InvoiceLine.objects.create(invoice=bill, material=self.bricks, slum=self.slum, phase="p1", source="challan",
                                          rate=D("8.5"), gst_percent=D("5"))
        InvoiceHouse.objects.create(line=line, slum=self.slum, household_number="0415", material=self.bricks, phase="p1",
                                    quantity=D("230"), qty_source="avni")
        lines = by_material(compose.lines(self.vendor, [compose.challan_group(self.city, "ch-1")], BILL_DAY))
        self.assertEqual(sorted(houses_of(lines["Bricks-230 Phase-1"])), ["416"])
        self.assertEqual(sorted(houses_of(lines["Cement-4 Bags Phase-1"])), ["415", "416"])
        self.assertEqual(sorted(houses_of(by_material(compose.lines(
            self.vendor, [compose.challan_group(self.city, "ch-1")], BILL_DAY, invoice=bill))["Bricks-230 Phase-1"])),
            ["415", "416"])

    def test_shifted_house_billed_to_the_house_that_got_it(self):
        self.household("hh-3", "417")
        self.tracking("hh-3", uuid="tr-3", bricks=230)
        self.toilet_row("415", p1_material_shifted_to="417")
        self.challan("ch-3", "128", ["hh-1", "hh-3"])
        group = compose.challan_group(self.city, "ch-3")
        self.assertIn("A7", [r.code for r in group["houses"]["hh-1"]["problems"]])
        bricks = by_material(compose.lines(self.vendor, [group], BILL_DAY))["Bricks-230 Phase-1"]
        self.assertEqual(houses_of(bricks)["417"]["shifted_from"], "415")
        self.assertNotIn("415", houses_of(bricks))

    def test_sponsor_project_picked_when_only_one(self):
        bricks = by_material(compose.lines(self.vendor, [compose.challan_group(self.city, "ch-1")], BILL_DAY))["Bricks-230 Phase-1"]
        house = houses_of(bricks)["415"]
        self.assertEqual((house["sponsor"], house["sponsor_projects"], house["sponsor_project"]),
                         (self.hdfc, [self.project], self.project))


class GroupTests(BillCase):
    def test_ready_lists_only_challans_of_the_vendor_phase(self):
        found = {group["challan"]["number"]: group for group in compose.ready(self.city, self.vendor, BILL_DAY)}
        self.assertEqual((sorted(found), found["123"]["state"], found["123"]["waiting"]), (["123"], "ready", []))
        self.assertEqual([g["challan"]["number"] for g in compose.ready(self.city, self.navkar, BILL_DAY)], ["124"])

    def test_waiting_reasons_name_the_paper_and_the_house(self):
        seed()
        Item.objects.filter(kind="agreement", household_uuid="hh-2").update(status="waiting")
        Item.objects.filter(kind="challan", record_uuid="ch-1").update(status="waiting")
        group = {g["challan"]["number"]: g for g in compose.ready(self.city, self.vendor, BILL_DAY)}["123"]
        self.assertEqual(group["state"], "waiting")
        self.assertEqual(group["waiting"], ["Challan 123 of 05-Dec-2026 is not verified yet: waiting for the data team",
                                            "House 416: its agreement is not verified yet: waiting for the data team"])

    def test_challan_with_a_foreign_house_stops_only_that_house(self):
        other = make_slum(self.city, "Sanpada", "SN1")
        self.record("subject", "hh-9", number="900", slum=other)
        self.challan("ch-9", "129", ["hh-1", "hh-9"])
        self.paper("challan_house", "ch-9", "hh-1", number="415")
        group = compose.challan_group(self.city, "ch-9")
        self.assertIn("A8", [r.code for r in group["houses"]["hh-9"]["problems"]])
        self.assertEqual(group["houses"]["hh-1"]["problems"], [])

    def test_toilet_group_only_before_challan_from(self):
        self.household("hh-4", "430")
        self.daily("hh-4", {"Bricks": "Shree Sai Krupa Enterprises"}, p1_day=DAY(2026, 10, 5))
        self.household("hh-8", "431")
        self.tracking("hh-8", p1_day=DAY(2026, 12, 3), uuid="tr-8")
        group = compose.toilet_group(self.city, self.vendor, self.slum, "p1", BILL_DAY)
        self.assertEqual(sorted(h["number"] for h in group["houses"].values()), ["430"])
        self.assertEqual(group["source"], "toilet")

    def test_vendors_with_work_sorted_by_houses_ready(self):
        self.assertEqual([(vendor.name, count) for vendor, count in compose.vendors_with_work(self.city, BILL_DAY)],
                         [("Shree Sai Krupa Enterprises", 2), ("Navkar Hardware and Trading", 1)])
