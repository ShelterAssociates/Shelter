from decimal import Decimal as D

from django.test import TestCase, override_settings

from invoices import billed, copying
from invoices.models import Invoice, InvoiceLine
from invoices.tests.seed_support import OldBills
from invoices.tests.support import DAY, make_user
from mastersheet.sheet import challans

TODAY = DAY(2026, 12, 18)


class BilledCase(TestCase):
    def setUp(self):
        self.old = OldBills()
        copying.copy_all(make_user("admin", superuser=True), apply=True, today=TODAY)


class ReaderSwitchTests(BilledCase):
    def test_off_reads_the_old_tables(self):
        Invoice.objects.all().update(status="cancelled")
        with override_settings(INVOICES_READ_NEW=False):
            self.assertTrue(challans.invoice_lines(self.old.slum.id))

    def test_on_reads_the_new_tables(self):
        with override_settings(INVOICES_READ_NEW=True):
            self.assertEqual(challans.invoice_lines(self.old.slum.id), billed.lines_for_slum(self.old.slum.id))
            Invoice.objects.all().update(status="cancelled")
            self.assertEqual(challans.invoice_lines(self.old.slum.id), {})

    def test_new_reader_matches_the_old_one_after_a_copy(self):
        with override_settings(INVOICES_READ_NEW=False):
            old = challans.invoice_lines(self.old.slum.id)
        new = billed.lines_for_slum(self.old.slum.id)
        numbers = lambda index: {key: sorted({line["invoice"] for line in rows}) for key, rows in index.items()}
        old_numbers, new_numbers = numbers(old), numbers(new)
        for key, found in new_numbers.items():
            self.assertEqual(found, [n for n in old_numbers.get(key, []) if n in found], key)
        self.assertTrue(set(new_numbers) <= set(old_numbers) | {(house, "st") for house, phase in old_numbers})

    def test_house_amounts_add_up_to_line_totals(self):
        for line in InvoiceLine.objects.filter(invoice__status__in=("entered", "paid")):
            amounts = [row["amount"] for rows in billed.lines_for_slum(line.slum_id).values() for row in rows
                       if row["invoice_id"] == line.invoice_id and row["material"] == billed.material_name(line.material)
                       and row["line_id"] == line.id]
            self.assertEqual(sum(D(str(a)) for a in amounts), line.line_total)

    def test_drafts_practice_and_cancelled_are_left_out(self):
        bill = Invoice.objects.filter(lines__houses__isnull=False).first()
        for change in ({"status": "draft"}, {"status": "cancelled"}, {"is_practice": True}):
            Invoice.objects.filter(pk=bill.pk).update(**dict({"status": "entered", "is_practice": False}, **change))
            ids = {row["invoice_id"] for rows in billed.lines_for_slum(self.old.slum.id).values() for row in rows}
            self.assertNotIn(bill.pk, ids, change)

    def test_phase_households_in_old_phase_codes(self):
        rows = billed.phase_households(self.old.slum.id)
        self.assertTrue(rows)
        self.assertTrue(all(code in ("1", "2", "3") and isinstance(houses, list) for code, houses in rows))

    def test_invoice_numbers_by_material_for_the_old_sheet(self):
        found = billed.numbers_by_material(self.old.slum.id)
        bill = Invoice.objects.get(bill_number="K3")
        self.assertEqual(found[("5", "Bricks-230 Phase-1")], ("K3", bill.pk))

    def test_material_names_keep_the_old_names(self):
        self.assertIn("Bricks-230 Phase-1", billed.material_names())
