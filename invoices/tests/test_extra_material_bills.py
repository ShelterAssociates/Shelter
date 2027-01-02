"""Shifted and extra material on bills: each vendor is paid once, exactly for what that vendor brought.

House 161 got the Phase 1 of house 43 (130 bricks of Krupa, 05-Dec) and later 40 more bricks. Challan 201 is the original
one, changed to house 161; challan 202 is the extra one."""

import json
from decimal import Decimal as D
from unittest import mock

from avni.sync.program_encounters import save_tracking
from django.db import transaction
from django.db.models import Q

from invoices import bills, compose, requests, sources
from invoices.models import BOTH, TRIAL, AvniVendorName, ChangeRequest, InvoiceHouse, InvoiceLine
from invoices.tests.avni_support import DAY
from invoices.tests.support import NOW, add_rate, make_vendor
from invoices.tests.test_checks import TODAY, CheckCase
from invoices.tests.test_switch import set_switch
from mastersheet.models import ToiletConstruction
from mastersheet.sheet import visits
from survey.models import Answer, Record
from verification.models import Item
from verification.services import facts

KRUPA, NAVKAR = "Shree Sai Krupa Enterprises", "Navkar hardware"
BRICKS, CEMENT = "Number of bricks given", "Number of cement bags given"
FIRST, LATER = DAY(2026, 12, 5), DAY(2026, 12, 9)


def delivery(day=LATER, count=40, vendors=(NAVKAR,), on=None, items=("Bricks",), qty=None):
    return {"on": (on or day).isoformat(), "d": day.isoformat(), "items": list(items),
            "qty": qty if qty is not None else {BRICKS: count}, "vendors": list(vendors)}


def shift_note(*givers, day=FIRST, shifted_on=DAY(2026, 12, 8)):
    return json.dumps({"v": 1, "ph": {"Phase 1": {"d": day.isoformat(), "sole": True, "qty": {BRICKS: 130}, "vendors": [KRUPA], "src": [
        {"u": uuid, "n": number, "sd": shifted_on.isoformat() if shifted_on else None} for uuid, number in givers]}}})


