from decimal import Decimal as D
from unittest import mock

from django.contrib.auth.models import Group
from django.core import mail

from invoices import bills
from invoices.models import ChangeRequest, CitySetting, Invoice, InvoiceEvent, InvoiceHouse
from invoices.tests.bill_support import BillCase
from invoices.tests.support import DAY, make_user

TODAY = DAY(2026, 12, 12)


class BillServiceCase(BillCase):
    def setUp(self):
        super().setUp()
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.city))[0])

    def total(self, **fields):
        return str(bills.build(self.form(**fields), self.accounts, today=TODAY)["figures"].system_total)

    def enter(self, **fields):
        fields.setdefault("bill_total", self.total(**fields))
        return bills.save(self.form(**fields), self.accounts, finish=True, today=TODAY)[0]


class SaveTests(BillServiceCase):
    def test_save_draft_then_enter(self):
        bill, remarks = bills.save(self.form(), self.accounts, today=TODAY)
        self.assertEqual((bill.status, bill.version), ("draft", 1))
        self.assertEqual(InvoiceHouse.objects.filter(line__invoice=bill, is_active=True).count(), 4)
        total = str(bills.build(self.form(), self.accounts, bill, TODAY)["figures"].system_total)
        bill, remarks = bills.save(self.form(bill_total=total, version=1), self.accounts, bill, finish=True, today=TODAY)
        self.assertEqual((bill.status, bill.version), ("entered", 2))
        self.assertEqual(bill.bill_total, D(total))

    def test_stops_block_entering_but_not_a_draft(self):
        from verification.models import Item
        bill, remarks = bills.save(self.form(), self.accounts, today=TODAY)
        Item.objects.filter(kind="challan_house", household_uuid="hh-2").update(status="waiting")       # waits again after the draft
        bill, remarks = bills.save(self.form(version=1), self.accounts, bill, today=TODAY)
        self.assertEqual(bill.status, "draft")
        with self.assertRaises(bills.Refused) as refused:
            bills.save(self.form(bill_total=self.total(), version=bill.version), self.accounts, bill, finish=True, today=TODAY)
        self.assertIn("A4", [r.code for r in refused.exception.remarks])

    def test_reason_needed_for_reason_remarks(self):
        off = str(D(self.total()) + 5)
        with self.assertRaises(bills.Refused) as refused:
            bills.save(self.form(bill_total=off), self.accounts, finish=True, today=TODAY)
        self.assertEqual([r.code for r in refused.exception.remarks], ["A19"])
        bill = bills.save(self.form(bill_total=off, reasons={"A19": "Vendor added ₹5 for unloading"}), self.accounts,
                          finish=True, today=TODAY)[0]
        self.assertEqual((bill.reasons, bill.round_off), ({"A19": "Vendor added ₹5 for unloading"}, D("5.00")))

    def test_stale_version_is_refused(self):
        bill, remarks = bills.save(self.form(), self.accounts, today=TODAY)
        bills.save(self.form(version=1, transport="10"), self.accounts, bill, today=TODAY)
        with self.assertRaises(bills.Refused) as refused:
            bills.save(self.form(version=1), self.accounts, bill, today=TODAY)
        self.assertEqual(refused.exception.status, 409)
        self.assertIn("changed this bill at", refused.exception.message)

    def test_save_ignores_quantities_and_rates_from_the_browser(self):
        data = self.form(bill_total=self.total())
        data["lines"] = [{"material": self.bricks.id, "rate": "1", "houses": [{"number": "415", "quantity": "1"}]}]
        bill = bills.save(data, self.accounts, finish=True, today=TODAY)[0]
        bricks = bill.lines.get(material=self.bricks)
        self.assertEqual((bricks.rate, bricks.quantity), (D("8.5000"), D("430.000")))

    def test_practice_stage_saves_practice_and_holds_nothing(self):
        CitySetting.objects.filter(city=self.city).update(stage=1)
        bill = self.enter()
        self.assertTrue(bill.is_practice)
        self.assertFalse(InvoiceHouse.objects.filter(line__invoice=bill, is_active=True).exists())
        CitySetting.objects.filter(city=self.city).update(stage=2)
        real = self.enter()
        self.assertFalse(real.is_practice)
        self.assertEqual(InvoiceHouse.objects.filter(line__invoice=real, is_active=True).count(), 4)

    def test_shares_add_up_and_charges_split_equally(self):
        total = D(self.total(transport="500", loading="0")) + D("0.40")
        bill = self.enter(transport="500", loading="0", bill_total=str(total))
        houses = list(InvoiceHouse.objects.filter(line__invoice=bill))
        self.assertEqual(sum(h.share for h in houses) + sum(h.charges_share for h in houses), bill.bill_total)
        per_house = sorted(h.charges_share for h in houses if h.charges_share)
        self.assertEqual(per_house, [D("250.20"), D("250.20")])
        for line in bill.lines.all():
            self.assertEqual(sum(h.share for h in line.houses.all()), line.line_total)

    def test_money_rule_broken_refuses_and_mails(self):
        with mock.patch("invoices.checks.broken_rules", return_value=["subtotal"]):
            with self.assertRaises(bills.Refused) as refused:
                bills.save(self.form(bill_total=self.total()), self.accounts, finish=True, today=TODAY)
        self.assertEqual(refused.exception.remarks[0].code, "A25")
        self.assertEqual(Invoice.objects.count(), 0)
        self.assertIn("money rule broken", mail.outbox[0].subject)

    def test_events_record_before_and_after(self):
        bill = self.enter()
        event = InvoiceEvent.objects.get(invoice=bill)
        self.assertEqual((event.kind, event.before, event.after["status"]), ("created", {}, "entered"))
        self.assertEqual(sorted(line["material"] for line in event.after["lines"]),
                         ["Bricks-230 Phase-1", "Cement-4 Bags Phase-1"])

    def test_user_of_another_city_is_refused(self):
        stranger = make_user("thane", "Account")
        with self.assertRaises(bills.Refused) as refused:
            bills.save(self.form(), stranger, today=TODAY)
        self.assertEqual(refused.exception.status, 403)

    def test_same_bill_number_twice_is_refused_when_entering(self):
        self.enter()
        self.household("hh-3", "417")
        with self.assertRaises(bills.Refused) as refused:
            bills.save(self.form(groups=[{"challan": "ch-2"}], vendor=self.navkar, bill_total="1"), self.accounts,
                       finish=True, today=TODAY)
        self.assertNotIn("A20", [r.code for r in refused.exception.remarks])


