import datetime
from decimal import Decimal as D

from django.urls import reverse

from invoices import bills, compose, desk, rates, setup
from invoices.models import RateVersion, SetupChange, VendorRate
from invoices.tests.support import DAY, add_rate, make_user
from invoices.tests.test_dashboard import TODAY, DashboardCase
from verification.models import AppendOnlyError


class LockCase(DashboardCase):
    def row(self, material=None):
        return VendorRate.objects.filter(vendor=self.vendor, material=material or self.cement).order_by("valid_from", "id").last()

    def edit(self, rate_row, **values):
        data = {"row": rate_row.pk, "rate": str(rate_row.rate), "gst_percent": str(rate_row.gst_percent),
                "valid_from": rate_row.valid_from.isoformat()}
        return rates.edit_rate(self.accounts, self.vendor, dict(data, **values))

    def lock(self):
        return rates.lock_card(self.accounts, self.vendor, rates.open_stamp(self.vendor))

    def item(self, material=None):
        return next(entry for entry in rates.versions(self.vendor, TODAY) if entry["material"] == (material or self.cement))


class OpenRateTests(LockCase):
    def test_existing_rates_are_open_and_used(self):
        self.assertFalse(VendorRate.objects.filter(version__isnull=False).exists())
        self.assertIsNone(self.item()["current"]["number"])
        self.assertEqual(compose.rate_card(self.vendor, TODAY)[self.cement].rate, D("340"))

    def test_the_start_day_can_be_moved_to_an_older_day(self):
        older = DAY(2026, 10, 15)
        row = self.row()
        self.assertNotIn(self.cement, compose.rate_card(self.vendor, older))
        self.edit(row, valid_from="2026-10-15", rate="345.50")
        self.assertEqual(VendorRate.objects.filter(vendor=self.vendor, material=self.cement).count(), 1)
        self.assertEqual(compose.rate_card(self.vendor, older)[self.cement].rate, D("345.50"))
        change = SetupChange.objects.get(kind="rate", object_id=self.vendor.pk)
        self.assertIn("340.00", change.before)
        self.assertIn("15-Oct-2026", change.after)

    def test_edit_refusals(self):
        row = self.row()
        add_rate(self.vendor, self.cement, "350", "18", DAY(2026, 12, 20), self.admin)
        for values in ({"valid_from": "2026-12-20"}, {"valid_from": "soon"}, {"rate": "0"}, {"gst_percent": "17"}, {"row": "x"},
                       {"row": VendorRate.objects.filter(vendor=self.navkar).first().pk}):
            with self.assertRaises(bills.Refused):
                self.edit(row, **values)
        with self.assertRaises(bills.Refused) as refused:
            rates.edit_rate(make_user("pune", "Account"), self.vendor, {"row": row.pk})
        self.assertEqual(refused.exception.status, 403)
        self.assertEqual(VendorRate.objects.get(pk=row.pk).rate, D("340"))

    def test_same_material_and_day_replaces_the_open_rate(self):
        row = self.row()
        rates.add_rate(self.accounts, self.vendor, {"material": self.cement.pk, "rate": "360", "gst_percent": "18",
                                                    "valid_from": row.valid_from.isoformat()})
        self.assertEqual([item.rate for item in VendorRate.objects.filter(vendor=self.vendor, material=self.cement)], [D("360")])

    def test_remove(self):
        first = self.row()
        again = setup.reuse_rate(self.accounts, self.vendor, {"row": first.pk, "valid_from": "2026-12-10"})
        rates.remove_rate(self.accounts, self.vendor, {"row": first.pk})
        self.assertEqual(self.row().pk, again.pk)
        rates.remove_rate(self.accounts, self.vendor, {"row": again.pk})
        self.assertNotIn(self.cement, compose.rate_card(self.vendor, TODAY))

    def test_an_open_stop_can_be_undone(self):
        setup.stop_rate(self.accounts, self.vendor, self.cement, {"valid_from": datetime.date.today().isoformat()})
        self.assertNotIn(self.cement, compose.rate_card(self.vendor, datetime.date.today()))
        rates.remove_rate(self.accounts, self.vendor, {"row": self.row().pk})
        self.assertIn(self.cement, compose.rate_card(self.vendor, datetime.date.today()))

    def test_a_start_again_on_the_day_of_an_open_stop(self):
        first, today = self.row(), datetime.date.today().isoformat()
        setup.stop_rate(self.accounts, self.vendor, self.cement, {"valid_from": today})
        setup.reuse_rate(self.accounts, self.vendor, {"row": first.pk, "valid_from": today})
        self.assertIn(self.cement, compose.rate_card(self.vendor, datetime.date.today()))

    def test_use_again_from_its_own_day_is_refused(self):
        row = self.row()
        with self.assertRaises(bills.Refused):
            setup.reuse_rate(self.accounts, self.vendor, {"row": row.pk, "valid_from": row.valid_from.isoformat()})

    def test_the_vendor_cards_follow_an_edit_and_a_removal(self):
        stamps = [desk.stamp(self.city, TODAY)]
        self.edit(self.row(), rate="341")
        stamps.append(desk.stamp(self.city, TODAY))
        rates.remove_rate(self.accounts, self.vendor, {"row": self.row(self.bricks).pk})
        stamps.append(desk.stamp(self.city, TODAY))
        self.assertEqual(len(set(stamps)), 3)

    def test_a_long_material_name_can_be_changed(self):
        self.cement.name = "Cement " * 15
        self.cement.save()
        self.edit(self.row(), rate="341")
        self.assertEqual(self.row().rate, D("341"))


