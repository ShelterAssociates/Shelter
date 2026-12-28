"""Edge cases an accountant would try: odd amounts, odd house numbers, odd workbook cells."""

import datetime
import shutil
import tempfile
from decimal import Decimal as D
from decimal import InvalidOperation, localcontext
from pathlib import Path

import openpyxl
from django.core.management import call_command
from django.db import DataError, IntegrityError, transaction
from django.test import SimpleTestCase, TestCase

from avni.models import AvniForm, AvniFormQuestion
from invoices import money, seeding
from invoices.models import (AvniCount, AvniSponsorName, AvniVendorName, CitySetting, CitySettingChange, Invoice,
                             InvoiceHouse, InvoiceLine, KitItem, Material, RateVersion, Vendor, VendorRate)
from invoices.tests import plain_money
from invoices.tests.seed_support import OldBills
from invoices.tests.support import DAY, NOW, Case, add_kit, add_rate, make_slum, make_user
from verification.models import AppendOnlyError


class MoneyEdgeTests(SimpleTestCase):
    def test_one_rupee_over_seven_houses_adds_up_and_lowest_houses_get_the_extra_paise(self):
        shares = money.split(D("1.00"), {str(n): 1 for n in range(7, 0, -1)})
        self.assertEqual(sum(shares.values()), D("1.00"))
        self.assertEqual((shares["1"], shares["2"], shares["3"], shares["7"]), (D("0.15"), D("0.15"), D("0.14"), D("0.14")))

    def test_one_paisa_over_three_houses_goes_to_the_lowest_house_whatever_its_padding(self):
        self.assertEqual(money.split(D("0.01"), {"12": 1, "7A": 1, "0007": 1}), {"0007": D("0.01"), "7A": D("0.00"), "12": D("0.00")})

    def test_crore_bill_over_ten_thousand_houses_adds_up_to_the_paisa(self):
        amount = D("999999999.99")
        shares = money.split(amount, {str(n): 1 for n in range(1, 10001)})
        self.assertEqual(sum(shares.values()), amount)
        self.assertLessEqual(max(shares.values()) - min(shares.values()), D("0.01"))
        self.assertEqual(shares["1"], D("100000.00"))
        self.assertEqual(shares["10000"], D("99999.99"))

    def test_line_of_ten_thousand_houses(self):
        figures = money.line([D("230")] * 10000, D("8.50"), D("5"), True)
        self.assertEqual(figures, money.Line(D("2300000"), D("19550000.00"), D("488750.00"), D("488750.00"),
                                             D("977500.00"), D("20527500.00")))

    def test_largest_storable_quantity_times_largest_rate_is_exact(self):
        figures = money.line([D("999999999.999")], D("9999999999.9999"), D("28"), True)
        taxable = plain_money.half_up(999999999999 * 99999999999999, 100000)
        self.assertEqual(figures.taxable, D(taxable) / 100)
        self.assertEqual(figures.cgst, D(plain_money.half_up(taxable * 2800, 20000)) / 100)

    def test_fractional_quantities_and_four_decimal_rate(self):
        figures = money.line([D("0.333")] * 3, D("412.3750"), D("18"), True)
        self.assertEqual(figures, money.Line(D("0.999"), D("411.96"), D("37.08"), D("37.08"), D("74.16"), D("486.12")))

    def test_float_quantities_and_rates_give_the_same_line_as_typed_decimals(self):
        self.assertEqual(money.line([0.1, 0.1, 0.1], 412.375, 18.0, True),
                         money.line([D("0.1")] * 3, D("412.375"), D("18"), True))

    def test_weights_as_ints_floats_decimals_and_strings_split_alike(self):
        expected = money.split(D("100.00"), {"1": 1, "2": 2})
        for weights in ({"1": 1.0, "2": 2.0}, {"1": D("1"), "2": D("2")}, {"1": "1", "2": "2"}, {"1": 0.5, "2": "1.0"}):
            self.assertEqual(money.split(D("100.00"), weights), expected, weights)

    def test_transport_and_loading_typed_as_floats_round_half_up(self):
        figures = money.bill([], 2.675, 0.125, None)
        self.assertEqual((figures.transport, figures.loading, figures.system_total), (D("2.68"), D("0.13"), D("2.81")))

    def test_bill_total_with_a_fraction_of_a_paisa_is_rounded_half_up(self):
        self.assertEqual(money.bill([], D("0"), D("0"), D("100.005")).bill_total, D("100.01"))
        self.assertEqual(money.bill([], D("0"), D("0"), 100.005).bill_total, D("100.01"))

    def test_round_off_beyond_half_a_rupee_is_reported_exactly(self):
        lines = [money.line([D("180")] * 12, D("8.50"), D("5"), True)]
        self.assertEqual(money.bill(lines, D("0"), D("0"), D("19279.01")).round_off, D("1.01"))
        self.assertEqual(money.bill(lines, D("0"), D("0"), D("19028.00")).round_off, D("-250.00"))
        self.assertEqual(money.bill(lines, D("0"), D("0"), D("19278.51")).round_off, D("0.51"))

    def test_no_gst_vendor_adds_no_gst_at_any_rate(self):
        lines = [money.line([D("1")], D("100"), D(p), False) for p in ("0", "5", "12", "18", "28")]
        figures = money.bill(lines, D("0"), D("0"), D("500"))
        self.assertEqual((figures.gst_total, figures.system_total, figures.round_off), (D("0.00"), D("500.00"), D("0.00")))

    def test_zero_quantity_line_is_all_zero(self):
        for quantities in ([D("0")], [], [0, 0.0, "0"]):
            figures = money.line(quantities, D("8.50"), D("5"), True)
            self.assertEqual((figures.quantity, figures.taxable, figures.gst, figures.line_total), (0, 0, 0, 0), quantities)

    def test_zero_amount_over_houses_with_zero_quantity_gives_zero_shares(self):
        """A line whose houses all have quantity 0 totals 0; sharing that 0 should give each house 0, not crash."""
        try:
            shares = money.split(D("0.00"), {"1": D("0"), "2": D("0")})
        except ValueError as problem:
            self.fail("split of 0.00 over zero quantities raised {!r}".format(problem))
        self.assertEqual(shares, {"1": D("0.00"), "2": D("0.00")})

    def test_credit_of_a_negative_amount_splits_and_adds_up(self):
        shares = money.split(D("-100.00"), {"1": 1, "2": 1, "3": 1})
        self.assertEqual(sum(shares.values()), D("-100.00"))
        self.assertEqual(sorted(shares.values()), [D("-33.34"), D("-33.33"), D("-33.33")])

    def test_negative_house_weight_is_refused(self):
        """A house cannot have a negative quantity; split should refuse it instead of giving another house more than the line."""
        with self.assertRaises(ValueError):
            money.split(D("100.00"), {"1": 2, "2": -1})

    def test_empty_weights_are_refused(self):
        with self.assertRaises(ValueError):
            money.split(D("100.00"), {})

    def test_amount_finer_than_a_paisa_is_refused_or_adds_up(self):
        """split promises shares that add up exactly; an amount like 0.015 should be refused rather than split into 0.02."""
        for amount in (D("0.005"), D("0.015"), D("10.125")):
            try:
                shares = money.split(amount, {"1": 1, "2": 1})
            except ValueError:
                continue
            self.assertEqual(sum(shares.values()), amount, amount)

    def test_shares_are_always_written_to_two_decimals(self):
        """A share is money: 2500.00, not 2500, even when the amount was given without paise."""
        shares = money.split(D("5000"), {"1": D("230"), "2": D("230")})
        self.assertEqual([str(value) for value in shares.values()], ["2500.00", "2500.00"])

    def test_house_order_ignores_padding_spaces_and_case(self):
        self.assertEqual(money.house_order("0007"), money.house_order("7"))
        self.assertEqual(money.house_order(" 7A "), money.house_order("7a"))
        self.assertEqual(money.house_order(7), money.house_order("7"))
        ordered = sorted(["", "None", "12", "7a", "0007", "x"], key=money.house_order)
        self.assertEqual(ordered[:3], ["0007", "7a", "12"])
        self.assertEqual(set(ordered[3:]), {"", "None", "x"})

    def test_house_order_does_not_crash_on_unusual_digits(self):
        for number in ("³", "७", "٣", "1²"):
            money.house_order(number)

    def test_rate_that_is_not_a_number_is_refused(self):
        """A NaN rate should raise, not give a bill whose totals are NaN."""
        with self.assertRaises((InvalidOperation, ValueError)):
            money.line([D("1")], float("nan"), D("18"), True)

    def test_infinite_rate_is_refused(self):
        with self.assertRaises((InvalidOperation, ValueError)):
            money.line([D("1")], float("inf"), D("18"), True)

    def test_bill_with_every_gst_slab_matches_a_plain_paise_calculation(self):
        specs = [("180", "8.50", "0"), ("4", "340", "5"), ("3", "412.3750", "12"), ("2.5", "1234.5678", "18"),
                 ("0.333", "99.9999", "28")]
        lines = [money.line([D(qty)], D(rate), D(gst), True) for qty, rate, gst in specs]
        figures = money.bill(lines, D("150"), D("75.50"), D("12345.67"))
        plain = plain_money.bill_paise(
            [(int(D(qty) * 1000), int(D(rate) * 10000), int(D(gst) * 100), True, 1) for qty, rate, gst in specs],
            15000, 7550, 1234567)
        self.assertEqual([int(item.taxable * 100) for item in lines], plain["taxable"])
        self.assertEqual([int(item.cgst * 100) for item in lines], plain["cgst"])
        self.assertEqual((int(figures.system_total * 100), int(figures.round_off * 100)),
                         (plain["system_total"], plain["round_off"]))
        self.assertEqual(money.broken_rules(figures, lines, [{"1": item.line_total} for item in lines],
                                            {"1": money.charges(figures)}), [])

    def test_credit_line_is_the_exact_mirror_of_the_same_line(self):
        for qty, rate in (("2.5", "412.3750"), ("0.333", "8.015"), ("1", "0.005")):
            plus = money.line([D(qty)], D(rate), D("18"), True)
            minus = money.line([-D(qty)], D(rate), D("18"), True)
            self.assertEqual(minus, money.Line(*[-value for value in plus]), qty)

    def test_split_with_a_weight_that_is_not_a_number_is_refused(self):
        """A NaN or infinite house quantity should be refused, not give NaN shares."""
        for bad in (D("NaN"), float("nan"), float("inf")):
            with self.assertRaises((InvalidOperation, ValueError), msg=repr(bad)):
                money.split(D("100.00"), {"1": 1, "2": bad})

    def test_figures_do_not_depend_on_the_callers_decimal_precision(self):
        """Bill figures must be the same whatever decimal context the calling code happens to have set."""
        expected = money.line([D("123456")], D("8.50"), D("5"), True)
        with localcontext() as context:
            context.prec = 6
            try:
                figures = money.line([D("123456")], D("8.50"), D("5"), True)
            except InvalidOperation:
                self.fail("money.line raised InvalidOperation under a 6-digit decimal context")
        self.assertEqual(figures, expected)


