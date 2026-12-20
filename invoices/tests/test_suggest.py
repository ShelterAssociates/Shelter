from decimal import Decimal as D
from types import SimpleNamespace

from django.test import SimpleTestCase

from invoices import money, suggest


def draft(total, transport="0", lines=None, gst_added=True):
    lines = lines or [("Bricks-230 Phase-1", ["230", "200"], "8.50", "5"), ("Cement-4 Bags Phase-1", ["4", "3"], "340", "18")]
    built = []
    for name, quantities, rate, gst in lines:
        houses = [{"number": str(415 + n), "quantity": D(q)} for n, q in enumerate(quantities)]
        built.append({"material": SimpleNamespace(name=name), "rate": D(rate), "gst_percent": D(gst), "houses": houses,
                      "figures": money.line([D(q) for q in quantities], D(rate), D(gst), gst_added)})
    figures = money.bill([line["figures"] for line in built], D(transport), D("0"), None)
    figures = money.bill([line["figures"] for line in built], D(transport), D("0"),
                         figures.system_total + D(total) if total is not None else None)
    return {"lines": built, "figures": figures, "vendor": SimpleNamespace(gst_mode="added" if gst_added else "none"),
            "transport": D(transport), "loading": D("0")}


class DifferenceHintTests(SimpleTestCase):
    def test_no_hint_within_a_rupee_or_without_a_total(self):
        self.assertEqual(suggest.difference_hints(draft("0.80")), [])
        self.assertEqual(suggest.difference_hints(draft(None)), [])

    def test_one_house_more_on_the_bill(self):
        house_cost = money.line([D("230")], D("8.50"), D("5"), True).line_total
        hints = suggest.difference_hints(draft(str(house_cost)))
        self.assertIn("The bill is {0} more: about house 415's Bricks-230 Phase-1 ({0}). Is a house missing here?".format(
            money.rupees(house_cost)), hints)

    def test_another_gst_slab(self):
        line = money.line([D("4"), D("3")], D("340"), D("18"), True)
        other = money.line([D("4"), D("3")], D("340"), D("28"), True)
        hints = suggest.difference_hints(draft(str(other.line_total - line.line_total)))
        self.assertIn("Cement-4 Bags Phase-1 at 28% GST instead of 18% gives the bill's total", hints)

    def test_transport_not_typed(self):
        hints = suggest.difference_hints(draft("650"))
        self.assertIn("The bill is ₹650.00 more: is transport or loading on the vendor's bill and not typed?", hints)

    def test_at_most_three_hints(self):
        lines = [("Item {}".format(n), ["1"], "100", "0") for n in range(10)]
        self.assertLessEqual(len(suggest.difference_hints(draft("100", lines=lines))), 3)


class RupeeTests(SimpleTestCase):
    def test_indian_grouping(self):
        self.assertEqual([money.rupees(D(v)) for v in ("123456.7", "999", "1000", "10000000", "-5", "0")],
                         ["₹1,23,456.70", "₹999.00", "₹1,000.00", "₹1,00,00,000.00", "-₹5.00", "₹0.00"])


class MedianTests(SimpleTestCase):
    def test_median_of_amounts(self):
        self.assertEqual(suggest.median([D("500"), D("700"), D("600")]), D("600"))
        self.assertEqual(suggest.median([D("500"), D("700")]), D("600.00"))
        self.assertIsNone(suggest.median([]))