class ExtraCase(CheckCase):
    def setUp(self):
        super().setUp()
        add_rate(self.navkar, self.bricks, "9", "0", DAY(2026, 11, 1), self.admin)
        self.household("hh-43", "43")
        self.household("hh-161", "161")
        self.giver = self.tracking("hh-43", bricks=130, cement=None, kit="Other")
        self.receiver = self.tracking("hh-161", bricks=130, cement=None, kit="Other")
        self.answer(self.receiver, "Shifted material (locked)", text=shift_note(("hh-43", "43")))
        self.original = self.challan("ch-orig", "201", ["hh-43"], day=FIRST)
        self.paper("challan", "ch-orig")
        for uuid, number in (("hh-43", "43"), ("hh-161", "161")):
            self.paper("agreement", uuid, uuid, number=number)
            self.paper("challan_house", "ch-orig", uuid, number=number)

    def shift(self):
        """House 43's Phase 1 goes to 161, and the original challan now names 161."""
        self.gave(self.giver, "hh-161")
        self.served(self.original, "hh-161")

    def gave(self, entry, *houses, day=DAY(2026, 12, 8), phase="Phase 1", where="Yes, Within the Slum"):
        """A house's Tracking entry says where its material went, saved through the real sync."""
        self.kept(entry)
        self.answer(entry, facts.SHIFTED, coded=where)
        self.answer(entry, "Date material shifted", day=day)
        for house in houses:
            self.answer(entry, phase + " material shifted to", text=house)
        self.synced(entry)

    def kept(self, entry):
        """The shift is taken back: the entry no longer says it."""
        Answer.objects.filter(record=entry).filter(Q(question__name__in=(facts.SHIFTED, "Date material shifted"))
                                                   | Q(question__name__endswith="material shifted to")).delete()
        self.synced(entry)

    def set(self, entry, question, **value):
        Answer.objects.filter(record=entry, question__name=question).delete()
        if value:
            self.answer(entry, question, **value)
        self.synced(entry)

    def synced(self, entry):
        """What the nightly sync writes on the toilet row for this entry."""
        observations = {}
        for question, listed in visits.answers([entry.id])[entry.id].items():
            values = [value.isoformat() if hasattr(value, "isoformat") else value for value in listed]
            observations[question] = values if question.endswith("shifted to") or question.endswith("vendors") else values[0]
        number = Record.objects.get(external_id=entry.subject_external_id).household_number
        with mock.patch("avni.sync.program_encounters.slum_and_city_ids", return_value=(self.slum.id, self.city.id)):
            save_tracking(observations, self.slum.name, number, entry.external_id)

    def served(self, challan, *houses):
        Answer.objects.filter(record=challan, question__name="Households served").delete()
        for house in houses:
            self.answer(challan, "Households served", text=house)

    def extra(self, *listed):
        Answer.objects.filter(record=self.receiver, question__name="Phase 1 extra deliveries").delete()
        if listed:
            self.answer(self.receiver, "Phase 1 extra deliveries", text=json.dumps({"v": 1, "list": list(listed)}))

    def extra_challan(self, uuid="ch-extra", number="202", day=LATER, houses=("hh-161",)):
        found = self.challan(uuid, number, list(houses), day=day)
        self.paper("challan", uuid)
        for house in houses:
            self.paper("challan_house", uuid, house, number="161")
        return found

    def usual(self, *listed):
        self.shift()
        self.extra(*(listed or (delivery(),)))
        self.extra_challan()

    def draft(self, *challans, vendor=None, **fields):
        invoice = fields.pop("invoice", None)
        return bills.build(self.form(vendor=vendor, groups=[{"challan": uuid} for uuid in challans], **fields),
                           self.accounts_user(), invoice, today=TODAY)

    def got(self, draft):
        """[(challan number, house, quantity)] of the bricks."""
        return [(line["challan"]["number"], house["number"], house["quantity"]) for line in draft["lines"]
                if line["material"] == self.bricks for house in line["houses"]]

    def said(self, draft, code, kind=None):
        return [remark.text for remark in draft["remarks"] if remark.code == code and kind in (None, remark.kind)]

    def bill(self, *challans, vendor=None, number="B/1", finish=True, invoice=None, **fields):
        form = self.form(vendor=vendor, groups=[{"challan": uuid} for uuid in challans], bill_number=number, **fields)
        if invoice is not None:
            form["version"] = invoice.version
        shown = bills.build(form, self.accounts_user(), invoice, today=TODAY)
        total, form["moved"] = shown["figures"].system_total, [change["key"] for change in shown["moved"]]
        try:
            return bills.save(dict(form, bill_total=str(total)), self.accounts_user(), invoice, finish=finish, today=TODAY)[0]
        except bills.Refused as refused:
            refused.args = (" | ".join([refused.message] + [remark.text for remark in refused.remarks]),)
            raise

    def on_bills(self):
        return sorted((row.line.invoice.vendor.name, row.household_number, row.quantity) for row in
                      InvoiceHouse.objects.filter(is_active=True, material=self.bricks).select_related("line__invoice__vendor"))

    def refused(self, *args, **kwargs):
        with self.assertRaises(bills.Refused) as caught:
            self.bill(*args, **kwargs)
        return " | ".join([caught.exception.message] + [remark.text for remark in caught.exception.remarks])

    def ready(self, vendor):
        return {group["challan"]["number"]: group for group in compose.ready(self.city, vendor, TODAY)}