def make_bill(vendor, number, user, **fields):
    return Invoice.objects.create(vendor=vendor, bill_number=number, bill_date=DAY(2026, 12, 5), created_by=user,
                                  modified_by=user, **fields)


def make_line(bill, slum, material, phase="p1"):
    return InvoiceLine.objects.create(invoice=bill, material=material, slum=slum, phase=phase, source="challan",
                                      rate=D("8.50"), gst_percent=D("5"))


def make_house(line, number, **fields):
    return InvoiceHouse.objects.create(line=line, slum=line.slum, household_number=number, material=line.material,
                                       phase=line.phase, quantity=D("180"), qty_source="avni", **fields)


class BillNumberEdgeTests(Case):
    def test_bill_number_with_tabs_and_non_breaking_spaces_is_the_same_bill(self):
        make_bill(self.vendor, "SK 412", self.accounts)
        for number in ("SK\t412", "sk\xa0412", "  SK   412\n"):
            with self.assertRaises(IntegrityError, msg=repr(number)), transaction.atomic():
                make_bill(self.vendor, number, self.accounts)

    def test_bill_number_with_an_invisible_zero_width_space_is_the_same_bill(self):
        """A number pasted from WhatsApp or a PDF may carry a zero-width space; it is still the same bill number."""
        make_bill(self.vendor, "SK/412", self.accounts)
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_bill(self.vendor, "SK/412\u200b", self.accounts)

    def test_cancelled_bill_cannot_be_reopened_over_a_live_one(self):
        old = make_bill(self.vendor, "SK/412", self.accounts, status="cancelled")
        make_bill(self.vendor, "sk/412", self.accounts)
        old.status = "entered"
        with self.assertRaises(IntegrityError), transaction.atomic():
            old.save()

    def test_practice_bill_cannot_turn_real_over_a_live_one(self):
        practice = make_bill(self.vendor, "SK/412", self.accounts, is_practice=True)
        make_bill(self.vendor, "SK/412", self.accounts)
        practice.is_practice = False
        with self.assertRaises(IntegrityError), transaction.atomic():
            practice.save()

    def test_renamed_bill_number_is_compared_by_its_new_name(self):
        make_bill(self.vendor, "SK/1", self.accounts)
        bill = make_bill(self.vendor, "SK/2", self.accounts)
        bill.bill_number = " sk/1 "
        with self.assertRaises(IntegrityError), transaction.atomic():
            bill.save()

    def test_bills_created_in_bulk_still_get_their_compare_key(self):
        """Copying old bills in bulk must not leave the key blank, or two different numbers would clash."""
        bills = [Invoice(vendor=self.vendor, bill_number=number, bill_date=DAY(2026, 12, 5), created_by=self.accounts,
                         modified_by=self.accounts) for number in ("A/1", "A/2")]
        try:
            with transaction.atomic():
                Invoice.objects.bulk_create(bills)
        except IntegrityError:
            self.fail("bulk_create of bills A/1 and A/2 clashed: bill_key is only set in save()")
        self.assertEqual(sorted(Invoice.objects.values_list("bill_key", flat=True)), ["A/1", "A/2"])

    def test_bill_total_of_a_hundred_crore_fits_and_beyond_twelve_digits_is_refused(self):
        bill = make_bill(self.vendor, "BIG", self.accounts, bill_total=D("999999999.99"))
        bill.refresh_from_db()
        self.assertEqual(bill.bill_total, D("999999999.99"))
        with self.assertRaises((DataError, InvalidOperation)), transaction.atomic():
            make_bill(self.vendor, "BIGGER", self.accounts, bill_total=D("1000000000000.00"))

    def test_money_with_a_third_decimal_is_refused(self):
        """The database rounds unrounded decimals differently in Django 3.0 (half even) and 3.2 (half up), so the app
        never hands it one: typed amounts have at most 2 decimals."""
        from invoices import bills
        for value in ("0.125", "2.675"):
            with self.assertRaises(bills.Refused):
                bills.amount(value, "Transport")
        self.assertEqual(bills.amount("2.68", "Transport"), D("2.68"))

    def test_rate_with_a_fifth_decimal_is_refused(self):
        from invoices import bills, rates
        with self.assertRaises(bills.Refused):
            rates.add_rate(self.admin, self.vendor, {"material": self.bricks.pk, "rate": "8.12345", "gst_percent": "5",
                                                     "valid_from": "2026-04-01"})
        row = rates.add_rate(self.admin, self.vendor, {"material": self.bricks.pk, "rate": "8.1235", "gst_percent": "5",
                                                       "valid_from": "2026-04-01"})
        self.assertEqual(VendorRate.objects.get(pk=row.pk).rate, D("8.1235"))


