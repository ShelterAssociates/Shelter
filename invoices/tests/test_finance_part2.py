"""An accountant's audit of saved bills: every rupee reconciles, GST is right, history is kept, copies match the old screen."""

import random
from collections import defaultdict
from decimal import Decimal as D

from django.contrib.auth.models import Group
from django.test import TestCase

from invoices import bills, checks, copying, money
from invoices.models import AvniSponsorName, Invoice, InvoiceEvent, InvoiceHouse, InvoiceLine
from invoices.tests.bill_support import BillCase
from invoices.tests.seed_support import OldBills
from invoices.tests.support import DAY, NOW, add_rate, make_user
from mastersheet.models import Invoice as OldInvoice
from mastersheet.models import InvoiceItems
from sponsor.models import Sponsor, SponsorProject, SponsorProjectDetails
from survey.models import Answer

TODAY = DAY(2026, 12, 12)
TWO_PAISE = D("0.02")


def snapshot(bill):
    """Every stored figure of a bill, its lines and its houses."""
    bill = Invoice.objects.get(pk=bill.pk)
    head = (bill.subtotal, bill.gst_total, bill.transport, bill.loading, bill.system_total, bill.bill_total, bill.round_off)
    lines = list(InvoiceLine.objects.filter(invoice=bill).order_by("id").values_list(
        "material_id", "rate", "gst_percent", "quantity", "taxable", "cgst", "sgst", "gst", "line_total"))
    houses = list(InvoiceHouse.objects.filter(line__invoice=bill).order_by("id").values_list(
        "household_number", "material_id", "quantity", "share", "charges_share", "sponsor_id"))
    return head, lines, houses


class LedgerCase(BillCase):
    """Krupa's bill with an odd brick rate (₹8.37 at 5 %) so every rounding point is exercised."""

    def setUp(self):
        super().setUp()
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.city))[0])
        add_rate(self.vendor, self.bricks, "8.37", "5", DAY(2026, 12, 2), self.admin)

    def system_total(self, **fields):
        return bills.build(self.form(**fields), self.accounts, today=TODAY)["figures"].system_total

    def enter(self, off=D("0"), reasons=None, **fields):
        fields.setdefault("bill_total", str(self.system_total(**fields) + off))
        return bills.save(self.form(reasons=reasons or {}, **fields), self.accounts, finish=True, today=TODAY)[0]

    def assert_reconciles(self, bill):
        bill = Invoice.objects.get(pk=bill.pk)
        lines = list(bill.lines.all())
        houses = list(InvoiceHouse.objects.filter(line__invoice=bill))
        self.assertTrue(lines)
        self.assertEqual(bill.subtotal, sum((item.taxable for item in lines), D("0")))
        self.assertEqual(bill.gst_total, sum((item.gst for item in lines), D("0")))
        for item in lines:
            self.assertEqual(item.cgst, item.sgst, item)
            self.assertEqual(item.gst, item.cgst + item.sgst, item)
            self.assertEqual(item.taxable, money.round2(item.quantity * item.rate), item)
            self.assertEqual(item.cgst, money.round2(item.taxable * item.gst_percent / 200) if item.gst else D("0"), item)
            self.assertEqual(item.line_total, item.taxable + item.gst, item)
            self.assertEqual(sum((house.share for house in item.houses.all()), D("0")), item.line_total, item)
            self.assertEqual(sum((house.quantity for house in item.houses.all()), D("0")), item.quantity, item)
        self.assertEqual(bill.system_total, bill.subtotal + bill.gst_total + bill.transport + bill.loading)
        self.assertEqual(bill.bill_total, bill.system_total + bill.round_off)
        self.assertEqual(sum((h.share for h in houses), D("0")) + sum((h.charges_share for h in houses), D("0")),
                         bill.bill_total)
        return bill