class TwoVendorTests(ExtraCase):
    def test_each_vendor_is_billed_for_what_it_brought(self):
        self.usual()
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "161", D(130))])
        self.assertEqual(self.got(self.draft("ch-extra", vendor=self.navkar)), [("202", "161", D(40))])
        self.bill("ch-orig")
        self.bill("ch-extra", vendor=self.navkar)
        self.assertEqual([row[2] for row in self.on_bills()], [D(40), D(130)])

    def test_the_house_facts_keep_the_normal_count(self):
        self.usual()
        house = sources.houses(self.slum.id)["hh-161"]
        self.assertEqual(house["counts"][self.bricks.id], D(130))
        self.assertEqual([one["counts"] for one in house["extra"]["p1"]], [{self.bricks.id: D(40)}])
        self.assertEqual(sources.houses(self.slum.id)["hh-1"]["extra"], {})

    def test_neither_vendor_is_offered_the_other_ones_challan(self):
        self.usual()
        self.assertEqual({number: group["state"] for number, group in self.ready(self.vendor).items()}, {"123": "ready", "201": "ready"})
        self.assertEqual({number: group["state"] for number, group in self.ready(self.navkar).items() if number != "124"},
                         {"202": "ready"})

    def test_picking_the_other_vendors_challan_bills_nothing_of_it(self):
        self.usual()
        self.assertEqual(self.got(self.draft("ch-orig", "ch-extra")), [("201", "161", D(130))])
        self.assertEqual(self.got(self.draft("ch-orig", "ch-extra", vendor=self.navkar)), [("202", "161", D(40))])

    def test_dates_that_fit_both_deliveries_are_told_apart_by_the_nearest_day_and_the_vendor(self):
        near = DAY(2026, 12, 6)
        self.shift()
        self.extra(delivery(near))
        self.extra_challan(day=near)
        self.assertEqual(self.got(self.draft("ch-orig", "ch-extra")), [("201", "161", D(130))])
        self.assertEqual(self.got(self.draft("ch-orig", "ch-extra", vendor=self.navkar)), [("202", "161", D(40))])

    def test_a_challan_a_day_late_is_still_the_extras(self):
        self.shift()
        self.extra(delivery(DAY(2026, 12, 6)))
        self.extra_challan(day=DAY(2026, 12, 7))
        self.assertEqual(self.got(self.draft("ch-orig", "ch-extra", vendor=self.navkar)), [("202", "161", D(40))])

    def test_both_challans_dated_on_the_extra_day_still_pay_each_vendor_once(self):
        near = DAY(2026, 12, 6)
        self.shift()
        self.served(self.original)
        self.extra(delivery(near))
        self.extra_challan("ch-a", "301", near)
        self.extra_challan("ch-b", "302", near)
        self.assertEqual([row[2] for row in self.got(self.draft("ch-a", "ch-b"))], [D(130)])
        self.assertEqual([row[2] for row in self.got(self.draft("ch-a", "ch-b", vendor=self.navkar))], [D(40)])

    def test_the_extra_without_a_challan_is_not_billed_and_does_not_touch_the_normal_bill(self):
        self.shift()
        self.extra(delivery())
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "161", D(130))])
        self.assertNotIn("201", self.ready(self.navkar))

    def test_a_vendor_named_only_on_an_extra_delivery_has_a_card_on_the_desk(self):
        from invoices import desk

        other = make_vendor(self.city, "Omkar Traders", "none")
        AvniVendorName.objects.create(avni_name="Omkar", vendor=other, confirmed_by=self.admin, confirmed_on=NOW)
        add_rate(other, self.bricks, "9", "0", DAY(2026, 11, 1), self.admin)
        self.usual(delivery(vendors=("Omkar",)))
        card = [card for card in desk.build_cards(self.city, TODAY) if card["vendor"] == other][0]
        self.assertEqual((card["state"], card["houses_ready"]), ("ready", 1))

    def test_a_house_without_a_shift_or_extra_has_none_of_it(self):
        saved = self.bill("ch-1")
        for row in InvoiceHouse.objects.filter(line__invoice=saved):
            self.assertEqual((sorted(row.verified_at_save), row.repeat_reason, row.shifted_from), (["eligible", "problems"], "", ""))


class SameVendorTests(ExtraCase):
    def setUp(self):
        super().setUp()
        self.usual(delivery(vendors=(KRUPA,)))

    def test_one_invoice_has_both_in_two_lines(self):
        draft = self.draft("ch-orig", "ch-extra")
        self.assertEqual(self.got(draft), [("201", "161", D(130)), ("202", "161", D(40))])
        saved = self.bill("ch-orig", "ch-extra")
        rows = InvoiceHouse.objects.filter(line__invoice=saved).order_by("id")
        self.assertEqual([(row.quantity, row.repeat_reason) for row in rows],
                         [(D(130), ""), (D(40), "Extra material of 09-Dec-2026")])
        self.assertEqual(sum(row.share for row in rows), saved.subtotal + saved.gst_total)

    def test_the_extra_after_the_first_bill_is_paid(self):
        first = self.bill("ch-orig")
        bills.mark_paid(first, self.accounts_user())
        second = self.bill("ch-orig", "ch-extra", number="B/2")
        self.assertEqual([row.quantity for row in InvoiceHouse.objects.filter(line__invoice=second)], [D(40)])

    def test_the_extra_is_not_billed_twice(self):
        self.bill("ch-extra")
        draft = self.draft("ch-extra")
        self.assertEqual(self.got(draft), [])
        self.assertIn("House 161: the extra Bricks-230 Phase-1 of 09-Dec-2026 is already billed on bill B/1 (Shree Sai Krupa Enterprises)",
                      self.said(draft, "A1"))
        self.assertIn("Nothing to bill", self.refused("ch-extra", number="B/2"))
        self.assertNotIn("202", self.ready(self.vendor))

    def test_nor_on_two_challans_of_one_bill(self):
        self.extra_challan("ch-again", "203", LATER)
        self.assertEqual([row[2] for row in self.got(self.draft("ch-extra", "ch-again"))], [D(40)])

    def test_the_extra_first_and_the_normal_later(self):
        self.bill("ch-extra")
        self.bill("ch-orig", number="B/2")
        self.assertEqual(sorted(row[2] for row in self.on_bills()), [D(40), D(130)])

    def test_a_date_that_fits_both_stops_for_a_person(self):
        near = DAY(2026, 12, 6)
        self.extra(delivery(near, vendors=(KRUPA,)))
        self.served(self.original)
        self.extra_challan("ch-mid", "204", DAY(2026, 12, 7))
        draft = self.draft("ch-mid")
        self.assertIn("House 161: challan 204 of 07-Dec-2026 fits 2 deliveries of the house (normal of 05-Dec-2026, extra of "
                      "06-Dec-2026); correct the dates in AVNI so that each challan fits one", self.said(draft, "A35", "stop"))
        self.assertIn("fits 2 deliveries", self.refused("ch-mid"))
        self.assertEqual(self.ready(self.vendor)["204"]["state"], "waiting")

    def test_the_same_day_stops_for_a_person(self):
        self.extra(delivery(FIRST, vendors=(KRUPA,)))
        self.assertIn("fits 2 deliveries", self.refused("ch-orig"))

    def test_a_challan_dated_far_from_every_delivery_stops_as_today(self):
        self.extra_challan("ch-far", "205", DAY(2026, 12, 1))
        self.assertTrue(self.said(self.draft("ch-far"), "A6", "stop"))


