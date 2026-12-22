"""A month that was finished reads as finished, everywhere and until something on it really changes."""

import json
from unittest import mock

from reports.models import DonorCardEvent
from reports.services.donor_card import (
    copy_into_draft, finish_problems, month_state, save_project_settings, seen_mark,
)
from reports.services.donor_pdf import OK, UNREACHABLE
from reports.services.donor_setup import project_overview
from reports.tests.test_donor_card_versions import SEND, VersionTestCase


class FinishedStaysFinishedTests(VersionTestCase):
    def setUp(self):
        super().setUp()
        self.base = "/reports/donor-report/%d/" % self.month.id
        self.make_ready()
        self.client.force_login(self.user)

    def tile(self):
        return project_overview(type(self.month.project_report).objects.get())["months"][0]["label"]

    def post(self, path, body):
        return self.client.post(self.base + path, json.dumps(body), content_type="application/json")

    def test_the_tab_says_completed_after_finishing(self):
        with mock.patch(SEND, return_value=OK):
            self.assertEqual(self.post("finish/", {"page": 100, "drawn": self.drawn()}).status_code, 200)

        self.assertEqual(self.tile(), "Completed v1")
        self.assertContains(self.client.get("/reports/"), "Completed v1")

    def test_the_tab_says_completed_when_the_pdf_could_not_be_made(self):
        with mock.patch(SEND, return_value=UNREACHABLE):
            self.post("finish/", {"page": 100, "drawn": self.drawn()})

        self.assertEqual(self.tile(), "Completed v1")

    def test_opening_the_month_again_keeps_it_finished(self):
        self.finish()

        self.client.get(self.base)

        self.assertEqual(self.tile(), "Completed v1")

    def test_a_save_that_changes_nothing_keeps_it_finished(self):
        self.set_value("113")
        self.finish()
        row = self.month.deliverable_achievements.get()
        photo = self.month.photos.get()
        before = seen_mark(self.month)

        for body in ({}, {"values": {"deliverable:%d" % row.id: "113"}}, {"remarks": ""}, {"layout": {}},
                     {"captions": {str(photo.id): " Shastri Nagar — toilet "}}, {"photo_order": [photo.id]},
                     {"photo_positions": {str(photo.id): [50, 50]}}):
            self.month.refresh_from_db()
            response = self.post("save/", dict(body, seen=seen_mark(self.month)))
            self.assertEqual(response.json()["state"], "Completed v1", body)

        self.month.refresh_from_db()
        self.assertEqual(seen_mark(self.month), before)
        self.assertEqual(self.tile(), "Completed v1")

    def test_a_refused_number_keeps_it_finished(self):
        self.finish()
        key = "deliverable:%d" % self.month.deliverable_achievements.get().id

        response = self.post("save/", {"values": {key: "abc"}, "seen": seen_mark(self.month)})

        self.assertEqual(response.json()["problems"], {key: "One Home One Toilet: whole numbers only, from 0 to 999,999."})
        self.assertEqual(self.tile(), "Completed v1")

    def test_a_real_change_starts_the_next_draft(self):
        self.finish()
        key = "deliverable:%d" % self.month.deliverable_achievements.get().id

        response = self.post("save/", {"values": {key: "7"}, "seen": seen_mark(self.month)})

        self.assertEqual(response.json()["state"], "Draft · v2 in progress")
        self.assertEqual(self.tile(), "Draft · v2 in progress")

    def test_copying_an_older_version_starts_a_draft(self):
        first = self.finish()
        self.set_value("7")
        self.finish()

        copy_into_draft(first, self.user)

        self.assertEqual(self.tile(), "Draft · v3 in progress")

    def test_copying_the_version_the_card_already_shows_keeps_it_finished(self):
        copy_into_draft(self.finish(), self.user)

        self.assertEqual(self.tile(), "Completed v1")

    def test_a_change_taken_back_finishes_as_the_same_version(self):
        self.set_value("5")
        self.finish()
        self.set_value("6")
        self.set_value("5")
        self.assertEqual(self.tile(), "Draft · v2 in progress")

        with mock.patch(SEND, return_value=OK):
            answer = self.post("finish/", {"page": 100, "drawn": self.drawn()}).json()

        self.assertEqual((answer["version"], self.month.versions.count(), self.tile()), (1, 1, "Completed v1"))

    def test_a_card_that_changed_after_the_page_drew_it_is_not_finished(self):
        drawn = self.drawn()
        self.set_value("9")

        response = self.post("finish/", {"page": 100, "drawn": drawn})

        self.assertEqual((response.status_code, self.month.versions.count(), self.tile()), (409, 0, "Draft"))
        self.assertIn("Reload to see it", response.json()["message"])
        self.assertEqual(self.post("finish/", {"page": 100}).status_code, 409)

    def test_a_settings_change_by_someone_else_is_not_finished_unseen(self):
        drawn = self.drawn()
        save_project_settings(self.month.project_report, {"wording": {"title": "Another title"}})

        self.assertEqual(self.post("finish/", {"page": 100, "drawn": drawn}).status_code, 409)

    def test_neither_page_is_kept_by_the_browser(self):
        for url in ("/reports/", self.base):
            self.assertIn("no-store", self.client.get(url)["Cache-Control"], url)

    def test_the_box_lists_what_is_left_as_soon_as_it_opens(self):
        self.assertEqual(self.client.get(self.base + "ready/").json(), {"problems": [], "warnings": []})

        self.month.photos.update(caption="")
        self.assertEqual(self.client.get(self.base + "ready/").json(),
                         {"problems": [{"message": "Photo 1 has no caption.", "open": "photos"}], "warnings": []})

    def test_the_box_says_when_nothing_has_changed(self):
        self.finish()
        self.month.refresh_from_db()
        self.assertEqual(finish_problems(self.month), [{"message": "Nothing has changed since v1.", "open": "card"}])

        save_project_settings(self.month.project_report, {"wording": {"title": "Another title"}})
        self.assertEqual(finish_problems(type(self.month).objects.get(pk=self.month.pk)), [])

    def test_a_refused_finish_says_why_and_is_logged(self):
        self.month.photos.all().delete()

        response = self.post("finish/", {"page": None, "drawn": self.drawn()})

        messages = [problem["message"] for problem in response.json()["problems"]]
        self.assertEqual((response.status_code, messages),
                         (400, ["Add at least one photo.", "The card is longer than one page."]))
        self.assertEqual(self.tile(), "Not started")
        self.assertEqual(DonorCardEvent.objects.get(kind="refused").after, "; ".join(messages))

    def test_check_pdf_answers_the_real_state_not_draft(self):
        self.finish()

        with mock.patch(SEND, return_value=OK) as send:
            self.post("check-pdf/", {"page": 108})

        self.assertIn("size: 8.9316in 12.6252in", send.call_args[0][0])
        self.month.refresh_from_db()
        self.assertEqual(month_state(self.month), (1, "Completed v1"))

    def test_an_editor_left_open_cannot_save_over_a_finished_month(self):
        old = seen_mark(self.month)
        self.finish()

        self.assertEqual(self.post("save/", {"remarks": "Old tab", "seen": old}).status_code, 409)
        self.assertEqual(self.tile(), "Completed v1")