class LockTests(LockCase):
    def test_lock_makes_one_version_of_the_whole_card(self):
        card = compose.rate_card(self.vendor, TODAY)
        version = self.lock()
        self.assertEqual((version.number, version.locked_by), (1, self.accounts))
        self.assertEqual(set(VendorRate.objects.filter(vendor=self.vendor).values_list("version__number", flat=True)), {1})
        self.assertFalse(VendorRate.objects.filter(vendor=self.navkar, version__isnull=False).exists())
        self.assertEqual({row.pk for row in compose.rate_card(self.vendor, TODAY).values()}, {row.pk for row in card.values()})
        self.assertEqual(self.item()["current"]["number"], 1)

    def test_locked_rates_stay(self):
        self.lock()
        row = self.row()
        with self.assertRaises(bills.Refused):
            self.edit(row, rate="1")
        with self.assertRaises(bills.Refused):
            rates.remove_rate(self.accounts, self.vendor, {"row": row.pk})
        for change in (row.save, row.delete, VendorRate.objects.filter(pk=row.pk).delete,
                       lambda: VendorRate.objects.filter(pk=row.pk).update(rate=1)):
            with self.assertRaises(AppendOnlyError):
                change()
        row.version = None
        with self.assertRaises(AppendOnlyError):
            row.save()

    def test_the_next_change_is_version_2(self):
        self.lock()
        first = self.row()
        rates.add_rate(self.accounts, self.vendor, {"material": self.cement.pk, "rate": "360", "gst_percent": "18",
                                                    "valid_from": first.valid_from.isoformat()})
        self.assertEqual(VendorRate.objects.get(pk=first.pk).rate, D("340"))
        self.assertEqual(compose.rate_card(self.vendor, TODAY)[self.cement].rate, D("360"))
        self.assertEqual(self.lock().number, 2)
        second, one = rates.card_versions(self.vendor)
        self.assertEqual((second["version"].number, second["added"], len(second["rows"])), (2, 1, 3))
        self.assertEqual({row["row"].rate for row in second["rows"] if row["row"].material == self.cement}, {D("360")})
        self.assertEqual({row["row"].rate for row in one["rows"] if row["row"].material == self.cement}, {D("340")})

    def test_lock_refusals(self):
        seen = rates.open_stamp(self.vendor)
        self.edit(self.row(), rate="341")
        with self.assertRaises(bills.Refused) as refused:
            rates.lock_card(self.accounts, self.vendor, seen)
        self.assertEqual(refused.exception.status, 409)
        with self.assertRaises(bills.Refused):
            rates.lock_card(make_user("pune", "Account"), self.vendor, rates.open_stamp(self.vendor))
        self.lock()
        with self.assertRaises(bills.Refused):
            self.lock()
        self.assertEqual(RateVersion.objects.count(), 1)


class PageTests(LockCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.accounts)
        self.url = reverse("invoices:rates_vendor", args=[self.vendor.pk])

    def post(self, **values):
        return self.client.post(self.url, values, follow=True)

    def test_edit_then_lock(self):
        page = self.client.get(self.url)
        self.assertContains(page, "3 rates not locked yet")
        self.assertContains(page, "Lock as Version 1")
        row = self.row()
        page = self.post(action="edit", row=row.pk, rate="342", gst_percent="18", valid_from="2026-10-01")
        self.assertContains(page, "Rate corrected.")
        self.assertContains(page, "₹342.00")
        page = self.post(action="lock", seen=rates.open_stamp(self.vendor))
        self.assertContains(page, "Locked as Version 1.")
        self.assertContains(page, "All rates are locked")
        self.assertNotContains(page, 'name="action" value="edit"')
        self.assertNotContains(page, 'name="action" value="lock"')

    def test_an_older_rate_says_until_when_it_counts(self):
        start = self.row().valid_from
        page = self.post(action="change", material=self.cement.pk, rate="300", gst_percent="18", valid_from="2026-09-01")
        self.assertContains(page, "It counts for bills dated 01-Sep-2026 to {:%d-%b-%Y}".format(start - datetime.timedelta(days=1)))

    def test_remove_from_the_page_and_other_city(self):
        self.assertContains(self.post(action="remove", row=self.row().pk), "Rate removed.")
        self.client.force_login(make_user("pune", "Account"))
        self.assertEqual(self.client.post(self.url, {"action": "lock", "seen": rates.open_stamp(self.vendor)}).status_code, 403)
        self.assertFalse(RateVersion.objects.exists())
