import datetime
import shutil
from unittest import mock
import tempfile
from pathlib import Path

from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from invoices import bills, compose, desk, setup, sources
from invoices.models import AvniCount, AvniVendorName, Material, SetupChange, Vendor, VendorRate
from invoices.tests.seed_support import OldBills
from invoices.tests.support import DAY, add_rate, make_city, make_user
from invoices.tests.test_dashboard import TODAY, DashboardCase

VENDOR = {"name": "Om Traders", "gstin": "27AGQPD9105P1ZT", "gst_mode": "added", "phone": "98200 12345",
          "email": "om@example.org"}


class VendorTests(DashboardCase):
    def test_add_a_vendor_of_the_city(self):
        vendor = setup.add_vendor(self.accounts, self.city, VENDOR)
        self.assertEqual((vendor.city, vendor.gstin, vendor.is_active), (self.city, "27AGQPD9105P1ZT", True))
        self.assertTrue(SetupChange.objects.filter(kind="vendor", object_id=vendor.pk, field="Name", after="Om Traders").exists())

    def test_bad_values_and_duplicates_are_refused(self):
        for values, words in ((dict(VENDOR, gstin="12345"), "GST number"), (dict(VENDOR, name=""), "name"),
                              (dict(VENDOR, gst_mode="half"), "GST setting"), (dict(VENDOR, phone="call me"), "Phone"),
                              (dict(VENDOR, email="nope"), "email"), (dict(VENDOR, name="shree sai krupa enterprises"), "already")):
            with self.assertRaises(bills.Refused) as refused:
                setup.add_vendor(self.accounts, self.city, values)
            self.assertIn(words, refused.exception.message)

    def test_another_citys_accountant_is_refused(self):
        other = make_user("thane", "Account")
        other.groups.add(Group.objects.get_or_create(name=str(make_city("Thane")))[0])
        with self.assertRaises(bills.Refused):
            setup.add_vendor(other, self.city, VENDOR)
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse("invoices:vendor", args=[self.vendor.pk])).status_code, 403)

    def test_switched_off_vendor_gets_no_new_bill_and_shows_off_on_the_desk(self):
        setup.change_vendor(self.accounts, self.vendor, {"name": self.vendor.name, "gst_mode": "added", "gstin": ""})
        self.vendor.refresh_from_db()
        self.assertFalse(self.vendor.is_active)
        card = next(card for card in desk.build_cards(self.city, TODAY) if card["vendor"] == self.vendor)
        self.assertEqual(card["state"], "off")
        with self.assertRaises(bills.Refused) as refused:
            bills.save(self.form(), self.accounts, today=TODAY)
        self.assertIn("switched off", refused.exception.message)
        setup.change_vendor(self.accounts, self.vendor, {"name": self.vendor.name, "gst_mode": "added", "is_active": "on"})
        self.assertEqual(self.enter().vendor, self.vendor)

    def test_no_gst_refused_while_rates_carry_gst(self):
        with self.assertRaises(bills.Refused) as refused:
            setup.change_vendor(self.accounts, self.vendor, {"name": self.vendor.name, "gst_mode": "none", "is_active": "on"})
        self.assertIn("carry GST", refused.exception.message)

    @mock.patch("invoices.sources.avni_vendor_names", return_value={"Navkar H/W", "Om traders"})
    def test_avni_names_match_and_come_off(self, names):
        with self.assertRaises(bills.Refused):
            setup.map_name(self.accounts, self.navkar, "Not in AVNI")
        row = setup.map_name(self.accounts, self.navkar, "Navkar H/W")
        self.assertTrue(row.is_mapped)
        with self.assertRaises(bills.Refused):
            setup.map_name(self.accounts, self.vendor, "Navkar H/W")
        setup.unmap_name(self.accounts, row)
        row.refresh_from_db()
        self.assertFalse(row.is_mapped)
        self.assertIn("Navkar H/W", setup.avni_names_waiting(self.city))
        self.assertEqual(list(SetupChange.objects.filter(kind="vendor", object_id=self.navkar.pk).values_list("before", "after")),
                         [("Navkar H/W", ""), ("", "Navkar H/W")])

    @mock.patch("invoices.sources.avni_vendor_names", return_value={"Navkar hardware"})
    def test_one_avni_name_stands_for_a_vendor_in_each_city(self, names):
        thane = make_city("Thane")
        twin = Vendor.objects.create(name="Navkar Hardware", city=thane, gst_mode="none")
        self.assertEqual(setup.avni_names_waiting(self.city), [])
        self.assertEqual(setup.avni_names_waiting(thane), ["Navkar hardware"], "matched in Navi Mumbai only")
        row = setup.map_name(self.admin, twin, "Navkar hardware")
        found = sources.vendors_by_city()
        self.assertEqual((found[self.city.id]["Navkar hardware"], found[thane.id]["Navkar hardware"]), (self.navkar, twin))
        self.assertEqual(setup.avni_names_waiting(thane), [])
        second = Vendor.objects.create(name="Other", city=thane)
        with self.assertRaises(bills.Refused) as refused:
            setup.map_name(self.admin, second, "Navkar hardware")
        self.assertIn("already stands for Navkar Hardware", refused.exception.message)
        with self.assertRaises(ValidationError):
            AvniVendorName(avni_name="Navkar hardware", vendor=second).full_clean()
        setup.unmap_name(self.admin, row)
        self.assertEqual(sources.vendors_by_city()[self.city.id]["Navkar hardware"], self.navkar, "the other city keeps its own")
        self.assertEqual(setup.avni_names_waiting(thane), ["Navkar hardware"])

    def test_the_vendor_of_another_city_does_not_take_the_houses(self):
        thane = make_city("Thane")
        twin = Vendor.objects.create(name="Krupa Thane", city=thane)
        name = self.vendor.avni_names.get()
        AvniVendorName.objects.filter(pk=name.pk).update(vendor=twin)
        self.assertFalse(any(self.vendor.id in ids for house in sources.houses(self.slum.id).values()
                             for ids in house["vendors"].values()))
        AvniVendorName.objects.create(avni_name=name.avni_name, vendor=self.vendor, confirmed_by=self.admin,
                                      confirmed_on=name.confirmed_on)
        houses = sources.houses(self.slum.id).values()
        self.assertTrue(any(self.vendor.id in ids for house in houses for ids in house["vendors"].values()))
        self.assertFalse(any(twin.id in ids for house in houses for ids in house["vendors"].values()))
        card = next(card for card in desk.build_cards(self.city, TODAY) if card["vendor"] == self.vendor)
        self.assertEqual(card["state"], "ready")

    @mock.patch("invoices.sources.avni_vendor_names", return_value={"Om traders"})
    def test_vendor_pages(self, names):
        self.client.force_login(self.accounts)
        self.assertContains(self.client.get(reverse("invoices:vendors"), {"city": self.city.id}), "Vendors of Navi Mumbai")
        response = self.client.post(reverse("invoices:vendors") + "?city={}".format(self.city.id), VENDOR)
        made = Vendor.objects.get(name="Om Traders")
        self.assertRedirects(response, reverse("invoices:rates_vendor", args=[made.pk]) + "?added=1", fetch_redirect_response=False)
        page = self.client.get(reverse("invoices:vendor", args=[self.vendor.pk]))
        self.assertContains(page, "Bricks-230 Phase-1")
        self.assertContains(page, "Shree Sai Krupa Enterprises")
        self.client.post(reverse("invoices:vendor", args=[made.pk]), {"action": "map", "avni_name": "Om traders"})
        self.assertEqual(AvniVendorName.objects.get(avni_name="Om traders").vendor, made)


