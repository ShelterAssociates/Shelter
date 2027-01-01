"""Every dated table: old rows stay empty, every kind of write sets the date, and no report shows the columns."""

import json
from unittest.mock import patch

from django.apps import apps
from django.contrib import admin
from django.contrib.auth.models import User
from django.db import connection
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from component import views as component_views
from master.models import Rapid_Slum_Appraisal
from mastersheet.models import ActivityType
from mastersheet.views import _rim_additional_info_fields
from reports.services import rim_factsheet
from survey import versioning
from survey.tests.support import make_city, make_slum
from utils.dated import DATE_FIELDS, NOT_RECORDED, Dated, DatedAdminMixin, DatedQuerySet, Updated

DATED = [model for model in apps.get_models() if issubclass(model, Updated)]


class DatedTablesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser("dates", "dates@example.org", "pw")

    def old_row(self):
        number = ActivityType.objects.count() + 1
        row = ActivityType.objects.create(name="Old %d" % number, key=number, display_order=number)
        ActivityType.objects.filter(pk=row.pk).update(created_on=None, updated_on=None)
        return row

    def test_adding_the_columns_leaves_old_rows_empty(self):
        self.assertGreater(len(DATED), 50)
        for model in DATED:
            for name in DATE_FIELDS if issubclass(model, Dated) else ("updated_on",):
                with self.subTest(model.__name__, field=name):
                    self.assertIsNone(connection.schema_editor().effective_default(model._meta.get_field(name)))

    def test_no_table_has_a_manager_that_skips_the_date(self):
        for model in DATED:
            with self.subTest(model.__name__):
                self.assertIsInstance(model._default_manager.all(), DatedQuerySet)

    def test_a_new_row_has_both_dates(self):
        start = timezone.now()
        made = ActivityType.objects.create(name="One", key=1, display_order=1)
        ActivityType.objects.bulk_create([ActivityType(name="Two", key=2, display_order=2)])
        for row in ActivityType.objects.filter(name__in=("One", "Two")):
            self.assertGreater(row.created_on, start)
            self.assertGreater(row.updated_on, start)
        self.assertIsNotNone(made.updated_on)

    def test_every_kind_of_write_dates_an_old_row_and_invents_no_created_date(self):
        def save(row):
            ActivityType.objects.get(pk=row.pk).save()

        def save_one_field(row):
            ActivityType.objects.get(pk=row.pk).save(update_fields=["name"])

        def save_partly_loaded(row):
            ActivityType.objects.only("name").get(pk=row.pk).save()

        def update(row):
            ActivityType.objects.filter(pk=row.pk).update(name="Changed")

        def bulk_update(row):
            ActivityType.objects.bulk_update([ActivityType.objects.get(pk=row.pk)], ["name"])

        def update_or_create(row):
            ActivityType.objects.update_or_create(pk=row.pk, defaults={"name": "Changed"})

        for write in (save, save_one_field, save_partly_loaded, update, bulk_update, update_or_create):
            with self.subTest(write.__name__):
                row = self.old_row()
                start = timezone.now()
                write(row)
                row.refresh_from_db()
                self.assertGreater(row.updated_on, start)
                self.assertIsNone(row.created_on)

    def test_admin_lists_and_forms_open_with_the_dates(self):
        self.client.force_login(self.user)
        shown = [model for model in DATED if model in admin.site._registry]
        self.assertGreater(len(shown), 30)
        for model in shown:
            with self.subTest(model.__name__):
                self.assertIsInstance(admin.site._registry[model], DatedAdminMixin)
                name = "admin:%s_%s_" % (model._meta.app_label, model._meta.model_name)
                self.assertContains(self.client.get(reverse(name + "changelist")), "")
        row = self.old_row()
        for url in (reverse("admin:mastersheet_activitytype_changelist"),
                    reverse("admin:mastersheet_activitytype_change", args=[row.pk])):
            self.assertContains(self.client.get(url), NOT_RECORDED)

    def test_rim_reports_do_not_get_the_dates(self):
        slum = make_slum(make_city())
        Rapid_Slum_Appraisal.objects.create(slum_name=slum, approximate_population="1250")
        request = RequestFactory().get("/")
        request.user = self.user
        with patch.object(component_views, "get_kobo_RIM_report_detail", return_value={}):
            for view in (component_views.get_kobo_RIM_report_data, component_views.get_kobo_drainage_report_data):
                with self.subTest(view.__name__):
                    answer = json.loads(view(request, slum.shelter_slum_code).content)
                    self.assertEqual(answer["approximate_population"], "1250")
                    self.assertFalse(set(DATE_FIELDS) & set(answer))
        with patch.object(rim_factsheet, "get_rim_factsheet_detail", return_value={"a": 1}):
            answer = rim_factsheet.rim_factsheet_view(slum.id, pictures=False)
        self.assertIn("version_choices", answer)
        self.assertFalse(set(DATE_FIELDS) & set(answer))
        self.assertFalse(set(DATE_FIELDS) & set(versioning.rim_at(slum.id)[1]))
        self.assertFalse(set(DATE_FIELDS) & set(_rim_additional_info_fields(Rapid_Slum_Appraisal.objects.get())))
        versioning.start_new_version(slum.id)
        self.assertFalse(set(DATE_FIELDS) & set(versioning.rim_at(slum.id, 1)[1]))