class SavedBillTests(LedgerCase):
    def test_every_figure_reconciles_with_charges_and_small_round_off(self):
        bill = self.assert_reconciles(self.enter(off=D("0.37"), transport="333.33", loading="0.01"))
        self.assertEqual((bill.status, bill.round_off, bill.transport, bill.loading),
                         ("entered", D("0.37"), D("333.33"), D("0.01")))
        bricks = bill.lines.get(material=self.bricks)
        self.assertEqual((bricks.quantity, bricks.taxable, bricks.cgst, bricks.line_total),
                         (D("430.000"), D("3599.10"), D("89.98"), D("3779.06")))
        cement = bill.lines.get(material=self.cement)
        self.assertEqual((cement.taxable, cement.cgst, cement.line_total), (D("2380.00"), D("214.20"), D("2808.40")))
        self.assertEqual(bill.system_total, D("3779.06") + D("2808.40") + D("333.34"))
        charges = sorted(InvoiceHouse.objects.filter(line__invoice=bill).exclude(charges_share=0)
                         .values_list("charges_share", flat=True))
        self.assertEqual(charges, [D("166.85"), D("166.86")])

    def test_negative_round_off_still_adds_up(self):
        bill = self.assert_reconciles(self.enter(off=D("-0.49")))
        self.assertEqual(bill.round_off, D("-0.49"))
        self.assertEqual(sum(InvoiceHouse.objects.filter(line__invoice=bill).values_list("charges_share", flat=True)),
                         D("-0.49"))

    def test_large_difference_with_reason_still_adds_up(self):
        bill = self.assert_reconciles(self.enter(off=D("-150.00"), reasons={"A19": "Vendor gave a discount of 150"}))
        self.assertEqual((bill.round_off, bill.reasons), (D("-150.00"), {"A19": "Vendor gave a discount of 150"}))

    def test_charges_are_given_once_per_house_not_per_line(self):
        bill = self.enter(transport="100")
        per_house = defaultdict(D)
        for house in InvoiceHouse.objects.filter(line__invoice=bill):
            per_house[house.household_number] += house.charges_share
        self.assertEqual(dict(per_house), {"415": D("50.00"), "416": D("50.00")})
        self.assertEqual(InvoiceHouse.objects.filter(line__invoice=bill).exclude(charges_share=0).count(), 2)

    def test_resaving_a_draft_does_not_double_the_figures(self):
        bill, remarks = bills.save(self.form(transport="10"), self.accounts, today=TODAY)
        first = snapshot(bill)
        bill, remarks = bills.save(self.form(transport="10", version=1), self.accounts, bill, today=TODAY)
        self.assertEqual(snapshot(bill)[0], first[0])
        self.assertEqual([row[1:] for row in snapshot(bill)[2]], [row[1:] for row in first[2]])
        self.assertEqual(InvoiceHouse.objects.filter(line__invoice=bill).count(), 4)

    def test_a_discount_never_makes_a_house_cost_negative(self):
        """A vendor discount shared equally can push the smaller house below zero; per house cost must stay >= 0."""
        bill = self.enter(bill_total="500.00", reasons={"A19": "Vendor settled the bill at 500 only"})
        self.assert_reconciles(bill)
        per_house = defaultdict(D)
        for house in InvoiceHouse.objects.filter(line__invoice=bill):
            per_house[house.household_number] += house.share + house.charges_share
        self.assertTrue(all(cost >= 0 for cost in per_house.values()), dict(per_house))


class SponsorCostTests(LedgerCase):
    """House 416 belongs to SA Funds in AVNI, house 415 to HDFC Life; the city lets a challan mix sponsors, and each
    sponsor's houses go on their own bill."""

    def setUp(self):
        super().setUp()
        from invoices.models import CitySetting
        CitySetting.objects.filter(city=self.city).update(challan_one_sponsor=False)
        self.sa = Sponsor.objects.create(organization_name="SA Funds", address="Pune", user=self.admin)
        project = SponsorProject.objects.create(name="SA 2026", project_type="1", funds_sponsored=D("1"), status="2",
                                                created_by=self.admin, sponsor=self.sa)
        SponsorProjectDetails.objects.create(sponsor=self.sa, sponsor_project=project, slum=self.slum, household_code=[])
        AvniSponsorName.objects.create(avni_name="SA Funds", sponsor=self.sa, confirmed_by=self.admin, confirmed_on=NOW)
        answer = Answer.objects.get(record__external_id="tr-hh-2", question__name="Select Sponsor Details")
        answer.answer, answer.value_text = self.concept("SA Funds"), "SA Funds"
        answer.save()

    def by_sponsor(self, bill):
        found = defaultdict(D)
        for house in InvoiceHouse.objects.filter(line__invoice=bill):
            found[house.sponsor_id] += house.share + house.charges_share
        return dict(found)

    def test_sponsor_costs_add_up_to_each_bill(self):
        hdfc = self.assert_reconciles(self.enter(off=D("0.63"), transport="250.01", loading="99.99",
                                                 groups=[{"challan": "ch-1", "houses": ["hh-1"]}]))
        sa = self.assert_reconciles(self.enter(transport="10", bill_number="SK/413", groups=[{"challan": "ch-1", "houses": ["hh-2"]}]))
        self.assertEqual(self.by_sponsor(hdfc), {self.hdfc.id: hdfc.bill_total})
        self.assertEqual(self.by_sponsor(sa), {self.sa.id: sa.bill_total})
        houses = InvoiceHouse.objects.all()
        self.assertEqual(set(houses.filter(household_number="415").values_list("sponsor_id", flat=True)), {self.hdfc.id})
        self.assertEqual(set(houses.filter(household_number="416").values_list("sponsor_id", flat=True)), {self.sa.id})

    def test_two_sponsors_on_one_bill_are_refused(self):
        with self.assertRaises(bills.Refused) as refused:
            self.enter()
        self.assertIn("A28", [remark.code for remark in refused.exception.remarks])

    def test_sponsor_costs_across_bills_count_only_active_houses(self):
        hdfc = [{"challan": "ch-1", "houses": ["hh-1"]}]
        first = self.enter(transport="10", groups=hdfc)
        bills.cancel(first, self.accounts, "Vendor sent a corrected bill")
        second = self.enter(bill_number="SK/412-R", transport="20", groups=hdfc)
        active = defaultdict(D)
        for house in InvoiceHouse.objects.filter(is_active=True):
            active[house.sponsor_id] += house.share + house.charges_share
        self.assertEqual(sum(active.values()), Invoice.objects.get(pk=second.pk).bill_total)
        self.assertEqual(dict(active), self.by_sponsor(second))


