"""An accountant's checks of the bill arithmetic: GST halves, rounding points, round-off, house shares, old-bill replay."""

import random
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal as D

from django.test import SimpleTestCase

from invoices import money
from invoices.tests import plain_money
from mastersheet.models import item_total

GST_RATES = (D("0"), D("5"), D("12"), D("18"), D("28"))
RUPEE = D("1")


def half_up(value, places=money.CENT):
    return value.quantize(places, rounding=ROUND_HALF_UP)


def invoice_level_gst(lines, percents):
    """GST worked out once per rate on the summed taxable value, CGST and SGST each rounded: the other common practice."""
    taxable = defaultdict(lambda: money.ZERO)
    for item, percent in zip(lines, percents):
        taxable[percent] += item.taxable
    return sum((2 * half_up(value * percent / 200) for percent, value in taxable.items()), money.ZERO)


def random_houses(rng, count=None):
    count = count or rng.randint(1, 40)
    return {str(number): D(rng.choice((1, 2, 3, 4, 5, 10, 230, 180))) for number in rng.sample(range(1, 999), count)}


def random_line(rng, gst_added=True):
    houses = random_houses(rng)
    rate = D(rng.randint(1, 5000000)) / 100
    percent = rng.choice(GST_RATES)
    return houses, rate, percent, money.line(list(houses.values()), rate, percent, gst_added)


def old_total(houses, quantity, rate, tax):
    """The old screen's line total (floats, one rounding), from mastersheet.models.item_total."""
    return money.to_decimal(item_total(list(range(houses)), float(quantity), float(rate), float(tax)))


def new_total(houses, quantity, rate, tax):
    return money.line([quantity] * houses, rate, tax, tax > 0).line_total


class GstHalvesTests(SimpleTestCase):
    def test_cgst_equals_sgst_and_each_is_half_of_gst_rounded_per_line(self):
        rng = random.Random(101)
        for attempt in range(3000):
            houses, rate, percent, item = random_line(rng)
            self.assertEqual(item.cgst, item.sgst)
            self.assertEqual(item.gst, item.cgst + item.sgst)
            self.assertEqual(item.cgst, half_up(item.taxable * percent / 200))
            self.assertEqual(item.taxable, half_up(sum(houses.values()) * rate))
            self.assertEqual(item.line_total, item.taxable + item.gst)
            self.assertLessEqual(abs(item.gst - half_up(item.taxable * percent / 100)), D("0.01"))

    def test_small_five_percent_lines(self):
        """(taxable, CGST, GST, line total, GST if rounded once on the whole line)."""
        cases = (
            (D("10.01"), D("0.25"), D("0.50"), D("10.51"), D("0.50")),
            (D("10.10"), D("0.25"), D("0.50"), D("10.60"), D("0.51")),
            (D("1.00"), D("0.03"), D("0.06"), D("1.06"), D("0.05")),
            (D("0.10"), D("0.00"), D("0.00"), D("0.10"), D("0.01")),
            (D("0.01"), D("0.00"), D("0.00"), D("0.01"), D("0.00")),
        )
        for taxable, cgst, gst, total, once in cases:
            item = money.line([D("1")], taxable, D("5"), True)
            self.assertEqual((item.taxable, item.cgst, item.sgst, item.gst, item.line_total), (taxable, cgst, cgst, gst, total))
            self.assertEqual(half_up(taxable * 5 / 100), once)

    def test_odd_percent_and_fractional_rate(self):
        item = money.line([D("2.5")], D("412.3750"), D("2.5"), True)
        self.assertEqual((item.taxable, item.cgst, item.gst, item.line_total),
                         (D("1030.94"), D("12.89"), D("25.78"), D("1056.72")))

    def test_there_is_no_igst_figure(self):
        self.assertNotIn("igst", money.Line._fields)
        self.assertNotIn("igst", money.Bill._fields)


