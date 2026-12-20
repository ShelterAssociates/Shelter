"""Edge cases of part 2: what the page may send, AVNI oddities, verification states, the life cycle and the copy."""

from decimal import Decimal as D

from django.contrib.auth.models import Group
from django.test import TestCase

from invoices import bills, compose, copying
from invoices.models import Invoice, InvoiceHouse, InvoiceLine, Material
from invoices.tests.avni_support import DAY
from invoices.tests.bill_support import BillCase
from invoices.tests.seed_support import OldBills
from invoices.tests.support import add_kit, add_rate, make_city, make_material, make_slum, make_user
from mastersheet.models import Invoice as OldInvoice
from mastersheet.models import InvoiceItems
from verification.models import Item

TODAY = DAY(2026, 12, 12)


class EdgeCase(BillCase):
    def setUp(self):
        super().setUp()
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.city))[0])

    def build(self, user=None, **fields):
        return bills.build(self.form(**fields), user or self.accounts, today=TODAY)

    def total(self, **fields):
        return str(self.build(**fields)["figures"].system_total)

    def enter(self, **fields):
        fields.setdefault("bill_total", self.total(**fields))
        return bills.save(self.form(**fields), self.accounts, finish=True, today=TODAY)[0]

    def refused(self, finish=False, user=None, invoice=None, **fields):
        with self.assertRaises(bills.Refused) as caught:
            bills.save(self.form(**fields), user or self.accounts, invoice, finish=finish, today=TODAY)
        return caught.exception

    def ready_challan(self, uuid, number, houses, phase="Phase 1", day=DAY(2026, 12, 5), slum=None):
        """A challan with its paper, each house's line and agreement verified; houses: [(uuid, number)]."""
        slum = slum or self.slum
        self.challan(uuid, number, [house for house, n in houses], phase=phase, day=day, slum=slum)
        Item.objects.create(kind="challan", slum=slum, city=self.city, record_uuid=uuid, status="verified", fingerprint="f")
        for house, house_number in houses:
            Item.objects.create(kind="challan_house", slum=slum, city=self.city, record_uuid=uuid, household_uuid=house,
                                household_number=house_number, status="verified", fingerprint="f")
            Item.objects.get_or_create(kind="agreement", record_uuid=house, household_uuid=house, defaults=dict(
                slum=slum, city=self.city, household_number=house_number, status="verified", fingerprint="f"))

    def adds_up(self, bill):
        houses = list(InvoiceHouse.objects.filter(line__invoice=bill))
        self.assertEqual(sum(h.share for h in houses) + sum(h.charges_share for h in houses), bill.bill_total)
        for line in bill.lines.all():
            self.assertEqual(sum(h.share for h in line.houses.all()), line.line_total)
        return houses


