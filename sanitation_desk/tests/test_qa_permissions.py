"""Who can open which slum, who can save, CSRF on every POST."""

import json

from django.contrib.auth.models import User
from django.test import Client, override_settings

from sanitation_desk.models import ChangeSet, HouseholdNote, RecordChange
from sanitation_desk.tests.test_views import AJAX, ViewCase


def slum_gets(case, slum_id):
    return [
        case.url("slum", slum_id), case.url("challans_json", slum_id), case.url("challan_json", slum_id, "ch-1"),
        case.url("candidates_json", slum_id, "ch-1"), case.url("households_json", slum_id),
        case.url("entry_json", slum_id, "tracking", "trk-1"), case.url("changes_json", slum_id),
        case.url("notes_json", slum_id),
    ]


def slum_posts(case, slum_id):
    return [
        (case.url("resolve_json", slum_id), {"text": "0578"}),
        (case.url("sync", slum_id), {"step": "challans"}),
        (case.url("latest", slum_id, "challan", "ch-1"), {}),
        (case.url("preview", slum_id), {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}),
        (case.url("note_add", slum_id), {"text": "a note", "household_uuid": "hh-1"}),
    ]


class PermissionMatrixTests(ViewCase):
    def setUp(self):
        super().setUp()
        self.pune_reader = self.user("pune_reader", "Data readers", "ulb:Pune")
        self.pune_editor = self.user("pune_editor", "Sanitation desk editors", "ulb:Pune")
        self.write_group_only = self.user("console_writer", "Data team", "ulb:Thane")
        self.outsider = self.user("outsider", "ulb:Thane")
        self.admin = User.objects.create_superuser("admin", "a@example.test", "pw")
        # a saved change and a note in Thane, to probe the global endpoints
        self.change = ChangeSet.objects.create(user=self.writer, slum=self.slum, source="challan", token="t-1",
                                               status="done", token_spent=True)
        self.record = RecordChange.objects.create(change_set=self.change, kind="subject", record_uuid="ch-1",
                                                  label="Challan 0366", status="verified", slum=self.slum)
        self.note = HouseholdNote.objects.create(slum=self.slum, household_uuid="hh-1", text="Thane note", author=self.writer)

    def post_json(self, url, body, client=None):
        return (client or self.client).post(url, json.dumps(body), content_type="application/json", **AJAX)

    def test_anonymous_gets_login_on_every_endpoint_and_avni_is_not_asked(self):
        for url in slum_gets(self, self.slum.id) + [self.url("home"), self.url("changes"), self.url("rules"),
                                                    self.url("change_detail", self.change.pk)]:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertIn("/accounts/login/", response["Location"])
        for url, body in slum_posts(self, self.slum.id) + [
                (self.url("confirm"), {"token": "t-1"}), (self.url("note_done", self.note.pk), {}),
                (self.url("recheck", self.record.pk), {}), (self.url("revert", self.record.pk), {})]:
            self.assertEqual(self.post_json(url, body).status_code, 302, url)
        self.assertEqual(self.api.calls, [])
        self.assertEqual(HouseholdNote.objects.count(), 1)

    def test_a_user_without_desk_access_is_refused_everywhere(self):
        self.login(self.outsider)
        for url in slum_gets(self, self.slum.id) + [self.url("home"), self.url("changes"), self.url("rules"),
                                                    self.url("change_detail", self.change.pk)]:
            self.assertEqual(self.client.get(url, **AJAX).status_code, 403, url)
        for url, body in slum_posts(self, self.slum.id) + [
                (self.url("confirm"), {"token": "t-1"}), (self.url("note_done", self.note.pk), {}),
                (self.url("recheck", self.record.pk), {}), (self.url("revert", self.record.pk), {})]:
            self.assertEqual(self.post_json(url, body).status_code, 403, url)
        self.assertEqual(self.api.calls, [])
        self.assertEqual(HouseholdNote.objects.get().status, "open")

    def test_a_reader_of_another_city_cannot_open_or_touch_this_slum(self):
        self.login(self.pune_reader)
        for url in slum_gets(self, self.slum.id) + [self.url("change_detail", self.change.pk)]:
            self.assertEqual(self.client.get(url, **AJAX).status_code, 403, url)
        for url, body in slum_posts(self, self.slum.id)[:3] + [(self.url("note_add", self.slum.id), {"text": "x", "household_uuid": "hh-1"}),
                                                              (self.url("note_done", self.note.pk), {})]:
            self.assertEqual(self.post_json(url, body).status_code, 403, url)
        self.assertEqual(self.api.calls, [], "permission must be checked before any AVNI read")
        self.assertEqual(HouseholdNote.objects.get().status, "open")
        # the change log, the home page and the CSV hide Thane
        self.assertNotContains(self.client.get(self.url("changes")), "Lokmanya Nagar")
        csv_body = self.client.get(self.url("changes"), {"format": "csv"}).content.decode()
        self.assertNotIn("Challan 0366", csv_body)
        self.assertNotContains(self.client.get(self.url("home")), "Thane note")
        # filtering the log by the Thane slum id gives nothing either
        self.assertNotContains(self.client.get(self.url("changes"), {"slum": self.slum.id}), "Challan 0366")

    def test_an_editor_of_another_city_cannot_save_undo_or_recheck_here(self):
        self.login(self.pune_editor)
        self.assertEqual(self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id).status_code, 403)
        self.assertEqual(self.post("revert", {}, self.record.pk).status_code, 403)
        self.assertEqual(self.post("recheck", {}, self.record.pk).status_code, 403)
        self.assertEqual(self.api.calls, [])

    def test_an_editor_of_another_city_cannot_confirm_a_thane_draft(self):
        draft = ChangeSet.objects.create(user=self.pune_editor, slum=self.slum, source="challan", token="t-draft")
        self.login(self.pune_editor)
        response = self.post("confirm", {"token": "t-draft", "category": "other", "reason": "a reason long enough"})
        self.assertEqual(response.status_code, 400)
        draft.refresh_from_db()
        self.assertFalse(draft.token_spent)

    def test_the_console_write_group_alone_cannot_save(self):
        self.login(self.write_group_only)
        self.assertEqual(self.client.get(self.url("slum", self.slum.id)).status_code, 200)
        self.assertEqual(self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id).status_code, 403)
        self.assertEqual(self.post("revert", {}, self.record.pk).status_code, 403)

    def test_a_reader_reads_but_cannot_undo_or_recheck(self):
        self.login(self.reader)
        self.assertEqual(self.post("revert", {}, self.record.pk).status_code, 403)
        self.assertEqual(self.post("recheck", {}, self.record.pk).status_code, 403)

    def test_the_editor_and_the_administrator_can_preview(self):
        for who in (self.writer, self.admin):
            self.login(who)
            response = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id)
            self.assertEqual(response.status_code, 200, who.username)
            self.assertTrue(response.json()["token"])

    def test_the_administrator_opens_every_city(self):
        self.login(self.admin)
        self.assertEqual(self.client.get(self.url("slum", self.other_slum.id)).status_code, 200)
        self.assertEqual(self.client.get(self.url("challans_json", self.other_slum.id), **AJAX).status_code, 200)

    def test_post_endpoints_refuse_get(self):
        self.login(self.writer)
        for url, body in slum_posts(self, self.slum.id) + [(self.url("confirm"), {})]:
            self.assertEqual(self.client.get(url).status_code, 405, url)

    def test_every_post_needs_the_csrf_token(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.writer)
        for url, body in slum_posts(self, self.slum.id) + [
                (self.url("confirm"), {"token": "t-1"}), (self.url("note_done", self.note.pk), {}),
                (self.url("recheck", self.record.pk), {}), (self.url("revert", self.record.pk), {})]:
            self.assertEqual(self.post_json(url, body, client=strict).status_code, 403, url)
        self.assertEqual(self.api.calls, [])
        self.assertEqual(HouseholdNote.objects.get().status, "open")
        self.assertEqual(HouseholdNote.objects.count(), 1)


@override_settings(AVNI_SYNC_GROUPS=["Data readers"], AVNI_WRITE_GROUPS=["Data team"])
class RecordsJsonAccessTests(ViewCase):
    """The desk's verification column: records_json answers 401 / 403 and the column hides itself."""

    def test_anonymous_gets_401_json(self):
        from django.urls import reverse
        response = self.client.get(reverse("verification:records_json"), {"uuids": "ch-1"})
        self.assertEqual(response.status_code, 401)
        self.assertIn("error", response.json())

    def test_a_desk_reader_without_mastersheet_access_gets_403(self):
        from django.urls import reverse
        self.login(self.reader)
        response = self.client.get(reverse("verification:records_json"), {"uuids": "ch-1"})
        self.assertEqual(response.status_code, 403)