class PaidAndCancelTests(BillServiceCase):
    def test_mark_paid_refused_with_open_change_request(self):
        bill = self.enter()
        ChangeRequest.objects.create(slum=self.slum, household_number="415", invoice=bill, what="quantity",
                                     asked_by=self.accounts)
        with self.assertRaises(bills.Refused):
            bills.mark_paid(bill, self.accounts)
        ChangeRequest.objects.update(status="done")
        self.assertEqual(bills.mark_paid(bill, self.accounts).status, "paid")

    def test_paid_is_locked_and_only_superuser_takes_it_out(self):
        bill = bills.mark_paid(self.enter(), self.accounts)
        with self.assertRaises(bills.Refused):
            bills.save(self.form(version=bill.version), self.accounts, bill, today=TODAY)
        with self.assertRaises(bills.Refused):
            bills.take_out_of_paid(bill, self.accounts, "The vendor returned the money")
        with self.assertRaises(bills.Refused):
            bills.cancel(bill, self.accounts, "Paid twice by mistake")
        bill = bills.take_out_of_paid(bill, self.admin, "The cheque bounced, pay again")
        self.assertEqual(bill.status, "entered")
        self.assertEqual(InvoiceEvent.objects.filter(invoice=bill, kind="unpaid").get().comment, "The cheque bounced, pay again")

    def test_cancel_frees_houses_for_a_new_bill(self):
        bill = self.enter()
        with self.assertRaises(bills.Refused):
            bills.cancel(bill, self.accounts, "short")
        bills.cancel(bill, self.accounts, "Vendor sent a corrected bill")
        self.assertFalse(InvoiceHouse.objects.filter(line__invoice=bill, is_active=True).exists())
        again = self.enter(bill_number="SK/412-R")
        self.assertEqual(InvoiceHouse.objects.filter(line__invoice=again, is_active=True).count(), 4)
        self.assertEqual(Invoice.objects.get(pk=bill.pk).status, "cancelled")

    def test_discard_draft_keeps_the_row(self):
        bill, remarks = bills.save(self.form(), self.accounts, today=TODAY)
        bills.discard_draft(bill, self.accounts)
        bill.refresh_from_db()
        self.assertEqual((bill.status, bill.cancel_reason, bill.lines.count()), ("cancelled", "Draft discarded", 0))
        with self.assertRaises(bills.Refused):
            bills.discard_draft(self.enter(), self.accounts)

    def test_a_draft_holds_its_houses(self):
        bills.save(self.form(), self.accounts, today=TODAY)
        draft = bills.build(self.form(bill_number="OTHER"), self.accounts, today=TODAY)
        self.assertEqual(draft["lines"], [])
        self.assertIn("A1", [r.code for r in draft["remarks"]])


