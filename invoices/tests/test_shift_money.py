"""The money rule for shifted houses: every delivery is paid once, to the vendor who brought it, and every stop says what
clears it. Each test that expects a stop also does what the text says and sees the stop go."""


from invoices import api, bills, requests, sources
from invoices.models import InvoiceHouse, InvoiceLine
from invoices.tests.avni_support import DAY
from invoices.tests.support import make_material
from invoices.tests.test_extra_material_bills import BRICKS, FIRST, KRUPA, LATER, NAVKAR, D, ExtraCase, delivery, shift_note
from mastersheet.models import ToiletConstruction
from survey.models import Answer, Record
from verification.models import Item
from verification.services import facts

NOTE = "Shifted material (locked)"
SHIFT = DAY(2026, 12, 8)


class ShiftOnTheTrackingFormTests(ExtraCase):
    def test_a_challan_with_both_houses_pays_the_material_once(self):
        self.gave(self.giver, "hh-161")
        self.assertFalse(ToiletConstruction.objects.get(household_number="43").p1_material_shifted_to)
        self.served(self.original, "hh-43", "hh-161")
        draft = self.draft("ch-orig")
        self.assertEqual(self.got(draft), [("201", "161", D(130))])
        self.assertEqual(self.ready(self.vendor)["201"]["state"], "ready")
        self.assertIn("House 43: Phase 1 material was shifted to house 161; bill house 161 (left out of this bill)", self.said(draft, "A7"))

    def test_the_giving_house_is_not_billed_on_a_challan_of_its_own(self):
        self.shift()
        self.bill("ch-orig")
        self.challan("ch-43", "299", ["hh-43"], day=FIRST)
        self.paper("challan", "ch-43")
        self.paper("challan_house", "ch-43", "hh-43", number="43")
        self.assertEqual(self.got(self.draft("ch-43")), [])

    def test_two_receiving_houses_are_named(self):
        self.household("hh-162", "162")
        self.gave(self.giver, "hh-161", "hh-162")
        self.assertIn("House 43: Phase 1 material was shifted to houses 161, 162; bill those houses (left out of this bill)",
                      self.said(self.draft("ch-orig"), "A7"))

    def test_only_the_phase_that_went(self):
        self.answer(self.giver, "Phase 2 delivery date (latest)", day=FIRST)
        self.gave(self.giver, "hh-161", phase="Phase 2")
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "43", D(130))])
        self.assertEqual(list(sources.houses(self.slum.id)["hh-43"]["shifted_to"]), ["p2"])

    def test_new_material_after_the_shift_is_the_houses_own(self):
        self.gave(self.giver, "hh-161")
        self.set(self.giver, "Phase 1 delivery date (latest)", day=DAY(2026, 12, 11))
        self.assertEqual(sources.houses(self.slum.id)["hh-43"]["shifted_to"], {})

    def test_material_that_left_the_slum_is_billed_where_it_was_brought(self):
        """No house of this slum can take its place on the challan, so nobody else is ever billed for it."""
        self.gave(self.giver, where="Yes, Outside the Slum")
        self.set(self.giver, facts.CANCELLED_DATE, day=SHIFT)
        draft = self.draft("ch-orig")
        self.assertEqual((self.got(draft), self.said(draft, "A5", "stop")), ([("201", "43", D(130))], []))
        self.assertIn("House 43: Phase 1 material went to a house outside the slum on 08-Dec-2026. It is billed here, on its own "
                      "challan; do not bill it in the other slum too", self.said(draft, "A35", "remark"))
        self.bill("ch-orig")

    def test_a_challan_that_still_names_only_the_giving_house_is_shown_as_waiting(self):
        self.gave(self.giver, "hh-161")
        waiting = self.ready(self.vendor)["201"]
        self.assertEqual((waiting["state"], waiting["waiting_codes"]), ("waiting", ["A7"]))
        self.assertIn("House 43: Phase 1 material was shifted to house 161; challan 201 must name house 161 instead of 43 in AVNI "
                      "(Sanitation desk, Shifted houses)", waiting["waiting"])
        self.served(self.original, "hh-161")
        self.assertEqual(self.ready(self.vendor)["201"]["state"], "ready")
        self.bill("ch-orig")
        self.served(self.original, "hh-43")
        self.assertNotIn("201", self.ready(self.vendor), "paid already: nothing waits")


