import shutil
import tempfile
from decimal import Decimal as D
from pathlib import Path

import openpyxl
from django.core.management import call_command
from django.test import TestCase

from invoices import bills, copying, dashboard
from invoices.models import Invoice, InvoiceEvent, InvoiceHouse, Material, Vendor
from invoices.tests.seed_support import OldBills
from invoices.tests.support import DAY, make_user
from mastersheet.models import Invoice as OldInvoice
from mastersheet.models import InvoiceItems

TODAY = DAY(2026, 12, 18)


class CopyCase(TestCase):
    def setUp(self):
        self.old = OldBills()
        self.admin = make_user("admin", superuser=True)

    def copy(self, apply=True):
        return copying.copy_all(self.admin, apply=apply, today=TODAY)


class CopyTests(CopyCase):
    def test_dry_run_writes_nothing(self):
        report = self.copy(apply=False)
        self.assertEqual((Invoice.objects.count(), Vendor.objects.count(), len(report.copied)), (0, 0, 10))

    def test_copy_keeps_old_figures_and_recomputes(self):
        self.copy()
        bill = Invoice.objects.get(old_id=OldInvoice.objects.get(invoice_number="K3").pk)
        self.assertEqual((bill.source, bill.status, bill.bill_number), ("copied", "entered", "K3"))
        bricks = bill.lines.get(material__name="Bricks")
        self.assertEqual((bricks.quantity, bricks.rate, bricks.gst_percent, bricks.taxable, bricks.gst),
                         (D("300.000"), D("8.5000"), D("5.00"), D("2550.00"), D("127.50")))
        self.assertEqual(sorted(bill.old_figures), ["final_total", "lines", "roundoff", "total"])
        self.assertEqual(bill.bill_total, D(str(OldInvoice.objects.get(invoice_number="K3").final_total)).quantize(D("0.01")))
        self.assertEqual(sorted(h.household_number for h in bricks.houses.all()), ["5", "6"])
        self.assertEqual(InvoiceEvent.objects.get(invoice=bill).kind, "copied")

    def test_vendors_and_materials_are_created_inactive_when_missing(self):
        report = self.copy()
        krupa = Vendor.objects.get(old_vendor=self.old.krupa)
        self.assertEqual((krupa.is_active, krupa.gst_mode), (False, "added"))
        self.assertEqual(Material.objects.get(old_material=self.old.septic).phase, "st")
        self.assertIn("Shree Sai Krupa Enterprises", report.created_vendors)

    def test_copy_is_idempotent(self):
        self.copy()
        counts = (Invoice.objects.count(), InvoiceHouse.objects.count())
        report = self.copy()
        self.assertEqual((len(report.copied), len(report.updated), len(report.unchanged)), (0, 0, 10))
        self.assertEqual((Invoice.objects.count(), InvoiceHouse.objects.count()), counts)

    def test_recopy_updates_untouched_and_reports_conflicts(self):
        self.copy()
        k1, k2 = OldInvoice.objects.get(invoice_number="K1"), OldInvoice.objects.get(invoice_number="K2")
        for old in (k1, k2):
            InvoiceItems.objects.filter(invoice=old).update(rate=9.0)
            old.save()
        touched = Invoice.objects.get(old_id=k2.pk)
        InvoiceEvent.objects.create(invoice=touched, kind="changed", user=self.admin)
        report = self.copy()
        self.assertEqual([row["number"] for row in report.updated], ["K1"])
        self.assertEqual([row["number"] for row in report.conflicts], ["K2"])
        self.assertEqual(Invoice.objects.get(old_id=k1.pk).lines.get().rate, D("9.0000"))
        self.assertEqual(Invoice.objects.get(old_id=k2.pk).lines.get().rate, D("8.5000"))

    def test_deleted_old_bill_is_listed_not_deleted(self):
        self.copy()
        old = OldInvoice.objects.get(invoice_number="N4")
        InvoiceItems.objects.filter(invoice=old).delete()
        old.delete()
        report = self.copy()
        self.assertEqual([row["number"] for row in report.deleted_in_old], ["N4"])
        self.assertTrue(Invoice.objects.filter(bill_number="N4", old_invoice=None).exists())

    def test_unreadable_house_is_listed(self):
        line = InvoiceItems.objects.filter(invoice__invoice_number="N1").get()
        InvoiceItems.objects.filter(pk=line.pk).update(household_numbers=["12", "x-9", None])
        report = self.copy()
        self.assertEqual([(row["number"], row["house"]) for row in report.skipped_houses], [("N1", "x-9"), ("N1", "None")])
        self.assertEqual(InvoiceHouse.objects.filter(line__invoice__bill_number="N1").count(), 1)

    def test_old_double_billing_kept_with_repeat_reason(self):
        old = OldInvoice.objects.get(invoice_number="N2")
        InvoiceItems.objects.filter(invoice=old).update(household_numbers=["13", "14"])
        InvoiceItems.objects.filter(invoice__invoice_number="N3").update(household_numbers=["13", "16"])
        report = self.copy()
        repeated = InvoiceHouse.objects.exclude(repeat_reason="")
        self.assertEqual([(h.household_number, h.repeat_reason) for h in repeated], [("13", "copied from old screen")])
        self.assertEqual(len(report.repeats), 1)

    def test_bill_in_both_screens_is_skipped(self):
        from invoices.tests.support import make_material
        vendor = Vendor.objects.create(name="Navkar", city=self.old.city, gst_mode="none", old_vendor=self.old.navkar)
        Invoice.objects.create(vendor=vendor, bill_number="n1 ", bill_date=DAY(2026, 6, 1), created_by=self.admin,
                               modified_by=self.admin, status="entered")
        report = self.copy()
        self.assertEqual([row["number"] for row in report.both_screens], ["N1"])
        self.assertFalse(Invoice.objects.filter(old_id=OldInvoice.objects.get(invoice_number="N1").pk).exists())
        self.assertTrue(make_material)

    def test_december_bill_without_challan_is_flagged(self):
        self.old.line(self.old.krupa, "K12", DAY(2026, 12, 3), self.old.bricks, 8.5, 5.0, 180, "1")
        report = self.copy()
        bill = Invoice.objects.get(bill_number="K12")
        self.assertEqual(bill.reasons, {"A2": "No challan (old screen)"})
        self.assertEqual([row["number"] for row in report.no_challan], ["K12"])

    def test_paid_old_bill_copied_as_paid(self):
        OldInvoice.objects.filter(invoice_number="K1").update(paid=True)
        self.copy()
        self.assertEqual(Invoice.objects.get(bill_number="K1").status, "paid")

    def test_copied_houses_hold_against_new_bills(self):
        self.copy()
        self.assertTrue(InvoiceHouse.objects.filter(line__invoice__bill_number="K3", is_active=True).exists())

    def test_old_bill_whose_lines_do_not_add_up_is_listed(self):
        OldInvoice.objects.filter(invoice_number="N1").update(total=999.0, final_total=999.0)
        report = self.copy()
        row = [row for row in report.rows if row["number"] == "N1"][0]
        self.assertIn("lines did not add up", row["reasons"])

    def test_negative_transport_goes_into_round_off(self):
        OldInvoice.objects.filter(invoice_number="N1").update(transport_charges=-10.0, final_total=140.0, total=150.0)
        self.copy()
        bill = Invoice.objects.get(bill_number="N1")
        self.assertEqual((bill.transport, bill.bill_total, bill.round_off), (D("0.00"), D("140.00"), D("-10.00")))

    def test_workbook_sheets(self):
        report = self.copy()
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        path = str(Path(folder) / "replay.xlsx")
        copying.write_report(report, path)
        self.assertEqual(openpyxl.load_workbook(path).sheetnames, ["Summary", "Bills", "Skipped houses", "Conflicts"])
        self.assertTrue(copying.summary_lines(report)[0].startswith("Old bills copied: 10"))