class NoGstVendorTests(LedgerCase):
    """Navkar is "No GST added", yet its trap rate card says 18 %."""

    def setUp(self):
        super().setUp()
        add_rate(self.navkar, self.trap, "80.55", "18", DAY(2026, 12, 2), self.admin)

    def navkar_form(self, **fields):
        return self.form(vendor=self.navkar, groups=[{"challan": "ch-2"}], bill_number="NH/77", **fields)

    def test_no_gst_anywhere_and_the_bill_is_stopped(self):
        draft = bills.build(self.navkar_form(), self.accounts, today=TODAY)
        self.assertTrue(draft["lines"])
        for line in draft["lines"]:
            self.assertEqual((line["figures"].cgst, line["figures"].sgst, line["figures"].gst), (D("0"), D("0"), D("0")))
            self.assertEqual(line["figures"].line_total, line["figures"].taxable)
        self.assertEqual(draft["figures"].gst_total, D("0"))
        stops = [r for r in draft["remarks"] if r.code == "A16"]
        self.assertEqual([r.kind for r in stops], [checks.STOP])
        total = str(draft["figures"].system_total)
        with self.assertRaises(bills.Refused) as refused:
            bills.save(self.navkar_form(bill_total=total), self.accounts, finish=True, today=TODAY)
        self.assertIn("A16", [r.code for r in refused.exception.remarks])
        self.assertFalse(Invoice.objects.filter(status="entered").exists())

    def test_saved_draft_stores_zero_gst(self):
        bill, remarks = bills.save(self.navkar_form(), self.accounts, today=TODAY)
        self.assertEqual(bill.gst_total, D("0"))
        for line in bill.lines.all():
            self.assertEqual((line.cgst, line.sgst, line.gst, line.line_total), (D("0"), D("0"), D("0"), line.taxable))

    def test_saved_draft_does_not_show_a_gst_percent_it_did_not_charge(self):
        bill, remarks = bills.save(self.navkar_form(), self.accounts, today=TODAY)
        self.assertEqual([line.gst_percent for line in bill.lines.all() if line.gst == 0 and line.gst_percent],
                         [], "a line with no GST charged still says it is taxed at that %")


class CancelTests(LedgerCase):
    def test_cancelled_bill_keeps_its_figures_and_holds_nothing(self):
        bill = self.enter(off=D("0.21"), transport="45.45")
        before = snapshot(bill)
        bills.cancel(bill, self.accounts, "Vendor sent a corrected bill")
        after = snapshot(bill)
        self.assertEqual(after, before)
        self.assertFalse(InvoiceHouse.objects.filter(line__invoice=bill, is_active=True).exists())
        self.assertEqual(InvoiceHouse.objects.filter(line__invoice=bill).count(), 4)
        event = InvoiceEvent.objects.get(invoice=bill, kind="cancelled")
        self.assertEqual((event.before["status"], event.after["status"], event.before["bill_total"]),
                         ("entered", "cancelled", str(before[0][5])))
        draft = bills.build(self.form(bill_number="SK/412-R"), self.accounts, today=TODAY)
        self.assertEqual(sum(len(line["houses"]) for line in draft["lines"]), 4)
        self.assertNotIn("A1", [r.code for r in draft["remarks"]])

    def test_a_cancelled_bill_number_can_be_used_again_without_double_counting(self):
        bill = self.enter()
        bills.cancel(bill, self.accounts, "Typed against the wrong challan")
        again = self.enter()
        self.assertEqual(Invoice.objects.filter(bill_key=again.bill_key).exclude(status="cancelled").count(), 1)
        self.assertEqual(sum(InvoiceHouse.objects.filter(is_active=True).values_list("share", flat=True)) +
                         sum(InvoiceHouse.objects.filter(is_active=True).values_list("charges_share", flat=True)),
                         Invoice.objects.get(pk=again.pk).bill_total)