class MaterialTests(DashboardCase):
    @mock.patch("invoices.setup.count_questions", return_value=["Number of bricks given", "Number of cement bags given"])
    def test_add_with_an_avni_count_and_refuse_a_twin(self, questions):
        AvniCount.objects.filter(question="Number of cement bags given").delete()
        made = setup.add_material(self.accounts, {"name": "Cement 50 kg", "unit": "2", "phase": "p1", "display_order": "4",
                                                  "count_question": "Number of cement bags given"})
        self.assertEqual(AvniCount.objects.get(question="Number of cement bags given").material, made)
        with self.assertRaises(bills.Refused):
            setup.add_material(self.accounts, {"name": "cement 50 KG", "unit": "2", "phase": "p1"})
        with self.assertRaises(bills.Refused) as refused:
            setup.add_material(self.accounts, {"name": "Brick", "unit": "3", "phase": "p1",
                                               "count_question": "Number of bricks given"})
        self.assertIn("already gives the quantity", refused.exception.message)

    def test_phase_stays_once_used_and_off_leaves_the_rate_card(self):
        with self.assertRaises(bills.Refused) as refused:
            setup.change_material(self.accounts, self.bricks, {"name": self.bricks.name, "unit": "3", "phase": "p1"})
        self.assertIn("shared by every city", refused.exception.message)
        with self.assertRaises(bills.Refused) as refused:
            setup.change_material(self.admin, self.bricks, {"name": self.bricks.name, "unit": "3", "phase": "p2", "is_active": "on"})
        self.assertIn("phase stays", refused.exception.message)
        invoice = self.enter()
        setup.change_material(self.admin, self.bricks, {"name": self.bricks.name, "unit": "3", "phase": "p1",
                                                        "count_question": "Number of bricks given"})
        self.assertNotIn(self.bricks, compose.rate_card(self.vendor, TODAY))
        self.assertIn(self.bricks, compose.rate_card(self.vendor, TODAY, compose.kept_materials(invoice)))
        saved, remarks = bills.save(self.form(version=invoice.version, transport="10", bill_total=str(invoice.bill_total + 10)),
                                    self.accounts, invoice, finish=True, today=TODAY)
        self.assertIn(self.bricks.pk, set(saved.lines.values_list("material_id", flat=True)))

    def test_only_the_accounts_team(self):
        with self.assertRaises(bills.Refused):
            setup.add_material(make_user("someone"), {"name": "X", "unit": "3", "phase": "p1"})

    def test_materials_page(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse("invoices:materials"))
        self.assertContains(page, "AVNI: Number of bricks given")
        self.client.post(reverse("invoices:materials"), {"name": "Door frame", "unit": "3", "phase": "p3", "display_order": "1"})
        door = Material.objects.get(name="Door frame")
        self.assertContains(self.client.get(reverse("invoices:material", args=[door.pk])), "Edit Door frame")


