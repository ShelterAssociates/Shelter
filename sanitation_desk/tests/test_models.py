"""The change log cannot be rewritten: rows are added, and only the pipeline's status fields move."""

from django.contrib import admin
from django.contrib.auth.models import User
from django.test import RequestFactory, TestCase

from sanitation_desk.models import AppendOnlyError, ChangeSet, FieldChange, HouseholdNote, RecordChange


def make_change(user=None):
    user = user or User.objects.create(username="data")
    change_set = ChangeSet.objects.create(user=user, source="challan", token="t-1")
    record = RecordChange.objects.create(change_set=change_set, kind="subject", record_uuid="ch-1", label="Challan 0366")
    field = FieldChange.objects.create(record_change=record, concept_name="Material phase", old_value="Phase 1",
                                       new_value="Phase 2", action="set")
    return change_set, record, field


class AppendOnlyTests(TestCase):
    def test_a_saved_reason_cannot_be_rewritten_by_a_plain_save(self):
        change_set, _, _ = make_change()
        change_set.user = User.objects.create(username="other")
        with self.assertRaises(AppendOnlyError):
            change_set.save()

    def test_the_pipeline_may_move_the_status_fields(self):
        change_set, record, _ = make_change()
        change_set.status = "done"
        change_set.save(update_fields=["status"])
        record.status = "verified"
        record.save(update_fields=["status", "after"])
        self.assertEqual(ChangeSet.objects.get(pk=change_set.pk).status, "done")

    def test_a_field_outside_the_allowed_list_is_refused_even_with_update_fields(self):
        _, record, field = make_change()
        with self.assertRaises(AppendOnlyError):
            record.save(update_fields=["record_uuid"])
        with self.assertRaises(AppendOnlyError):
            field.save(update_fields=["new_value"])

    def test_nothing_in_the_log_can_be_deleted(self):
        for row in make_change():
            with self.assertRaises(AppendOnlyError):
                row.delete()

    def test_a_note_keeps_its_text_but_can_be_closed(self):
        user = User.objects.create(username="data")
        note = HouseholdNote.objects.create(household_uuid="hh-1", household_number="0578", author=user, text="Check the photo")
        note.status = "done"
        note.save(update_fields=["status", "closed_by", "closed_on"])
        note.text = "changed"
        with self.assertRaises(AppendOnlyError):
            note.save()


class AdminTests(TestCase):
    def test_the_log_is_read_only_in_admin(self):
        request = RequestFactory().get("/")
        request.user = User.objects.create(username="root", is_superuser=True, is_staff=True)
        for model in (ChangeSet, RecordChange, FieldChange):
            model_admin = admin.site._registry[model]
            self.assertFalse(model_admin.has_add_permission(request))
            self.assertFalse(model_admin.has_change_permission(request))
            self.assertFalse(model_admin.has_delete_permission(request))