class HouseEdgeTests(Case):
    def setUp(self):
        super().setUp()
        self.line_one = make_line(make_bill(self.vendor, "SK/1", self.accounts), self.slum, self.bricks)
        self.line_two = make_line(make_bill(self.vendor, "SK/2", self.accounts), self.slum, self.bricks)

    def test_house_007_and_7_with_spaces_are_one_house(self):
        make_house(self.line_one, "007")
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_house(self.line_two, " 7 ")

    def test_house_a_and_capital_a_are_one_house(self):
        make_house(self.line_one, "12a")
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_house(self.line_two, "12A")

    def test_house_7_space_a_and_7a_are_one_house(self):
        """House "7 A" and "7A" are the same house (house_order already treats them so); billing it twice must be refused."""
        make_house(self.line_one, "7A")
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_house(self.line_two, "7 A")

    def test_same_number_in_another_phase_material_and_slum_is_allowed(self):
        make_house(self.line_one, "7")
        make_house(make_line(self.line_two.invoice, self.slum, self.bricks, "p2"), "7")
        make_house(make_line(self.line_two.invoice, self.slum, self.pan, "p1"), "7")
        make_house(make_line(self.line_two.invoice, make_slum(self.city, "Sanpada", "SN1"), self.bricks), "7")
        self.assertEqual(InvoiceHouse.objects.filter(household_key="7").count(), 4)

    def test_cancelled_house_cannot_be_reactivated_while_billed_elsewhere(self):
        old = make_house(self.line_one, "415", is_active=False)
        make_house(self.line_two, "415")
        old.is_active = True
        with self.assertRaises(IntegrityError), transaction.atomic():
            old.save()

    def test_blank_looking_repeat_reason_does_not_allow_a_second_bill(self):
        """A repeat must carry a real reason; a reason of only spaces should not let the house be billed twice."""
        make_house(self.line_one, "415")
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_house(self.line_two, "415", repeat_reason="   ")

    def test_houses_created_in_bulk_still_get_their_compare_key(self):
        """Saving a line's houses in bulk must not leave the key blank, or two different houses would clash."""
        houses = [InvoiceHouse(line=self.line_one, slum=self.slum, household_number=number, material=self.bricks, phase="p1",
                               quantity=D("180"), qty_source="avni") for number in ("1", "2")]
        try:
            with transaction.atomic():
                InvoiceHouse.objects.bulk_create(houses)
        except IntegrityError:
            self.fail("bulk_create of houses 1 and 2 clashed: household_key is only set in save()")
        self.assertEqual(sorted(InvoiceHouse.objects.values_list("household_key", flat=True)), ["1", "2"])