class PaidTests(LedgerCase):
    def test_paid_bill_cannot_change_and_taking_it_out_keeps_history(self):
        bill = bills.mark_paid(self.enter(transport="12.34"), self.accounts)
        paid = snapshot(bill)
        for data in (self.form(version=bill.version), self.form(version=bill.version, transport="999")):
            for finish in (False, True):
                with self.assertRaises(bills.Refused) as refused:
                    bills.save(data, self.accounts, bill, finish=finish, today=TODAY)
                self.assertEqual(refused.exception.status, 409)
        with self.assertRaises(bills.Refused):
            bills.save(self.form(version=bill.version), self.admin, bill, today=TODAY)
        with self.assertRaises(bills.Refused):
            bills.discard_draft(bill, self.admin)
        with self.assertRaises(bills.Refused):
            bills.mark_paid(bill, self.accounts)
        self.assertEqual(snapshot(bill), paid)
        with self.assertRaises(bills.Refused):
            bills.take_out_of_paid(bill, self.admin, "short")
        bill = bills.take_out_of_paid(bill, self.admin, "The cheque bounced, pay again")
        self.assertEqual((bill.status, bill.paid_on, bill.paid_by), ("entered", None, None))
        self.assertEqual(snapshot(bill), paid)
        kinds = list(InvoiceEvent.objects.filter(invoice=bill).order_by("id").values_list("kind", flat=True))
        self.assertEqual(kinds, ["created", "paid", "unpaid"])
        paid_event = InvoiceEvent.objects.get(invoice=bill, kind="paid")
        unpaid_event = InvoiceEvent.objects.get(invoice=bill, kind="unpaid")
        self.assertEqual((paid_event.before["status"], paid_event.after["status"]), ("entered", "paid"))
        self.assertEqual((unpaid_event.before["status"], unpaid_event.after["status"]), ("paid", "entered"))
        self.assertEqual(unpaid_event.comment, "The cheque bounced, pay again")
        self.assertEqual(unpaid_event.before["bill_total"], str(paid[0][5]))