class SeveralDeliveriesTests(ExtraCase):
    def test_two_deliveries_on_different_days_are_two_payments(self):
        second = DAY(2026, 12, 12)
        self.usual(delivery(), delivery(second, 25))
        self.extra_challan("ch-second", "203", second)
        draft = self.draft("ch-extra", "ch-second", vendor=self.navkar)
        self.assertEqual(self.got(draft), [("202", "161", D(40)), ("203", "161", D(25))])
        self.bill("ch-extra", vendor=self.navkar)
        self.assertEqual(self.got(self.draft("ch-extra", "ch-second", vendor=self.navkar)), [("203", "161", D(25))])

    def test_two_entered_on_one_day_are_two_payments(self):
        second = DAY(2026, 12, 12)
        self.usual(delivery(on=second), delivery(second, 25))
        self.extra_challan("ch-second", "203", second)
        self.bill("ch-extra", vendor=self.navkar)
        self.bill("ch-second", vendor=self.navkar, number="B/2", bill_date="2026-12-12")
        self.assertEqual([row[2] for row in self.on_bills()], [D(25), D(40)])
        self.assertEqual(self.got(self.draft("ch-extra", "ch-second", vendor=self.navkar)), [])

    def test_two_of_one_day_by_two_vendors(self):
        self.usual(delivery(), delivery(count=25, vendors=(KRUPA,)))
        self.extra_challan("ch-second", "203", LATER)
        self.bill("ch-extra", vendor=self.navkar)
        self.bill("ch-second", number="B/2")
        self.assertEqual([(name, count) for name, house, count in self.on_bills()], [("Navkar Hardware and Trading", D(40)), (KRUPA, D(25))])

    def test_two_of_one_day_by_one_vendor_need_a_challan_each(self):
        self.usual(delivery(), delivery(count=25))
        self.assertIn("fits 2 deliveries", self.refused("ch-extra", vendor=self.navkar))
        self.extra_challan("ch-second", "203", LATER)
        self.bill("ch-extra", vendor=self.navkar)
        self.assertEqual(self.got(self.draft("ch-extra", "ch-second", vendor=self.navkar)), [("203", "161", D(25))])
        self.bill("ch-second", vendor=self.navkar, number="B/2")
        self.assertEqual([row[2] for row in self.on_bills()], [D(25), D(40)])
        self.extra_challan("ch-third", "204", LATER)
        self.assertIn("fits 2 deliveries", self.refused("ch-third", vendor=self.navkar, number="B/3"))

    def test_a_correction_of_one_of_them_leaves_the_other(self):
        self.usual(delivery(), delivery(count=25))
        self.extra_challan("ch-second", "203", LATER)
        self.bill("ch-extra", vendor=self.navkar)
        self.extra(delivery(), delivery(count=30))
        self.assertEqual(self.got(self.draft("ch-extra", "ch-second", vendor=self.navkar)), [("203", "161", D(30))])

    def test_twins_are_billed_with_a_note_to_check(self):
        second = DAY(2026, 12, 12)
        self.usual(delivery(), delivery(second))
        self.extra_challan("ch-second", "203", second)
        draft = self.draft("ch-second", vendor=self.navkar)
        self.assertEqual(self.got(draft), [("203", "161", D(40))])
        self.assertEqual(self.said(draft, "A35", "remark"), ["House 161: the extra delivery of 12-Dec-2026 has the same counts and vendor "
                                                             "as the delivery of 09-Dec-2026; check that both really came"])

    def test_the_same_as_the_normal_delivery_is_noted_too(self):
        self.usual(delivery(count=130, vendors=(KRUPA,)))
        self.assertIn("05-Dec-2026 (the normal one)", self.said(self.draft("ch-extra"), "A35", "remark")[0])

    def test_several_vendors_with_one_count_stop_for_a_person(self):
        self.usual(delivery(vendors=(KRUPA, NAVKAR)))
        for vendor in (self.vendor, self.navkar):
            self.assertIn("names 2 vendors (Navkar hardware, Shree Sai Krupa Enterprises) with one count",
                          self.refused("ch-extra", vendor=vendor))
        self.assertEqual(self.ready(self.navkar)["202"]["waiting_codes"], ["A35"])
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "161", D(130))])