class RateAndKitEdgeTests(Case):
    def test_rate_entered_later_for_an_earlier_day_applies_only_until_the_next_rate(self):
        add_rate(self.vendor, self.bricks, "8.50", "5", DAY(2026, 12, 1), self.admin)
        add_rate(self.vendor, self.bricks, "8.00", "5", DAY(2026, 9, 1), self.admin)
        self.assertEqual(VendorRate.on(self.vendor, self.bricks, DAY(2026, 11, 30)).rate, D("8.0000"))
        self.assertEqual(VendorRate.on(self.vendor, self.bricks, DAY(2026, 12, 18)).rate, D("8.5000"))

    def test_future_rate_is_not_used_before_its_day(self):
        add_rate(self.vendor, self.bricks, "8.50", "5", DAY(2026, 12, 1), self.admin)
        add_rate(self.vendor, self.bricks, "9.00", "5", DAY(2027, 1, 1), self.admin)
        self.assertEqual(VendorRate.on(self.vendor, self.bricks, DAY(2026, 12, 31)).rate, D("8.5000"))
        self.assertEqual(VendorRate.on(self.vendor, self.bricks, DAY(2027, 1, 1)).rate, D("9.0000"))

    def test_same_day_rate_entered_last_wins_even_with_another_gst(self):
        add_rate(self.vendor, self.bricks, "8.50", "5", DAY(2026, 12, 1), self.admin)
        add_rate(self.vendor, self.bricks, "8.50", "12", DAY(2026, 12, 1), self.admin)
        self.assertEqual(VendorRate.on(self.vendor, self.bricks, DAY(2026, 12, 1)).gst_percent, D("12.00"))

    def test_kit_item_taken_out_and_put_back_comes_back(self):
        add_kit(self.city, "A", "p2", self.trap, "1", DAY(2026, 12, 1), self.admin)
        add_kit(self.city, "A", "p2", self.trap, "0", DAY(2026, 12, 10), self.admin)
        add_kit(self.city, "A", "p2", self.trap, "2", DAY(2026, 12, 15), self.admin)
        self.assertEqual(KitItem.kit_for(self.city, "A", "p2", DAY(2026, 12, 12)), {})
        self.assertEqual(KitItem.kit_for(self.city, "A", "p2", DAY(2026, 12, 15)), {self.trap: D("2.000")})

    def test_kit_same_day_entry_made_last_wins(self):
        add_kit(self.city, "A", "p2", self.trap, "2", DAY(2026, 12, 1), self.admin)
        add_kit(self.city, "A", "p2", self.trap, "0", DAY(2026, 12, 1), self.admin)
        self.assertEqual(KitItem.kit_for(self.city, "A", "p2", DAY(2026, 12, 1)), {})

    def test_append_only_rows_are_refused_one_by_one(self):
        rate = add_rate(self.vendor, self.bricks, "8.50", "5", DAY(2026, 12, 1), self.admin)
        kit = add_kit(self.city, "A", "p2", self.trap, "1", DAY(2026, 12, 1), self.admin)
        rate.version = RateVersion.objects.create(vendor=self.vendor, number=1, locked_by=self.admin)
        rate.save()
        for row in (rate, kit):
            self.assertRaises(AppendOnlyError, row.save)
            self.assertRaises(AppendOnlyError, row.delete)

    def test_append_only_rows_cannot_be_deleted_in_bulk(self):
        """Rate card rows are never deleted, also not through a queryset delete."""
        add_rate(self.vendor, self.bricks, "8.50", "5", DAY(2026, 12, 1), self.admin)
        try:
            VendorRate.objects.all().delete()
        except AppendOnlyError:
            pass
        self.assertEqual(VendorRate.objects.count(), 1)

    def test_append_only_rows_cannot_be_changed_in_bulk(self):
        """Rate card rows are never changed, also not through a queryset update."""
        add_rate(self.vendor, self.bricks, "8.50", "5", DAY(2026, 12, 1), self.admin)
        try:
            VendorRate.objects.all().update(rate=D("1"))
        except AppendOnlyError:
            pass
        self.assertEqual(VendorRate.objects.get().rate, D("8.5000"))


