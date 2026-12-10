"""The "Download selected as Excel" action on admin list pages."""

from io import BytesIO

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from survey.models import SyncDuplicate
from survey.tests.support import make_city, make_slum


class AdminExportTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser("root", "root@example.com", "x"))
        slum = make_slum(make_city())
        city = slum.electoral_ward.administrative_ward.city
        self.dup = SyncDuplicate.objects.create(
            provider="avni", kind="household", key="1:5", slum=slum, city=city, household_number="=SUM(A1)",
            external_ids=["a", "b"], details={"head": "Asha"})

    def export(self, model_label, ids):
        response = self.client.post(reverse("admin:{}_changelist".format(model_label)), {
            "action": "export_selected_xlsx", "_selected_action": ids})
        self.assertEqual(response.status_code, 200)
        return load_workbook(BytesIO(response.content)).active

    def test_action_is_on_every_list_page(self):
        response = self.client.get(reverse("admin:auth_user_changelist"))
        self.assertContains(response, "Download selected as Excel")

    def test_duplicates_export_has_extra_columns_and_readable_values(self):
        rows = list(self.export("survey_syncduplicate", [self.dup.pk]).values)
        self.assertEqual(rows[0][0], "Kind")
        self.assertIn("External ids", rows[0])
        self.assertEqual(rows[1][0], "Same household number used twice")
        self.assertIn('["a", "b"]', rows[1])

    def test_formula_text_stays_text(self):
        sheet = self.export("survey_syncduplicate", [self.dup.pk])
        cells = [c for c in sheet[2] if c.value == "=SUM(A1)"]
        self.assertEqual(len(cells), 1)
        self.assertEqual(cells[0].data_type, "s")

    def test_list_display_columns_used_when_no_export_fields(self):
        rows = list(self.export("auth_user", [User.objects.get(username="root").pk]).values)
        self.assertEqual(rows[0][0], "Username")
        self.assertEqual(rows[1][0], "root")

    def test_select_across_pages_exports_every_filtered_row(self):
        city = self.dup.city
        for number in range(130):
            SyncDuplicate.objects.create(provider="avni", kind="household", key="k{}".format(number), city=city)
        response = self.client.post(reverse("admin:survey_syncduplicate_changelist") + "?city__id__exact={}".format(city.pk), {
            "action": "export_selected_xlsx", "select_across": "1", "index": "0", "_selected_action": [self.dup.pk]})
        rows = list(load_workbook(BytesIO(response.content)).active.values)
        self.assertEqual(len(rows), 1 + 131)

    def test_download_all_button_exports_every_filtered_row_without_ticking(self):
        city = self.dup.city
        for number in range(130):
            SyncDuplicate.objects.create(provider="avni", kind="household", key="k{}".format(number), city=city)
        url = reverse("admin:survey_syncduplicate_changelist") + "?city__id__exact={}".format(city.pk)
        page = self.client.get(url)
        self.assertContains(page, "Download all 131 as Excel")
        self.assertContains(page, 'action="?city__id__exact={}"'.format(city.pk))
        response = self.client.post(url, {"action": "export_selected_xlsx", "select_across": "1",
                                          "index": "0", "_selected_action": "all"})
        rows = list(load_workbook(BytesIO(response.content)).active.values)
        self.assertEqual(len(rows), 1 + 131)

    def test_download_all_button_follows_the_filter(self):
        other = make_city("Pune")
        SyncDuplicate.objects.create(provider="avni", kind="household", key="elsewhere", city=other)
        page = self.client.get(reverse("admin:survey_syncduplicate_changelist") + "?city__id__exact={}".format(other.pk))
        self.assertContains(page, "Download all 1 as Excel")