class StopTests(DashboardCase):
    def test_stops_start_today_or_later(self):
        with self.assertRaises(bills.Refused):
            setup.stop_rate(self.accounts, self.vendor, self.cement, {"valid_from": "2020-01-01"})
        future = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
        setup.stop_rate(self.accounts, self.vendor, self.cement, {"valid_from": future})
        self.assertTrue(VendorRate.objects.filter(vendor=self.vendor, material=self.cement, stops=True).exists())

    def test_a_stopped_material_leaves_bills_from_that_day(self):
        VendorRate.objects.create(vendor=self.vendor, material=self.cement, rate=1, gst_percent=18, valid_from=DAY(2026, 12, 11),
                                  created_by=self.admin, stops=True)
        self.assertIn(self.cement, compose.rate_card(self.vendor, DAY(2026, 12, 10)))
        self.assertNotIn(self.cement, compose.rate_card(self.vendor, DAY(2026, 12, 11)))
        add_rate(self.vendor, self.cement, "350", "18", DAY(2026, 12, 15), self.admin)
        self.assertIn(self.cement, compose.rate_card(self.vendor, DAY(2026, 12, 15)))

    def test_rates_page_stop_button(self):
        self.client.force_login(self.accounts)
        url = reverse("invoices:rates_vendor", args=[self.vendor.pk])
        self.assertContains(self.client.get(url), "Rates in use today")
        self.client.post(url, {"action": "stop", "material": self.cement.pk, "valid_from": datetime.date.today().isoformat()})
        self.assertTrue(VendorRate.objects.filter(vendor=self.vendor, material=self.cement, stops=True).exists())