class CountTests(ExtraCase):
    def test_a_ticked_item_without_a_count_stops(self):
        self.usual(delivery(qty={}))
        self.assertIn("no quantity for Bricks-230 Phase-1", self.refused("ch-extra", vendor=self.navkar))
        self.assertEqual(self.ready(self.navkar)["202"]["waiting_codes"], ["A14"])

    def test_a_count_of_zero_stops(self):
        self.usual(delivery(count=0))
        self.assertIn("quantity of 0", self.refused("ch-extra", vendor=self.navkar))

    def test_an_item_that_did_not_come_is_not_asked_for(self):
        self.usual(delivery(vendors=(KRUPA,)))
        draft = self.draft("ch-extra")
        self.assertEqual([line["material"] for line in draft["lines"]], [self.bricks])
        self.assertEqual([remark for remark in draft["remarks"] if remark.code in ("A14", "A17", "A30", "A32")], [])

    def test_text_that_cannot_be_read_leaves_the_normal_bill_as_it_is(self):
        self.shift()
        for text in ("{", "null", "[]", '{"v":2,"list":[]}', '{"v":1,"list":[{"on":"x"}]}'):
            Answer.objects.filter(record=self.receiver, question__name="Phase 1 extra deliveries").delete()
            self.answer(self.receiver, "Phase 1 extra deliveries", text=text)
            self.assertEqual(self.got(self.draft("ch-orig")), [("201", "161", D(130))], text)

    def test_an_item_without_a_count_question_needs_the_quantity_typed(self):
        day = DAY(2026, 12, 11)
        self.shift()
        self.answer(self.receiver, "Phase 2 delivery date (latest)", day=FIRST)
        self.answer(self.receiver, "Phase 2 vendors", coded=NAVKAR)
        self.answer(self.receiver, "Phase 2 extra deliveries", text=json.dumps(
            {"v": 1, "list": [delivery(day, items=("Pan",), qty={})]}))
        self.challan("ch-pan", "206", ["hh-161"], phase="Phase 2", day=day)
        self.paper("challan", "ch-pan")
        self.paper("challan_house", "ch-pan", "hh-161", number="161")
        self.assertIn("House 161: no quantity for Pan", self.refused("ch-pan", vendor=self.navkar))
        key = "hh-161@{}".format(day.isoformat())
        typed = {"{}:{}".format(key, self.pan.id): {"quantity": "1", "reason": "Broken pan replaced"},
                 "{}:{}".format(key, self.trap.id): {"quantity": "0", "reason": "Not brought"}}
        saved = self.bill("ch-pan", vendor=self.navkar, quantities=typed, bill_date="2026-12-12")
        row = InvoiceHouse.objects.get(line__invoice=saved)
        self.assertEqual((row.material, row.quantity, row.qty_source, row.kit_quantity), (self.pan, D(1), "typed", None))


class CorrectedInAvniTests(ExtraCase):
    def setUp(self):
        super().setUp()
        self.usual()
        self.saved = self.bill("ch-extra", vendor=self.navkar)

    def test_another_count_is_seen_and_not_billed_again(self):
        self.extra(delivery(count=45))
        draft = self.draft("ch-extra", vendor=self.navkar)
        self.assertEqual(self.got(draft), [])
        self.assertIn("is billed as 40 on bill B/1 (Navkar Hardware and Trading), AVNI now says 45", self.said(draft, "A35")[0])
        waiting = self.ready(self.navkar)["202"]
        self.assertEqual((waiting["state"], waiting["waiting_codes"]), ("waiting", ["A35"]))

    def test_the_bill_itself_takes_the_new_count(self):
        self.extra(delivery(count=45))
        self.bill("ch-extra", vendor=self.navkar, invoice=self.saved)
        self.assertEqual([row[2] for row in self.on_bills()], [D(45)])

    def test_another_date_is_still_the_same_delivery(self):
        moved = DAY(2026, 12, 11)
        self.extra(delivery(moved, on=LATER))
        self.extra_challan("ch-moved", "207", moved)
        self.assertEqual(self.got(self.draft("ch-moved", vendor=self.navkar)), [])

    def test_entered_again_on_another_day_with_the_same_date_or_count(self):
        self.extra(delivery(on=DAY(2026, 12, 11)))
        self.assertEqual(self.got(self.draft("ch-extra", vendor=self.navkar)), [])
        moved = DAY(2026, 12, 12)
        self.extra(delivery(moved))
        self.extra_challan("ch-moved", "207", moved)
        self.assertEqual(self.got(self.draft("ch-moved", vendor=self.navkar)), [])

    def test_when_nothing_matches_a_person_decides(self):
        moved = DAY(2026, 12, 12)
        self.extra(delivery(moved, 60))
        self.extra_challan("ch-moved", "207", moved)
        self.assertIn("House 161: bill B/1 (Navkar Hardware and Trading) has extra Bricks-230 Phase-1 of 09-Dec-2026 that AVNI no "
                      "longer shows", self.refused("ch-moved", vendor=self.navkar))
        self.assertEqual(self.ready(self.navkar)["207"]["waiting_codes"], ["A35"])

    def test_another_vendor_in_avni_is_not_paid_again(self):
        self.extra(delivery(vendors=(KRUPA,)))
        draft = self.draft("ch-extra")
        self.assertEqual(self.got(draft), [])
        self.assertIn("AVNI now names another vendor", self.said(draft, "A35")[0])

    def test_a_cancelled_bill_frees_the_extra(self):
        bills.cancel(self.saved, self.accounts_user(), "Entered by mistake")
        self.assertEqual(self.got(self.draft("ch-extra", vendor=self.navkar)), [("202", "161", D(40))])

    def test_saving_the_bill_again_keeps_it_as_it_is(self):
        self.bill("ch-extra", vendor=self.navkar, invoice=self.saved)
        self.assertEqual([row[2] for row in self.on_bills()], [D(40)])


