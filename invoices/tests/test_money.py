from decimal import Decimal as D

from django.test import SimpleTestCase

from invoices import money


class SplitTests(SimpleTestCase):
    def test_split_hundred_by_three(self):
        self.assertEqual(money.split(D("100.00"), {"1": 1, "2": 1, "3": 1}),
                         {"1": D("33.34"), "2": D("33.33"), "3": D("33.33")})

    def test_split_one_paisa_goes_to_first_house_in_natural_order(self):
        self.assertEqual(money.split(D("0.01"), {"12": 1, "5": 1, "3A": 1}),
                         {"3A": D("0.01"), "5": D("0.00"), "12": D("0.00")})

    def test_split_by_quantity_gives_leftover_to_largest_remainder(self):
        self.assertEqual(money.split(D("100.00"), {"1": D("1"), "2": D("2")}), {"1": D("33.33"), "2": D("66.67")})

    def test_split_zero_amount_and_zero_weights(self):
        self.assertEqual(money.split(D("0.00"), {"1": 1, "2": 1}), {"1": D("0.00"), "2": D("0.00")})
        with self.assertRaises(ValueError):
            money.split(D("10.00"), {"1": 0, "2": 0})

    def test_split_one_house_takes_everything(self):
        self.assertEqual(money.split(D("1606.50"), {"14": D("230")}), {"14": D("1606.50")})

    def test_house_order_is_natural(self):
        self.assertEqual(sorted(["12", "3A", "5", "3", "x"], key=money.house_order), ["3", "3A", "5", "12", "x"])


class LineTests(SimpleTestCase):
    def test_line_bricks_five_percent(self):
        self.assertEqual(money.line([D("180")] * 12, D("8.50"), D("5"), True),
                         money.Line(D("2160"), D("18360.00"), D("459.00"), D("459.00"), D("918.00"), D("19278.00")))

    def test_line_fractional_rate(self):
        self.assertEqual(money.line([D("2.5")], D("412.3750"), D("18"), True),
                         money.Line(D("2.5"), D("1030.94"), D("92.78"), D("92.78"), D("185.56"), D("1216.50")))

    def test_line_rounds_half_up_not_to_even(self):
        self.assertEqual(money.line([D("1")], D("0.125"), D("0"), True).taxable, D("0.13"))
        self.assertEqual(money.line([D("1")], D("10.01"), D("5"), True).gst, D("0.50"))

    def test_line_no_gst_vendor_ignores_percent(self):
        figures = money.line([D("1")], D("100"), D("18"), False)
        self.assertEqual((figures.cgst, figures.sgst, figures.gst, figures.line_total), (0, 0, 0, D("100.00")))


class BillTests(SimpleTestCase):
    def test_bill_mixed_rates(self):
        lines = [money.line([D("1")], D("100"), D(p), True) for p in ("0", "5", "12", "18", "28")]
        figures = money.bill(lines, D("0"), D("0"), D("563.00"))
        self.assertEqual((figures.subtotal, figures.gst_total, figures.system_total, figures.round_off),
                         (D("500.00"), D("63.00"), D("563.00"), D("0.00")))

    def test_bill_round_off_plus_and_minus_half(self):
        lines = [money.line([D("180")] * 12, D("8.50"), D("5"), True), money.line([D("2.5")], D("412.3750"), D("18"), True)]
        self.assertEqual(money.bill(lines, D("500"), D("0"), D("20995.00")).round_off, D("0.50"))
        self.assertEqual(money.bill(lines, D("500"), D("0"), D("20994.00")).round_off, D("-0.50"))
        self.assertIsNone(money.bill(lines, D("500"), D("0"), None).round_off)

    def test_bill_with_no_lines(self):
        figures = money.bill([], D("0"), D("0"), D("0"))
        self.assertEqual((figures.subtotal, figures.system_total, figures.round_off), (D("0.00"), D("0.00"), D("0.00")))

    def test_to_decimal_floats_and_strings(self):
        self.assertEqual(money.to_decimal(0.1 + 0.2), D("0.30000000000000004"))
        self.assertEqual(money.to_decimal(8.5), D("8.5"))
        self.assertEqual(money.to_decimal("4"), D("4"))
        self.assertEqual(money.to_decimal(None), D("0"))
        self.assertEqual(money.to_decimal(""), D("0"))

    def test_broken_rules_clean_and_tampered(self):
        lines = [money.line([D("1"), D("2")], D("100"), D("18"), True)]
        figures = money.bill(lines, D("10"), D("0"), D("364.00"))
        shares = [money.split(lines[0].line_total, {"1": D("1"), "2": D("2")})]
        charges = money.split(D("10"), {"1": 1, "2": 1})
        self.assertEqual(money.broken_rules(figures, lines, shares, charges), [])
        self.assertEqual(money.broken_rules(figures._replace(subtotal=D("299.99")), lines, shares, charges),
                         ["subtotal", "bill_total"])
        self.assertEqual(money.broken_rules(figures, lines, [{"1": D("1.00")}], charges), ["line_shares"])

    def test_round_off_is_shared_with_the_charges(self):
        lines = [money.line([D("1")], D("100"), D("18"), True)]
        figures = money.bill(lines, D("10"), D("0"), D("127.50"))
        shares = [money.split(lines[0].line_total, {"1": 1})]
        self.assertEqual(money.broken_rules(figures, lines, shares, money.split(D("10.00"), {"1": 1})), ["charges_shares"])
        self.assertEqual(money.broken_rules(figures, lines, shares, money.split(money.charges(figures), {"1": 1})), [])
        self.assertEqual(money.charges(figures), D("9.50"))
        self.assertEqual(money.charges(money.bill(lines, D("10"), D("0"), None)), D("10.00"))

    def test_broken_rules_unequal_halves_and_charges(self):
        lines = [money.line([D("1")], D("100"), D("18"), True)._replace(sgst=D("9.01"))]
        figures = money.bill(lines, D("10"), D("0"), None)
        self.assertEqual(money.broken_rules(figures, lines, [{"1": lines[0].line_total}], {"1": D("9.99")}),
                         ["cgst_sgst", "charges_shares"])


class TextTests(SimpleTestCase):
    def test_rupees_groups_the_indian_way(self):
        from invoices.money import rupees
        self.assertEqual([rupees(D("123456.7")), rupees(D("-1250")), rupees(D("0")), rupees(D("412300.5"), 0)],
                         ["₹1,23,456.70", "-₹1,250.00", "₹0.00", "₹4,12,301"])

    def test_rate_keeps_up_to_four_decimals(self):
        from invoices.money import rate_text
        self.assertEqual([rate_text(D("8.5000")), rate_text(D("305.0847")), rate_text(D("1250.1200")), rate_text(D("9"))],
                         ["₹8.50", "₹305.0847", "₹1,250.12", "₹9.00"])