class VendorsOnlySeedTests(TestCase):
    def test_vendors_only_loads_vendors_and_their_avni_names(self):
        old = OldBills()
        make_user("admin", superuser=True)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        path = str(Path(folder) / "proposal.xlsx")
        call_command("seed_invoices", "--propose", path, "--today", "2026-12-18", stdout=open("/dev/null", "w"))
        call_command("seed_invoices", "--load", path, "--user", "admin", "--vendors-only", "--apply", stdout=open("/dev/null", "w"))
        self.assertEqual(Vendor.objects.count(), 3)
        self.assertTrue(AvniVendorName.objects.get(avni_name="Navkar hardware").is_mapped)
        self.assertEqual((Material.objects.count(), VendorRate.objects.count(), AvniCount.objects.count()), (0, 0, 0))
        self.assertEqual(str(Vendor.objects.get(old_vendor=old.navkar).city), "Navi Mumbai")


class VersionTests(DashboardCase):
    def test_versions_change_and_use_again(self):
        from decimal import Decimal as D
        from invoices import rates
        add_rate(self.vendor, self.cement, "374", "18", DAY(2026, 12, 5), self.admin)
        item = next(entry for entry in rates.versions(self.vendor, TODAY) if entry["material"] == self.cement)
        self.assertEqual(item["state"], "in_use")
        self.assertEqual((item["current"]["number"], item["current"]["change"], item["current"]["big"], item["current"]["previous"].rate),
                         (None, D("10.0"), True, D("340")))
        rates.lock_card(self.accounts, self.vendor, rates.open_stamp(self.vendor))
        first = item["entries"][-1]["row"]
        setup.reuse_rate(self.accounts, self.vendor, {"row": first.pk, "valid_from": "2026-12-10"})
        item = next(entry for entry in rates.versions(self.vendor, TODAY) if entry["material"] == self.cement)
        current = item["current"]
        self.assertEqual((current["number"], current["same_as"], current["row"].rate, current["change"]), (None, 1, D("340"), D("-9.1")))
        self.assertEqual(compose.rate_card(self.vendor, TODAY)[self.cement].rate, D("340"))
        self.assertEqual(compose.rate_card(self.vendor, DAY(2026, 12, 6))[self.cement].rate, D("374"))

    def test_use_again_refusals(self):
        with self.assertRaises(bills.Refused):
            setup.reuse_rate(self.accounts, self.vendor, {"row": "abc", "valid_from": "2026-12-10"})
        other = VendorRate.objects.filter(vendor=self.navkar).first()
        with self.assertRaises(bills.Refused):
            setup.reuse_rate(self.accounts, self.vendor, {"row": other.pk, "valid_from": "2026-12-10"})

    def test_stopped_and_later_states(self):
        from invoices import rates
        VendorRate.objects.create(vendor=self.vendor, material=self.cement, rate=1, gst_percent=18, valid_from=DAY(2026, 12, 11),
                                  created_by=self.admin, stops=True)
        add_rate(self.vendor, self.pan, "520", "18", DAY(2026, 12, 30), self.admin)
        items = {entry["material"]: entry for entry in rates.versions(self.vendor, TODAY)}
        self.assertEqual(items[self.cement]["state"], "stopped")
        self.assertEqual(items[self.cement]["last_rate"]["row"].rate, 340)
        self.assertEqual(len(items[self.pan]["later"]), 1)
        self.assertEqual(items[self.pan]["state"], "in_use")

    def test_rates_page(self):
        self.client.force_login(self.accounts)
        url = reverse("invoices:rates_vendor", args=[self.vendor.pk])
        page = self.client.get(url)
        self.assertContains(page, "Rates in use today (3)")
        self.assertContains(page, "First rate")
        self.assertContains(page, "+ Add a material")
        cement = VendorRate.objects.get(vendor=self.vendor, material=self.cement)
        self.client.post(url, {"action": "change", "material": self.cement.pk, "rate": "357", "gst_percent": "18", "valid_from": "2026-12-01"})
        page = self.client.get(url)
        self.assertContains(page, "▲ 5.0%")
        self.assertContains(page, "Use ₹340.00 again")
        self.client.post(url, {"action": "reuse", "row": cement.pk, "valid_from": "2026-12-02"})
        self.assertContains(self.client.get(url), "Earlier version used again")