class WhatThePageSendsTests(EdgeCase):
    def test_extra_keys_from_the_browser_change_nothing(self):
        data = self.form(status="paid", is_practice=True, subtotal="1", system_total="1", round_off="99", id=999,
                         created_by=self.admin.id, source="copied")
        bill = bills.save(data, self.accounts, today=TODAY)[0]
        self.assertEqual((bill.status, bill.is_practice, bill.source, bill.created_by), ("draft", False, "page", self.accounts))
        self.assertNotEqual(bill.pk, 999)

    def test_a_thousand_groups_are_refused_with_a_plain_message(self):
        error = self.refused(groups=[{"challan": "ch-1"}] * 1000)
        self.assertEqual(error.status, 400)

    def test_groups_sent_as_text_or_a_dict_are_refused(self):
        self.assertEqual(self.refused(groups="ch-1").status, 400)
        self.assertEqual(self.refused(groups={"challan": "ch-1"}).status, 400)
        self.assertEqual(self.refused(groups=["ch-1"]).status, 400)

    def test_household_uuid_sent_as_a_challan_is_refused(self):
        self.assertEqual(self.refused(groups=[{"challan": "hh-1"}]).status, 400)

    def test_voided_challan_is_refused(self):
        from survey.models import Record
        Record.objects.filter(external_id="ch-1").update(is_voided=True)
        self.assertEqual(self.refused().status, 400)

    def test_challan_of_a_city_the_accountant_does_not_bill_is_refused(self):
        thane = make_city("Thane")
        slum = make_slum(thane, "Kisan Nagar", "KN1")
        self.record("subject", "hh-t", number="10", slum=slum)
        self.challan("ch-t", "900", ["hh-t"], slum=slum)
        self.assertEqual(self.refused(groups=[{"challan": "ch-t"}]).status, 403)

    def test_challans_of_two_cities_on_one_bill_are_refused(self):
        thane = make_city("Thane")
        slum = make_slum(thane, "Kisan Nagar", "KN1")
        self.record("subject", "hh-t", number="10", slum=slum)
        self.challan("ch-t", "900", ["hh-t"], slum=slum)
        error = self.refused(user=self.admin, groups=[{"challan": "ch-1"}, {"challan": "ch-t"}])
        self.assertEqual((error.status, error.message), (400, "A bill covers one city"))

    def test_toilet_group_with_a_house_of_another_slum_bills_nothing_for_it(self):
        other = make_slum(self.city, "Sanpada", "SN1")
        self.household("hh-x", "700", slum=other)
        self.tracking("hh-x", p1_day=DAY(2026, 10, 5), uuid="tr-x")
        draft = self.build(groups=[{"slum": self.slum.id, "phase": "p1", "houses": ["hh-x"]}])
        self.assertEqual(draft["lines"], [])
        self.assertIn("A8", [r.code for r in draft["remarks"]])

    def test_toilet_group_phase_p9_is_refused(self):
        error = self.refused(groups=[{"slum": self.slum.id, "phase": "p9", "houses": ["hh-1"]}])
        self.assertEqual(error.status, 400)

    def test_toilet_group_slum_given_as_text_is_refused_not_a_crash(self):
        """A slum id that is not a number is a 400, not a server error."""
        error = self.refused(groups=[{"slum": "abc", "phase": "p1", "houses": ["hh-1"]}])
        self.assertEqual(error.status, 400)

    def test_vendor_given_as_text_is_refused_not_a_crash(self):
        """A vendor id that is not a number is a 400 'Pick a vendor', not a server error."""
        data = self.form()
        data["vendor"] = "abc"
        with self.assertRaises(bills.Refused) as caught:
            bills.save(data, self.accounts, today=TODAY)
        self.assertEqual(caught.exception.status, 400)

    def test_bill_number_of_101_characters_is_refused(self):
        self.assertEqual(self.refused(bill_number="X" * 101).status, 400)
        bill = bills.save(self.form(bill_number="X" * 100), self.accounts, today=TODAY)[0]
        self.assertEqual(len(bill.bill_number), 100)

    def test_bill_number_of_only_spaces_is_refused(self):
        self.assertEqual(self.refused(bill_number="   \t ").status, 400)

    def test_bill_number_of_only_zero_width_spaces_is_asked_for_again(self):
        """Invisible characters only: 400 'Type the bill number', not a 409 saying another bill took it."""
        error = self.refused(bill_number="\u200b\u200b\ufeff")
        self.assertEqual(error.status, 400)
        self.assertIn("bill number", error.message.lower())

    def test_bill_number_with_a_zero_width_space_is_stored_without_it(self):
        """The bill number kept on the bill (and shown, exported) has no invisible character in it."""
        bill = bills.save(self.form(bill_number="SK/\u200b412"), self.accounts, today=TODAY)[0]
        self.assertEqual(bill.bill_number, "SK/412")

    def test_bill_dates_in_other_shapes_or_impossible_are_refused(self):
        for text in ("31-12-2026", "2026-02-30", "2026/12/10", "", None, "2026-12-10T00:00"):
            self.assertEqual(self.refused(bill_date=text).status, 400, text)

    def test_amounts_with_indian_commas_and_spaces_are_read(self):
        draft = self.build(transport="1,00,000.50", loading="  12.5 ", bill_total=" 2,50,000 ")
        self.assertEqual((draft["transport"], draft["loading"], draft["bill_total"]),
                         (D("100000.50"), D("12.5"), D("250000")))

    def test_negative_exponent_and_odd_amounts_are_refused(self):
        for text in ("-5", "1e3", "12.345", "₹500", "NaN", "Infinity", "1 000", "0x10", ".5"):
            self.assertEqual(self.refused(transport=text).status, 400, text)

    def test_bill_total_zero_is_kept_and_needs_a_reason(self):
        draft = self.build(bill_total="0")
        self.assertEqual(draft["bill_total"], D("0"))
        self.assertIn("A19", [r.code for r in draft["remarks"]])