class FinanceFixTests(BillServiceCase):
    def test_a_large_difference_is_shared_by_value_so_no_house_goes_below_zero(self):
        bill = self.enter(bill_total="500.00", reasons={"A19": "Vendor gave a discount on the whole bill"})
        houses = InvoiceHouse.objects.filter(line__invoice=bill)
        per_house = {}
        for house in houses:
            per_house[house.household_number] = per_house.get(house.household_number, D("0")) + house.share + house.charges_share
        self.assertTrue(all(cost >= 0 for cost in per_house.values()), per_house)
        self.assertEqual(sum(per_house.values()), D("500.00"))

    def test_small_round_off_is_still_shared_equally(self):
        total = D(self.total()) + D("0.40")
        bill = self.enter(bill_total=str(total))
        charges = sorted(h.charges_share for h in InvoiceHouse.objects.filter(line__invoice=bill) if h.charges_share)
        self.assertEqual(charges, [D("0.20"), D("0.20")])

    def test_no_gst_vendor_line_stores_zero_gst_percent(self):
        from invoices.tests.support import add_rate
        add_rate(self.navkar, self.pan, "570", "18", DAY(2026, 12, 1), self.admin)
        bill, remarks = bills.save(self.form(vendor=self.navkar, groups=[{"challan": "ch-2"}]), self.accounts, today=TODAY)
        pan = bill.lines.get(material=self.pan)
        self.assertEqual((pan.gst_percent, pan.gst), (D("0.00"), D("0.00")))
        self.assertIn("A16", [r.code for r in remarks])

    def test_cancelling_a_paid_bill_keeps_its_houses_billed(self):
        bill = bills.mark_paid(self.enter(), self.accounts)
        bills.cancel(bill, self.admin, "Vendor will refund; record pending")
        self.assertEqual(InvoiceHouse.objects.filter(line__invoice=bill, is_active=True).count(), 4)
        draft = bills.build(self.form(bill_number="AGAIN"), self.accounts, today=TODAY)
        self.assertEqual(draft["lines"], [])