class TwoGiverCase(ExtraCase):
    """Houses 43 (130 bricks of Krupa) and 44 (100 of Navkar) both went to house 161."""
    vendor_44, day_44 = NAVKAR, FIRST

    def setUp(self):
        super().setUp()
        self.household("hh-44", "44")
        self.paper("agreement", "hh-44", "hh-44", number="44")
        self.second = self.tracking("hh-44", bricks=100, cement=None, kit="Other", p1_vendors=(self.vendor_44,), p1_day=self.day_44)
        self.extra_challan("ch-44", "244", self.day_44, houses=("hh-44",))
        self.paper("challan_house", "ch-44", "hh-161", number="161")

    def both(self, count=230):
        self.shift()
        self.gave(self.second, "hh-161", day=max(SHIFT, self.day_44))
        self.served(Record.objects.get(external_id="ch-44"), "hh-161")
        Answer.objects.filter(record=self.receiver, question__name__in=(NOTE, BRICKS, "Phase 1 vendors", "Phase 1 delivery date (latest)")).delete()
        self.answer(self.receiver, NOTE, text=shift_note(("hh-43", "43"), ("hh-44", "44")))
        self.answer(self.receiver, BRICKS, number=count)
        for name in sorted({KRUPA, self.vendor_44}):
            self.answer(self.receiver, "Phase 1 vendors", coded=name)
        self.answer(self.receiver, "Phase 1 delivery date (latest)", day=max(FIRST, self.day_44))