class Workbook(TestCase):
    """The proposal workbook of OldBills, written to a temporary file."""

    def setUp(self):
        self.old = OldBills()
        self.admin = make_user("admin", superuser=True)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        self.path = str(Path(folder) / "proposal.xlsx")

    def propose(self):
        call_command("seed_invoices", "--propose", self.path, "--today", "2026-12-18", stdout=open("/dev/null", "w"))

    def sheets(self):
        self.propose()
        return seeding.read_workbook(self.path)

    def row(self, sheets, sheet, **where):
        for number, values in sheets[sheet]:
            if all(values[key] == value for key, value in where.items()):
                return number, values
        raise AssertionError("no row of {} with {}".format(sheet, where))

    def edit(self, sheet, where, **values):
        book = openpyxl.load_workbook(self.path)
        rows = book[sheet]
        header = [cell.value for cell in rows[1]]
        for number in range(2, rows.max_row + 1):
            cells = {name: rows.cell(row=number, column=index + 1) for index, name in enumerate(header)}
            if all(cells[key].value == value for key, value in where.items()):
                for key, value in values.items():
                    cells[key].value = value
                book.save(self.path)
                return number
        raise AssertionError("no row of {} with {}".format(sheet, where))


class WorkbookCellTests(Workbook):
    def test_numbers_written_as_nan_or_infinity_text_are_refused(self):
        sheets = self.sheets()
        number, row = self.row(sheets, "Rates", material_name="P-Trap Phase-2")
        for value in ("NaN", "Infinity", "-Infinity", "sNaN", "nan"):
            row["rate"] = value
            messages = seeding.validate(sheets)
            self.assertTrue(any("Rates row {}: rate".format(number) in m and "is not a number" in m for m in messages),
                            (value, messages))

    def test_float_cells_that_are_nan_or_infinite_are_reported_not_a_crash(self):
        """A NaN or infinite float cell (e.g. from a pandas-written file) should be a problem line, not a traceback."""
        sheets = self.sheets()
        number, row = self.row(sheets, "Rates", material_name="P-Trap Phase-2")
        for value in (float("nan"), float("inf")):
            row["rate"] = value
            try:
                messages = seeding.validate(sheets)
            except (ValueError, OverflowError) as problem:
                self.fail("validate crashed on {!r}: {!r}".format(value, problem))
            self.assertTrue(any("Rates row {}: rate".format(number) in m for m in messages), (value, messages))

    def test_exponent_and_other_script_digits_are_read_as_their_number(self):
        sheets = self.sheets()
        number, row = self.row(sheets, "Rates", material_name="P-Trap Phase-2")
        for value, expected in (("1e3", D("1000")), ("٣", D("3")), (" 8.50 ", D("8.50"))):
            row["rate"] = value
            self.assertEqual(seeding.validate(sheets), [], value)
            self.assertEqual(seeding.as_decimal(value), expected)

    def test_superscript_digit_in_an_id_is_reported_not_a_crash(self):
        """A stray ² in an id cell should come back as a problem line, not stop the check with a traceback."""
        sheets = self.sheets()
        number, row = self.row(sheets, "Rates", material_name="P-Trap Phase-2")
        row["old_vendor_id"] = "²"
        try:
            messages = seeding.validate(sheets)
        except ValueError as problem:
            self.fail("validate crashed: {!r}".format(problem))
        self.assertTrue(any("Rates row {}".format(number) in m for m in messages), messages)

    def test_excel_floats_for_ids_units_stage_and_order_are_read_as_whole_numbers(self):
        self.propose()
        self.edit("Vendors", {"name": "Navkar Hardware and Trading"}, old_vendor_id=float(self.old.navkar.pk))
        self.edit("Materials", {"name": "Patra"}, unit=2.0, display_order=7.0, old_material_id=float(self.old.patra.pk))
        self.edit("Cities", {"city": "Navi Mumbai"}, stage=1.0)
        self.edit("Rates", {"material_name": "Patra"}, old_vendor_id=float(self.old.navkar.pk), gst_percent=0.0)
        sheets = seeding.read_workbook(self.path)
        self.assertEqual(seeding.validate(sheets), [])
        seeding.load(sheets, self.admin, apply=True, now=NOW)
        patra = Material.objects.get(old_material=self.old.patra)
        self.assertEqual((patra.unit, patra.display_order), ("2", 7))
        self.assertEqual(CitySetting.objects.get().stage, 1)

    def test_dates_as_datetime_date_or_text_are_read_alike(self):
        sheets = self.sheets()
        number, row = self.row(sheets, "Rates", material_name="P-Trap Phase-2")
        for value in (datetime.datetime(2026, 10, 10, 0, 0), datetime.date(2026, 10, 10), "2026-10-10", " 2026-10-10 "):
            row["valid_from"] = value
            self.assertEqual(seeding.validate(sheets), [], value)
        for value in ("10/10/2026", "2026-10-10 00:00:00", 46305.0, "2026-02-30"):
            row["valid_from"] = value
            self.assertTrue(any("is not a date" in m for m in seeding.validate(sheets)), value)

    def test_blank_trailing_rows_and_extra_columns_are_ignored(self):
        self.propose()
        before = {name: len(rows) for name, rows in seeding.read_workbook(self.path).items()}
        book = openpyxl.load_workbook(self.path)
        rates = book["Rates"]
        rates.cell(row=1, column=rates.max_column + 1).value = "accountant note"
        rates.cell(row=2, column=rates.max_column).value = "checked with Sunita"
        rates.append([None] * 5)
        rates.append(["", " ", None, "  "])
        rates.append([None] * (rates.max_column - 1) + ["note only in an unknown column"])
        book.save(self.path)
        sheets = seeding.read_workbook(self.path)
        self.assertEqual({name: len(rows) for name, rows in sheets.items()}, before)
        self.assertEqual(seeding.validate(sheets), [])

    def test_header_with_spaces_around_a_column_name_is_read(self):
        self.propose()
        book = openpyxl.load_workbook(self.path)
        header = book["Rates"][1]
        for cell in header:
            if cell.value == "rate":
                cell.value = "  rate "
        book.save(self.path)
        sheets = seeding.read_workbook(self.path)
        self.assertTrue(all(row["rate"] is not None for number, row in sheets["Rates"]))

    def test_gst_percent_written_as_an_excel_percentage_is_reported(self):
        """Typing 18% in Excel stores 0.18; a GST of 0.18 % is surely that mistake and should be reported."""
        sheets = self.sheets()
        number, row = self.row(sheets, "Rates", material_name="Bricks-230 Phase-1")
        row["gst_percent"] = 0.05
        self.assertTrue(any("Rates row {}".format(number) in m for m in seeding.validate(sheets)))

    def test_rate_cell_holding_true_or_false_is_reported(self):
        """An Excel TRUE in a rate cell is a slip, not a rate of ₹1; it should be reported."""
        sheets = self.sheets()
        number, row = self.row(sheets, "Rates", material_name="P-Trap Phase-2")
        for value in (True, False):
            row["rate"] = value
            self.assertTrue(any("Rates row {}: rate".format(number) in m for m in seeding.validate(sheets)), value)

    def test_kit_row_in_another_phase_than_its_material_is_reported(self):
        """A Phase 1 material put in a Phase 2 kit would bill it as Phase 2; the check should say so."""
        sheets = self.sheets()
        number, row = self.row(sheets, "Kits", material_name="P-Trap Phase-2", kit_type="A")
        row["phase"] = "p1"
        self.assertTrue(any("Kits row {}".format(number) in m for m in seeding.validate(sheets)))

    def test_display_order_that_is_not_a_whole_number_is_reported(self):
        """display_order 'abc' or 2.5 should be reported, not quietly loaded as 0."""
        sheets = self.sheets()
        number, row = self.row(sheets, "Materials", name="Patra")
        for value in ("abc", 2.5, "-1"):
            row["display_order"] = value
            self.assertTrue(any("Materials row {}".format(number) in m for m in seeding.validate(sheets)), value)


