from decimal import Decimal as D

from django.db import IntegrityError, transaction

from invoices.models import AvniCount, AvniSponsorName, AvniVendorName, CitySetting, KitItem, RateVersion, Vendor, VendorRate
from invoices.tests.support import DAY, NOW, Case, add_kit, add_rate, make_city, make_vendor
from verification.models import AppendOnlyError


class RateCardTests(Case):
    def test_rate_on_a_day_takes_latest_valid_from(self):
        add_rate(self.vendor, self.bricks, "8.00", "5", DAY(2026, 4, 1), self.admin)
        add_rate(self.vendor, self.bricks, "8.50", "5", DAY(2026, 12, 1), self.admin)
        self.assertEqual(VendorRate.on(self.vendor, self.bricks, DAY(2026, 11, 30)).rate, D("8.0000"))
        self.assertEqual(VendorRate.on(self.vendor, self.bricks, DAY(2026, 12, 5)).rate, D("8.5000"))
        self.assertEqual(VendorRate.on(self.vendor, self.bricks, DAY(2026, 12, 1)).rate, D("8.5000"))
        self.assertIsNone(VendorRate.on(self.vendor, self.bricks, DAY(2026, 3, 1)))

    def test_same_day_rates_take_the_last_entered(self):
        add_rate(self.vendor, self.bricks, "8.00", "5", DAY(2026, 4, 1), self.admin)
        add_rate(self.vendor, self.bricks, "8.25", "5", DAY(2026, 4, 1), self.admin)
        self.assertEqual(VendorRate.on(self.vendor, self.bricks, DAY(2026, 4, 2)).rate, D("8.2500"))

    def test_rate_of_another_vendor_or_material_is_not_used(self):
        other = make_city("Thane")
        add_rate(make_vendor(other, "Navkar Hardware"), self.bricks, "9.00", "0", DAY(2026, 4, 1), self.admin)
        add_rate(self.vendor, self.pan, "300", "18", DAY(2026, 4, 1), self.admin)
        self.assertIsNone(VendorRate.on(self.vendor, self.bricks, DAY(2026, 5, 1)))

    def test_locked_rate_rows_are_never_changed_or_deleted(self):
        row = add_rate(self.vendor, self.bricks, "8.00", "5", DAY(2026, 4, 1), self.admin)
        row.version = RateVersion.objects.create(vendor=self.vendor, number=1, locked_by=self.admin)
        row.save()
        row.rate = D("9")
        self.assertRaises(AppendOnlyError, row.save)
        self.assertRaises(AppendOnlyError, row.delete)


class KitTests(Case):
    def test_kit_for_takes_latest_rows_and_drops_zero(self):
        add_kit(self.city, "A", "p2", self.pan, "1", DAY(2026, 12, 1), self.admin)
        add_kit(self.city, "A", "p2", self.trap, "1", DAY(2026, 12, 1), self.admin)
        add_kit(self.city, "A", "p2", self.trap, "0", DAY(2026, 12, 10), self.admin)
        self.assertEqual(KitItem.kit_for(self.city, "A", "p2", DAY(2026, 12, 12)), {self.pan: D("1.000")})
        self.assertEqual(len(KitItem.kit_for(self.city, "A", "p2", DAY(2026, 12, 5))), 2)

    def test_kit_is_per_type_city_and_phase(self):
        add_kit(self.city, "A", "p2", self.pan, "1", DAY(2026, 12, 1), self.admin)
        self.assertEqual(KitItem.kit_for(self.city, "B", "p2", DAY(2026, 12, 12)), {})
        self.assertEqual(KitItem.kit_for(self.city, "A", "p1", DAY(2026, 12, 12)), {})
        self.assertEqual(KitItem.kit_for(make_city("Thane"), "A", "p2", DAY(2026, 12, 12)), {})
        self.assertEqual(KitItem.kit_for(self.city, "A", "p2", DAY(2026, 11, 30)), {})


class MappingTests(Case):
    def test_mapping_counts_only_when_confirmed(self):
        name = AvniVendorName.objects.create(avni_name="Navkar hardware", vendor=self.vendor)
        self.assertFalse(name.is_mapped)
        name.confirmed_on, name.confirmed_by = NOW, self.admin
        self.assertTrue(name.is_mapped)
        self.assertFalse(AvniSponsorName(avni_name="HDFCLife", confirmed_on=NOW).is_mapped)

    def test_count_question_unique_for_every_city(self):
        AvniCount.objects.create(question="Number of bricks given", material=self.bricks)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AvniCount.objects.create(question="Number of bricks given", material=self.bricks)

    def test_count_question_unique_per_city_but_allowed_beside_every_city(self):
        AvniCount.objects.create(question="Number of bricks given", material=self.bricks)
        AvniCount.objects.create(question="Number of bricks given", city=self.city, material=self.bricks)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AvniCount.objects.create(question="Number of bricks given", city=self.city, material=self.bricks)


class VendorAndCityTests(Case):
    def test_gstin_format(self):
        self.assertTrue(Vendor(gstin="27AGQPD9105P1ZT").gstin_looks_valid())
        self.assertFalse(Vendor(gstin="NA").gstin_looks_valid())
        self.assertFalse(Vendor(gstin="").gstin_looks_valid())
        self.assertFalse(Vendor(gstin="27agqpd9105p1zt").gstin_looks_valid())
        self.assertFalse(Vendor(gstin="27CEQPS3087FIZW").gstin_looks_valid())
        self.assertTrue(Vendor(gstin="27AAPFU0939F1ZV").gstin_looks_valid())

    def test_city_setting_defaults(self):
        setting = CitySetting.objects.create(city=self.city)
        self.assertEqual((setting.stage, setting.challan_from), (None, DAY(2026, 12, 1)))