class VendorsNowTests(TestCase):
    def test_vendors_load_in_one_go_under_the_first_administrator(self):
        old = OldBills()
        admin = make_user("admin", superuser=True)
        call_command("seed_invoices", "--vendors-now", "--today", "2026-12-18", stdout=open("/dev/null", "w"))
        self.assertEqual(Vendor.objects.count(), 3)
        self.assertEqual(AvniVendorName.objects.get(avni_name="Navkar hardware").confirmed_by, admin)
        self.assertEqual((Material.objects.count(), VendorRate.objects.count()), (0, 0))
        self.assertEqual(str(Vendor.objects.get(old_vendor=old.navkar).city), "Navi Mumbai")


class VendorTabsTests(DashboardCase):
    def test_every_tab_of_a_vendor(self):
        self.client.force_login(self.accounts)
        url = reverse("invoices:vendor", args=[self.vendor.pk])
        expected = {"rates": "Rates in use today", "details": "On: new bills can be entered", "names": "Names in AVNI",
                    "bills": "No bill of", "history": "No change yet"}
        expected["names"] = "AVNI picks one of these"
        for tab, words in expected.items():
            self.assertContains(self.client.get(url, {"tab": tab}), words, msg_prefix=tab)
        self.assertContains(self.client.get(url, {"tab": "nonsense"}), "Rates in use today")
        self.client.post(url, {"action": "save", "name": self.vendor.name, "gst_mode": "added"})
        response = self.client.post(url, {"action": "save", "name": self.vendor.name, "gst_mode": "added", "is_active": "on"})
        self.assertRedirects(response, url + "?tab=details", fetch_redirect_response=False)

    def test_the_vendor_list_and_old_addresses(self):
        self.client.force_login(self.accounts)
        page = self.client.get(reverse("invoices:vendors"), {"city": self.city.id})
        self.assertContains(page, "+ Add vendor")
        self.assertContains(page, reverse("invoices:vendor", args=[self.vendor.pk]))
        self.assertRedirects(self.client.get(reverse("invoices:rates")), reverse("invoices:vendors"), fetch_redirect_response=False)
        self.assertContains(self.client.get(reverse("invoices:rates_vendor", args=[self.vendor.pk])), "Rates in use today")


class MaterialSwitchTests(DashboardCase):
    def test_switch_several_at_once_by_an_administrator_only(self):
        door = Material.objects.create(name="Door", phase="p3", unit="3", is_active=False)
        frame = Material.objects.create(name="Frame", phase="p3", unit="3", is_active=False)
        with self.assertRaises(bills.Refused):
            setup.switch_materials(self.accounts, [door.pk], True)
        self.client.force_login(self.admin)
        self.client.post(reverse("invoices:materials"), {"action": "switch_on", "material": [door.pk, frame.pk, "abc"]})
        self.assertEqual(Material.objects.filter(pk__in=[door.pk, frame.pk], is_active=True).count(), 2)
        self.assertEqual(SetupChange.objects.filter(kind="material", field="On", after="yes").count(), 2)
        self.client.post(reverse("invoices:materials"), {"action": "switch_off", "material": [door.pk]})
        self.assertFalse(Material.objects.get(pk=door.pk).is_active)
        page = self.client.get(reverse("invoices:materials"))
        self.assertContains(page, "data-check-all")
        self.assertContains(page, "Kits per city")