class WorkbookOkColumnTests(Workbook):
    def test_ok_written_yes_in_any_case_or_with_spaces_confirms(self):
        self.propose()
        self.edit("AVNI vendors", {"avni_name": "Shree Sai Kripa Enterprises"}, ok="YES ")
        self.edit("AVNI sponsors", {"avni_name": "HDFCLife"}, ok="Yes")
        sheets = seeding.read_workbook(self.path)
        self.assertEqual(seeding.validate(sheets), [])
        seeding.load(sheets, self.admin, apply=True, now=NOW)
        self.assertTrue(AvniVendorName.objects.get(avni_name="Shree Sai Kripa Enterprises").is_mapped)
        self.assertTrue(AvniSponsorName.objects.get(avni_name="HDFCLife").is_mapped)

    def test_ok_written_y_or_true_is_reported_not_silently_ignored(self):
        """ok = y / TRUE / ok means the person approved; loading it as not confirmed without a word loses that check."""
        self.propose()
        rows = [self.edit("AVNI vendors", {"avni_name": "Shree Sai Kripa Enterprises"}, ok="y"),
                self.edit("AVNI sponsors", {"avni_name": "HDFCLife"}, ok=True)]
        messages = seeding.validate(seeding.read_workbook(self.path))
        self.assertTrue(any("AVNI vendors row {}".format(rows[0]) in m for m in messages), messages)
        self.assertTrue(any("AVNI sponsors row {}".format(rows[1]) in m for m in messages), messages)

    def test_ok_yes_without_a_vendor_is_reported(self):
        """ok = yes on a row with no vendor cannot be confirmed; the check should say so instead of skipping it quietly."""
        self.propose()
        number = self.edit("AVNI vendors", {"avni_name": "Mr. Shirish Berry"}, ok="yes")
        messages = seeding.validate(seeding.read_workbook(self.path))
        self.assertTrue(any("AVNI vendors row {}".format(number) in m for m in messages), messages)


