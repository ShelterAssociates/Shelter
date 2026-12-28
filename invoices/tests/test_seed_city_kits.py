import io

from django.core.management import call_command
from django.core.management.base import CommandError

from invoices import compose, rates, sources
from invoices.management.commands.seed_city_kits import KITS
from invoices.models import AvniVendorName, KitItem, Material, Vendor, VendorRate
from invoices.tests.support import DAY, NOW, Case, add_kit, add_rate, make_city


class SeedCityKitsTests(Case):
    def setUp(self):
        super().setUp()
        for phase, items in KITS["Navi Mumbai"].items():
            for name, quantity in items:
                Material.objects.get_or_create(name=name, phase=phase, defaults={"unit": "3"})
        self.alfa = Vendor.objects.create(name="New Alfa", city=self.city)
        self.thane = Vendor.objects.create(name="New Alfa Traders", city=make_city("Thane"))
        AvniVendorName.objects.create(avni_name="New Alfa traders", vendor=self.thane, confirmed_by=self.admin, confirmed_on=NOW)

    def seed(self, *flags):
        out = io.StringIO()
        call_command("seed_city_kits", *flags, stdout=out)
        return out.getvalue()

    def test_adds_the_kits_and_the_vendor_name_once(self):
        self.assertIn("44 added", self.seed())
        kits = compose.kits_on(self.city, DAY(2026, 12, 1))
        for kit_type in "ABCD":
            named = {Material.objects.get(pk=pk).name: quantity for pk, quantity in kits[(kit_type, "p2")].items()}
            self.assertEqual((len(named), named["12x18 Tiles"], named["P-Trap"]), (10, 4, 1))
            self.assertEqual(list(kits[(kit_type, "p3")].values()), [1])
        names = sources.vendors_by_city()
        self.assertEqual((names[self.city.id]["New Alfa traders"], names[self.thane.city_id]["New Alfa traders"]),
                         (self.alfa, self.thane))
        self.assertIn("0 added, 44 already there", self.seed())
        self.assertEqual((KitItem.objects.count(), AvniVendorName.objects.filter(avni_name="New Alfa traders").count()), (44, 2))

    def test_keeps_a_quantity_accounts_typed(self):
        door = Material.objects.get(name="Door")
        add_kit(self.city, "B", "p3", door, "2", DAY(2026, 12, 20), self.admin)
        self.assertIn("43 added, 1 already there", self.seed())
        self.assertEqual(compose.kits_on(self.city, DAY(2026, 12, 25))[("B", "p3")], {door.id: 2})

    def test_dry_run_writes_nothing(self):
        self.assertIn("Dry run", self.seed("--dry-run"))
        self.assertEqual((KitItem.objects.count(), AvniVendorName.objects.count()), (0, 1))

    def test_a_missing_material_or_vendor_stops_it_whole(self):
        Vendor.objects.filter(pk=self.alfa.pk).update(name="Alfa")
        with self.assertRaises(CommandError):
            self.seed()
        self.assertEqual(KitItem.objects.count(), 0)
        Material.objects.filter(name="Door").update(is_active=False)
        with self.assertRaises(CommandError):
            self.seed()
        self.assertEqual(KitItem.objects.count(), 0)

    def test_rates_typed_late_start_in_october(self):
        door = Material.objects.get(name="Door")
        row = add_rate(self.alfa, door, "1860", "18", DAY(2026, 12, 25), self.admin)
        self.seed("--dry-run")
        self.assertEqual(VendorRate.objects.get(pk=row.pk).valid_from, DAY(2026, 12, 25))
        self.assertIn("New Alfa, Door: starts 01-Oct-2026 (was 25-Dec-2026)", self.seed())
        moved = compose.rate_card(self.alfa, DAY(2026, 10, 1))[door]
        self.assertEqual((moved.pk, moved.rate, moved.gst_percent), (row.pk, 1860, 18))
        rates.edit_rate(self.admin, self.alfa, {"row": row.pk, "rate": "1860", "gst_percent": "18", "valid_from": "2026-12-25"})
        self.assertIn("New Alfa, Door: start day left as it is", self.seed())
        self.assertEqual(VendorRate.objects.get(pk=row.pk).valid_from, DAY(2026, 12, 25))

    def test_a_locked_rate_or_another_day_stays(self):
        door = Material.objects.get(name="Door")
        row = add_rate(self.alfa, door, "1860", "18", DAY(2026, 12, 20), self.admin)
        self.seed()
        self.assertEqual(VendorRate.objects.get(pk=row.pk).valid_from, DAY(2026, 12, 20))
        late = add_rate(self.alfa, door, "1860", "18", DAY(2026, 12, 25), self.admin)
        rates.lock_card(self.admin, self.alfa, rates.open_stamp(self.alfa))
        self.seed()
        self.assertEqual(VendorRate.objects.get(pk=late.pk).valid_from, DAY(2026, 12, 25))