class ReasonTests(EdgeCase):
    def off_by_five(self):
        return str(D(self.total()) + 5)

    def test_reason_of_four_characters_is_not_enough(self):
        error = self.refused(finish=True, bill_total=self.off_by_five(), reasons={"A19": "abcd"})
        self.assertEqual([r.code for r in error.remarks], ["A19"])

    def test_reason_of_spaces_is_not_a_reason(self):
        error = self.refused(finish=True, bill_total=self.off_by_five(), reasons={"A19": "          "})
        self.assertEqual([r.code for r in error.remarks], ["A19"])

    def test_reason_for_a_code_that_is_not_asked_is_not_kept(self):
        bill = self.enter(reasons={"A3": "We trust this challan", "A99": "nonsense"})
        self.assertEqual(bill.reasons, {})

    def test_reasons_sent_as_a_list_are_refused_not_a_crash(self):
        """reasons must be a dict; a list is a 400, not an AttributeError."""
        error = self.refused(reasons=["Vendor added ₹5 for unloading"])
        self.assertEqual(error.status, 400)

    def test_sponsor_projects_sent_as_a_list_are_refused_not_a_crash(self):
        """sponsor_projects must be a dict; a list is a 400, not an AttributeError."""
        error = self.refused(sponsor_projects=[self.project.id])
        self.assertEqual(error.status, 400)

    def test_sponsor_project_of_another_sponsor_is_not_taken(self):
        from sponsor.models import Sponsor, SponsorProject
        ikea = Sponsor.objects.create(organization_name="IKEA", address="Pune", user=self.admin)
        foreign = SponsorProject.objects.create(name="IKEA 2026", project_type="1", funds_sponsored=D("1"), status="2",
                                                created_by=self.admin, sponsor=ikea)
        bill = bills.save(self.form(sponsor_projects={"hh-1": foreign.id}), self.accounts, today=TODAY)[0]
        projects = set(InvoiceHouse.objects.filter(line__invoice=bill).values_list("sponsor_project_id", flat=True))
        self.assertEqual(projects, {self.project.id})