class AnalystFixTests(BillServiceCase):
    def test_paying_is_checked_against_the_bills_city_not_the_vendors(self):
        from invoices.tests.support import make_city, make_vendor
        thane = make_city("Thane")
        bill = self.enter()
        self.vendor.city = thane
        self.vendor.save()
        thane_accounts = make_user("thane-acc", "Account")
        thane_accounts.groups.add(Group.objects.get_or_create(name="Thane")[0])
        with self.assertRaises(bills.Refused):
            bills.mark_paid(bill, thane_accounts)
        self.assertEqual(bills.mark_paid(bill, self.accounts).status, "paid")
        self.assertTrue(make_vendor)

    def test_change_request_keeps_its_house_when_the_bill_is_saved_again(self):
        bill, remarks = bills.save(self.form(), self.accounts, today=TODAY)
        house = InvoiceHouse.objects.get(line__invoice=bill, household_number="415", material=self.bricks)
        request = ChangeRequest.objects.create(slum=self.slum, household_number="415", invoice=bill, house=house,
                                               what="quantity", material=self.bricks, asked_by=self.accounts)
        bills.save(self.form(version=bill.version, transport="10"), self.accounts, bill, today=TODAY)
        request.refresh_from_db()
        self.assertIsNotNone(request.house)
        self.assertEqual((request.house.household_number, request.house.material), ("415", self.bricks))

    def test_an_unchanged_save_writes_nothing(self):
        bill, remarks = bills.save(self.form(), self.accounts, today=TODAY)
        again, remarks = bills.save(self.form(version=bill.version), self.accounts, bill, today=TODAY)
        self.assertEqual((again.version, InvoiceEvent.objects.filter(invoice=bill).count()), (bill.version, 1))

    def test_cancel_and_discard_withdraw_open_requests(self):
        bill, remarks = bills.save(self.form(), self.accounts, today=TODAY)
        request = ChangeRequest.objects.create(slum=self.slum, household_number="415", invoice=bill, what="quantity",
                                               asked_by=self.accounts)
        bills.discard_draft(bill, self.accounts)
        request.refresh_from_db()
        self.assertEqual(request.status, "withdrawn")


class PageSafetyTests(BillServiceCase):
    def test_an_entered_bill_stays_entered_when_saved_without_finish(self):
        bill = self.enter()
        again, remarks = bills.save(self.form(version=bill.version, transport="10", bill_total=str(bill.bill_total + 10)),
                                    self.accounts, bill, today=TODAY)
        self.assertEqual(again.status, "entered")

    def test_another_citys_bill_cannot_be_built_or_saved(self):
        bill = self.enter()
        stranger = make_user("pune-acc", "Account")
        stranger.groups.add(Group.objects.get_or_create(name="Pune")[0])
        with self.assertRaises(bills.Refused) as refused:
            bills.build(self.form(), stranger, bill, TODAY)
        self.assertEqual(refused.exception.status, 403)

    def test_a_sponsor_with_two_projects_in_the_slum_asks_to_pick_one(self):
        from decimal import Decimal
        from sponsor.models import SponsorProject, SponsorProjectDetails
        second = SponsorProject.objects.create(name="HDFC 2027", project_type="1", funds_sponsored=Decimal("1"), status="2",
                                               created_by=self.admin, sponsor=self.hdfc)
        SponsorProjectDetails.objects.create(sponsor=self.hdfc, sponsor_project=second, slum=self.slum, household_code=[])
        remarks = bills.build(self.form(), self.accounts, today=TODAY)["remarks"]
        self.assertTrue(any(r.code == "A23" and "pick one" in r.text for r in remarks), remarks)
        picked = bills.build(self.form(sponsor_projects={"hh-1": second.id, "hh-2": second.id}), self.accounts, today=TODAY)
        self.assertFalse(any("pick one" in r.text for r in picked["remarks"]))


class ReadyOwnBillTests(BillServiceCase):
    def test_a_saved_bills_own_challans_are_listed_when_it_is_opened_again(self):
        from invoices import compose
        bill = self.enter()
        self.assertEqual(compose.ready(self.city, self.vendor, TODAY), [])
        self.assertEqual([g["challan"]["number"] for g in compose.ready(self.city, self.vendor, TODAY, invoice=bill)], ["123"])


class PreviewWithoutNumberTests(BillServiceCase):
    def test_preview_works_before_the_bill_number_is_typed(self):
        draft = bills.build(self.form(bill_number=""), self.accounts, today=TODAY, require_number=False)
        self.assertEqual(len(draft["lines"]), 2)
        self.assertIn("Type the bill number written on the vendor's bill", [r.text for r in draft["remarks"] if r.kind == "stop"])

    def test_saving_still_needs_the_bill_number(self):
        with self.assertRaises(bills.Refused) as refused:
            bills.save(self.form(bill_number=""), self.accounts, today=TODAY)
        self.assertEqual(refused.exception.status, 400)