class LineLevelRoundingTests(SimpleTestCase):
    def test_three_one_rupee_lines_line_level_against_invoice_level(self):
        lines = [money.line([D("1")], D("1.00"), D("5"), True) for number in range(3)]
        figures = money.bill(lines, D("0"), D("0"), None)
        self.assertEqual(figures.gst_total, D("0.18"))
        self.assertEqual(invoice_level_gst(lines, [D("5")] * 3), D("0.16"))
        self.assertEqual(half_up(figures.subtotal * 5 / 100), D("0.15"))

    def test_bill_gst_is_always_the_sum_of_line_gst(self):
        rng = random.Random(202)
        differed = 0
        for attempt in range(1000):
            drawn = [random_line(rng) for number in range(rng.randint(1, 8))]
            lines, percents = [d[3] for d in drawn], [d[2] for d in drawn]
            figures = money.bill(lines, D("0"), D("0"), None)
            self.assertEqual(figures.gst_total, sum((item.gst for item in lines), money.ZERO))
            gap = abs(figures.gst_total - invoice_level_gst(lines, percents))
            self.assertLessEqual(gap, D("0.02") * len(lines))
            differed += gap > 0
        self.assertGreater(differed, 0)


class RoundOffTests(SimpleTestCase):
    def test_rounding_the_bill_to_the_rupee_keeps_round_off_within_half_a_rupee(self):
        rng = random.Random(303)
        for attempt in range(2000):
            lines = [random_line(rng)[3] for number in range(rng.randint(1, 6))]
            transport, loading = D(rng.randint(0, 500000)) / 100, D(rng.randint(0, 50000)) / 100
            system = money.bill(lines, transport, loading, None).system_total
            figures = money.bill(lines, transport, loading, system.quantize(RUPEE, rounding=ROUND_HALF_UP))
            self.assertTrue(D("-0.50") <= figures.round_off <= D("0.50"), figures)
            self.assertEqual(figures.system_total + figures.round_off, figures.bill_total)
            self.assertEqual(money.broken_rules(figures, lines, [{"1": item.line_total} for item in lines],
                                                {"1": money.charges(figures)}), [])

    def test_exactly_half_a_rupee(self):
        lines = [money.line([D("1")], D("100.50"), D("0"), True)]
        self.assertEqual(money.bill(lines, D("0"), D("0"), D("101")).round_off, D("0.50"))
        self.assertEqual(money.bill(lines, D("0"), D("0"), D("100")).round_off, D("-0.50"))

    def test_a_bigger_difference_is_still_kept_exactly(self):
        lines = [money.line([D("230")], D("8.50"), D("5"), True)]
        for typed, expected in ((D("2058.01"), D("5.25")), (D("2040.42"), D("-12.34")), (D("3052.76"), D("1000.00"))):
            figures = money.bill(lines, D("0"), D("0"), typed)
            self.assertEqual(figures.round_off, expected)
            self.assertEqual(money.broken_rules(figures, lines, [{"1": lines[0].line_total}], {"1": money.charges(figures)}), [])

    def test_no_typed_total_means_no_round_off(self):
        figures = money.bill([money.line([D("1")], D("10"), D("5"), True)], D("0"), D("0"), None)
        self.assertEqual((figures.bill_total, figures.round_off), (None, None))