class ProposalEdgeTests(Workbook):
    def test_avni_answers_that_are_blank_or_none_make_no_vendor_rows(self):
        """An AVNI answer list holding None or "" should not turn into vendor names "None" or "" in the proposal."""
        form = AvniForm.objects.get(uuid="form-tracking")
        AvniFormQuestion.objects.create(form=form, uuid="q-p2", question_name="Phase 2 vendors", concept_name="Phase 2 vendors",
                                        data_type="Coded", is_multi_select=True, answers=[None, "", "  ", 7, "Navkar hardware"])
        names = {row["avni_name"] for row in seeding.avni_vendor_rows()}
        self.assertNotIn("None", names)
        self.assertNotIn("", names)

    def test_proposal_with_odd_avni_answers_still_passes_its_own_check(self):
        """The proposal, loaded unedited, must pass validate; a blank AVNI answer must not make a row with a blank name."""
        form = AvniForm.objects.get(uuid="form-tracking")
        AvniFormQuestion.objects.create(form=form, uuid="q-p2", question_name="Phase 2 vendors", concept_name="Phase 2 vendors",
                                        data_type="Coded", is_multi_select=True, answers=["", "Navkar hardware"])
        self.assertEqual(seeding.validate(self.sheets()), [])

    def test_avni_number_answer_becomes_a_text_name(self):
        form = AvniForm.objects.get(uuid="form-tracking")
        AvniFormQuestion.objects.create(form=form, uuid="q-p3", question_name="Phase 3 vendors", concept_name="Phase 3 vendors",
                                        data_type="Coded", is_multi_select=True, answers=[7, 8.5])
        names = {row["avni_name"] for row in seeding.avni_vendor_rows()}
        self.assertTrue({"7", "8.5"} <= names)

    def test_november_with_two_rates_takes_the_last_and_lists_the_other(self):
        self.old.line(self.old.navkar, "N7", DAY(2026, 11, 5), self.old.patra, 125.0, 0.0, 2, "2")
        self.old.line(self.old.navkar, "N8", DAY(2026, 11, 20), self.old.patra, 130.0, 0.0, 2, "2")
        row = [r for r in seeding.rate_rows(DAY(2026, 12, 18)) if r["material_name"] == "Patra"][0]
        self.assertEqual((row["rate"], row["valid_from"], row["taken_from"], row["other_rates_in_month"], row["bills_at_this_rate"]),
                         (D("130.0"), DAY(2026, 11, 20), "Nov 2026", "125.0 @ 0.0%", 1))

    def test_november_rate_back_to_an_earlier_rate_starts_from_its_last_change(self):
        self.old.line(self.old.navkar, "N7", DAY(2026, 11, 5), self.old.patra, 120.0, 0.0, 2, "2")
        self.old.line(self.old.navkar, "N8", DAY(2026, 11, 10), self.old.patra, 125.0, 0.0, 2, "2")
        self.old.line(self.old.navkar, "N9", DAY(2026, 11, 20), self.old.patra, 120.0, 0.0, 2, "2")
        row = [r for r in seeding.rate_rows(DAY(2026, 12, 18)) if r["material_name"] == "Patra"][0]
        self.assertEqual((row["rate"], row["valid_from"], row["other_rates_in_month"], row["bills_at_this_rate"]),
                         (D("120.0"), DAY(2026, 11, 20), "125.0 @ 0.0%", 1))

    def test_two_november_bills_on_the_same_day_take_the_one_entered_last(self):
        self.old.line(self.old.navkar, "N7", DAY(2026, 11, 5), self.old.patra, 125.0, 0.0, 2, "2")
        self.old.line(self.old.navkar, "N8", DAY(2026, 11, 5), self.old.patra, 130.0, 0.0, 2, "2")
        row = [r for r in seeding.rate_rows(DAY(2026, 12, 18)) if r["material_name"] == "Patra"][0]
        self.assertEqual((row["rate"], row["other_rates_in_month"]), (D("130.0"), "125.0 @ 0.0%"))

    def test_material_name_with_trailing_spaces_is_trimmed_everywhere(self):
        spaced = self.old.material("Sanla Phase-2   ", 9)
        self.old.line(self.old.navkar, "N7", DAY(2026, 11, 5), spaced, 50.0, 0.0, 1, "2")
        self.assertIn("Sanla Phase-2", {row["name"] for row in seeding.material_rows(DAY(2026, 12, 18))})
        self.assertIn("Sanla Phase-2", {row["material_name"] for row in seeding.rate_rows(DAY(2026, 12, 18))})
        sheets = self.sheets()
        self.assertEqual(seeding.validate(sheets), [])
        seeding.load(sheets, self.admin, apply=True, now=NOW)
        self.assertEqual(Material.objects.get(old_material=spaced).name, "Sanla Phase-2")

    def test_proposal_from_old_float_rates_passes_its_own_check(self):
        """Old rates are floats (e.g. 25/3 = 8.333333333333334); the unedited proposal should still load, or flag them gently."""
        self.old.line(self.old.navkar, "N7", DAY(2026, 11, 5), self.old.patra, 25 / 3, 0.0, 1 / 3, "2")
        self.assertEqual(seeding.validate(self.sheets()), [])


