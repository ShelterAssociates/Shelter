"""Finishing a month freezes a numbered version of its card; older versions never change."""

import json
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.base import ContentFile

from reports.models import SponsorProjectMonthlyReportVersion
from reports.services.donor_card import (
    NotReady, card_data, copy_into_draft, drawn_mark, finish, make_version_pdf, ready_check,
    save_draft, seen_mark, version_card,
)
from reports.services.donor_pdf import OK, UNREACHABLE
from reports.tests.support import add_photo_row, draw, image_bytes, make_month
from reports.tests.test_donor_card import CardTestCase

SEND = "reports.services.donor_pdf.make_pdf"
FETCH = "reports.services.donor_pdf.fetch_pdf"


class VersionTestCase(CardTestCase):
    def setUp(self):
        super().setUp()
        self.month = make_month()
        self.user = User.objects.get(username="shelter")

    def make_ready(self, month=None):
        month = month or self.month
        sponsor = month.project_report.sponsor_project.sponsor
        sponsor.logo.save("logo.png", ContentFile(image_bytes(image_format="PNG")))
        deliverable = month.deliverable_achievements.get().deliverable
        deliverable.icon.save("icon.png", ContentFile(image_bytes(image_format="PNG")))
        add_photo_row(month, "Shastri Nagar — toilet")

    def drawn(self):
        """What an editor opened now would send with Finish."""
        return drawn_mark(card_data(type(self.month).objects.get(pk=self.month.pk)))

    def finish(self, note="", page=100):
        with mock.patch(SEND, return_value=OK) as send:
            self.sent = send
            version = finish(self.month, self.user, note, page)
            make_version_pdf(version, self.user)
            return version

    def set_value(self, value):
        row = self.month.deliverable_achievements.get()
        save_draft(self.month, {"values": {"deliverable:%d" % row.id: value}}, seen_mark(self.month))


class ReadyCheckTests(VersionTestCase):
    def messages(self):
        return [line["message"] for line in ready_check(self.month)]

    def test_a_month_with_everything_is_ready(self):
        self.make_ready()

        self.assertEqual(ready_check(self.month), [])

    def test_not_ready_lists_what_is_missing(self):
        self.assertEqual(self.messages(), [
            "Add the donor logo.",
            "One Home One Toilet has no icon.",
            "Add at least one photo.",
        ])

    def test_a_project_without_a_sponsor_says_so(self):
        month = self.month
        month.project_report.sponsor_project.sponsor = None
        month.project_report.sponsor_project.save()

        self.assertEqual(self.messages()[0], "This project has no sponsor.")
        self.assertNotIn("Add the donor logo.", self.messages())

    def test_a_missing_target_and_caption_are_listed(self):
        self.make_ready()
        self.month.project_report.project_deliverables.update(target_value=None)
        add_photo_row(self.month, "")

        self.assertEqual(self.messages(), ["One Home One Toilet has no target.", "Photo 2 has no caption."])

    def test_each_line_says_where_to_fix_it(self):
        self.assertEqual({line["open"] for line in ready_check(self.month)}, {"settings", "photos"})


class FinishTests(VersionTestCase):
    def test_finish_freezes_a_snapshot_later_edits_do_not_change(self):
        self.make_ready()
        self.set_value("113")
        version = self.finish(note="Sent to HDFC")
        self.set_value("226")

        frozen = version_card(SponsorProjectMonthlyReportVersion.objects.get(pk=version.pk))

        self.assertEqual(frozen["deliverables"][0]["value"], 113)
        self.assertEqual(card_data(self.month)["deliverables"][0]["value"], 226)
        self.assertEqual((version.number, version.note, version.created_by), (1, "Sent to HDFC", self.user))
        self.assertIn(">113<", draw(frozen))

    def test_finish_completes_the_month_and_sends_the_pdf_under_the_versions_id(self):
        self.make_ready()

        self.finish()

        html, report_id, name = self.sent.call_args[0]
        self.month.refresh_from_db()
        self.assertEqual(self.month.status, "completed")
        self.assertEqual((report_id, name), ("%d-v1" % self.month.id, "Donor_Monthly_Report_HDFCLife_Feb_2026_v1"))
        self.assertNotIn('src="/', html)

    def test_versions_count_up(self):
        self.make_ready()
        first = self.finish()
        self.set_value("5")
        second = self.finish()

        self.assertEqual((first.number, second.number), (1, 2))
        self.assertEqual(self.sent.call_args[0][1], "%d-v2" % self.month.id)

    def test_not_ready_creates_nothing(self):
        with self.assertRaises(NotReady) as refused:
            self.finish()

        self.assertIn("Add the donor logo.", [line["message"] for line in refused.exception.problems])
        self.assertEqual(SponsorProjectMonthlyReportVersion.objects.count(), 0)
        self.sent.assert_not_called()

    def test_finish_refuses_a_card_longer_than_one_page(self):
        self.make_ready()

        with self.assertRaises(NotReady) as refused:
            self.finish(page=None)

        self.assertEqual([line["message"] for line in refused.exception.problems], ["The card is longer than one page."])

    def test_a_page_outside_the_allowed_sizes_is_refused(self):
        self.make_ready()

        for page in (99, 126, True, "100", 104.5):
            with self.assertRaises(NotReady, msg=page):
                self.finish(page=page)
        self.assertEqual(SponsorProjectMonthlyReportVersion.objects.count(), 0)

    def test_the_measured_page_size_is_frozen_with_the_version(self):
        self.make_ready()

        version = self.finish(page=112)

        self.assertEqual(version_card(version)["page"], 112)
        self.assertIn("size: 9.2624in 13.0928in", self.sent.call_args[0][0])

    def test_a_long_note_is_cut_to_fit(self):
        self.make_ready()

        self.assertEqual(len(self.finish(note="x" * 400).note), 255)