class HouseShareTests(SimpleTestCase):
    def test_house_shares_and_charges_shares_add_up_to_the_bill(self):
        rng = random.Random(404)
        for attempt in range(500):
            drawn = [random_line(rng) for number in range(rng.randint(1, 5))]
            lines = [d[3] for d in drawn]
            transport, loading = D(rng.randint(0, 300000)) / 100, D(rng.randint(0, 30000)) / 100
            system = money.bill(lines, transport, loading, None).system_total
            figures = money.bill(lines, transport, loading, system.quantize(RUPEE, rounding=ROUND_HALF_UP))
            line_shares = [money.split(item.line_total, d[0]) for d, item in zip(drawn, lines)]
            everyone = {house: 1 for d in drawn for house in d[0]}
            charges = money.split(money.charges(figures), everyone)
            self.assertEqual(money.broken_rules(figures, lines, line_shares, charges), [])
            per_house = defaultdict(lambda: money.ZERO)
            for shares in line_shares + [charges]:
                for house, share in shares.items():
                    self.assertEqual(share, share.quantize(money.CENT))
                    per_house[house] += share
            for shares in line_shares:
                self.assertTrue(all(share >= 0 for share in shares.values()))
            self.assertEqual(sum(per_house.values(), money.ZERO), figures.bill_total)
            self.assertLessEqual(max(charges.values()) - min(charges.values()), money.CENT)

    def test_equal_quantities_get_shares_at_most_a_paisa_apart(self):
        item = money.line([D("230")] * 7, D("8.53"), D("12"), True)
        shares = money.split(item.line_total, {str(n): D("230") for n in range(1, 8)})
        self.assertEqual(sum(shares.values(), money.ZERO), item.line_total)
        self.assertLessEqual(max(shares.values()) - min(shares.values()), money.CENT)

    def test_round_off_is_not_shared_to_houses(self):
        lines = [money.line([D("1")] * 3, D("100.33"), D("0"), True)]
        figures = money.bill(lines, D("0"), D("0"), D("301.00"))
        shares = money.split(lines[0].line_total, {"1": 1, "2": 1, "3": 1})
        self.assertEqual(sum(shares.values(), money.ZERO), D("300.99"))
        self.assertEqual(figures.round_off, D("0.01"))


class NoGstVendorTests(SimpleTestCase):
    def test_no_gst_added_never_produces_gst(self):
        rng = random.Random(505)
        lines = []
        for attempt in range(1000):
            percent = rng.choice(GST_RATES + (D("100"), D("0.01")))
            item = money.line([D(rng.randint(1, 500))], D(rng.randint(1, 10 ** 7)) / 10000, percent, False)
            self.assertEqual((item.cgst, item.sgst, item.gst), (0, 0, 0))
            self.assertEqual(item.line_total, item.taxable)
            lines.append(item)
        self.assertEqual(money.bill(lines, D("10"), D("0"), None).gst_total, 0)


class GstRateSummaryTests(SimpleTestCase):
    def test_summary_by_gst_rate_adds_up_to_the_bill(self):
        rng = random.Random(606)
        for attempt in range(500):
            drawn = [random_line(rng) for number in range(rng.randint(1, 10))]
            lines = [d[3] for d in drawn]
            figures = money.bill(lines, D("120"), D("30"), None)
            summary = defaultdict(lambda: [money.ZERO, money.ZERO, money.ZERO, money.ZERO])
            for d, item in zip(drawn, lines):
                row = summary[d[2]]
                row[0] += item.taxable
                row[1] += item.cgst
                row[2] += item.sgst
                row[3] += item.gst
            for percent, (taxable, cgst, sgst, gst) in summary.items():
                self.assertEqual(cgst, sgst)
                self.assertEqual(gst, cgst + sgst)
                if percent == 0:
                    self.assertEqual(gst, 0)
            self.assertEqual(sum((row[0] for row in summary.values()), money.ZERO), figures.subtotal)
            self.assertEqual(sum((row[3] for row in summary.values()), money.ZERO), figures.gst_total)