class MaterialsInUseTests(TestCase):
    def test_materials_of_bills_of_the_last_months_are_switched_on(self):
        from invoices import copying
        old = OldBills()
        admin = make_user("admin", superuser=True)
        copying.copy_all(admin, apply=True, today=DAY(2026, 12, 18))
        Material.objects.update(is_active=False)
        names = setup.materials_in_use(admin, DAY(2026, 12, 18), months=3)
        self.assertIn("Bricks", names)
        self.assertNotIn("Patra", names)
        self.assertTrue(Material.objects.get(old_material=old.bricks).is_active)
        self.assertFalse(Material.objects.get(old_material=old.patra).is_active)
        call_command("seed_invoices", "--materials-in-use", stdout=open("/dev/null", "w"))


class CountsNowTests(TestCase):
    def test_count_questions_are_linked_to_the_copied_materials(self):
        from invoices import copying
        old = OldBills()
        admin = make_user("admin", superuser=True)
        copying.copy_all(admin, apply=True, today=DAY(2026, 12, 18))
        Material.objects.update(is_active=False)
        made = dict(setup.counts_from_avni(admin, DAY(2026, 12, 18)))
        self.assertEqual(made["Number of bricks given"], "Bricks")
        bricks = Material.objects.get(old_material=old.bricks)
        self.assertEqual(AvniCount.objects.get(question="Number of bricks given").material, bricks)
        self.assertTrue(bricks.is_active)
        self.assertEqual(setup.counts_from_avni(admin, DAY(2026, 12, 18)), [])
        call_command("seed_invoices", "--counts-now", stdout=open("/dev/null", "w"))


class CountsLinkedByThemselvesTests(TestCase):
    def test_the_morning_copy_job_links_counts(self):
        from io import StringIO
        old = OldBills()
        make_user("admin", superuser=True)
        call_command("seed_notification_config", stdout=StringIO())
        call_command("run_job", "invoices_copy", "--trigger", "manual", stdout=StringIO(), stderr=StringIO())
        self.assertEqual(AvniCount.objects.get(question="Number of bricks given").material,
                         Material.objects.get(old_material=old.bricks))

    def test_a_material_added_on_the_page_is_linked(self):
        OldBills()
        admin = make_user("admin", superuser=True)
        made = setup.add_material(admin, {"name": "Bricks red", "unit": "3", "phase": "p1"})
        self.assertEqual(AvniCount.objects.get(question="Number of bricks given").material, made)

    def test_a_link_made_by_hand_is_kept(self):
        OldBills()
        admin = make_user("admin", superuser=True)
        mine = Material.objects.create(name="Brick special", phase="p1", unit="3")
        AvniCount.objects.create(question="Number of bricks given", material=mine)
        setup.counts_from_avni(admin, DAY(2026, 12, 18))
        self.assertEqual(AvniCount.objects.get(question="Number of bricks given").material, mine)


class NoQuantityTests(DashboardCase):
    def test_a_challan_without_quantities_waits_and_says_why(self):
        from invoices.models import KitItem
        from django.db import models
        models.QuerySet(KitItem).filter(material=self.pan).delete()
        group = compose.ready(self.city, self.navkar, TODAY)[0]
        self.assertEqual(group["state"], "waiting")
        self.assertIn("A14", group["waiting_codes"])
        self.assertIn("no kit for Case", group["waiting"][-1])
        self.client.force_login(self.accounts)
        data = self.client.get(reverse("invoices:ready_json"), {"vendor": self.navkar.pk, "city": self.city.id}).json()
        self.assertIn("a quantity (AVNI count or kit)", data["groups"][0]["waits_for"])
