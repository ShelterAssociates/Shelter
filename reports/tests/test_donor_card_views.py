"""The donor report editor's pages and JSON endpoints under /reports/donor-report/."""

import json
import re
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile

from reports.models import SponsorProjectMonthlyReportVersion, WorkProgressParameter
from reports.services import donor_pdf
from reports.services.donor_card import seen_mark
from reports.tests.support import add_photo_row, image_bytes, make_month
from reports.tests.test_donor_card import CardTestCase


class EditorViewTestCase(CardTestCase):
    def setUp(self):
        super().setUp()
        self.month = make_month()
        self.project = self.month.project_report
        self.staff = User.objects.get(username="shelter")
        self.base = "/reports/donor-report/%d/" % self.month.id

    def sign_in(self):
        self.client.force_login(self.staff)

    def post_json(self, url, body):
        return self.client.post(url, json.dumps(body), content_type="application/json")

    def save(self, body):
        self.month.refresh_from_db()
        return self.post_json(self.base + "save/", dict(body, seen=seen_mark(self.month)))


class AccessTests(EditorViewTestCase):
    def urls(self):
        photo = add_photo_row(self.month, "Toilet")
        return [
            ("get", self.base),
            ("post", self.base + "save/"),
            ("post", self.base + "photos/"),
            ("post", self.base + "photos/%d/remove/" % photo.id),
            ("get", "/reports/donor-report/project/%d/settings/" % self.project.id),
            ("post", "/reports/donor-report/project/%d/settings/" % self.project.id),
            ("post", self.base + "check-pdf/"),
            ("get", self.base + "draft.pdf"),
            ("get", self.base + "ready/"),
            ("get", self.base + "history/"),
            ("post", self.base + "check/"),
            ("post", self.base + "versions/1/attach/"),
            ("get", "/reports/donor-report/project/%d/sponsor-preview/" % self.project.id),
        ]

    def test_every_view_sends_anonymous_users_to_login(self):
        for method, url in self.urls():
            response = getattr(self.client, method)(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertIn("/login/", response["Location"], url)
        self.assertEqual(self.month.photos.count(), 1)

    def test_non_staff_users_are_refused(self):
        self.client.force_login(User.objects.create_user("visitor", password="x"))
        for method, url in self.urls():
            self.assertNotEqual(getattr(self.client, method)(url).status_code, 200, url)
        self.assertEqual(self.month.photos.count(), 1)

    def test_saving_needs_a_post(self):
        self.sign_in()
        self.assertEqual(self.client.get(self.base + "save/").status_code, 405)


class EditorPageTests(EditorViewTestCase):
    def test_editor_opens_and_creates_missing_rows(self):
        WorkProgressParameter.objects.create(name="Menstrual Cups Distributed")
        self.sign_in()

        response = self.client.get(self.base)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.month.work_progress.count(), 6)
        self.assertContains(response, "Menstrual Cups Distributed")
        self.assertContains(response, 'id="card-frame"')

    def test_editor_page_has_no_inline_handlers_and_a_nonce(self):
        self.sign_in()
        html = self.client.get(self.base).content.decode()
        page = html[html.index('class="dc-page"'):html.index('id="footer"')]

        self.assertIsNone(re.search(r"\son[a-z]+\s*=", page))
        for script in re.findall(r"<script\b[^>]*>", page):
            self.assertTrue("src=" in script or "nonce=" in script or 'type="application/json"' in script, script)

    def test_the_history_takes_any_number_of_lines_asked_for(self):
        self.sign_in()
        for most in ("5", "", "0", "²", "९", "-1", "9" * 30):
            self.assertEqual(self.client.get(self.base + "history/", {"most": most}).status_code, 200, most)

    def test_a_month_that_does_not_exist_is_404(self):
        self.sign_in()
        self.assertEqual(self.client.get("/reports/donor-report/999999/").status_code, 404)

    def test_stored_text_is_escaped_in_the_page(self):
        self.month.remarks = "</script><script>alert(1)</script>"
        self.month.save()
        self.sign_in()

        html = self.client.get(self.base).content.decode()

        self.assertNotIn("<script>alert(1)</script>", html)