class BilledBeforeTheShiftTests(ExtraCase):
    def test_the_receiver_is_not_billed_for_it_again(self):
        self.bill("ch-orig")
        self.usual()
        draft = self.draft("ch-orig")
        self.assertEqual(self.got(draft), [])
        self.assertIn("House 161: Bricks-230 Phase-1 came from house 43 and is already billed on bill B/1 (Shree Sai Krupa Enterprises)",
                      self.said(draft, "A1"))
        self.assertEqual(self.got(self.draft("ch-extra", vendor=self.navkar)), [("202", "161", D(40))])

    def test_the_same_vendor_is_paid_only_for_the_extra(self):
        self.bill("ch-orig")
        self.usual(delivery(vendors=(KRUPA,)))
        self.assertEqual(self.got(self.draft("ch-orig", "ch-extra")), [("202", "161", D(40))])

    def test_the_bill_from_before_the_shift_can_still_be_opened_and_does_not_grow(self):
        saved = self.bill("ch-orig")
        self.usual()
        bills.stored_groups(saved)
        self.assertEqual([row[2] for row in self.on_bills()], [D(130)])

    def test_a_shift_known_only_from_the_toilet_row(self):
        Answer.objects.filter(record=self.receiver, question__name="Shifted material (locked)").delete()
        self.bill("ch-orig")
        self.toilet_row("43", p1_material_shifted_to="161")       # the old form, or typed on the old page
        self.served(self.original, "hh-161")
        self.assertEqual(self.got(self.draft("ch-orig")), [])

    def test_on_a_new_challan_of_the_receiver_too(self):
        self.bill("ch-orig")
        self.gave(self.giver, "hh-161")
        self.extra_challan("ch-copy", "208", FIRST)
        self.assertEqual(self.got(self.draft("ch-copy")), [])

    def test_through_two_houses(self):
        self.bill("ch-orig")
        self.shift()
        self.household("hh-200", "200")
        last = self.tracking("hh-200", bricks=130, cement=None, kit="Other")
        self.answer(last, "Shifted material (locked)", text=shift_note(("hh-161", "161")))
        self.gave(self.receiver, "hh-200")
        self.served(self.original, "hh-200")
        self.assertEqual(self.got(self.draft("ch-orig")), [])

    def test_a_bill_of_another_date_needs_a_person(self):
        self.bill("ch-orig")
        InvoiceLine.objects.update(challan_uuid="other", challan_date=DAY(2026, 11, 10))
        self.shift()
        self.assertIn("If it is the same delivery, correct the date in AVNI", self.refused("ch-orig", number="B/2"))
        self.assertEqual(self.ready(self.vendor)["201"]["waiting_codes"], ["A35"])

    def test_the_giving_houses_own_new_material_is_another_delivery(self):
        self.bill("ch-orig")
        InvoiceLine.objects.update(challan_uuid="other", challan_date=DAY(2026, 12, 12))
        self.shift()
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "161", D(130))])

    def test_an_undated_copied_bill_counts_as_the_same(self):
        self.bill("ch-orig")
        InvoiceLine.objects.update(challan_uuid="", challan_date=None)
        self.shift()
        self.assertEqual(self.got(self.draft("ch-orig")), [])

    def test_two_givers_and_only_one_billed_needs_a_person(self):
        self.bill("ch-orig")
        self.household("hh-44", "44")
        self.gave(self.tracking("hh-44", bricks=100, cement=None, kit="Other"), "hh-161")
        Answer.objects.filter(record=self.receiver, question__name="Shifted material (locked)").delete()
        self.answer(self.receiver, "Shifted material (locked)", text=shift_note(("hh-43", "43"), ("hh-44", "44")))
        self.shift()
        self.assertIn("came from house 43 (130) and house 44 (100), together 230, but house 161 says 130",
                      self.refused("ch-orig", number="B/2"))

    def test_one_giver_and_two_receivers_are_both_paid(self):
        self.household("hh-162", "162")
        other = self.tracking("hh-162", bricks=70, cement=None, kit="Other")
        self.answer(other, "Shifted material (locked)", text=shift_note(("hh-43", "43")))
        self.paper("agreement", "hh-162", "hh-162", number="162")
        self.paper("challan_house", "ch-orig", "hh-162", number="162")
        self.shift()
        self.bill("ch-orig")
        self.served(self.original, "hh-161", "hh-162")
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "162", D(70))])

    def test_a_shift_that_is_taken_back_after_the_bill(self):
        self.shift()
        saved = self.bill("ch-orig")
        self.assertEqual(InvoiceHouse.objects.get(line__invoice=saved).shifted_from, "43")
        self.kept(self.giver)
        Answer.objects.filter(record=self.receiver, question__name="Shifted material (locked)").delete()
        self.served(self.original, "hh-43")
        self.assertEqual(self.got(self.draft("ch-orig")), [])

    def test_the_extra_stays_when_the_shifted_material_moves_on(self):
        self.usual()
        self.household("hh-200", "200")
        self.gave(self.receiver, "hh-200")
        self.served(self.original)
        self.assertEqual(self.got(self.draft("ch-extra", vendor=self.navkar)), [("202", "161", D(40))])


