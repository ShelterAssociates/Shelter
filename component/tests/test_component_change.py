"""KML deletes and metric changes are recorded for the 9 AM email instead of being emailed at once."""

from unittest import mock

from django.contrib.auth.models import Permission, User
from django.contrib.contenttypes.models import ContentType
from django.core import mail
from django.test import TestCase, override_settings

from avni.tests.support import SQUARE, make_city, make_slum
from component import changes as component_changes
from component.models import Component, ComponentChange, ComponentMetric, Metadata, Section


@override_settings(DEBUG=False)
class ComponentChangeTests(TestCase):
    def setUp(self):
        self.city = make_city("Pune")
        self.slum = make_slum(self.city, name="Ganesh Nagar")
        section = Section.objects.create(name="Infrastructure", order=1)
        self.metadata = Metadata.objects.create(
            name="Drainage", section=section, level="S", type="C", visible=True, order=1, code="drainage",
            display_type="M", blob={},
        )
        Component.objects.create(metadata=self.metadata, housenumber="1", shape=SQUARE, object_id=self.slum.id)
        Component.objects.create(metadata=self.metadata, housenumber="2", shape=SQUARE, object_id=self.slum.id)
        self.user = User.objects.create_user("gis", password="x", is_staff=True)
        perm, _ = Permission.objects.get_or_create(
            codename="can_upload_KML", content_type=ContentType.objects.get_for_model(Component),
            defaults={"name": "Can upload KML"},
        )
        self.user.user_permissions.add(perm)
        self.client.force_login(self.user)

    def delete(self, reason="Redrawn by survey team"):
        return self.client.post("/component/delete_component/", {
            "object_id": self.slum.id, "comp_name": "Drainage", "reason": reason,
        })

    def set_metric(self, value, reason="Measured on site"):
        return self.client.post("/component/set_component_metric/", {
            "object_id": self.slum.id, "comp_name": "Drainage", "value": value, "unit": "m", "reason": reason,
        })

    def test_delete_is_recorded_and_sends_no_email(self):
        response = self.delete()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Component.objects.filter(metadata=self.metadata).exists())
        change = ComponentChange.objects.get()
        self.assertEqual(change.kind, ComponentChange.DELETE)
        self.assertEqual(change.component_name, "Drainage")
        self.assertEqual(change.reason, "Redrawn by survey team")
        self.assertEqual(change.details["deleted_count"], 2)
        self.assertEqual(change.slum, self.slum)
        self.assertEqual(change.city, self.city)
        self.assertEqual(change.place["slum"], "Ganesh Nagar")
        self.assertEqual(change.place["city"], "Pune")
        self.assertEqual(change.changed_by, self.user)
        self.assertEqual(mail.outbox, [])

    def test_delete_is_not_done_when_the_record_cannot_be_saved(self):
        with mock.patch.object(component_changes, "record", side_effect=RuntimeError("db down")):
            response = self.delete()
        self.assertEqual(response.status_code, 500)
        self.assertEqual(Component.objects.filter(metadata=self.metadata).count(), 2)
        self.assertFalse(ComponentChange.objects.exists())

    def test_delete_still_needs_a_reason(self):
        self.assertEqual(self.delete(reason="").status_code, 400)
        self.assertFalse(ComponentChange.objects.exists())

    def test_metric_change_records_old_and_new_values(self):
        self.assertEqual(self.set_metric("120").status_code, 200)
        self.assertEqual(self.set_metric("150").status_code, 200)
        first, second = ComponentChange.objects.order_by("pk")
        self.assertEqual(first.kind, ComponentChange.METRIC)
        self.assertIsNone(first.details["old_value"])
        self.assertEqual(second.details["old_value"], "120.00")
        self.assertEqual(second.details["value"], "150.0")
        self.assertEqual(ComponentMetric.objects.get().value, 150)
        self.assertEqual(mail.outbox, [])

    def test_metric_is_not_saved_when_the_record_cannot_be_saved(self):
        with mock.patch.object(component_changes, "record", side_effect=RuntimeError("db down")):
            response = self.set_metric("120")
        self.assertEqual(response.status_code, 500)
        self.assertFalse(ComponentMetric.objects.exists())