class CommandTests(CopyCase):
    def test_command_dry_run_and_apply(self):
        call_command("copy_old_invoices", "--user", "admin", "--today", "2026-12-18", stdout=open("/dev/null", "w"))
        self.assertEqual(Invoice.objects.count(), 0)
        call_command("copy_old_invoices", "--user", "admin", "--today", "2026-12-18", "--apply", stdout=open("/dev/null", "w"))
        self.assertEqual(Invoice.objects.count(), 10)
        self.assertTrue(bills)

    def test_command_without_user_records_the_first_superuser(self):
        call_command("copy_old_invoices", "--today", "2026-12-18", "--apply", stdout=open("/dev/null", "w"))
        self.assertEqual(set(Invoice.objects.values_list("created_by__username", flat=True)), {"admin"})


class RecopyRepeatTests(CopyCase):
    def test_recopy_of_a_bill_with_a_repeat_keeps_it_a_repeat(self):
        InvoiceItems.objects.filter(invoice__invoice_number="N2").update(household_numbers=["13", "14"])
        InvoiceItems.objects.filter(invoice__invoice_number="N3").update(household_numbers=["13", "16"])
        self.copy()
        InvoiceItems.objects.filter(invoice__invoice_number="N3").update(rate=81.0)
        report = self.copy()
        self.assertEqual(([row["number"] for row in report.updated], report.failed), (["N3"], []))
        self.assertEqual(InvoiceHouse.objects.filter(household_number="13").exclude(repeat_reason="").count(), 1)