class WrittenOffTests(ExtraCase):
    def test_what_a_written_off_house_got_is_billed(self):
        self.answer(self.giver, facts.CANCELLED_DATE, day=DAY(2026, 12, 9))
        self.toilet_row("43", status="7", agreement_cancelled=False)
        draft = self.draft("ch-orig")
        self.assertEqual((self.got(draft), self.said(draft, "A5", "stop")), ([("201", "43", D(130))], []))
        self.bill("ch-orig")

    def test_a_cancelled_agreement_stays_blocked(self):
        self.answer(self.giver, facts.CANCELLED_DATE, day=DAY(2026, 12, 9))
        for status in (None, "2"):
            ToiletConstruction.objects.all().delete()
            self.toilet_row("43", status=status, agreement_cancelled=True)
            self.assertIn("the agreement is cancelled", self.refused("ch-orig"))


class RequestTests(ExtraCase):
    def test_a_request_about_the_extra_reads_the_extra(self):
        self.usual(delivery(vendors=(KRUPA,)))
        saved = self.bill("ch-orig", "ch-extra")
        values = {"house": "hh-161", "what": "quantity", "material": self.bricks.id, "asked_value": "45", "note": ""}
        extra = requests.ask_change(self.accounts_user(), saved, dict(values, extra=LATER.isoformat()))
        normal = requests.ask_change(self.accounts_user(), saved, dict(values, asked_value="120"))
        self.assertEqual((extra.current_value, normal.current_value), ("40", "130"))
        self.assertEqual((requests.avni_value(extra), requests.avni_value(normal)), ("40", "130"))
        self.bill("ch-orig", "ch-extra", invoice=saved, transport="10")
        self.assertEqual([ChangeRequest.objects.get(pk=one.pk).house.quantity for one in (extra, normal)], [D(40), D(130)])


class TrialTests(ExtraCase):
    def test_a_trial_bill_with_an_extra_is_made_real(self):
        self.usual(delivery(vendors=(KRUPA,)))
        set_switch(TRIAL)
        trial = self.bill("ch-orig", "ch-extra")
        self.assertEqual(self.on_bills(), [])
        set_switch(BOTH)
        bills.make_real(trial, self.accounts_user(), today=TODAY)
        self.assertEqual([row[2] for row in self.on_bills()], [D(40), D(130)])

    def test_it_is_refused_when_the_extra_was_billed_meanwhile(self):
        self.usual(delivery(vendors=(KRUPA,)))
        set_switch(TRIAL)
        trial = self.bill("ch-orig", "ch-extra")
        set_switch(BOTH)
        self.bill("ch-extra", number="B/2")
        with self.assertRaises(bills.Refused) as caught:
            bills.make_real(trial, self.accounts_user(), today=TODAY)
        self.assertIn("House 161: Bricks-230 Phase-1 would be left out", " ".join(r.text for r in caught.exception.remarks))