class VersionAndLifeCycleTests(EdgeCase):
    def test_version_as_number_or_text_both_work(self):
        bill = bills.save(self.form(), self.accounts, today=TODAY)[0]
        bill = bills.save(self.form(version=1, transport="10"), self.accounts, bill, today=TODAY)[0]
        bill = bills.save(self.form(version="2", transport="20"), self.accounts, bill, today=TODAY)[0]
        self.assertEqual(bill.version, 3)

    def test_missing_version_on_a_saved_bill_is_refused(self):
        bill = bills.save(self.form(), self.accounts, today=TODAY)[0]
        data = self.form()
        del data["version"]
        with self.assertRaises(bills.Refused) as caught:
            bills.save(data, self.accounts, bill, today=TODAY)
        self.assertEqual(caught.exception.status, 409)

    def test_discarded_draft_cannot_be_saved_again_and_frees_its_number_and_houses(self):
        bill = bills.save(self.form(), self.accounts, today=TODAY)[0]
        bills.discard_draft(bill, self.accounts)
        self.assertEqual(self.refused(invoice=bill, version=bill.version + 1).status, 409)
        again = self.enter()
        self.assertEqual(InvoiceHouse.objects.filter(line__invoice=again, is_active=True).count(), 4)

    def test_entering_a_cancelled_bill_is_refused(self):
        bill = self.enter()
        bills.cancel(bill, self.accounts, "Vendor sent a corrected bill")
        bill.refresh_from_db()
        error = self.refused(finish=True, invoice=bill, version=bill.version, bill_total="1")
        self.assertEqual(error.status, 409)

    def test_mark_paid_twice_is_refused(self):
        bill = bills.mark_paid(self.enter(), self.accounts)
        with self.assertRaises(bills.Refused):
            bills.mark_paid(bill, self.accounts)

    def test_mark_paid_of_a_draft_is_refused(self):
        bill = bills.save(self.form(), self.accounts, today=TODAY)[0]
        with self.assertRaises(bills.Refused):
            bills.mark_paid(bill, self.accounts)

    def test_cancel_twice_is_refused(self):
        bill = self.enter()
        bills.cancel(bill, self.accounts, "Vendor sent a corrected bill")
        with self.assertRaises(bills.Refused) as caught:
            bills.cancel(bill, self.accounts, "Vendor sent a corrected bill")
        self.assertEqual(caught.exception.status, 409)

    def test_discarding_a_paid_bill_is_refused(self):
        bill = bills.mark_paid(self.enter(), self.accounts)
        with self.assertRaises(bills.Refused):
            bills.discard_draft(bill, self.admin)
        self.assertEqual(Invoice.objects.get(pk=bill.pk).status, "paid")

    def test_taking_a_draft_out_of_paid_is_refused(self):
        bill = bills.save(self.form(), self.accounts, today=TODAY)[0]
        with self.assertRaises(bills.Refused):
            bills.take_out_of_paid(bill, self.admin, "The cheque bounced, pay again")

    def test_cancel_reason_of_padded_spaces_is_too_short(self):
        bill = self.enter()
        with self.assertRaises(bills.Refused):
            bills.cancel(bill, self.accounts, "   short       ")

    def test_cancelled_bill_number_can_be_used_again(self):
        bill = self.enter()
        bills.cancel(bill, self.accounts, "Vendor sent a corrected bill")
        again = self.enter()
        self.assertEqual(again.bill_number, bill.bill_number)

    def test_a_cancelled_bill_frees_houses_for_a_draft_and_the_draft_then_holds_them(self):
        bills.cancel(self.enter(), self.accounts, "Vendor sent a corrected bill")
        bills.save(self.form(bill_number="SK/500"), self.accounts, today=TODAY)
        third = self.build(bill_number="SK/501")
        self.assertEqual(third["lines"], [])

    def test_vendor_of_a_saved_bill_does_not_change(self):
        bill = bills.save(self.form(), self.accounts, today=TODAY)[0]
        error = self.refused(invoice=bill, vendor=self.navkar, groups=[{"challan": "ch-2"}], version=1)
        self.assertEqual(error.status, 400)


