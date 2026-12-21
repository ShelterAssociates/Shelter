from decimal import Decimal as D

from invoices import bills, compose
from invoices.models import AvniCount
from invoices.tests.support import DAY, add_rate, make_material
from invoices.tests.test_checks import CheckCase, TODAY
from survey.models import Record

OTHER = "Other"
TYPE_A = "Type A - 3 walls and 1 door wall"


class NotGivenCase(CheckCase):
    """Challan 130 of Phase 1 with 415 (Type A) and 416 (Type B), each with bricks, cement and sand; tests add more houses."""

    def setUp(self):
        super().setUp()
        self.sand = make_material("Sand-Bag Phase-1", "p1", "2", 5)
        add_rate(self.vendor, self.sand, "100", "5", DAY(2026, 11, 1), self.admin)
        AvniCount.objects.create(question="Number of river sand bags given", material=self.sand)
        for uuid in ("tr-hh-1", "tr-hh-2"):
            self.answer(Record.objects.get(external_id=uuid), "Number of river sand bags given", number=3)
        self.houses = ["hh-1", "hh-2"]
        self.paper("challan_house", "ch-4", "hh-1", number="415")
        self.paper("challan_house", "ch-4", "hh-2", number="416")

    def add(self, uuid, number, kit=TYPE_A, sand=3, **fields):
        self.household(uuid, number)
        entry = self.tracking(uuid, kit=kit, uuid="tr-" + uuid, **fields)
        if sand is not None:
            self.answer(entry, "Number of river sand bags given", number=sand)
        self.houses.append(uuid)
        self.paper("challan_house", "ch-4", uuid, number=number)
        self.paper("agreement", uuid, uuid, number=number)

    def group(self):
        self.challan("ch-4", "130", self.houses)
        self.paper("challan", "ch-4")
        return [g for g in compose.ready(self.city, self.vendor, TODAY) if g["challan"]["uuid"] == "ch-4"][0]

    def draft(self):
        self.group()
        return bills.build(self.form(groups=[{"challan": "ch-4"}]), self.accounts_user(), today=TODAY)

    def remark_codes(self, draft):
        return {remark.code: remark for remark in draft["remarks"]}

    def numbers(self, draft, material):
        return [(house["number"], house["quantity"]) for line in draft["lines"] if line["material"] == material
                for house in line["houses"]]


class OtherTests(NotGivenCase):
    def test_no_bricks_leaves_the_house_out_of_bricks_only(self):
        self.add("hh-3", "417", kit=OTHER, bricks=None, cement=4, sand=None)
        draft = self.draft()
        self.assertEqual(self.numbers(draft, self.bricks), [("415", D("230")), ("416", D("200"))])
        self.assertIn("417", [number for number, quantity in self.numbers(draft, self.cement)])
        remark = [r for r in draft["remarks"] if r.code == "A30" and "Bricks" in r.text][0]
        self.assertEqual(remark.kind, "remark")
        self.assertIn("not given to house 417", remark.text)
        self.assertEqual([r for r in draft["remarks"] if r.code in ("A14", "A17")], [])

    def test_a_zero_count_is_left_out_too(self):
        self.add("hh-3", "417", kit=OTHER, bricks=0, cement=4, sand=None)
        draft = self.draft()
        self.assertNotIn("417", [number for number, quantity in self.numbers(draft, self.bricks)])
        self.assertNotIn("A17", self.remark_codes(draft))

    def test_two_items_missing_for_one_house_are_each_left_out(self):
        self.add("hh-3", "417", kit=OTHER, bricks=None, cement=None, sand=None)
        group = self.group()
        self.assertEqual(group["state"], "ready")
        self.assertEqual({item["material"] for item in group["left_out"]},
                         {"Bricks-230 Phase-1", "Cement-4 Bags Phase-1", "Sand-Bag Phase-1"})

    def test_the_challan_is_ready_and_names_the_left_out_houses(self):
        self.add("hh-3", "417", kit=OTHER, bricks=None, cement=4, sand=3)
        group = self.group()
        self.assertEqual(group["state"], "ready")
        self.assertEqual(group["left_out"], [{"material": "Bricks-230 Phase-1", "houses": ["417"],
                                              "why": "Other: counts typed by hand"}])

    def test_a_negative_count_still_stops(self):
        self.add("hh-3", "417", kit=OTHER, bricks=-5, cement=4)
        self.assertIn("A17", self.remark_codes(self.draft()))

    def test_the_bill_money_counts_only_the_houses_that_got_bricks(self):
        self.add("hh-3", "417", kit=OTHER, bricks=None, cement=4)
        draft = self.draft()
        line = [line for line in draft["lines"] if line["material"] == self.bricks][0]
        self.assertEqual(line["figures"].quantity, D("430"))