class LargeAmountTests(SimpleTestCase):
    def test_crore_line_keeps_paise(self):
        item = money.line([D("123456.789")], D("987.6543"), D("18"), True)
        exact = D("123456.789") * D("987.6543")
        self.assertEqual(item.taxable, half_up(exact))
        self.assertEqual(item.taxable, D("121932628.52"))
        self.assertEqual(item.cgst, D("10973936.57"))
        self.assertEqual(item.line_total, D("143880501.66"))
        plain = plain_money.bill_paise([(123456789, 9876543, 1800, True, 1)], 0, 0, 0)
        self.assertEqual(plain["line_total"], [14388050166])

    def test_many_lakh_lines_sum_without_losing_a_paisa(self):
        rng = random.Random(707)
        lines, plain_lines = [], []
        for number in range(60):
            quantity, rate = rng.randint(1000, 50000), rng.randint(100000, 9999999)
            percent = rng.choice((0, 5, 12, 18, 28))
            lines.append(money.line([D(quantity)], D(rate) / 100, D(percent), True))
            plain_lines.append((quantity * 1000, rate * 100, percent * 100, True, 1))
        figures = money.bill(lines, D("99999.99"), D("12345.67"), D("98765432.10"))
        plain = plain_money.bill_paise(plain_lines, 9999999, 1234567, 9876543210)
        self.assertGreater(figures.system_total, D("10000000"))
        self.assertEqual(int(figures.system_total * 100), plain["system_total"])
        self.assertEqual(int(figures.round_off * 100), plain["round_off"])

    def test_old_float_amounts_in_crores_read_exactly(self):
        for value, expected in ((123456789.01, "123456789.01"), (99999999.99, "99999999.99"), (1234567.1, "1234567.1"),
                                (8.5, "8.5"), (0.1 + 0.2, "0.30000000000000004")):
            self.assertEqual(money.to_decimal(value), D(expected))
        self.assertEqual(money.round2(0.1 + 0.2), D("0.30"))


class OldBillReplayTests(SimpleTestCase):
    """Old bills: one rounding of houses × qty × rate × (1 + tax/100) in floats; new: taxable, then each GST half."""

    def test_real_two_paise_line(self):
        """CE-1058/2021-22, Shree Sai Krupa, cement: 13 houses × 3.5 bags × ₹320.31 at 28 %."""
        self.assertEqual(old_total(13, D("3.5"), D("320.31"), D("28")), D("18654.85"))
        self.assertEqual(new_total(13, D("3.5"), D("320.31"), D("28")), D("18654.87"))

    def test_whole_quantities_and_two_decimal_rates_differ_by_at_most_a_paisa(self):
        rng = random.Random(808)
        seen = defaultdict(int)
        for attempt in range(20000):
            houses, quantity = rng.randint(1, 43), D(rng.randint(1, 400))
            rate, tax = D(rng.randint(1, 500000)) / 100, rng.choice(GST_RATES)
            gap = int((new_total(houses, quantity, rate, tax) - old_total(houses, quantity, rate, tax)) * 100)
            self.assertLessEqual(abs(gap), 1 if tax else 0, (houses, quantity, rate, tax))
            seen[gap] += 1
        self.assertGreater(seen[1] + seen[-1], 0)

    def test_any_old_line_differs_by_at_most_two_paise(self):
        rng = random.Random(909)
        for attempt in range(20000):
            houses, quantity = rng.randint(1, 43), D(rng.randint(1, 4000)) / rng.choice((1, 2, 4, 8))
            rate, tax = D(rng.randint(1, 5000000)) / rng.choice((100, 1000, 10000)), rng.choice(GST_RATES)
            gap = new_total(houses, quantity, rate, tax) - old_total(houses, quantity, rate, tax)
            self.assertLessEqual(abs(gap), D("0.02"), (houses, quantity, rate, tax))

    def test_copied_bill_keeps_its_final_total_and_round_off_absorbs_the_drift(self):
        rng = random.Random(1010)
        for attempt in range(500):
            drawn = []
            for number in range(rng.randint(1, 12)):
                drawn.append((rng.randint(1, 43), D(rng.randint(1, 400)) / rng.choice((1, 2)),
                               D(rng.randint(1, 500000)) / 100, rng.choice(GST_RATES)))
            old_lines = [old_total(*d) for d in drawn]
            transport = D(rng.randint(0, 200000)) / 100
            old_sum = sum(old_lines, money.ZERO)
            old_round = (old_sum + transport).quantize(RUPEE, rounding=ROUND_HALF_UP) - (old_sum + transport)
            final = old_sum + transport + old_round
            lines = [money.line([q] * h, r, t, t > 0) for h, q, r, t in drawn]
            figures = money.bill(lines, transport, D("0"), final)
            drift = figures.round_off - old_round
            self.assertEqual(drift, old_sum - figures.subtotal - figures.gst_total)
            self.assertLessEqual(abs(drift), D("0.02") * len(drawn))
            self.assertEqual(figures.system_total + figures.round_off, final)
