"""Map records carry their created and last-updated dates; rows older than the dates say "Not recorded"."""

from django.contrib import admin
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from component import boundaries
from component.models import Component, Metadata, Section
from component.tests.test_boundary_upload import NEW, UPLOAD_URL, BoundaryCase, kml, placemark
from master.models import AdministrativeWard, City, ElectoralWard, Slum
from utils.dated import NOT_RECORDED

MODELS = (City, AdministrativeWard, ElectoralWard, Slum, Section, Metadata, Component)


class DatedModelTests(BoundaryCase):
    def make_old(self, model):
        model.objects.update(updated_on=None, **({} if model is City else {"created_on": None}))

    def test_a_new_row_has_both_dates_and_a_save_moves_only_the_second(self):
        for model in MODELS:
            with self.subTest(model.__name__):
                row = model.objects.first()
                created, updated = row.created_on, row.updated_on
                self.assertIsNotNone(created)
                row.save()
                row.refresh_from_db()
                self.assertEqual(row.created_on, created)
                self.assertGreater(row.updated_on, updated)

    def test_adding_the_columns_leaves_old_rows_empty(self):
        for model in MODELS:
            for name in ("updated_on",) if model is City else ("created_on", "updated_on"):
                with self.subTest(model.__name__, field=name):
                    self.assertIsNone(connection.schema_editor().effective_default(model._meta.get_field(name)))

    def test_an_old_row_gets_no_invented_created_date(self):
        self.make_old(Slum)
        slum = Slum.objects.get(id=self.slum.id)
        slum.save()
        slum.refresh_from_db()
        self.assertIsNone(slum.created_on)
        self.assertIsNotNone(slum.updated_on)

    def test_both_uploads_set_the_dates(self):
        start = timezone.now()
        self.make_old(Slum)
        self.client.post(UPLOAD_URL, {
            "level": "Slum", "City": self.city.id, "slum_name": self.slum.id, "update_both": "on",
            "kml_file": kml(placemark("Slum A", NEW))}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertGreater(Slum.objects.get(id=self.slum.id).updated_on, start)
        self.assertGreater(boundaries.layer_of(self.slum).get().created_on, start)
        self.make_old(Slum)
        self.client.post(reverse("admin:slum-kml-upload", args=[self.city.pk]), {
            "file": kml(placemark("Slum A", NEW)), "chk_delete": "false", "update_both": "true"})
        self.assertGreater(Slum.objects.get(id=self.slum.id).updated_on, start)

    def test_admin_lists_and_forms_show_them(self):
        for model in MODELS:
            self.make_old(model)
            name = "admin:%s_%s_" % (model._meta.app_label, model._meta.model_name)
            with self.subTest(model.__name__):
                self.assertIn("last_updated", admin.site._registry[model].get_list_display(None))
                self.assertContains(self.client.get(reverse(name + "changelist")), NOT_RECORDED)
                page = self.client.get(reverse(name + "change", args=[model.objects.first().pk]))
                self.assertContains(page, NOT_RECORDED)