class TwoVendorsTests(TwoGiverCase):
    def test_each_vendor_gets_its_own_count(self):
        self.both()
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "161", D(130))])
        self.assertEqual(self.got(self.draft("ch-44", vendor=self.navkar)), [("244", "161", D(100))])
        self.assertEqual({number: group["state"] for number, group in self.ready(self.navkar).items() if number == "244"}, {"244": "ready"})
        self.bill("ch-orig")
        self.bill("ch-44", vendor=self.navkar)
        self.assertEqual(self.on_bills(), [("Navkar Hardware and Trading", "161", D(100)), (KRUPA, "161", D(130))])
        self.assertEqual(self.got(self.draft("ch-orig", "ch-44")), [])
        self.assertEqual(self.got(self.draft("ch-orig", "ch-44", vendor=self.navkar)), [])

    def test_in_the_other_order_and_opened_again(self):
        self.both()
        first = self.bill("ch-44", vendor=self.navkar)
        self.bill("ch-orig")
        self.bill("ch-44", vendor=self.navkar, invoice=first)
        self.assertEqual([row[2] for row in self.on_bills()], [D(100), D(130)])
        bills.cancel(first, self.accounts_user(), "Entered by mistake")
        self.assertEqual(self.got(self.draft("ch-44", vendor=self.navkar)), [("244", "161", D(100))])

    def test_the_page_names_the_giving_house_and_a_request_reads_its_count(self):
        self.both()
        saved = self.bill("ch-44", vendor=self.navkar)
        line, = [api.line_json(line) for line in self.draft("ch-44", vendor=self.navkar, invoice=saved)["lines"]]
        self.assertEqual((line["houses"][0]["extra"], line["houses"][0]["shifted_from"]),
                         ({"key": "from-44", "short": "from house 44", "text": "from house 44"}, "44"))
        asked = requests.ask_change(self.accounts_user(), saved, {
            "house": "hh-161", "what": "quantity", "material": self.bricks.id, "asked_value": "110", "note": "", "extra": "from-44"})
        self.assertEqual((asked.current_value, requests.avni_value(asked)), ("100", "100"))
        self.set(self.second, BRICKS, number=110)
        self.set(self.receiver, BRICKS, number=240)
        self.assertEqual(requests.avni_value(asked), "110")

    def test_one_challan_for_both(self):
        self.both()
        self.served(Record.objects.get(external_id="ch-44"))
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "161", D(130))])
        self.assertEqual(self.got(self.draft("ch-orig", vendor=self.navkar)), [("201", "161", D(100))])

    def test_one_of_them_was_billed_before_the_shift(self):
        self.bill("ch-44", vendor=self.navkar)
        self.both()
        self.assertEqual(self.got(self.draft("ch-44", vendor=self.navkar)), [])
        self.assertEqual(self.got(self.draft("ch-orig", "ch-44")), [("201", "161", D(130))])

    def test_both_were_billed_before_the_shift(self):
        self.bill("ch-44", vendor=self.navkar)
        self.bill("ch-orig")
        self.both()
        for vendor in (self.vendor, self.navkar):
            self.assertEqual(self.got(self.draft("ch-orig", "ch-44", vendor=vendor)), [])

    def test_the_material_goes_on_to_a_third_house(self):
        self.both()
        self.bill("ch-orig")
        self.household("hh-200", "200")
        last = self.tracking("hh-200", bricks=230, cement=None, kit="Other", p1_vendors=(KRUPA, NAVKAR))
        self.answer(last, NOTE, text=shift_note(("hh-161", "161")))
        self.paper("agreement", "hh-200", "hh-200", number="200")
        for challan in ("ch-orig", "ch-44"):
            self.paper("challan_house", challan, "hh-200", number="200")
            self.served(Record.objects.get(external_id=challan), "hh-200")
        self.gave(self.receiver, "hh-200", day=DAY(2026, 12, 10))
        self.assertEqual(self.got(self.draft("ch-orig", "ch-44")), [])
        self.assertEqual(self.got(self.draft("ch-orig", "ch-44", vendor=self.navkar)), [("201", "200", D(100))], "one of the two "
                         "challans of that day")

    def test_one_giving_house_was_split_the_rest_says_how_much(self):
        self.household("hh-162", "162")
        self.both(count=150)            # 50 of house 43's 130, and all of house 44's 100
        self.gave(self.giver, "hh-161", "hh-162")
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "161", D(50))])
        self.assertEqual(self.got(self.draft("ch-44", vendor=self.navkar)), [("244", "161", D(100))])

    def test_a_wrong_count_is_not_taken_for_the_share_of_a_house_that_was_split(self):
        """House 43's 130 went to 161 (50) and 162 (80); 161 says 157 where 150 is right."""
        self.household("hh-162", "162")
        other = self.tracking("hh-162", bricks=80, cement=None, kit="Other", p1_vendors=(KRUPA,))
        self.answer(other, NOTE, text=shift_note(("hh-43", "43")))
        self.both(count=157)
        self.gave(self.giver, "hh-161", "hh-162")
        self.assertIn("came from house 43 (50) and house 44 (100), together 150, but house 161 says 157", self.refused("ch-orig"))
        self.set(self.receiver, BRICKS, number=150)
        self.bill("ch-orig")
        self.assertEqual(self.on_bills(), [(KRUPA, "161", D(50))])

    def test_counts_that_do_not_add_up_stop_until_one_is_corrected(self):
        self.both(count=240)
        for vendor, challan in ((self.vendor, "ch-orig"), (self.navkar, "ch-44")):
            self.assertIn("House 161: Bricks-230 Phase-1 came from house 43 (130) and house 44 (100), together 230, but house 161 says "
                          "240. Correct the count of the house that is wrong in AVNI", self.refused(challan, vendor=vendor))
        self.assertEqual(self.ready(self.navkar)["244"]["waiting_codes"], ["A35"])
        self.set(self.second, BRICKS, number=110)
        self.assertEqual(self.got(self.draft("ch-44", vendor=self.navkar)), [("244", "161", D(110))])
        self.bill("ch-44", vendor=self.navkar)
        self.bill("ch-orig")

    def test_a_giving_house_without_an_entry_stops_until_it_has_one(self):
        self.both()
        self.second.delete()
        self.assertIn("House 161: its Phase 1 material came from several houses, and the Tracking entry of house 44 does not say that it "
                      "gave Phase 1 to house 161. Enter it in AVNI (what it got, and where it went)", self.refused("ch-orig"))
        self.assertEqual(self.ready(self.navkar)["244"]["waiting_codes"], ["A35"])
        self.second = self.tracking("hh-44", bricks=100, cement=None, kit="Other", p1_vendors=(NAVKAR,))
        self.gave(self.second, "hh-161")
        self.bill("ch-orig")
        self.bill("ch-44", vendor=self.navkar)
        self.assertEqual([row[2] for row in self.on_bills()], [D(100), D(130)])

    def test_a_giving_house_that_started_again_is_read_from_its_older_entry(self):
        self.both()
        self.tracking("hh-44", bricks=77, cement=None, kit="Other", p1_vendors=(KRUPA,), p1_day=DAY(2026, 12, 15), uuid="tr-new",
                      when=DAY(2026, 12, 15))
        self.assertEqual(self.got(self.draft("ch-44", vendor=self.navkar)), [("244", "161", D(100))])

    def test_a_bill_from_before_this_with_everything_on_one_vendor(self, **kept):
        self.both()
        saved = self.bill("ch-orig")
        InvoiceHouse.objects.filter(line__invoice=saved).update(quantity=D(230), repeat_reason="", shifted_from="",
                                                                verified_at_save=dict(kept, problems=[]))
        self.assertIn("House 161: bill B/1 (Shree Sai Krupa Enterprises) has 230 Bricks-230 Phase-1 for house 161, with what Navkar hardware brought. "
                      "Open that bill and save it again, or cancel it", self.refused("ch-44", vendor=self.navkar, number="B/2"))
        self.bill("ch-orig", invoice=saved)
        self.bill("ch-44", vendor=self.navkar, number="B/2")
        self.assertEqual([row[2] for row in self.on_bills()], [D(100), D(130)])


    def test_the_same_when_it_says_which_houses_gave(self):
        self.test_a_bill_from_before_this_with_everything_on_one_vendor(came_from=["43", "44"])