class VersionCardTests(VersionTestCase):
    def test_old_snapshot_missing_a_key_still_draws(self):
        self.make_ready()
        version = self.finish()
        version.snapshot = {"month": "Feb 2026", "project": {"name": "Old card"}}
        version.save()

        html = draw(version_card(version))

        self.assertIn("Old card", html)
        self.assertIn("Monthly Progress Updates", html)

    def test_a_snapshot_layout_is_cleaned_before_drawing(self):
        self.make_ready()
        version = self.finish()
        version.snapshot = dict(version.snapshot, layout={"title": {"dx": 900, "dy": "x;url(evil)"}})
        version.save()

        card = version_card(version)

        self.assertEqual(card["layout"], {"title": {"dx": 40, "dy": 0}})

    def test_a_version_keeps_a_photo_removed_from_the_draft(self):
        self.make_ready()
        version = self.finish()
        self.month.photos.all().delete()

        html = draw(version_card(version), for_pdf=True)

        self.assertIn("data:image/jpeg;base64,", html)

    def test_copy_into_draft_restores_values(self):
        self.make_ready()
        self.set_value("113")
        save_draft(self.month, {"remarks": "First", "layout": {"title": {"dx": 4, "dy": 0}}}, seen_mark(self.month))
        version = self.finish()
        self.set_value("999")
        save_draft(self.month, {"remarks": "Changed", "layout": {}}, seen_mark(self.month))

        copy_into_draft(version)

        card = card_data(type(self.month).objects.get(pk=self.month.pk))
        self.assertEqual((card["deliverables"][0]["value"], card["remarks"], card["layout"], card["status"]),
                         (113, "First", {"title": {"dx": 4, "dy": 0}}, "draft"))