class FingerprintTests(CopyCase):
    def test_the_last_digits_of_a_float_are_no_change(self):
        """A newer PostgreSQL gives 4615.1900000000005 where the old server gave 4615.19."""
        OldInvoice.objects.filter(invoice_number="N1").update(total=4615.19)
        before = copying.fingerprint(OldInvoice.objects.get(invoice_number="N1"))
        OldInvoice.objects.filter(invoice_number="N1").update(total=4615.1900000000005)
        self.assertEqual(copying.fingerprint(OldInvoice.objects.get(invoice_number="N1")), before)
        OldInvoice.objects.filter(invoice_number="N1").update(total=4615.20)
        self.assertNotEqual(copying.fingerprint(OldInvoice.objects.get(invoice_number="N1")), before)


class HouseTwiceOnALineTests(CopyCase):
    """An old bill with a house written twice on one line: the rows of the houses add up to the line and the bill."""

    def setUp(self):
        super().setUp()
        InvoiceItems.objects.filter(invoice__invoice_number="N3").update(household_numbers=["15", "15", "16"], quantity=100, rate=3.33)
        old = OldInvoice.objects.get(invoice_number="N3")
        old.recalculate_totals()

    def parts(self):
        bill = Invoice.objects.get(bill_number="N3")
        line = bill.lines.get()
        rows = list(line.houses.order_by("id"))
        self.assertEqual(sum(row.share for row in rows), line.line_total)
        self.assertEqual(sum(row.share + row.charges_share for row in rows), bill.bill_total)
        return bill, [(row.household_number, row.share) for row in rows]

    def test_the_house_gets_two_parts_of_three_and_nothing_is_counted_twice(self):
        self.copy()
        bill, rows = self.parts()
        self.assertEqual([number for number, share in rows], ["15", "15", "16"])
        self.assertEqual(max(share for number, share in rows) - min(share for number, share in rows), 0)
        self.assertEqual(dashboard.unsplit(bill, sum(row.share + row.charges_share for row in InvoiceHouse.objects.filter(
            line__invoice=bill))), 0)

    def test_a_copy_written_before_is_set_right_by_the_next_copy_and_then_left_alone(self):
        self.copy()
        before = Invoice.objects.get(bill_number="N3")
        InvoiceHouse.objects.filter(line__invoice=before, household_number="15").update(share=D("499.50"))
        report = self.copy()
        self.assertEqual(([row["number"] for row in report.updated], report.failed), (["N3"], []))
        bill, rows = self.parts()
        self.assertEqual((bill.pk, bill.bill_total, bill.system_total, bill.status),
                         (before.pk, before.bill_total, before.system_total, before.status))
        self.assertEqual(len(self.copy().updated), 0)
