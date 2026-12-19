import random
from decimal import Decimal as D

from django.test import SimpleTestCase

from invoices import money
from invoices.tests import plain_money

RATES = (0, 500, 1200, 1800, 2800)


def paise(value):
    return int(value * 100)


class RandomBill:
    """One random bill, in the engine's Decimals and in the plain implementation's integers."""

    def __init__(self, rng):
        self.lines = []
        for number in range(rng.randint(1, 6)):
            houses = [rng.randint(1, 999999) for house in range(rng.randint(1, 43))]
            self.lines.append((houses, rng.randint(1, 999999999), rng.choice(RATES), rng.random() < 0.6))
        self.transport, self.loading = rng.randint(0, 500000), rng.randint(0, 500000)
        system = money.bill(self.engine_lines(), D(self.transport) / 100, D(self.loading) / 100, None).system_total
        self.bill_total = paise(system) + rng.randint(-200, 200)

    def engine_lines(self):
        return [money.line([D(q) / 1000 for q in houses], D(rate) / 10000, D(gst) / 100, added)
                for houses, rate, gst, added in self.lines]

    def plain(self):
        lines = [(sum(houses), rate, gst, added, len(houses)) for houses, rate, gst, added in self.lines]
        return plain_money.bill_paise(lines, self.transport, self.loading, self.bill_total)

    def engine(self):
        lines = self.engine_lines()
        figures = money.bill(lines, D(self.transport) / 100, D(self.loading) / 100, D(self.bill_total) / 100)
        return {
            "taxable": [paise(item.taxable) for item in lines], "cgst": [paise(item.cgst) for item in lines],
            "gst": [paise(item.gst) for item in lines], "line_total": [paise(item.line_total) for item in lines],
            "subtotal": paise(figures.subtotal), "gst_total": paise(figures.gst_total),
            "system_total": paise(figures.system_total), "round_off": paise(figures.round_off),
        }

    def broken_rules(self):
        lines = self.engine_lines()
        figures = money.bill(lines, D(self.transport) / 100, D(self.loading) / 100, D(self.bill_total) / 100)
        line_shares, everyone = [], {}
        for index, ((houses, rate, gst, added), item) in enumerate(zip(self.lines, lines)):
            weights = {str(index * 100 + n + 1): D(q) / 1000 for n, q in enumerate(houses)}
            line_shares.append(money.split(item.line_total, weights))
            everyone.update({key: 1 for key in weights})
        charges = money.split(money.charges(figures), everyone)
        return money.broken_rules(figures, lines, line_shares, charges)


class RandomMoneyTests(SimpleTestCase):
    def test_engine_matches_plain_implementation_on_10000_bills(self):
        rng = random.Random(2026)
        for case in range(10000):
            spec = RandomBill(rng)
            self.assertEqual(spec.engine(), spec.plain(), "case %d" % case)

    def test_rules_hold_on_10000_bills(self):
        rng = random.Random(2026)
        for case in range(10000):
            self.assertEqual(RandomBill(rng).broken_rules(), [], "case %d" % case)

    def test_split_sums_exactly_on_10000_cases(self):
        rng = random.Random(2026)
        for case in range(10000):
            amount = D(rng.randint(0, 99999999)) / 100
            weights = {str(n): D(rng.randint(1, 999999)) / 1000 for n in range(1, rng.randint(1, 43) + 1)}
            shares = money.split(amount, weights)
            self.assertEqual(sum(shares.values()), amount, "case %d" % case)
            total = sum(weights.values())
            for key, share in shares.items():
                self.assertLess(abs(share - amount * weights[key] / total), D("0.01"), "case %d" % case)