class VersionViewTests(VersionTestCase):
    def setUp(self):
        super().setUp()
        self.base = "/reports/donor-report/%d/" % self.month.id

    def post(self, url, body=None):
        return self.client.post(url, json.dumps(body or {}), content_type="application/json")

    def test_version_views_refuse_anonymous_and_non_staff(self):
        self.make_ready()
        self.finish()
        urls = [("post", self.base + "finish/"), ("get", self.base + "versions/1/"),
                ("get", self.base + "versions/1/pdf/"), ("post", self.base + "versions/1/copy/")]
        for method, url in urls:
            response = getattr(self.client, method)(url)
            self.assertEqual(response.status_code, 302, url)
        self.client.force_login(User.objects.create_user("visitor", password="x"))
        for method, url in urls:
            self.assertNotEqual(getattr(self.client, method)(url).status_code, 200, url)
        self.assertEqual(SponsorProjectMonthlyReportVersion.objects.count(), 1)

    def test_finish_answers_the_version_its_words_and_its_pdf(self):
        self.make_ready()
        self.client.force_login(self.user)

        with mock.patch(SEND, return_value=OK):
            response = self.post(self.base + "finish/", {"note": "Sent", "page": 100, "drawn": self.drawn()})

        self.assertEqual(response.json(), {
            "version": 1, "message": "Feb 2026 is finished as version 1.", "state": "Completed v1",
            "pdf": self.base + "versions/1/pdf/", "pdf_problem": ""})

    def test_finish_lists_what_is_missing(self):
        self.client.force_login(self.user)

        response = self.post(self.base + "finish/", {"page": 100, "drawn": self.drawn()})

        self.assertEqual(response.status_code, 400)
        self.assertIn({"message": "Add at least one photo.", "open": "photos"}, response.json()["problems"])

    def test_finish_without_a_page_size_is_refused(self):
        self.make_ready()
        self.client.force_login(self.user)

        response = self.post(self.base + "finish/", {"drawn": self.drawn()})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["problems"][0]["message"], "The card is longer than one page.")

    def test_a_month_is_finished_even_when_the_pdf_service_is_down(self):
        self.make_ready()
        self.client.force_login(self.user)

        with mock.patch(SEND, return_value=UNREACHABLE):
            response = self.post(self.base + "finish/", {"page": 100, "drawn": self.drawn()})

        self.month.refresh_from_db()
        self.assertEqual((response.status_code, self.month.status), (200, "completed"))
        self.assertEqual(response.json()["pdf_problem"], "The PDF service could not be reached.")
        page = self.client.get(self.base)
        self.assertContains(page, "The PDF is not made yet. The numbers are finished.")
        self.assertContains(page, 'data-number="1" data-pdf="0"')

        with mock.patch(FETCH, side_effect=[None, b"%PDF-1.7"]), mock.patch(SEND, return_value=OK):
            self.assertEqual(self.client.get(self.base + "versions/1/pdf/").content, b"%PDF-1.7")
        self.assertContains(self.client.get(self.base), 'data-number="1" data-pdf="1"')

    def test_a_version_is_shown_as_its_frozen_card(self):
        self.make_ready()
        self.set_value("113")
        self.finish()
        self.set_value("226")
        self.client.force_login(self.user)

        response = self.client.get(self.base + "versions/1/")

        self.assertContains(response, ">113<")
        self.assertNotContains(response, ">226<")

    def test_version_pdf_is_downloaded_under_its_name(self):
        self.make_ready()
        self.finish()
        self.client.force_login(self.user)

        with mock.patch(FETCH, return_value=b"%PDF-1.7") as fetch:
            response = self.client.get(self.base + "versions/1/pdf/")

        fetch.assert_called_once_with("%d-v1" % self.month.id)
        self.assertEqual(response["Content-Disposition"], 'attachment; filename="Donor_Monthly_Report_HDFCLife_Feb_2026_v1.pdf"')
        self.assertEqual(response.content, b"%PDF-1.7")

    def test_version_pdf_is_regenerated_when_the_service_lost_it(self):
        self.make_ready()
        self.finish()
        self.client.force_login(self.user)

        with mock.patch(FETCH, side_effect=[None, b"%PDF-1.7"]), mock.patch(SEND, return_value=OK) as send:
            response = self.client.get(self.base + "versions/1/pdf/")

        self.assertEqual(response.content, b"%PDF-1.7")
        self.assertEqual(send.call_args[0][1], "%d-v1" % self.month.id)

    def test_version_pdf_that_cannot_be_made_is_503(self):
        self.make_ready()
        self.finish()
        self.client.force_login(self.user)

        with mock.patch(FETCH, return_value=None), mock.patch(SEND, return_value=UNREACHABLE):
            self.assertEqual(self.client.get(self.base + "versions/1/pdf/").status_code, 503)

    def test_a_version_of_another_month_is_404(self):
        self.client.force_login(self.user)

        self.assertEqual(self.client.get(self.base + "versions/1/").status_code, 404)
        self.assertEqual(self.client.get(self.base + "versions/1/pdf/").status_code, 404)
        self.assertEqual(self.post(self.base + "versions/1/copy/").status_code, 404)

    def test_copy_makes_the_month_a_draft_again(self):
        self.make_ready()
        self.finish()
        self.set_value("7")
        self.finish()
        self.client.force_login(self.user)

        response = self.post(self.base + "versions/1/copy/")

        self.month.refresh_from_db()
        self.assertEqual((response.status_code, self.month.status), (200, "draft"))

    def test_the_editor_lists_versions(self):
        self.make_ready()
        self.finish(note="Sent to HDFC")
        self.client.force_login(self.user)

        response = self.client.get(self.base)

        self.assertContains(response, "Completed v1")
        self.assertContains(response, "Sent to HDFC")
        self.assertContains(response, self.base + "versions/1/pdf/")