class TypeATests(NotGivenCase):
    def test_a_missing_brick_count_is_a_mistake_that_stops_and_says_why(self):
        self.add("hh-3", "417", bricks=None)
        group = self.group()
        self.assertEqual(group["state"], "waiting")
        self.assertIn("Case 1 must have bricks, cement and sand counts in AVNI", " ".join(group["waiting"]))
        self.assertEqual(group["waiting_codes"], ["A32"])
        self.assertEqual(group["left_out"], [])

    def test_a_zero_brick_count_stops_the_challan(self):
        self.add("hh-3", "417", kit="Type B - 2 walls and 1 door wall", bricks=0)
        group = self.group()
        self.assertEqual((group["state"], "A32" in group["waiting_codes"]), ("waiting", True))

    def test_missing_cement_stops(self):
        self.add("hh-3", "417", cement=None)
        self.assertEqual(self.group()["state"], "waiting")

    def test_missing_sand_stops(self):
        self.add("hh-3", "417", sand=None)
        self.assertEqual(self.group()["state"], "waiting")

    def test_all_three_given_is_ready(self):
        self.add("hh-3", "417")
        self.assertEqual(self.group()["state"], "ready")

    def test_an_item_outside_the_three_may_be_left_out(self):
        from invoices.tests.support import make_material as make
        plaster = make("Ready-mix Plaster", "p1", "2", 6)
        add_rate(self.vendor, plaster, "300", "18", DAY(2026, 11, 1), self.admin)
        AvniCount.objects.create(question="Number of Pre mix plaster bags are given ?", material=plaster)
        self.add("hh-3", "417")
        group = self.group()
        self.assertEqual(group["state"], "ready")
        self.assertEqual(group["left_out"][0]["material"], "Ready-mix Plaster")
        self.assertEqual(group["left_out"][0]["houses"], ["415", "416", "417"])


class OldFormTests(NotGivenCase):
    def test_a_house_with_no_tracking_form_is_never_left_out_silently(self):
        self.household("hh-3", "417")
        self.daily("hh-3", {"Bricks": "Shree Sai Krupa Enterprises"}, p1_day=DAY(2026, 12, 5))
        self.houses.append("hh-3")
        self.paper("challan_house", "ch-4", "hh-3", number="417")
        self.paper("agreement", "hh-3", "hh-3", number="417")
        self.assertEqual(self.group()["state"], "waiting")



class FixTests(NotGivenCase):
    def test_a_house_that_got_crush_sand_is_not_listed_as_missing_river_sand(self):
        crush = make_material("Crush Sand", "p1", "2", 7)
        add_rate(self.vendor, crush, "90", "5", DAY(2026, 11, 1), self.admin)
        AvniCount.objects.create(question="Number of crush sand bags given", material=crush)
        self.add("hh-3", "417", sand=None)
        self.answer(Record.objects.get(external_id="tr-hh-3"), "Number of crush sand bags given", number=4)
        group = self.group()
        self.assertEqual(group["state"], "ready")
        self.assertEqual([item["material"] for item in group["left_out"]], [], "neither sand kind is noted as missing")

    def test_a_negative_count_is_not_hidden_by_a_second_question(self):
        self.add("hh-3", "417", kit=OTHER, sand=-5)
        self.answer(Record.objects.get(external_id="tr-hh-3"), "Number of sand bags given", number=10)
        AvniCount.objects.create(question="Number of sand bags given", material=self.sand)
        self.assertIn("A17", self.group()["waiting_codes"])

    def test_a_challan_where_nobody_got_the_vendors_items_still_shows_and_says_why(self):
        self.houses = []
        self.add("hh-3", "417", kit=OTHER, bricks=None, cement=None, sand=None)
        group = self.group()
        self.assertEqual((group["state"], group["waiting_codes"]), ("waiting", ["A33"]))
        self.assertIn("Nothing to bill", group["waiting"][0])

    def test_other_is_its_own_case_on_the_bill(self):
        from invoices import api
        self.add("hh-3", "417", kit=OTHER, bricks=None)
        line = [line for line in self.draft()["lines"] if line["material"] == self.cement][0]
        self.assertIn(["Other", ["417"]], api.cases(line["houses"], "p1"))
