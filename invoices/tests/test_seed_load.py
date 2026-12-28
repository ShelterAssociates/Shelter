import shutil
import tempfile
from decimal import Decimal as D
from pathlib import Path

import openpyxl
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from invoices import seeding
from invoices.models import (AvniCount, AvniSponsorName, AvniVendorName, CitySetting, CitySettingChange, KitItem, Material,
                             Vendor, VendorRate)
from invoices.tests.seed_support import OldBills
from invoices.tests.support import DAY, NOW, make_city, make_user


def edit(path, sheet, where, **values):
    """Change the cells of the first row of sheet whose columns hold the values in where; returns its row number."""
    book = openpyxl.load_workbook(path)
    rows = book[sheet]
    header = [cell.value for cell in rows[1]]
    for number in range(2, rows.max_row + 1):
        cells = {name: rows.cell(row=number, column=index + 1) for index, name in enumerate(header)}
        if all(cells[key].value == value for key, value in where.items()):
            for key, value in values.items():
                cells[key].value = value
            book.save(path)
            return number
    raise AssertionError("no row of {} with {}".format(sheet, where))


class LoadTests(TestCase):
    def setUp(self):
        self.old = OldBills()
        self.admin = make_user("admin", superuser=True)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        self.path = str(Path(folder) / "proposal.xlsx")
        call_command("seed_invoices", "--propose", self.path, "--today", "2026-12-18", stdout=open("/dev/null", "w"))

    def load(self, *extra):
        call_command("seed_invoices", "--load", self.path, "--user", "admin", *extra, stdout=open("/dev/null", "w"))

    def test_load_dry_run_writes_nothing(self):
        self.load()
        self.assertEqual((Vendor.objects.count(), VendorRate.objects.count(), AvniVendorName.objects.count()), (0, 0, 0))

    def test_load_apply_creates_everything(self):
        self.load("--apply")
        navkar = Vendor.objects.get(old_vendor=self.old.navkar)
        self.assertEqual((navkar.gst_mode, navkar.gstin, str(navkar.city)), ("none", "27AOXPP3224N1Z5", "Navi Mumbai"))
        self.assertFalse(Vendor.objects.get(old_vendor=self.old.demo).is_active)
        self.assertEqual(Material.objects.get(old_material=self.old.septic).phase, "st")
        self.assertTrue(AvniVendorName.objects.get(avni_name="Navkar hardware").is_mapped)
        self.assertEqual(AvniVendorName.objects.get(avni_name="Navkar hardware").confirmed_by, self.admin)
        self.assertFalse(AvniVendorName.objects.get(avni_name="Mr. Shirish Berry").is_mapped)
        self.assertTrue(AvniSponsorName.objects.get(avni_name="HDFCLife").is_mapped)
        krupa = Vendor.objects.get(old_vendor=self.old.krupa)
        bricks = Material.objects.get(old_material=self.old.bricks)
        rate = VendorRate.on(krupa, bricks, DAY(2026, 12, 5))
        self.assertEqual((rate.rate, rate.gst_percent, rate.source, rate.created_by), (D("8.5000"), D("5.00"), "copied", self.admin))
        self.assertIsNone(VendorRate.on(krupa, bricks, DAY(2026, 8, 31)))
        trap = Material.objects.get(old_material=self.old.trap)
        self.assertEqual(KitItem.kit_for(CitySetting.objects.get().city, "C", "p2", DAY(2026, 12, 5)), {trap: D("1.000")})
        self.assertEqual(AvniCount.objects.get(question="Number of bricks given").material, bricks)
        self.assertFalse(AvniCount.objects.filter(question="Number of fine sand bags given").exists())
        self.assertEqual(CitySetting.objects.get().challan_from, DAY(2026, 12, 1))

    def test_load_twice_changes_nothing(self):
        self.load("--apply")
        counts = seeding.load(seeding.read_workbook(self.path), self.admin, apply=True, now=NOW)
        self.assertEqual(counts, {"vendors": (0, 0), "materials": (0, 0), "avni vendors": (0, 0), "avni sponsors": (0, 0),
                                  "avni counts": (0, 0), "kits": 0, "rates": 0, "cities": (0, 0)})

    def test_load_refuses_bad_rows_and_writes_nothing(self):
        rates = edit(self.path, "Rates", {"material_name": "P-Trap Phase-2"}, rate="8,50")
        materials = edit(self.path, "Materials", {"name": "Patra"}, phase="")
        vendors = edit(self.path, "Vendors", {"name": "Demo vendor"}, old_vendor_id=999999)
        messages = seeding.validate(seeding.read_workbook(self.path))
        self.assertEqual(messages, ["Vendors row {}: unknown old vendor 999999".format(vendors),
                                    "Materials row {}: phase is blank".format(materials),
                                    "Rates row {}: rate '8,50' is not a number".format(rates)])
        with self.assertRaises(CommandError):
            self.load("--apply")
        self.assertEqual(Vendor.objects.count(), 0)

    def test_load_refuses_wrong_choices_negative_numbers_and_unknown_city(self):
        edit(self.path, "Vendors", {"name": "Demo vendor"}, gst_mode="maybe")
        edit(self.path, "Kits", {"material_name": "P-Trap Phase-2", "kit_type": "A"}, kit_type="E", qty_per_house=-1)
        edit(self.path, "Cities", {"city": "Navi Mumbai"}, city="Atlantis", challan_from="soon")
        messages = seeding.validate(seeding.read_workbook(self.path))
        self.assertTrue(any("gst_mode 'maybe'" in message for message in messages), messages)
        self.assertTrue(any("kit_type 'E'" in message for message in messages), messages)
        self.assertTrue(any("qty_per_house is below 0" in message for message in messages), messages)
        self.assertTrue(any("unknown city 'Atlantis'" in message for message in messages), messages)
        self.assertTrue(any("challan_from 'soon' is not a date" in message for message in messages), messages)

    def test_load_refuses_missing_sheet(self):
        book = openpyxl.load_workbook(self.path)
        del book["Rates"]
        book.save(self.path)
        with self.assertRaises(CommandError):
            self.load()

    def test_load_new_rate_appends_old_stays(self):
        self.load("--apply")
        edit(self.path, "Rates", {"material_name": "Bricks-230 Phase-1"}, rate="9.00", valid_from="2027-01-01")
        self.load("--apply")
        krupa = Vendor.objects.get(old_vendor=self.old.krupa)
        self.assertEqual(VendorRate.objects.filter(vendor=krupa, material__old_material=self.old.bricks).count(), 2)
        bricks = Material.objects.get(old_material=self.old.bricks)
        self.assertEqual(VendorRate.on(krupa, bricks, DAY(2027, 1, 2)).rate, D("9.0000"))
        self.assertEqual(VendorRate.on(krupa, bricks, DAY(2026, 12, 31)).rate, D("8.5000"))

    def test_load_city_change_is_logged_and_mapping_can_be_cleared(self):
        self.load("--apply")
        edit(self.path, "Cities", {"city": "Navi Mumbai"}, stage=1)
        edit(self.path, "AVNI vendors", {"avni_name": "Navkar hardware"}, old_vendor_id=None, ok=None)
        self.load("--apply")
        self.assertEqual(list(CitySettingChange.objects.values_list("field", "before", "after")), [("stage", "", "1")])
        self.assertFalse(AvniVendorName.objects.get(avni_name="Navkar hardware").is_mapped)

    def test_load_leaves_the_same_name_in_another_city_alone(self):
        self.load("--apply")
        twin = Vendor.objects.create(name="Navkar Thane", city=make_city("Thane"))
        AvniVendorName.objects.create(avni_name="Navkar hardware", vendor=twin, confirmed_by=self.admin, confirmed_on=NOW)
        before = list(AvniVendorName.objects.order_by("id").values_list("avni_name", "vendor"))
        self.load("--apply")
        edit(self.path, "AVNI vendors", {"avni_name": "Navkar hardware"}, old_vendor_id=None, ok=None)
        self.load("--apply")
        self.assertEqual(list(AvniVendorName.objects.order_by("id").values_list("avni_name", "vendor")), before)

    def test_load_confirms_only_rows_marked_ok(self):
        self.load("--apply")
        self.assertTrue(AvniVendorName.objects.get(avni_name="Shree Sai Kripa Enterprises").is_mapped)
        edit(self.path, "AVNI vendors", {"avni_name": "Shree Sai Kripa Enterprises"}, ok=None)
        self.load("--apply")
        guess = AvniVendorName.objects.get(avni_name="Shree Sai Kripa Enterprises")
        self.assertEqual((guess.vendor.old_vendor_id, guess.is_mapped), (self.old.krupa.pk, False))

    def test_load_refuses_excess_decimals(self):
        rate = edit(self.path, "Rates", {"material_name": "P-Trap Phase-2"}, rate="80.12345")
        kit = edit(self.path, "Kits", {"material_name": "P-Trap Phase-2", "kit_type": "B"}, qty_per_house="1.0005")
        messages = seeding.validate(seeding.read_workbook(self.path))
        self.assertIn("Rates row {}: rate '80.12345' has more than 4 decimals".format(rate), messages)
        self.assertIn("Kits row {}: qty_per_house '1.0005' has more than 3 decimals".format(kit), messages)

    def test_load_refuses_repeated_keys(self):
        book = openpyxl.load_workbook(self.path)
        for sheet in ("Rates", "AVNI vendors", "Kits"):
            rows = book[sheet]
            rows.append([cell.value for cell in rows[2]])
        book.save(self.path)
        messages = seeding.validate(seeding.read_workbook(self.path))
        for sheet in ("Rates", "AVNI vendors", "Kits"):
            self.assertTrue(any(m.startswith(sheet + " row") and "same as row 2" in m for m in messages), (sheet, messages))
        with self.assertRaises(CommandError):
            self.load("--apply")

    def test_load_refuses_bad_gstin(self):
        short = edit(self.path, "Vendors", {"name": "Demo vendor"}, gstin="NA")
        long = edit(self.path, "Vendors", {"name": "Navkar Hardware and Trading"}, gstin="27AOXPP3224N1Z5X")
        messages = seeding.validate(seeding.read_workbook(self.path))
        self.assertIn("Vendors row {}: gstin 'NA' does not look like a GST number".format(short), messages)
        self.assertIn("Vendors row {}: gstin '27AOXPP3224N1Z5X' does not look like a GST number".format(long), messages)

    def test_rates_not_ok_are_not_loaded(self):
        self.load("--apply")
        patra = Material.objects.get(old_material=self.old.patra)
        self.assertFalse(VendorRate.objects.filter(material=patra).exists())
        edit(self.path, "Rates", {"material_name": "Patra"}, ok="yes")
        self.load("--apply")
        self.assertTrue(VendorRate.objects.filter(material=patra).exists())

    def test_load_needs_a_known_user(self):
        with self.assertRaises(CommandError):
            call_command("seed_invoices", "--load", self.path, "--user", "nobody")