class OneVendorTwoGiversTests(TwoGiverCase):
    vendor_44 = KRUPA

    def test_one_challan_or_two_of_one_day_give_one_line_as_before(self):
        self.both()
        saved = self.bill("ch-orig", "ch-44")
        self.assertEqual(self.on_bills(), [(KRUPA, "161", D(230))])
        self.assertEqual(InvoiceHouse.objects.get(line__invoice=saved).repeat_reason, "")

    def test_only_the_other_house_was_billed(self):
        self.bill("ch-orig")
        self.both()
        self.assertEqual(self.got(self.draft("ch-orig", "ch-44")), [("201", "161", D(100))])
        self.bill("ch-orig", number="B/2")
        self.assertEqual([row[2] for row in self.on_bills()], [D(100), D(130)])
        self.assertEqual(self.got(self.draft("ch-orig", "ch-44")), [])

    def test_counts_that_do_not_add_up_need_nobody_when_nothing_was_billed(self):
        self.both(count=240)
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "161", D(240))])

    def test_but_they_do_when_one_house_was_billed(self):
        self.bill("ch-orig")
        self.both(count=240)
        self.assertIn("Correct the count of the house that is wrong in AVNI", self.refused("ch-44", number="B/2"))
        self.set(self.receiver, BRICKS, number=230)
        self.bill("ch-44", number="B/2")
        self.assertEqual([row[2] for row in self.on_bills()], [D(100), D(130)])