class ShareTests(EdgeCase):
    def test_one_house_only_takes_all_the_charges(self):
        self.ready_challan("ch-o", "301", [("hh-2", "416")], day=DAY(2026, 12, 5))
        total = str(D(self.total(groups=[{"challan": "ch-o"}], transport="99.99")) + D("0.01"))
        bill = self.enter(groups=[{"challan": "ch-o"}], transport="99.99", bill_total=total)
        houses = self.adds_up(bill)
        self.assertEqual(sorted(h.charges_share for h in houses), [D("0"), D("100.00")])

    def test_bill_total_below_the_system_total_spreads_a_negative_round_off(self):
        total = str(D(self.total(transport="10")) - 50)
        bill = self.enter(transport="10", bill_total=total, reasons={"A19": "Vendor gave a discount of 50"})
        houses = self.adds_up(bill)
        self.assertEqual(bill.round_off, D("-50.00"))
        self.assertTrue(all(h.share + h.charges_share >= 0 for h in houses))
        self.assertEqual(sum(h.charges_share for h in houses), D("-40.00"))

    def test_same_house_number_in_two_slums_gets_two_charge_shares(self):
        other = make_slum(self.city, "Sanpada", "SN1")
        self.household("hh-s", "415", slum=other)
        entry = self.record("program_encounter", "tr-s", subject="hh-s",
                            encounter_type="Toilet Material & Construction Tracking", slum=other)
        self.answer(entry, "Type of material support provided", coded="Type A - 3 walls and 1 door wall")
        self.answer(entry, "Number of bricks given", number=100)
        self.answer(entry, "Number of cement bags given", number=2)
        self.answer(entry, "Phase 1 vendors", coded="Shree Sai Krupa Enterprises")
        self.answer(entry, "Select Sponsor Details", coded="HDFCLife")
        self.answer(entry, "Date of agreement", day=DAY(2026, 11, 20))
        self.answer(entry, "Phase 1 delivery date (latest)", day=DAY(2026, 12, 5))
        self.ready_challan("ch-s", "302", [("hh-s", "415")], slum=other)
        groups = [{"challan": "ch-1"}, {"challan": "ch-s"}]
        total = str(D(self.total(groups=groups, transport="300")))
        bill = self.enter(groups=groups, transport="300", bill_total=total)
        houses = self.adds_up(bill)
        self.assertEqual(sorted(h.charges_share for h in houses if h.charges_share), [D("100.00")] * 3)

    def test_forty_three_houses_and_three_materials_add_up_to_the_paisa(self):
        sand = make_material("Sand-2 Bags Phase-1", "p1", "2", 5)
        add_rate(self.vendor, sand, "47.37", "5", DAY(2026, 11, 1), self.admin)
        add_kit(self.city, "A", "p1", sand, "2.5", DAY(2026, 11, 1), self.admin)
        houses = []
        for index in range(43):
            uuid, number = "hb-{}".format(index), str(500 + index)
            self.household(uuid, number)
            self.tracking(uuid, bricks=230 + index, cement=3 + index % 3, uuid="tb-{}".format(index))
            houses.append((uuid, number))
        self.ready_challan("ch-big", "303", houses)
        groups = [{"challan": "ch-big"}]
        total = str(D(self.total(groups=groups, transport="1000.01", loading="333.33")) + D("0.73"))
        bill = self.enter(groups=groups, transport="1000.01", loading="333.33", bill_total=total)
        stored = self.adds_up(bill)
        self.assertEqual((bill.lines.count(), len(stored)), (3, 129))
        charges = [h.charges_share for h in stored if h.charges_share]
        self.assertEqual(len(charges), 43)
        self.assertLessEqual(max(charges) - min(charges), D("0.01"))
        self.assertEqual(bill.lines.get(material=sand).quantity, D("107.500"))


