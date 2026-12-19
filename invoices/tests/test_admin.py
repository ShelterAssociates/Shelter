from django.apps import apps
from django.contrib import admin
from django.test import RequestFactory
from django.urls import reverse

from invoices.models import AvniCount, AvniVendorName, CitySetting, CitySettingChange, Invoice, Vendor, VendorRate
from invoices.tests.support import DAY, Case, add_rate


def change_url(obj):
    return reverse("admin:invoices_{}_change".format(obj._meta.model_name), args=[obj.pk])


def add_url(model):
    return reverse("admin:invoices_{}_add".format(model._meta.model_name))


class AdminTests(Case):
    def setUp(self):
        super().setUp()
        self.accounts.is_staff = True
        self.accounts.save()

    def request(self, user):
        request = RequestFactory().get("/")
        request.user = user
        return request

    def test_nothing_can_be_deleted(self):
        registered = [model for model in apps.get_app_config("invoices").get_models() if model in admin.site._registry]
        self.assertGreaterEqual(len(registered), 14)
        for model in registered:
            self.assertFalse(admin.site._registry[model].has_delete_permission(self.request(self.admin)), model)

    def test_history_and_rate_cards_are_read_only(self):
        for model in (VendorRate, Invoice, CitySettingChange):
            model_admin = admin.site._registry[model]
            self.assertFalse(model_admin.has_add_permission(self.request(self.admin)), model)
            self.assertFalse(model_admin.has_change_permission(self.request(self.admin)), model)

    def test_rate_card_page_opens(self):
        row = add_rate(self.vendor, self.bricks, "8.50", "5", DAY(2026, 12, 1), self.admin)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(change_url(row)).status_code, 200)

    def test_mapping_change_is_superuser_only_and_sets_confirmation(self):
        name = AvniVendorName.objects.create(avni_name="Navkar hardware")
        self.client.force_login(self.accounts)
        response = self.client.post(change_url(name), {"avni_name": "Navkar hardware", "vendor": self.vendor.pk})
        self.assertEqual(response.status_code, 403)
        self.client.force_login(self.admin)
        self.client.post(change_url(name), {"avni_name": "Navkar hardware", "vendor": self.vendor.pk})
        name.refresh_from_db()
        self.assertTrue(name.is_mapped)
        self.assertEqual(name.confirmed_by, self.admin)

    def test_clearing_a_mapping_clears_its_confirmation(self):
        name = AvniVendorName.objects.create(avni_name="Navkar hardware")
        self.client.force_login(self.admin)
        self.client.post(change_url(name), {"avni_name": "Navkar hardware", "vendor": self.vendor.pk})
        self.client.post(change_url(name), {"avni_name": "Navkar hardware", "vendor": ""})
        name.refresh_from_db()
        self.assertEqual((name.vendor, name.confirmed_by, name.confirmed_on), (None, None, None))

    def test_count_mapping_is_superuser_only(self):
        count = AvniCount.objects.create(question="Number of bricks given", material=self.bricks)
        self.assertFalse(admin.site._registry[AvniCount].has_change_permission(self.request(self.accounts), count))
        self.assertTrue(admin.site._registry[AvniCount].has_change_permission(self.request(self.admin), count))

    def test_city_stage_change_is_logged(self):
        setting = CitySetting.objects.create(city=self.city)
        self.client.force_login(self.admin)
        self.client.post(change_url(setting), {"city": self.city.pk, "stage": 1, "challan_from": "2026-12-01"})
        self.assertEqual(list(CitySettingChange.objects.values_list("field", "before", "after", "user")),
                         [("stage", "", "1", self.admin.pk)])
        setting.refresh_from_db()
        self.assertEqual(setting.updated_by, self.admin)

    def test_city_setting_is_superuser_only(self):
        setting = CitySetting.objects.create(city=self.city)
        self.assertFalse(admin.site._registry[CitySetting].has_change_permission(self.request(self.accounts), setting))

    def test_vendor_form_refuses_bad_gstin_and_markup(self):
        self.client.force_login(self.admin)
        post = {"name": "New vendor", "city": self.city.pk, "gst_mode": "added", "is_active": "on",
                "phone": "", "email": "", "created_on_0": "2026-12-18", "created_on_1": "10:00:00"}
        self.assertContains(self.client.post(add_url(Vendor), dict(post, gstin="NA")), "This does not look like a GST number")
        response = self.client.post(add_url(Vendor), dict(post, gstin="", name="<b>x</b>"))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Vendor.objects.filter(name="<b>x</b>").exists())
        self.client.post(add_url(Vendor), dict(post, gstin="27AGQPD9105P1ZT"))
        self.assertTrue(Vendor.objects.filter(name="New vendor", gstin="27AGQPD9105P1ZT").exists())