class CopyLedgerTests(TestCase):
    """The fixture's old bills plus random ones with odd rates, GST rates and charges, totalled the old screen's way."""

    def setUp(self):
        self.old = OldBills()
        self.admin = make_user("admin", superuser=True)
        rng = random.Random(2026)
        materials = [self.old.bricks, self.old.cement, self.old.trap, self.old.septic, self.old.white]
        house = 1000
        for number in range(30):
            vendor = self.old.krupa if number % 2 else self.old.navkar
            bill = OldInvoice.objects.create(
                vendor=vendor, invoice_number="R{}".format(number), invoice_date=DAY(2026, 10, 1 + number % 28),
                transport_charges=rng.choice((0, 150, 333.33, 1200.5)), loading_unloading_charges=rng.choice((0, 0.01, 75)),
                roundoff=rng.choice((0, 0.4, -0.37, 0.99, -0.01)), paid=number % 3 == 0,
                created_by=self.old.user, modified_by=self.old.user)
            for item in range(rng.randint(1, 4)):
                count = rng.randint(1, 5)
                houses = [str(house + step) for step in range(count)]
                house += count
                InvoiceItems.objects.create(
                    invoice=bill, material_type=rng.choice(materials), slum=self.old.slum, household_numbers=houses,
                    phase=rng.choice(("1", "2")), quantity=rng.choice((1, 3, 4, 7, 150, 180, 230)), unit="3",
                    rate=rng.randint(100, 500000) / 100.0, tax=rng.choice((0, 0, 5, 12, 18, 28)),
                    created_by=self.old.user, modified_by=self.old.user)
        OldInvoice.objects.filter(invoice_number="K3").update(transport_charges=-50, roundoff=0.3)
        for bill in OldInvoice.objects.all():
            bill.refresh_from_db()
            bill.recalculate_totals()

    def copy(self):
        return copying.copy_all(self.admin, apply=True, today=DAY(2026, 12, 18))

    def test_every_copy_matches_the_old_final_total_and_lines(self):
        self.copy()
        olds = OldInvoice.objects.order_by("id")
        self.assertEqual(Invoice.objects.filter(source="copied").count(), olds.count())
        gaps = []
        for old in olds:
            bill = Invoice.objects.get(old_id=old.pk)
            self.assertEqual(bill.bill_total, money.round2(old.final_total), old.invoice_number)
            self.assertEqual(bill.status, "paid" if old.paid else "entered")
            items = list(old.invoiceitems_set.order_by("id"))
            lines = list(bill.lines.order_by("id"))
            self.assertEqual(len(lines), len(items), old.invoice_number)
            for item, line in zip(items, lines):
                gap = abs(line.line_total - money.round2(item.total))
                gaps.append(gap)
                if item.tax:
                    self.assertLessEqual(gap, TWO_PAISE, (old.invoice_number, item.rate, item.tax))
                    self.assertEqual(line.cgst, line.sgst)
                else:
                    self.assertEqual(gap, D("0"), (old.invoice_number, item.rate))
                    self.assertEqual(line.gst, D("0"))
            new_lines = sum((line.line_total for line in lines), D("0"))
            self.assertEqual(bill.round_off, bill.bill_total - bill.system_total)
            self.assertEqual(bill.round_off - (money.round2(old.roundoff) + money.round2(old.transport_charges) -
                                               bill.transport), money.round2(old.total) - new_lines, old.invoice_number)
            self.assertEqual(bill.old_figures, {"total": str(old.total), "final_total": str(old.final_total),
                                                "roundoff": str(old.roundoff),
                                                "lines": [str(item.total) for item in items]})
            houses = InvoiceHouse.objects.filter(line__invoice=bill)
            self.assertEqual(sum((h.share + h.charges_share for h in houses), D("0")), bill.bill_total, old.invoice_number)
            for line in lines:
                self.assertEqual(sum((h.share for h in line.houses.all()), D("0")), line.line_total)
        self.assertTrue(any(gaps), "the random bills should exercise at least one paisa of new rounding")

    def test_negative_old_transport_lands_in_round_off(self):
        self.copy()
        old = OldInvoice.objects.get(invoice_number="K3")
        bill = Invoice.objects.get(old_id=old.pk)
        self.assertEqual((bill.transport, bill.bill_total), (D("0.00"), money.round2(old.final_total)))
        self.assertEqual(bill.round_off, money.round2(old.roundoff) - D("50") + money.round2(old.total) -
                         (bill.subtotal + bill.gst_total))

    def test_copying_twice_changes_nothing(self):
        self.copy()
        first = {bill.pk: snapshot(bill) for bill in Invoice.objects.all()}
        events = InvoiceEvent.objects.count()
        report = self.copy()
        self.assertEqual((len(report.copied), len(report.updated), len(report.conflicts)), (0, 0, 0))
        self.assertEqual(len(report.unchanged), OldInvoice.objects.count())
        self.assertEqual({bill.pk: snapshot(bill) for bill in Invoice.objects.all()}, first)
        self.assertEqual(InvoiceEvent.objects.count(), events)

    def test_a_zero_gst_line_on_an_exact_half_paisa_matches_the_old_screen(self):
        """0.5 bag at ₹80.25 is ₹40.125: the old screen's round() gave 40.12, the new half-up rounding gives 40.13."""
        old = OldInvoice.objects.create(vendor=self.old.navkar, invoice_number="HALF", invoice_date=DAY(2026, 11, 3),
                                        created_by=self.old.user, modified_by=self.old.user)
        InvoiceItems.objects.create(invoice=old, material_type=self.old.trap, slum=self.old.slum,
                                    household_numbers=["9001"], phase="2", quantity=0.5, unit="2", rate=80.25, tax=0,
                                    created_by=self.old.user, modified_by=self.old.user)
        old.recalculate_totals()
        self.copy()
        old.refresh_from_db()
        bill = Invoice.objects.get(old_id=old.pk)
        self.assertEqual(bill.bill_total, money.round2(old.final_total))
        self.assertEqual(bill.lines.get().line_total, D("40.13"))
        self.assertEqual(bill.round_off, money.round2(old.final_total) - D("40.13"))