class EveryHouseCase(ExtraCase):
    """What must hold for a house that got shifted material and for one that did not: each has its normal delivery on
    challan 201 and an extra one of 09-Dec-2026 on challan 202."""

    house, number, count = "hh-161", "161", D(130)

    def prepared(self, vendor):
        self.usual(delivery(vendors=(vendor,)))


class ExtraOnAnotherBillTests(EveryHouseCase):
    def test_by_the_same_vendor_on_a_second_bill(self):
        self.prepared(KRUPA)
        self.bill("ch-orig")
        self.assertEqual([number for number, group in sorted(self.ready(self.vendor).items()) if group["state"] == "ready"], ["123", "202"])
        self.bill("ch-extra", number="B/2")
        self.assertEqual([row[1:] for row in self.on_bills()], [(self.number, D(40)), (self.number, self.count)])

    def test_by_another_vendor(self):
        self.prepared(NAVKAR)
        self.bill("ch-orig")
        self.assertEqual(self.ready(self.navkar)["202"]["state"], "ready")
        self.bill("ch-extra", vendor=self.navkar, number="N/1")
        self.assertEqual(self.on_bills(), [(self.navkar.name, self.number, D(40)), (self.vendor.name, self.number, self.count)])

    def test_after_the_first_bill_is_paid(self):
        for vendor, name in ((self.vendor, KRUPA), (self.navkar, NAVKAR)):
            with self.subTest(vendor=name), transaction.atomic():
                self.prepared(name)
                bills.mark_paid(self.bill("ch-orig"), self.accounts_user())
                self.assertEqual(self.ready(vendor)["202"]["state"], "ready")
                bills.mark_paid(self.bill("ch-extra", vendor=vendor, number="B/2"), self.accounts_user())
                self.assertEqual(sorted(row[2] for row in self.on_bills()), [D(40), self.count])
                transaction.set_rollback(True)

    def test_the_same_delivery_is_never_billed_twice(self):
        self.prepared(KRUPA)
        self.bill("ch-orig")
        self.bill("ch-extra", number="B/2")
        self.extra_challan("ch-again", "203", LATER, houses=(self.house,))
        for challans in (("ch-orig",), ("ch-extra",), ("ch-again",), ("ch-orig", "ch-extra", "ch-again")):
            self.assertEqual(self.got(self.draft(*challans)), [], challans)
            self.assertIn("Nothing to bill", self.refused(*challans, number="B/3"))
        self.assertEqual([number for number, group in self.ready(self.vendor).items() if group["lines"]], ["123"])

    def test_nor_by_the_other_vendor(self):
        self.prepared(NAVKAR)
        self.bill("ch-orig")
        self.bill("ch-extra", vendor=self.navkar, number="N/1")
        for vendor in (self.vendor, self.navkar):
            self.assertEqual(self.got(self.draft("ch-orig", "ch-extra", vendor=vendor)), [])

    def test_each_challan_needs_its_own_check(self):
        self.prepared(KRUPA)
        for waiting, other in (("ch-orig", "ch-extra"), ("ch-extra", "ch-orig")):
            for kind, code in (("challan", "A3"), ("challan_house", "A4")):
                papers = Item.objects.filter(kind=kind, record_uuid=waiting)
                papers.update(status="waiting")
                states = {group["challan"]["uuid"]: group for group in compose.ready(self.city, self.vendor, TODAY)}
                self.assertEqual((states[waiting]["state"], set(states[waiting]["waiting_codes"])), ("waiting", {code}))
                self.assertEqual(states[other]["state"], "ready", states[other]["waiting"])
                self.assertIn("not verified yet", self.refused(waiting))
                papers.update(status="verified")

    def test_the_agreement_is_needed_for_both(self):
        self.prepared(KRUPA)
        Item.objects.filter(kind="agreement", household_uuid=self.house).update(status="waiting")
        for challan in ("ch-orig", "ch-extra"):
            self.assertIn("its agreement is not verified yet", self.refused(challan))


class OrdinaryHouseExtraTests(ExtraOnAnotherBillTests):
    """The same for a house nothing was shifted to: the Tracking form keeps its extra deliveries the same way."""

    house, number, count = "hh-7", "700", D(100)

    def prepared(self, vendor):
        self.household("hh-7", "700")
        self.receiver = self.tracking("hh-7", bricks=100, cement=None, kit="Other")
        self.paper("agreement", "hh-7", "hh-7", number="700")
        self.served(self.original, "hh-7")
        Item.objects.filter(record_uuid="ch-orig", kind="challan_house").delete()
        self.paper("challan_house", "ch-orig", "hh-7", number="700")
        self.extra(delivery(vendors=(vendor,)))
        self.extra_challan(houses=("hh-7",))