class SaveViewTests(EditorViewTestCase):
    def test_save_returns_the_redrawn_card(self):
        self.sign_in()
        achievement = self.month.deliverable_achievements.get()

        response = self.save({"values": {"deliverable:%d" % achievement.id: "113"}})

        body = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertIn(">113<", body["card_html"])
        self.assertIn("50%", body["card_html"])
        self.assertEqual(body["problems"], {})
        self.month.refresh_from_db()
        self.assertEqual(body["seen"], seen_mark(self.month))
        self.assertRegex(body["saved_at"], r"^\d\d:\d\d$")

    def test_save_reports_refused_values(self):
        self.sign_in()
        key = "deliverable:%d" % self.month.deliverable_achievements.get().id

        body = self.save({"values": {key: "abc"}}).json()

        self.assertEqual(body["problems"], {key: "One Home One Toilet: whole numbers only, from 0 to 999,999."})

    def test_save_with_an_old_seen_mark_is_409(self):
        self.sign_in()
        old = seen_mark(self.month)
        self.save({"remarks": "Theirs"})

        response = self.post_json(self.base + "save/", {"seen": old, "remarks": "Mine"})

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["message"], "This month was changed by someone else — reload to see it.")
        self.month.refresh_from_db()
        self.assertEqual(self.month.remarks, "Theirs")

    def test_save_with_a_body_that_is_not_json_is_400(self):
        self.sign_in()
        for body in ("not json", "[1, 2]", ""):
            response = self.client.post(self.base + "save/", body, content_type="application/json")
            self.assertEqual(response.status_code, 400, body)


class MonthStateTests(EditorViewTestCase):
    def label(self):
        from reports.services.donor_setup import project_overview
        month = project_overview(type(self.project).objects.get(pk=self.project.pk))["months"][0]
        return month["label"], month["kind"]

    def test_a_months_state_follows_what_was_done_to_it(self):
        self.sign_in()
        self.assertEqual(self.label(), ("Not started", "new"))

        self.save({"remarks": "Started"})
        self.assertEqual(self.label(), ("Draft", "draft"))

        SponsorProjectMonthlyReportVersion.objects.create(
            monthly_report=self.month, number=2, snapshot={}, created_by=self.staff)
        self.assertEqual(self.label(), ("Draft · v3 in progress", "draft"))

        type(self.month).objects.filter(id=self.month.id).update(status="completed")
        self.assertEqual(self.label(), ("Completed v2", "completed"))

    def test_a_month_completed_in_the_admin_has_no_version(self):
        type(self.month).objects.filter(id=self.month.id).update(status="completed")

        self.assertEqual(self.label(), ("Completed · no saved version", "completed"))

    def test_reports_page_lists_the_projects(self):
        self.sign_in()

        response = self.client.get("/reports/")

        self.assertContains(response, "Toilet facilitation HDFC Life 2025_26")
        self.assertContains(response, 'href="%s"' % self.base)
        self.assertContains(response, "Not started")

    def test_old_donor_urls_are_gone(self):
        self.sign_in()
        for url in ("/reports/generate-donor-report/%d/" % self.month.id, "/reports/fetch-donor-report/%d/" % self.month.id,
                    "/reports/api/donor-projects/", "/reports/api/project-months/%d/" % self.project.id,
                    "/reports/donor-report/months/%d/" % self.project.id):
            self.assertEqual(self.client.get(url).status_code, 404, url)