class SameHouseTwiceTests(EdgeCase):
    def test_the_same_challan_picked_twice_counts_its_houses_once(self):
        """The preview total for [ch-1, ch-1] equals the total for [ch-1]."""
        once = self.build()["figures"].system_total
        twice = self.build(groups=[{"challan": "ch-1"}, {"challan": "ch-1"}])["figures"].system_total
        self.assertEqual(twice, once)

    def test_a_house_on_two_challans_of_the_same_phase_is_billed_once(self):
        """Both challans picked: house 415's bricks and cement go on the bill once, and the bill saves."""
        self.ready_challan("ch-dup", "131", [("hh-1", "415")])
        once = self.build()["figures"].system_total
        draft = self.build(groups=[{"challan": "ch-1"}, {"challan": "ch-dup"}])
        self.assertEqual(draft["figures"].system_total, once)
        bill = bills.save(self.form(groups=[{"challan": "ch-1"}, {"challan": "ch-dup"}]), self.accounts, today=TODAY)[0]
        self.assertEqual(InvoiceHouse.objects.filter(line__invoice=bill).count(), 4)

    def test_house_07a_in_avni_is_held_by_house_7_space_a_on_another_bill(self):
        self.household("hh-7", "07A")
        self.tracking("hh-7", uuid="tr-7")
        self.ready_challan("ch-7", "307", [("hh-7", "07A")])
        old = Invoice.objects.create(vendor=self.vendor, bill_number="OLD", bill_date=DAY(2026, 12, 1),
                                     created_by=self.admin, modified_by=self.admin, status="entered")
        line = InvoiceLine.objects.create(invoice=old, material=self.bricks, slum=self.slum, phase="p1", source="copied",
                                          rate=D("8.5"), gst_percent=D("5"))
        InvoiceHouse.objects.create(line=line, slum=self.slum, household_number="7 a", material=self.bricks, phase="p1",
                                    quantity=D("230"), qty_source="copied")
        draft = self.build(groups=[{"challan": "ch-7"}])
        self.assertEqual([line["material"] for line in draft["lines"]], [self.cement])
        self.assertIn("A1", [r.code for r in draft["remarks"]])


class AvniOddityTests(EdgeCase):
    def test_two_answers_for_the_brick_count_do_not_add_up(self):
        from survey.models import Record
        entry = Record.objects.get(external_id="tr-hh-1")
        self.answer(entry, "Number of bricks given", number=300)
        bricks = [line for line in self.build()["lines"] if line["material"] == self.bricks][0]
        quantity = {h["number"]: h["quantity"] for h in bricks["houses"]}["415"]
        self.assertIn(quantity, (D("230"), D("300")))

    def test_count_stored_as_a_float_is_read_exactly(self):
        from survey.models import Answer
        Answer.objects.filter(record__external_id="tr-hh-1", question__name="Number of bricks given").update(value_number=230.0)
        Answer.objects.filter(record__external_id="tr-hh-2", question__name="Number of bricks given").update(value_number=199.9)
        bricks = [line for line in self.build()["lines"] if line["material"] == self.bricks][0]
        self.assertEqual(bricks["figures"].quantity, D("429.9"))

    def test_negative_avni_count_is_a_stop_not_a_crash(self):
        """A count of -5 in AVNI: the draft is refused (or saved) with remark A17, never a server error."""
        from survey.models import Answer
        Answer.objects.filter(record__external_id="tr-hh-2", question__name="Number of bricks given").update(value_number=-5)
        draft = self.build()
        self.assertIn("A17", [r.code for r in draft["remarks"]])
        try:
            bills.save(self.form(), self.accounts, today=TODAY)
        except bills.Refused:
            pass

    def test_challan_with_an_unknown_phase_is_named(self):
        """A challan whose phase text is not known says so, rather than only 'Nothing to bill'."""
        self.ready_challan("ch-u", "308", [("hh-2", "416")], phase="phase 1")
        draft = self.build(groups=[{"challan": "ch-u"}])
        texts = " ".join(r.text for r in draft["remarks"] if r.kind == "stop")
        self.assertIn("308", texts)

    def test_challan_with_no_houses_cannot_be_saved(self):
        self.challan("ch-e", "309", [])
        self.paper("challan", "ch-e")
        error = self.refused(groups=[{"challan": "ch-e"}])
        self.assertEqual(error.status, 409)
        self.assertIn("A12", [r.code for r in error.remarks])


