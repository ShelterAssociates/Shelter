from decimal import Decimal as D

from django.contrib.auth.models import Group
from django.urls import reverse

from invoices import bills, rates
from invoices.models import KitItem, VendorRate
from invoices.tests.support import DAY, Case, make_user


class RateCase(Case):
    def setUp(self):
        super().setUp()
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.city))[0])


class RateTests(RateCase):
    def test_rate_typed(self):
        row = rates.add_rate(self.accounts, self.vendor, {"material": self.bricks.id, "rate": "8.75", "gst_percent": "5",
                                                          "valid_from": "2027-01-01"})
        self.assertEqual((row.rate, row.gst_percent, row.valid_from, row.source), (D("8.7500"), D("5"), DAY(2027, 1, 1), "typed"))

    def test_price_including_gst_is_worked_back_to_the_rate(self):
        row = rates.add_rate(self.accounts, self.vendor, {"material": self.bricks.id, "price_with_gst": "360",
                                                          "gst_percent": "18", "valid_from": "2027-01-01"})
        self.assertEqual(row.rate, D("305.0847"))

    def test_rate_and_price_together_are_refused(self):
        with self.assertRaisesRegex(bills.Refused, "not both"):
            rates.add_rate(self.accounts, self.vendor, {"material": self.bricks.id, "rate": "300", "price_with_gst": "360",
                                                        "gst_percent": "18", "valid_from": "2027-01-01"})
        self.assertEqual(VendorRate.objects.count(), 0)

    def test_bad_rates_are_refused(self):
        for values in ({"rate": "0", "gst_percent": "5"}, {"rate": "8.123456", "gst_percent": "5"},
                       {"rate": "8.5", "gst_percent": "7"}, {"rate": "abc", "gst_percent": "5"},
                       {"rate": "8.5", "gst_percent": "5", "valid_from": "soon"}):
            data = dict({"material": self.bricks.id, "valid_from": "2027-01-01"}, **values)
            with self.assertRaises(bills.Refused):
                rates.add_rate(self.accounts, self.vendor, data)
        self.assertEqual(VendorRate.objects.count(), 0)

    def test_no_gst_vendor_cannot_get_a_gst_rate(self):
        self.vendor.gst_mode = "none"
        with self.assertRaises(bills.Refused):
            rates.add_rate(self.accounts, self.vendor, {"material": self.bricks.id, "rate": "8.5", "gst_percent": "18",
                                                        "valid_from": "2027-01-01"})

    def test_other_city_is_refused(self):
        with self.assertRaises(bills.Refused) as refused:
            rates.add_rate(make_user("pune", "Account"), self.vendor, {"material": self.bricks.id, "rate": "8.5",
                                                                       "gst_percent": "5", "valid_from": "2027-01-01"})
        self.assertEqual(refused.exception.status, 403)

    def test_rate_page_adds_a_row(self):
        self.client.force_login(self.accounts)
        response = self.client.post(reverse("invoices:rates_vendor", args=[self.vendor.id]),
                                    {"material": self.bricks.id, "rate": "9", "gst_percent": "5", "valid_from": "2027-01-01"})
        self.assertEqual(response.status_code, 302)
        self.assertContains(self.client.get(reverse("invoices:rates_vendor", args=[self.vendor.id])), "₹9.00")


class KitTests(RateCase):
    def test_kit_row_and_phase_must_match(self):
        row = rates.add_kit(self.accounts, self.city, {"kit_type": "A", "phase": "p2", "material": self.pan.id,
                                                       "qty_per_house": "1", "valid_from": "2026-12-01"})
        self.assertEqual(KitItem.kit_for(self.city, "A", "p2", DAY(2026, 12, 5)), {self.pan: D("1.000")})
        with self.assertRaises(bills.Refused):
            rates.add_kit(self.accounts, self.city, {"kit_type": "A", "phase": "p1", "material": self.pan.id,
                                                     "qty_per_house": "1", "valid_from": "2026-12-01"})
        with self.assertRaises(bills.Refused):
            rates.add_kit(self.accounts, self.city, {"kit_type": "E", "phase": "p2", "material": self.pan.id,
                                                     "qty_per_house": "1", "valid_from": "2026-12-01"})
        self.assertTrue(row.pk)

    def test_kit_page_for_another_city_is_refused(self):
        self.client.force_login(make_user("pune", "Account"))
        self.assertEqual(self.client.get(reverse("invoices:kits_city", args=[self.city.id])).status_code, 403)