class OneVendorTwoDaysTests(TwoGiverCase):
    vendor_44, day_44 = KRUPA, DAY(2026, 12, 11)

    def test_each_challan_pays_its_own_delivery(self):
        self.both()
        draft = self.draft("ch-orig", "ch-44")
        self.assertEqual((self.got(draft), self.said(draft, "A6")), ([("201", "161", D(130)), ("244", "161", D(100))], []))
        saved = self.bill("ch-orig", "ch-44", bill_date="2026-12-12")
        self.bill("ch-orig", "ch-44", invoice=saved, bill_date="2026-12-12", transport="10")
        self.assertEqual([row[2] for row in self.on_bills()], [D(100), D(130)])

    def test_one_part_billed_and_the_rest_moved_on_with_an_entry_missing(self):
        """House 44 was billed, then both parts went to 161 and on to 200, and house 44's entry is lost: 130 is not paid yet."""
        self.bill("ch-44", bill_date="2026-12-12")
        self.both()
        self.household("hh-200", "200")
        last = self.tracking("hh-200", bricks=230, cement=None, kit="Other", p1_vendors=(KRUPA,), p1_day=self.day_44)
        self.answer(last, NOTE, text=shift_note(("hh-161", "161")))
        self.paper("agreement", "hh-200", "hh-200", number="200")
        self.paper("challan_house", "ch-orig", "hh-200", number="200")
        self.served(self.original, "hh-200")
        self.gave(self.receiver, "hh-200", day=DAY(2026, 12, 13))
        entry = self.second.external_id
        self.second.delete()
        self.assertIn("the Tracking entry of house 44 does not say that it gave Phase 1 to house 161",
                      self.refused("ch-orig", number="B/2", bill_date="2026-12-12"))
        self.second = self.tracking("hh-44", uuid=entry, bricks=100, cement=None, kit="Other", p1_vendors=(KRUPA,), p1_day=self.day_44)
        self.gave(self.second, "hh-161", day=self.day_44)
        self.bill("ch-orig", number="B/2", bill_date="2026-12-12")
        self.assertEqual([row[1:] for row in self.on_bills()], [("200", D(130)), ("44", D(100))])

    def test_an_earlier_challan_is_no_wrong_date_when_an_entry_is_missing(self):
        self.both()
        self.second.delete()
        self.assertEqual(self.said(self.draft("ch-orig"), "A6"), [])
        self.bill("ch-orig", bill_date="2026-12-12")
        self.assertEqual(self.on_bills(), [(KRUPA, "161", D(230))])


class WhichDeliveryTests(ExtraCase):
    def test_a_near_delivery_of_the_vendor_does_not_block_the_one_of_the_day(self):
        nine, eleven = LATER, DAY(2026, 12, 11)
        self.usual(delivery(nine, 71), delivery(eleven, 55, vendors=(KRUPA,)), delivery(eleven, 94))
        self.extra_challan("ch-b", "203", eleven)
        self.extra_challan("ch-c", "204", eleven)
        self.bill("ch-extra", vendor=self.navkar)
        self.bill("ch-c", vendor=self.navkar, number="B/2", bill_date="2026-12-11")
        self.bill("ch-b", number="B/3", bill_date="2026-12-11")
        self.assertEqual([row[2] for row in self.on_bills()], [D(71), D(94), D(55)])

    def test_two_of_one_vendor_and_one_of_another_on_one_day(self):
        self.usual(delivery(count=40), delivery(count=55, vendors=(KRUPA,)), delivery(count=25))
        self.assertIn("fits 2 deliveries", self.refused("ch-extra", vendor=self.navkar))
        self.extra_challan("ch-b", "203", LATER)
        self.extra_challan("ch-c", "204", LATER)
        self.assertEqual(sorted(row[2] for row in self.got(self.draft("ch-extra", "ch-b", "ch-c", vendor=self.navkar))), [D(25), D(40)])
        for number, challan in enumerate(("ch-extra", "ch-b", "ch-c")):
            for vendor in (self.vendor, self.navkar):
                if self.got(self.draft(challan, vendor=vendor)):
                    self.bill(challan, vendor=vendor, number="B/{}".format(number))
        self.assertEqual([row[2] for row in self.on_bills()], [D(25), D(40), D(55)])

    def test_a_wrong_challan_date_stops_until_it_is_right(self):
        six = DAY(2026, 12, 6)
        self.shift()
        self.extra(delivery(six, vendors=(KRUPA,)))
        self.extra_challan(day=six)
        self.set(self.original, "Delivery date", day=six)
        self.assertIn("correct the dates in AVNI so that each challan fits one", self.refused("ch-orig"))
        self.set(self.original, "Delivery date", day=FIRST)
        self.bill("ch-orig", "ch-extra")
        self.assertEqual([row[2] for row in self.on_bills()], [D(40), D(130)])

    def test_one_vendor_per_delivery_clears_the_two_vendor_stop(self):
        self.usual(delivery(vendors=(KRUPA, NAVKAR)))
        self.assertIn("one vendor for each delivery", self.refused("ch-extra", vendor=self.navkar))
        self.extra(delivery(count=30), delivery(count=10, vendors=(KRUPA,)))
        self.bill("ch-extra", vendor=self.navkar)
        self.assertEqual(self.on_bills()[0][2], D(30))