class LoadEdgeTests(Workbook):
    def counts_of_tables(self):
        return [model.objects.count() for model in (Vendor, Material, AvniVendorName, AvniSponsorName, AvniCount, KitItem,
                                                    VendorRate, CitySetting, CitySettingChange)]

    def test_dry_run_leaves_every_table_untouched_and_counts_like_the_real_load(self):
        sheets = self.sheets()
        dry = seeding.load(sheets, self.admin, apply=False, now=NOW)
        self.assertEqual(self.counts_of_tables(), [0] * 9)
        real = seeding.load(sheets, self.admin, apply=True, now=NOW)
        self.assertEqual(dry, real)

    def test_dry_run_after_a_load_changes_nothing(self):
        sheets = self.sheets()
        seeding.load(sheets, self.admin, apply=True, now=NOW)
        before = self.counts_of_tables()
        self.edit("Cities", {"city": "Navi Mumbai"}, stage=2)
        self.edit("Rates", {"material_name": "Bricks-230 Phase-1"}, rate=9)
        seeding.load(seeding.read_workbook(self.path), self.admin, apply=False, now=NOW)
        self.assertEqual(self.counts_of_tables(), before)
        self.assertIsNone(CitySetting.objects.get().stage)

    def test_reviewed_and_edited_workbook_loaded_twice_changes_nothing_the_second_time(self):
        self.propose()
        self.edit("Vendors", {"name": "Demo vendor"}, gst_mode="added", active="yes", gstin="27aapfu0939f1zv")
        self.edit("AVNI vendors", {"avni_name": "Shree Sai Kripa Enterprises"}, ok="Yes")
        self.edit("AVNI vendors", {"avni_name": "Mr. Shirish Berry"}, old_vendor_id=self.old.demo.pk, ok="yes")
        self.edit("Rates", {"material_name": "Bricks-230 Phase-1"}, rate="8.7500", valid_from="2026-12-01")
        self.edit("Kits", {"material_name": "P-Trap Phase-2", "kit_type": "D"}, qty_per_house=0)
        self.edit("Cities", {"city": "Navi Mumbai"}, stage=2, challan_from=datetime.datetime(2026, 12, 1))
        sheets = seeding.read_workbook(self.path)
        self.assertEqual(seeding.validate(sheets), [])
        seeding.load(sheets, self.admin, apply=True, now=NOW)
        again = seeding.load(seeding.read_workbook(self.path), self.admin, apply=True, now=NOW)
        self.assertEqual(again, {"vendors": (0, 0), "materials": (0, 0), "avni vendors": (0, 0), "avni sponsors": (0, 0),
                                 "avni counts": (0, 0), "kits": 0, "rates": 0, "cities": (0, 0)})
        demo = Vendor.objects.get(old_vendor=self.old.demo)
        self.assertEqual((demo.gst_mode, demo.is_active, demo.gstin), ("added", True, "27AAPFU0939F1ZV"))
        self.assertTrue(AvniVendorName.objects.get(avni_name="Mr. Shirish Berry").is_mapped)
        krupa, bricks = Vendor.objects.get(old_vendor=self.old.krupa), Material.objects.get(old_material=self.old.bricks)
        self.assertEqual(VendorRate.on(krupa, bricks, DAY(2026, 12, 5)).rate, D("8.7500"))
        self.assertIsNone(VendorRate.on(krupa, bricks, DAY(2026, 11, 30)))
        trap = Material.objects.get(old_material=self.old.trap)
        self.assertEqual(KitItem.kit_for(CitySetting.objects.get().city, "D", "p2", DAY(2026, 12, 5)), {})
        self.assertEqual(KitItem.kit_for(CitySetting.objects.get().city, "C", "p2", DAY(2026, 12, 5)), {trap: D("1.000")})

    def test_blanking_a_count_row_takes_the_count_out(self):
        """The Read me says a blank material means the count question is not used; loading it again should drop the old mapping."""
        self.propose()
        seeding.load(seeding.read_workbook(self.path), self.admin, apply=True, now=NOW)
        self.assertTrue(AvniCount.objects.filter(question="Number of bricks given").exists())
        self.edit("AVNI counts", {"question": "Number of bricks given"}, old_material_id=None, material_name=None)
        seeding.load(seeding.read_workbook(self.path), self.admin, apply=True, now=NOW)
        self.assertFalse(AvniCount.objects.filter(question="Number of bricks given").exists())
