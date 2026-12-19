from decimal import Decimal as D

from django.db import IntegrityError, transaction

from invoices.models import ChangeRequest, ChangeRequestEvent, CheckRequest, Invoice, InvoiceEvent, InvoiceHouse, InvoiceLine
from invoices.tests.support import DAY, Case, make_slum, make_vendor
from mastersheet.models import Invoice as OldInvoice
from mastersheet.models import Vendor as OldVendor
from verification.models import AppendOnlyError


def make_bill(vendor, number, user, **fields):
    return Invoice.objects.create(vendor=vendor, bill_number=number, bill_date=DAY(2026, 12, 5), created_by=user,
                                  modified_by=user, **fields)


def make_line(bill, slum, material, phase="p1"):
    return InvoiceLine.objects.create(invoice=bill, material=material, slum=slum, phase=phase, source="challan",
                                      rate=D("8.50"), gst_percent=D("5"))


def make_house(line, number, **fields):
    return InvoiceHouse.objects.create(line=line, slum=line.slum, household_number=number, material=line.material,
                                       phase=line.phase, quantity=D("180"), qty_source="avni", **fields)


class BillTableTests(Case):
    def setUp(self):
        super().setUp()
        self.other_vendor = make_vendor(self.city, "Navkar Hardware and Trading", "none")
        self.line_one = make_line(make_bill(self.vendor, "SK/1", self.accounts), self.slum, self.bricks)
        self.line_two = make_line(make_bill(self.vendor, "SK/2", self.accounts), self.slum, self.bricks)
        self.line_three = make_line(make_bill(self.vendor, "SK/3", self.accounts), self.slum, self.bricks)

    def test_database_refuses_a_house_billed_twice(self):
        make_house(self.line_one, "415")
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_house(self.line_two, "415")

    def test_same_house_other_material_phase_or_slum_is_allowed(self):
        make_house(self.line_one, "415")
        make_house(make_line(self.line_two.invoice, self.slum, self.pan, "p2"), "415")
        make_house(make_line(self.line_two.invoice, make_slum(self.city, "Sanpada", "SN1"), self.bricks), "415")
        self.assertEqual(InvoiceHouse.objects.filter(household_number="415").count(), 3)

    def test_cancelled_or_practice_houses_and_repeats_do_not_count(self):
        make_house(self.line_one, "415", is_active=False)
        make_house(self.line_two, "415")
        make_house(self.line_three, "415", repeat_reason="Replacement")
        self.assertEqual(InvoiceHouse.objects.filter(household_number="415").count(), 3)

    def test_bill_number_unique_per_vendor_except_cancelled_and_practice(self):
        make_bill(self.vendor, "SK/412", self.accounts, status="cancelled")
        make_bill(self.vendor, "SK/412", self.accounts, is_practice=True)
        make_bill(self.vendor, "SK/412", self.accounts)
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_bill(self.vendor, "SK/412", self.accounts)
        make_bill(self.other_vendor, "SK/412", self.accounts)

    def test_bill_number_compared_without_case_and_spaces(self):
        make_bill(self.vendor, "SK/412", self.accounts)
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_bill(self.vendor, " sk/412 ", self.accounts)

    def test_house_number_compared_without_leading_zeros_and_case(self):
        make_house(self.line_one, "07A")
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_house(self.line_two, "7a")

    def test_old_bill_can_still_be_deleted_after_it_was_copied(self):
        old_vendor = OldVendor.objects.create(name="Shree Sai Krupa Enterprises", gst_number="", city=self.city)
        old = OldInvoice.objects.create(vendor=old_vendor, invoice_number="K1", invoice_date=DAY(2026, 11, 1),
                                        created_by=self.accounts, modified_by=self.accounts)
        bill = make_bill(self.vendor, "SK/9", self.accounts, old_invoice=old)
        old.delete()
        bill.refresh_from_db()
        self.assertIsNone(bill.old_invoice)

    def test_bill_defaults(self):
        bill = self.line_one.invoice
        self.assertEqual((bill.status, bill.is_practice, bill.source, bill.version, bill.reasons), ("draft", False, "page", 1, {}))

    def test_bill_events_are_append_only(self):
        event = InvoiceEvent.objects.create(invoice=self.line_one.invoice, kind="created", user=self.admin)
        self.assertRaises(AppendOnlyError, event.delete)

    def test_change_request_and_check_request(self):
        house = make_house(self.line_one, "415")
        request = ChangeRequest.objects.create(slum=self.slum, household_number="415", invoice=self.line_one.invoice,
                                               house=house, what="quantity", material=self.bricks, current_value="230",
                                               asked_value="200", note="Challan says 200", asked_by=self.accounts)
        self.assertEqual(request.status, "open")
        event = ChangeRequestEvent.objects.create(request=request, kind="asked", user=self.accounts)
        self.assertRaises(AppendOnlyError, event.delete)
        self.assertEqual(CheckRequest._meta.get_field("item").related_model._meta.label, "verification.Item")