class VerificationStateTests(EdgeCase):
    def test_agreement_verified_by_exception_counts_as_verified(self):
        Item.objects.filter(kind="agreement", household_uuid="hh-2").update(exception=True)
        self.assertNotIn("A5", [r.code for r in self.build()["remarks"]])

    def test_withdrawn_agreement_in_scope_is_a_remark(self):
        Item.objects.filter(kind="agreement", household_uuid="hh-2").update(status="withdrawn")
        self.assertIn("A5", [r.code for r in self.build()["remarks"] if r.kind == "remark"])
        self.assertNotIn("A5", [r.code for r in self.build()["remarks"] if r.kind == "stop"])

    def test_challan_before_the_verification_start_needs_no_paper(self):
        self.household("hh-n", "450")
        self.tracking("hh-n", p1_day=DAY(2026, 11, 25), uuid="tr-n")
        self.challan("ch-n", "310", ["hh-n"], day=DAY(2026, 11, 25))
        draft = bills.build(self.form(groups=[{"challan": "ch-n"}], bill_date="2026-11-30"), self.accounts, today=TODAY)
        stops = [r.code for r in draft["remarks"] if r.kind == "stop" and r.code != "A18"]
        self.assertEqual(stops, [])

    def test_rejected_challan_before_the_verification_start_still_stops(self):
        self.household("hh-n", "450")
        self.tracking("hh-n", p1_day=DAY(2026, 11, 25), uuid="tr-n")
        self.challan("ch-n", "310", ["hh-n"], day=DAY(2026, 11, 25))
        self.paper("challan", "ch-n", status="rejected")
        draft = bills.build(self.form(groups=[{"challan": "ch-n"}], bill_date="2026-11-30"), self.accounts, today=TODAY)
        self.assertIn("A3", [r.code for r in draft["remarks"]])