class PhotoViewTests(EditorViewTestCase):
    def test_a_photo_is_added_and_comes_back_on_the_card(self):
        self.sign_in()

        response = self.client.post(self.base + "photos/", {"photo": SimpleUploadedFile("p.jpg", image_bytes()), "seen": seen_mark(self.month)})

        body = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.month.photos.count(), 1)
        self.assertEqual(len(body["photos"]), 1)
        self.assertIn("/image/?path=sponsor_projects/", body["photos"][0]["src"])
        self.assertIn('data-block="photo:1"', body["card_html"])
        self.assertEqual(self.client.get(body["photos"][0]["src"])["Cache-Control"], "private, max-age=86400")

    def test_a_file_that_is_not_a_photo_is_400_with_the_reason(self):
        self.sign_in()

        response = self.client.post(self.base + "photos/", {"photo": SimpleUploadedFile("p.jpg", b"hello")})

        self.assertEqual(response.status_code, 400)
        self.assertIn("not a valid JPG or PNG image", response.json()["message"])

    def test_no_file_is_400(self):
        self.sign_in()
        self.assertEqual(self.client.post(self.base + "photos/").status_code, 400)

    def test_a_photo_is_removed(self):
        self.sign_in()
        photo = add_photo_row(self.month, "Toilet")

        response = self.client.post(self.base + "photos/%d/remove/" % photo.id, json.dumps({"seen": seen_mark(self.month)}),
                                    content_type="application/json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["photos"], [])
        self.assertEqual(self.month.photos.count(), 0)


    def test_photos_are_refused_from_a_page_that_is_out_of_date(self):
        self.sign_in()
        photo = add_photo_row(self.month, "Toilet")

        added = self.client.post(self.base + "photos/", {
            "photo": SimpleUploadedFile("p.jpg", image_bytes()), "seen": "2026-01-01"})
        removed = self.client.post(self.base + "photos/%d/remove/" % photo.id, json.dumps({"seen": "2026-01-01"}),
                                   content_type="application/json")

        self.assertEqual((added.status_code, removed.status_code, self.month.photos.count()), (409, 409, 1))


class ProjectSettingsViewTests(EditorViewTestCase):
    def setUp(self):
        super().setUp()
        self.url = "/reports/donor-report/project/%d/settings/" % self.project.id

    def test_the_panel_lists_parameters_indicators_and_wording(self):
        self.sign_in()

        response = self.client.get(self.url)

        for text in ("Toilets Completed", "Female Beneficiaries", "One Home One Toilet", "Monthly Progress Updates",
                     "Shastri Nagar"):
            self.assertContains(response, text)

    def test_project_settings_post_hides_a_parameter_from_the_card(self):
        self.sign_in()
        shown = WorkProgressParameter.objects.get(name="Toilets Completed")

        response = self.post_json(self.url, {"parameters": [shown.id]})
        card = self.save({}).json()["card_html"]

        self.assertEqual(response.json(), {"problems": {}})
        self.assertIn("Toilets Completed", card)
        self.assertNotIn("Factsheets Assigned", card)

    def test_a_donor_logo_is_uploaded(self):
        self.sign_in()
        logo = SimpleUploadedFile("logo.png", image_bytes(image_format="PNG"), content_type="image/png")

        response = self.client.post(self.url, {"logo": logo})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["logo"].startswith("/media/sponsor_logo/"))

    def test_a_logo_for_a_project_without_a_sponsor_is_refused(self):
        self.sign_in()
        self.project.sponsor_project.sponsor = None
        self.project.sponsor_project.save()
        logo = SimpleUploadedFile("logo.png", image_bytes(image_format="PNG"), content_type="image/png")

        response = self.client.post(self.url, {"logo": logo})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["message"], "This project has no sponsor to hold a logo.")


class DraftPdfViewTests(EditorViewTestCase):
    def test_check_pdf_sends_the_draft_and_answers_its_address(self):
        self.sign_in()
        with mock.patch("reports.services.donor_pdf.make_pdf", return_value=donor_pdf.OK) as send:
            response = self.post_json(self.base + "check-pdf/", {"page": 100})

        html, report_id, name = send.call_args[0]
        self.assertEqual(response.json(), {"url": self.base + "draft.pdf"})
        self.assertEqual((report_id, name), ("%d-draft" % self.month.id, "Donor_Monthly_Report_HDFCLife_Feb_2026_DRAFT"))
        self.assertNotIn('src="/', html)

    def test_check_pdf_says_so_when_the_service_is_down(self):
        self.sign_in()
        with mock.patch("reports.services.donor_pdf.make_pdf", return_value=donor_pdf.REFUSED):
            response = self.post_json(self.base + "check-pdf/", {"page": 100})

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["message"], "The PDF service answered, but did not make the PDF. Nothing was changed.")

    def test_draft_pdf_is_shown_in_the_browser(self):
        self.sign_in()
        with mock.patch("reports.services.donor_pdf.fetch_pdf", return_value=b"%PDF-1.7") as fetch:
            response = self.client.get(self.base + "draft.pdf")

        fetch.assert_called_once_with("%d-draft" % self.month.id)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response["Content-Disposition"].startswith("inline;"))

    def test_draft_pdf_that_is_not_there_is_404(self):
        self.sign_in()
        with mock.patch("reports.services.donor_pdf.fetch_pdf", return_value=None):
            self.assertEqual(self.client.get(self.base + "draft.pdf").status_code, 404)