class MiddleHouseTests(ExtraCase):
    def test_the_extra_of_a_cancelled_house_that_shifted_its_material_on_is_paid(self):
        self.usual()
        self.household("hh-200", "200")
        self.gave(self.receiver, "hh-200", day=DAY(2026, 12, 10))
        self.set(self.receiver, facts.CANCELLED_DATE, day=DAY(2026, 12, 10))
        draft = self.draft("ch-extra", vendor=self.navkar)
        self.assertEqual((self.got(draft), self.said(draft, "A5", "stop")), ([("202", "161", D(40))], []))
        self.bill("ch-extra", vendor=self.navkar)

    def test_an_extra_of_the_same_day_and_vendor_as_the_material_that_went_on(self):
        self.shift()
        self.extra(delivery(FIRST, vendors=(KRUPA,)))
        self.extra_challan(day=FIRST)
        self.household("hh-200", "200")
        self.gave(self.receiver, "hh-200", day=DAY(2026, 12, 10))
        self.served(self.original, "hh-200")
        self.assertEqual(self.got(self.draft("ch-extra")), [("202", "161", D(40))])
        self.assertEqual(self.ready(self.vendor)["202"]["state"], "ready")

    def test_the_extra_of_a_house_that_is_only_cancelled_still_stops(self):
        self.usual()
        self.set(self.receiver, facts.CANCELLED_DATE, day=DAY(2026, 12, 10))
        self.assertIn("the agreement is cancelled", self.refused("ch-extra", vendor=self.navkar))


class ShiftTakenBackTests(ExtraCase):
    def undone(self, copied=False):
        """161 was billed by a bill that does not say whose material it was; then the shift is taken back."""
        self.shift()
        saved = self.bill("ch-orig")
        InvoiceHouse.objects.filter(line__invoice=saved).update(verified_at_save={"problems": []}, shifted_from="")
        if copied:
            InvoiceLine.objects.filter(invoice=saved).update(challan_uuid="", challan_date=None)
        Item.objects.filter(kind="challan_house", record_uuid="ch-orig", household_uuid="hh-161").update(status="withdrawn")   # as the nightly check does
        self.kept(self.giver)
        for question in (NOTE, BRICKS, "Phase 1 delivery date (latest)", "Phase 1 vendors"):
            Answer.objects.filter(record=self.receiver, question__name=question).delete()
        self.toilet("161")
        self.served(self.original, "hh-43")
        return saved

    def toilet(self, number):
        ToiletConstruction.objects.filter(household_number=number).delete()

    TEXT = ("House 43: bill B/1 (Shree Sai Krupa Enterprises) has the same Bricks-230 Phase-1 (130) for house 161, which has none in AVNI now. "
            "Cancel that bill or save it again with house 43; if house 161 did get its own, enter that in AVNI")

    def test_the_first_house_is_not_paid_again(self):
        saved = self.undone()
        self.assertIn(self.TEXT, self.refused("ch-orig", number="B/2"))
        self.assertEqual(self.ready(self.vendor)["201"]["waiting_codes"], ["A35"])
        self.bill("ch-orig", invoice=saved)
        self.assertEqual(self.on_bills(), [(KRUPA, "43", D(130))])

    def test_nor_after_a_copied_bill(self):
        saved = self.undone(copied=True)
        self.assertIn(self.TEXT, self.refused("ch-orig", number="B/2"))
        bills.cancel(saved, self.accounts_user(), "Entered by mistake")
        self.bill("ch-orig", number="B/2")

    def test_a_house_with_its_own_material_in_avni_blocks_nobody(self):
        self.undone(copied=True)
        self.set(self.receiver, "Phase 1 delivery date (latest)", day=FIRST)
        self.bill("ch-orig", number="B/2")

    def test_material_that_came_after_the_copied_bill_is_not_on_it(self):
        saved = self.undone(copied=True)
        type(saved).objects.filter(pk=saved.pk).update(bill_date=DAY(2026, 12, 1))
        self.bill("ch-orig", number="B/2")


