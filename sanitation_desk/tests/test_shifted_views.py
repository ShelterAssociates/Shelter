"""The page "Shifted houses": who sees and presses what, and what a change means for the data team's checking."""

import json
from unittest import mock

from django.contrib.auth.models import Group, User
from django.db import ProgrammingError
from django.test import Client, override_settings
from django.urls import reverse

from avni.client import reset_client, use_client
from avni.tests.support import located, make_city, make_slum
from sanitation_desk.models import ChangeSet, ShiftedChallan
from sanitation_desk.services import shifted_challans
from sanitation_desk.tests.test_shifted_challans import GIVER, NEIGHBOUR, RECEIVER, ShiftCase
from sanitation_desk.tests.test_views import AJAX


@override_settings(AVNI_SYNC_GROUPS=["Data readers"], AVNI_WRITE_GROUPS=["Data team"])
class ShiftedPageTests(ShiftCase):
    def setUp(self):
        super().setUp()
        use_client(self.api)
        self.addCleanup(reset_client)
        self.writer = self.member("writer", "Sanitation desk editors", "Data team", "ulb:Thane")
        self.reader = self.member("reader", "Data readers", "ulb:Thane")
        self.elsewhere = self.member("elsewhere", "Sanitation desk editors", "Data team", "ulb:Pune")
        make_slum(make_city("Pune"), name="Elsewhere", code="EL1")
        self.sync()
        shifted_challans.refresh()
        self.stamp = ShiftedChallan.objects.get().stamp

    def member(self, name, *groups):
        user = User.objects.create_user(name, password="pw")
        for group in groups:
            user.groups.add(Group.objects.get_or_create(name=group)[0])
        return user

    def url(self, name):
        return reverse("sanitation_desk:" + name)

    def rows(self):
        return self.client.get(self.url("shifted_rows"), **AJAX).json()["rows"]

    def send(self, name, body=None, client=None):
        return (client or self.client).post(self.url(name), json.dumps(body or {}), content_type="application/json", **AJAX)

    def test_visitors_and_people_outside_the_data_groups_are_kept_out(self):
        for name in ("shifted", "shifted_rows"):
            self.assertEqual(self.client.get(self.url(name)).status_code, 302)
        for name in ("shifted_check", "shifted_apply"):
            self.assertIn(self.send(name).status_code, (302, 401, 403))
        self.client.force_login(self.member("field", "ulb:Thane"))
        self.assertEqual(self.client.get(self.url("shifted")).status_code, 403)
        self.assertEqual(self.client.get(self.url("shifted_rows"), **AJAX).status_code, 403)
        self.assertEqual(self.send("shifted_apply", {"stamp": self.stamp}).status_code, 403)

    def test_a_reader_sees_the_list_and_cannot_change(self):
        self.client.force_login(self.reader)
        page = self.client.get(self.url("shifted"))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(json.loads(json.dumps(page.context["config"]))["can_save"], False)
        row = self.rows()[0]
        self.assertEqual((row["slum"], row["challan"], row["day_shown"], row["phase"], row["giver"], row["receivers"], row["shifted_on"], row["reason"]),
                         (self.slum.name, "366", "26-11-2026", "Phase 1", "43", ["161"], "26-12-2026", ""))
        self.assertEqual(self.send("shifted_apply", {"stamp": self.stamp}).status_code, 403)
        self.assertEqual(self.patches(), [])

    def test_another_citys_lines_are_neither_shown_nor_changed(self):
        self.client.force_login(self.elsewhere)
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.send("shifted_apply", {"stamp": self.stamp}).status_code, 403)
        self.assertEqual(self.send("shifted_check").json()["rows"], [])
        self.assertEqual(ShiftedChallan.objects.get().stamp, self.stamp)
        self.assertEqual(self.patches(), [])

    def test_the_button_changes_the_challan_once(self):
        self.client.force_login(self.writer)
        answer = self.send("shifted_apply", {"stamp": self.stamp})
        self.assertEqual((answer.status_code, answer.json()["state"]), (200, "verified"), answer.content)
        self.assertEqual(self.on(), [NEIGHBOUR, RECEIVER])
        self.assertEqual(answer.json()["url"], reverse("sanitation_desk:change_detail", args=[ChangeSet.objects.get().pk]))
        self.assertEqual(self.client.get(answer.json()["url"]).status_code, 200)
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.send("shifted_apply", {"stamp": self.stamp}).status_code, 409)
        self.assertEqual(len(self.patches()), 1)

    def test_nothing_but_the_stamp_is_taken_from_the_browser(self):
        self.client.force_login(self.writer)
        for body in ({}, {"stamp": 5}, {"stamp": ["x"]}, {"stamp": ""}):
            self.assertEqual(self.send("shifted_apply", body).status_code, 400, body)
        item = {"uuid": "ch-1", "shift": {"giver": GIVER}, "wanted": {"add": [RECEIVER], "comment": "mine", "comment_add": "mine"}}
        self.client.post(reverse("sanitation_desk:preview", args=[self.slum.id]), json.dumps({"items": [item]}),
                         content_type="application/json", **AJAX)
        for change in ChangeSet.objects.all():
            for record in change.records.all():
                self.assertNotIn("mine", json.dumps(record.plan))
                self.assertNotIn("shift", record.plan["item"])

    def test_a_post_without_the_csrf_token_is_refused(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.writer)
        for name in ("shifted_apply", "shifted_check"):
            self.assertEqual(self.send(name, {"stamp": self.stamp}, client=strict).status_code, 403)

    def test_a_get_never_changes(self):
        self.client.force_login(self.writer)
        for name in ("shifted_apply", "shifted_check"):
            self.assertEqual(self.client.get(self.url(name), **AJAX).status_code, 405)

    def test_check_again_reads_the_copy_and_not_avni(self):
        self.entry(GIVER)
        self.entry(RECEIVER)
        self.sync()
        self.client.force_login(self.writer)
        self.api.calls.clear()
        self.assertEqual(self.send("shifted_check").json()["rows"], [])
        self.assertEqual(self.api.calls, [])

    def test_the_page_keeps_the_script_rules_and_is_linked(self):
        self.client.force_login(self.writer)
        html = self.client.get(self.url("shifted")).content.decode()
        self.assertNotRegex(html, r"\son(click|change|submit|input)=")
        self.assertNotRegex(html, r"<script(?![^>]*\b(nonce|src|type=\"application/json\")=?)[^>]*>")
        self.assertIn(self.url("shifted"), self.client.get(self.url("home")).content.decode())

    def test_before_migrate_the_page_says_so_and_the_desk_goes_on(self):
        self.client.force_login(self.writer)
        missing = ProgrammingError('relation "sanitation_desk_shiftedchallan" does not exist')
        with mock.patch.object(ShiftedChallan.objects, "select_related", side_effect=missing), \
                mock.patch.object(ShiftedChallan.objects, "values_list", side_effect=missing), \
                mock.patch.object(ShiftedChallan.objects, "filter", side_effect=missing), \
                self.assertLogs("sanitation_desk.views", "ERROR"):
            self.assertEqual(self.client.get(self.url("shifted")).status_code, 200)
            for answer in (self.client.get(self.url("shifted_rows"), **AJAX), self.send("shifted_check")):
                self.assertEqual(answer.status_code, 503)
                self.assertNotIn("relation", answer.json()["error"])
            session = self.client.session
            session["sd-sync-{}".format(self.slum.id)] = ["challans", "households", "tracking", "daily"]
            session.save()
            with mock.patch("sanitation_desk.services.copy_sync.run_step", return_value={"read": 0, "failed": 0, "failed_records": []}):
                last = self.client.post(reverse("sanitation_desk:sync", args=[self.slum.id]), json.dumps({"step": "factsheet"}),
                                        content_type="application/json", **AJAX)
            self.assertEqual((last.status_code, last.json()["next"]), (200, ""))

    def test_sync_now_of_the_slum_brings_its_shifts(self):
        ShiftedChallan.objects.all().delete()
        self.client.force_login(self.writer)
        session = self.client.session
        session["sd-sync-{}".format(self.slum.id)] = ["challans", "households", "tracking", "daily"]
        session.save()
        with mock.patch("sanitation_desk.services.copy_sync.run_step", return_value={"read": 0, "failed": 0, "failed_records": []}):
            self.client.post(reverse("sanitation_desk:sync", args=[self.slum.id]), json.dumps({"step": "factsheet"}),
                             content_type="application/json", **AJAX)
        self.assertEqual(ShiftedChallan.objects.get().stamp, self.stamp)