class CopyEdgeTests(TestCase):
    def setUp(self):
        self.old = OldBills()
        self.admin = make_user("admin", superuser=True)

    def copy(self):
        return copying.copy_all(self.admin, apply=True, today=DAY(2026, 12, 18))

    def old_bill(self, number="X1", day=DAY(2026, 6, 1), vendor=None, **fields):
        return OldInvoice.objects.create(vendor=vendor or self.old.navkar, invoice_number=number, invoice_date=day,
                                         created_by=self.old.user, modified_by=self.old.user, **fields)

    def item(self, bill, houses=("40", "41"), quantity=1, rate=75.0, tax=0.0, phase="2", material=None):
        return InvoiceItems.objects.create(invoice=bill, material_type=material or self.old.trap, slum=self.old.slum,
                                           household_numbers=list(houses), phase=phase, quantity=quantity, unit="3",
                                           rate=rate, tax=tax, created_by=self.old.user, modified_by=self.old.user)

    def test_old_bill_with_no_lines_but_transport_is_copied_not_a_crash(self):
        """An old bill of only transport (no lines) is copied or listed; the other bills still copy."""
        self.old_bill(transport_charges=100.0, final_total=100.0)
        report = self.copy()
        self.assertEqual(len(report.copied), 11)

    def test_old_bill_with_no_lines_and_no_money_is_copied(self):
        self.old_bill()
        report = self.copy()
        self.assertEqual(len(report.copied), 11)

    def test_old_bill_without_a_number_is_listed_not_a_crash(self):
        """invoice_number None (allowed by the old screen) does not stop the whole copy."""
        self.item(self.old_bill(number=None))
        report = self.copy()
        self.assertGreaterEqual(len(report.copied), 10)

    def test_old_bill_without_a_date_is_listed_not_a_crash(self):
        """invoice_date None (allowed by the old screen) does not stop the whole copy."""
        self.item(self.old_bill(day=None))
        report = self.copy()
        self.assertGreaterEqual(len(report.copied), 10)

    def test_two_old_bills_differing_only_in_case_are_listed_not_a_crash(self):
        """Old K1 and 'k1 ' of one vendor (the old screen allows both) do not stop the whole copy."""
        self.item(self.old_bill(number="k1 ", vendor=self.old.krupa), material=self.old.bricks, phase="1", rate=8.0, tax=5.0)
        report = self.copy()
        self.assertGreaterEqual(len(report.copied), 10)

    def test_old_credit_line_with_a_negative_quantity_is_listed_not_a_crash(self):
        """A negative old quantity (a return) does not stop the whole copy."""
        self.item(self.old_bill(total=-75.0, final_total=-75.0), quantity=-1)
        report = self.copy()
        self.assertGreaterEqual(len(report.copied), 10)

    def test_quantity_of_a_third_house_quantities_add_up_to_the_line(self):
        """Stored house quantities add up to the stored line quantity."""
        self.item(self.old_bill(), quantity=0.333333)
        self.copy()
        line = InvoiceLine.objects.get(invoice__bill_number="X1")
        self.assertEqual(sum(h.quantity for h in line.houses.all()), line.quantity)

    def test_rate_with_six_decimals_line_can_be_worked_out_from_what_is_stored(self):
        """taxable = stored quantity x stored rate, rounded to the paisa."""
        self.item(self.old_bill(), quantity=1000, rate=8.123456)
        self.copy()
        line = InvoiceLine.objects.get(invoice__bill_number="X1")
        self.assertEqual(line.taxable, (line.quantity * line.rate).quantize(D("0.01")))

    def test_old_bill_marked_paid_after_the_copy_is_copied_again_as_paid(self):
        self.copy()
        OldInvoice.objects.filter(invoice_number="N1").update(paid=True)
        report = self.copy()
        self.assertEqual([row["number"] for row in report.updated], ["N1"])
        self.assertEqual(Invoice.objects.get(bill_number="N1").status, "paid")
        OldInvoice.objects.filter(invoice_number="N1").update(paid=False)
        self.copy()
        self.assertEqual(Invoice.objects.get(bill_number="N1").status, "entered")

    def test_old_bill_paid_in_the_new_page_is_not_overwritten(self):
        self.copy()
        bill = Invoice.objects.get(bill_number="N1")
        from invoices.models import NEW_ONLY, CitySetting
        CitySetting.objects.update_or_create(city=bill.vendor.city, defaults={"stage": NEW_ONLY})
        bills.mark_paid(bill, self.admin)
        OldInvoice.objects.filter(invoice_number="N1").update(transport_charges=10.0)
        report = self.copy()
        self.assertEqual([row["number"] for row in report.conflicts], ["N1"])
        self.assertEqual(Invoice.objects.get(bill_number="N1").status, "paid")

    def test_old_bill_with_a_challan_number_keeps_it_on_its_lines(self):
        self.item(self.old_bill(challan_number="CH-77"))
        self.copy()
        self.assertEqual(InvoiceLine.objects.get(invoice__bill_number="X1").challan_number, "CH-77")

    def test_old_bill_of_2018_is_copied_without_a_challan_flag(self):
        self.item(self.old_bill(day=DAY(2018, 4, 1)))
        report = self.copy()
        bill = Invoice.objects.get(bill_number="X1")
        self.assertEqual((bill.bill_date, bill.reasons, report.no_challan), (DAY(2018, 4, 1), {}, []))

    def test_same_house_twice_in_one_old_line_is_kept_as_a_repeat(self):
        self.item(self.old_bill(), houses=("40", "040"))
        report = self.copy()
        houses = InvoiceHouse.objects.filter(line__invoice__bill_number="X1")
        self.assertEqual(sorted(h.repeat_reason for h in houses), ["", copying.REPEAT])
        self.assertEqual(len(report.repeats), 1)

    def test_copy_dry_run_then_apply_gives_the_same_counts(self):
        dry = copying.copy_all(self.admin, apply=False, today=DAY(2026, 12, 18))
        self.assertEqual(Material.objects.count(), 0)
        real = self.copy()
        self.assertEqual((len(dry.copied), len(dry.repeats)), (len(real.copied), len(real.repeats)))