class RemovedExtraTests(ExtraCase):
    def setUp(self):
        super().setUp()
        self.usual()
        self.saved = self.bill("ch-extra", vendor=self.navkar)
        self.day = DAY(2026, 12, 10)
        self.extra(delivery(self.day, 40))
        self.extra_challan("ch-new", "210", self.day)

    def test_a_new_one_with_the_same_count_is_not_called_paid(self):
        self.assertIn("House 161: bill B/1 (Navkar Hardware and Trading) has extra Bricks-230 Phase-1 of 09-Dec-2026 that AVNI no longer shows. If "
                      "this delivery of 10-Dec-2026 is the same one, save that bill again with this challan; if both came, enter the one of "
                      "09-Dec-2026 in AVNI again; if that one never came, cancel that bill",
                      self.refused("ch-new", vendor=self.navkar, number="B/2"))
        self.assertEqual(self.ready(self.navkar)["210"]["waiting_codes"], ["A35"])

    def test_another_one_that_took_its_place_in_the_list(self):
        self.extra(delivery(self.day, 55, on=LATER))
        self.assertIn("that AVNI no longer shows", self.refused("ch-new", vendor=self.navkar, number="B/2"))

    def test_the_same_one(self):
        self.bill("ch-new", vendor=self.navkar, invoice=self.saved)
        self.assertEqual(self.got(self.draft("ch-new", vendor=self.navkar)), [])
        self.assertNotIn("210", self.ready(self.navkar))
        self.assertEqual([row[2] for row in self.on_bills()], [D(40)])

    def test_both_came(self):
        self.extra(delivery(), delivery(self.day, 40))
        self.bill("ch-new", vendor=self.navkar, number="B/2")
        self.assertEqual([row[2] for row in self.on_bills()], [D(40), D(40)])

    def test_the_first_never_came(self):
        bills.cancel(self.saved, self.accounts_user(), "Entered by mistake")
        self.bill("ch-new", vendor=self.navkar, number="B/2")


class GivingHouseStartsAgainTests(ExtraCase):
    def setUp(self):
        super().setUp()
        self.saved = self.bill("ch-orig")
        self.shift()
        self.day = DAY(2026, 12, 11)
        self.tracking("hh-43", bricks=90, cement=None, kit="Other", p1_day=self.day, uuid="tr-new", when=self.day)
        self.challan("ch-new", "300", ["hh-43"], day=self.day)
        self.paper("challan", "ch-new")
        self.paper("challan_house", "ch-new", "hh-43", number="43")

    def test_its_new_material_is_not_called_paid(self):
        self.assertIn("House 43: bill B/1 (Shree Sai Krupa Enterprises) has the Bricks-230 Phase-1 that went to house 161 since; the new material of "
                      "11-Dec-2026 is not paid. Save that bill again with the challan that now names house 161, then this one can be billed",
                      self.refused("ch-new", number="B/2", bill_date="2026-12-11"))
        self.assertEqual(self.ready(self.vendor)["300"]["waiting_codes"], ["A35"])

    def test_a_copied_bill_does_not_say_which_of_the_two_it_is_for(self):
        InvoiceLine.objects.update(challan_uuid="", challan_date=None)
        type(self.saved).objects.update(bill_date=DAY(2026, 12, 15))
        self.assertIn("which names no challan. House 43 got material twice, and it cannot be told which one that bill is for: cancel it and enter "
                      "it again with its challan", self.refused("ch-new", number="B/2", bill_date="2026-12-11"))
        bills.cancel(self.saved, self.accounts_user(), "Entered by mistake")
        self.bill("ch-orig", number="B/2")
        self.bill("ch-new", number="B/3", bill_date="2026-12-11")

    def test_saving_the_first_bill_again_clears_it(self):
        self.bill("ch-orig", invoice=self.saved)
        self.bill("ch-new", number="B/2", bill_date="2026-12-11")
        self.assertEqual(self.on_bills(), [(KRUPA, "161", D(130)), (KRUPA, "43", D(90))])


class OldBillWithOtherItemNamesTests(ExtraCase):
    """House 43 was billed on the old screen, which calls its item differently ("Crush Sand 2"); then its material went to 161."""

    def setUp(self):
        super().setUp()
        self.old = self.bill("ch-orig", number="OLD/1")
        other = make_material("Bricks 2", "p1", "3", 9)
        type(self.old).objects.filter(pk=self.old.pk).update(source="copied")
        InvoiceLine.objects.update(challan_uuid="", challan_number="", challan_date=None, material=other)
        InvoiceHouse.objects.update(material=other)
        self.shift()

    def old_bill(self, **fields):
        type(self.old).objects.filter(pk=self.old.pk).update(**fields)

    def test_the_receiving_house_is_not_billed_again(self):
        draft = self.draft("ch-orig")
        self.assertEqual(self.got(draft), [])
        self.assertIn("House 161: its Phase 1 material came from house 43 and is already on bill OLD/1 (Shree Sai Krupa Enterprises), so "
                      "Bricks-230 Phase-1 is not billed again. Is it missing there? Add it to that bill in the old screen", self.said(draft, "A1"))
        self.assertNotIn("201", self.ready(self.vendor))

    def test_nor_when_the_material_moved_on_once_more(self):
        self.household("hh-162", "162")
        last = self.tracking("hh-162", bricks=130, cement=None, kit="Other")
        self.answer(last, NOTE, text=shift_note(("hh-161", "161")))
        self.gave(self.receiver, "hh-162")
        self.served(self.original, "hh-162")
        self.assertEqual(self.got(self.draft("ch-orig")), [])

    def test_a_bill_from_before_the_challan_does_not_hold_it(self):
        self.old_bill(bill_date=DAY(2026, 12, 1))
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "161", D(130))])

    def test_a_bill_of_another_vendor_does_not_hold_it(self):
        self.old_bill(vendor=self.navkar)
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "161", D(130))])

    def test_a_person_decides_when_the_giving_house_got_new_material_before_the_bill(self):
        self.set(self.giver, "Phase 1 delivery date (latest)", day=DAY(2026, 12, 11))
        self.old_bill(bill_date=DAY(2026, 12, 15))
        self.assertIn("House 43 got material twice, and it cannot be told which one that bill is for", self.refused("ch-orig", number="B/2"))
        self.old_bill(bill_date=DAY(2026, 12, 9))
        self.assertEqual(self.got(self.draft("ch-orig")), [])

    def test_a_saved_bill_keeps_the_receiving_house(self):
        self.old_bill(bill_date=DAY(2026, 12, 1))
        saved = self.bill("ch-orig", number="B/2")
        self.old_bill(bill_date=DAY(2026, 12, 6))
        self.assertEqual(self.got(self.draft("ch-orig", invoice=saved, bill_number="B/2")), [("201", "161", D(130))])


class OlderBillOfTheGivingHouseTests(ExtraCase):
    def setUp(self):
        super().setUp()
        self.saved = self.bill("ch-orig")
        self.old = DAY(2026, 11, 10)
        InvoiceLine.objects.update(challan_uuid="ch-old", challan_number="150", challan_date=self.old)
        self.shift()

    def test_it_stops_until_the_older_delivery_is_in_the_register(self):
        self.assertIn("If it is the same delivery, correct the date in AVNI; if house 43 got both, its challan of 10-Nov-2026 must be in the delivery "
                      "register with house 43", self.refused("ch-orig", number="B/2"))
        self.challan("ch-old", "150", ["hh-43"], day=self.old)
        self.bill("ch-orig", number="B/2")

    def test_or_until_the_dates_agree(self):
        self.challan("ch-old", "150", ["hh-43"], day=FIRST)
        InvoiceLine.objects.update(challan_date=FIRST)
        self.assertEqual(self.got(self.draft("ch-orig")), [])
