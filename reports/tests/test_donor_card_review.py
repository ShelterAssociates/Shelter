"""Cases found by the branch review: the public/internal rule, stale saves, double finish, damaged uploads,
permissions, and the number of queries behind the Donor Report tab."""

import json
from datetime import date
from unittest import mock

from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext

from reports.models import BeneficiaryIndicator, SponsorProjectMonthlyReportVersion, WorkProgressParameter
from reports.services import donor_card, donor_pdf, donor_setup
from reports.services.donor_card import (
    NotReady, add_photo, card_data, finish, project_settings, save_draft, save_project_settings, seen_mark,
)
from reports.tests.support import add_photo_row, image_bytes, make_month, make_months
from reports.tests.test_donor_card import CardTestCase

SEND = "reports.services.donor_pdf.make_pdf"


class NothingChosenTests(CardTestCase):
    """A project that has chosen its rows never falls back to showing every row."""

    def setUp(self):
        super().setUp()
        self.month = make_month()
        self.project = self.month.project_report

    def rows(self):
        return [row["name"] for row in card_data(type(self.month).objects.get(pk=self.month.pk))["work"]["rows"]]

    def test_switching_every_row_off_leaves_the_table_empty(self):
        save_project_settings(self.project, {"parameters": []})

        self.assertEqual(self.rows(), [])
        self.assertEqual(project_settings(self.project)["parameters"], [])

    def test_saving_settings_again_after_the_chosen_rows_were_deleted_keeps_the_table_empty(self):
        only = WorkProgressParameter.objects.get(name="Toilets Completed")
        save_project_settings(self.project, {"parameters": [only.id]})
        only.delete()

        save_project_settings(self.project, {"parameters": [], "wording": {"title": "Monthly card"}})

        self.assertEqual(self.rows(), [])

    def test_switching_every_indicator_off_shows_none(self):
        save_project_settings(self.project, {"indicators": []})

        self.assertEqual(card_data(self.month)["beneficiaries"], [])

    def test_a_project_that_never_chose_still_shows_every_active_row(self):
        save_project_settings(self.project, {"wording": {"title": "Monthly card"}})

        self.assertEqual(self.rows(), ["Factsheets Assigned", "Toilets Completed"])
        self.assertEqual(len(card_data(self.month)["beneficiaries"]), 2)


class StaleCopyTests(CardTestCase):
    """A request holding an old copy of the month must not put old remarks or settings back."""

    def setUp(self):
        super().setUp()
        self.month = make_month()
        self.user = User.objects.get(username="shelter")

    def someone_else_saves(self):
        fresh = type(self.month).objects.get(pk=self.month.pk)
        save_draft(fresh, {"remarks": "Newer remarks", "layout": {"title": {"dx": 5, "dy": 0}}}, seen_mark(fresh))

    def test_adding_a_photo_with_an_old_copy_keeps_newer_remarks_and_layout(self):
        self.someone_else_saves()

        add_photo(self.month, SimpleUploadedFile("p.jpg", image_bytes()))

        fresh = type(self.month).objects.get(pk=self.month.pk)
        self.assertEqual(fresh.remarks, "Newer remarks")
        self.assertEqual(fresh.card_settings["layout"], {"title": {"dx": 5, "dy": 0}})
        self.assertEqual(fresh.status, "draft")

    def make_ready(self):
        sponsor = self.month.project_report.sponsor_project.sponsor
        sponsor.logo.save("logo.png", ContentFile(image_bytes(image_format="PNG")))
        deliverable = self.month.deliverable_achievements.get().deliverable
        deliverable.icon.save("icon.png", ContentFile(image_bytes(image_format="PNG")))
        add_photo_row(self.month, "Toilet")

    def test_finishing_with_an_old_copy_keeps_newer_remarks(self):
        self.make_ready()
        stale = type(self.month).objects.get(pk=self.month.pk)

        self.someone_else_saves()

        version = finish(stale, self.user, "", 100)

        fresh = type(self.month).objects.get(pk=self.month.pk)
        self.assertEqual((fresh.remarks, fresh.status), ("Newer remarks", "completed"))
        self.assertEqual(version.snapshot["remarks"], "Newer remarks")

    def test_an_edit_made_while_the_pdf_is_being_made_starts_the_next_draft(self):
        self.make_ready()
        version = finish(self.month, self.user, "", 100)

        def while_the_pdf_is_made(*args):
            self.someone_else_saves()
            return donor_pdf.OK

        with mock.patch(SEND, side_effect=while_the_pdf_is_made):
            donor_card.make_version_pdf(version, self.user)

        fresh = type(self.month).objects.get(pk=self.month.pk)
        self.assertEqual((fresh.remarks, fresh.status), ("Newer remarks", "draft"))
        self.assertEqual(version.snapshot["remarks"], "")


class FinishTwiceTests(CardTestCase):
    def test_a_month_with_nothing_new_since_its_version_is_not_finished_again(self):
        month = make_month()
        user = User.objects.get(username="shelter")
        month.project_report.sponsor_project.sponsor.logo.save("logo.png", ContentFile(image_bytes(image_format="PNG")))
        month.deliverable_achievements.get().deliverable.icon.save("icon.png", ContentFile(image_bytes(image_format="PNG")))
        add_photo_row(month, "Toilet")
        finish(month, user, "", 100)
        with self.assertRaises(NotReady) as refused:
            finish(type(month).objects.get(pk=month.pk), user, "", 100)

        self.assertEqual([line["message"] for line in refused.exception.problems], ["Nothing has changed since v1."])
        self.assertEqual(SponsorProjectMonthlyReportVersion.objects.count(), 1)

    def test_a_changed_setting_lets_a_finished_month_be_finished_again(self):
        month = make_month()
        user = User.objects.get(username="shelter")
        month.project_report.sponsor_project.sponsor.logo.save("logo.png", ContentFile(image_bytes(image_format="PNG")))
        month.deliverable_achievements.get().deliverable.icon.save("icon.png", ContentFile(image_bytes(image_format="PNG")))
        add_photo_row(month, "Toilet")
        finish(month, user, "", 100)
        save_project_settings(month.project_report, {"wording": {"title": "Monthly card"}})

        self.assertEqual(finish(type(month).objects.get(pk=month.pk), user, "", 100).number, 2)


class DamagedUploadTests(CardTestCase):
    def setUp(self):
        super().setUp()
        self.month = make_month()

    def test_a_cut_off_jpeg_is_refused_with_a_message(self):
        whole = image_bytes(size=(600, 400))

        with self.assertRaises(ValidationError) as refused:
            add_photo(self.month, SimpleUploadedFile("cut.jpg", whole[:len(whole) // 3]))

        self.assertEqual(refused.exception.messages, ["cut.jpg: this image is damaged and cannot be read."])
        self.assertEqual(self.month.photos.count(), 0)

    def test_an_image_with_too_many_pixels_is_refused(self):
        with mock.patch.object(donor_card, "MOST_PIXELS", 1000), self.assertRaises(ValidationError) as refused:
            add_photo(self.month, SimpleUploadedFile("huge.jpg", image_bytes(size=(40, 30))))

        self.assertIn("too large", refused.exception.messages[0])

    def test_a_damaged_icon_is_refused_with_a_message(self):
        whole = image_bytes(size=(600, 400))
        row, problems = donor_setup.create_master(
            "indicator", {"name": "Children"}, SimpleUploadedFile("cut.jpg", whole[:len(whole) // 3]))

        self.assertIsNone(row)
        self.assertEqual(problems, {"icon": "cut.jpg: this image is damaged and cannot be read."})


class SettingsPermissionTests(CardTestCase):
    """Project settings change what the donor sees, so they need the right the admin asked for."""

    def setUp(self):
        super().setUp()
        self.month = make_month()
        self.project = self.month.project_report
        self.url = "/reports/donor-report/project/%d/settings/" % self.project.id

    def clerk(self, *codenames):
        user = User.objects.create_user("clerk", password="x", is_staff=True)
        user.user_permissions.add(*Permission.objects.filter(codename__in=codenames))
        self.client.force_login(user)
        return user

    def post(self, body):
        return self.client.post(self.url, json.dumps(body), content_type="application/json")

    def test_staff_without_the_right_cannot_change_any_setting(self):
        self.clerk()
        shown = WorkProgressParameter.objects.get(name="Toilets Completed")

        response = self.post({"parameters": [shown.id], "wording": {"title": "Card"}, "targets": {}})

        self.project.refresh_from_db()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["message"], "You do not have permission to do this.")
        self.assertEqual(self.project.card_settings, {})

    def test_staff_with_the_right_can(self):
        self.clerk("change_sponsorprojectreportdetails")

        response = self.post({"wording": {"title": "Card"}, "period": {"start": "2026-02", "end": "2026-03"}})

        self.assertEqual(response.json(), {"problems": {}})
        self.assertEqual(self.project.monthly_reports.count(), 2)

    def test_the_donor_logo_needs_the_right_to_change_sponsors(self):
        self.clerk("change_sponsorprojectreportdetails")
        logo = SimpleUploadedFile("logo.png", image_bytes(image_format="PNG"), content_type="image/png")

        self.assertEqual(self.client.post(self.url, {"logo": logo}).status_code, 403)

    def test_the_panel_says_when_settings_cannot_be_changed(self):
        self.clerk()

        response = self.client.get(self.url)

        self.assertContains(response, "You can look at these settings, but not change them.")
        self.assertNotContains(response, 'id="dc-settings-save"')

    def test_staff_without_the_right_can_still_fill_a_month(self):
        self.clerk()
        achievement = self.month.deliverable_achievements.get()

        response = self.client.post("/reports/donor-report/%d/save/" % self.month.id, json.dumps(
            {"seen": seen_mark(self.month), "values": {"deliverable:%d" % achievement.id: "5"}}),
            content_type="application/json")

        self.assertEqual(response.status_code, 200)


class PrivatePhotosTests(CardTestCase):
    def test_card_photos_are_not_served_from_media_by_the_development_server(self):
        month = make_month()
        photo = add_photo_row(month, "Toilet")

        response = self.client.get("/media/" + photo.image.name)

        self.assertEqual(response.status_code, 403)


class ReportsPageQueryTests(CardTestCase):
    def test_the_tab_does_not_run_queries_per_month(self):
        make_months(start=date(2026, 1, 1), end=date(2026, 3, 1))
        projects = list(type(make_month_project()).objects.all())
        with CaptureQueriesContext(connection) as few:
            donor_setup.project_overviews(projects)
        project = projects[0]
        project.end_month = date(2028, 12, 1)
        project.save()
        from reports.services.monthly_report_service import create_monthly_reports
        create_monthly_reports(project)

        projects = list(type(project).objects.all())
        with CaptureQueriesContext(connection) as many:
            overviews = donor_setup.project_overviews(projects)

        self.assertEqual(len(overviews[0]["months"]), 36)
        self.assertEqual(len(many), len(few))
        self.assertLessEqual(len(many), 13)


def make_month_project():
    from reports.models import SponsorProjectReportDetails
    return SponsorProjectReportDetails.objects.first()


class FreshScriptsTests(CardTestCase):
    """A browser must not keep running an older copy of the editor's scripts after an update."""

    def test_editor_and_tab_scripts_carry_their_change_time(self):
        month = make_month()
        self.client.force_login(User.objects.get(username="shelter"))

        editor = self.client.get("/reports/donor-report/%d/" % month.id).content.decode()
        tab = self.client.get("/reports/").content.decode()

        for name in ("editor.js", "layout.js", "slum_picker.js", "editor.css", "donor.css"):
            self.assertRegex(editor, r"reports/donor_card/%s\?v=[0-9]{9,}" % name.replace(".", r"\."))
        for name in ("tab.js", "slum_picker.js", "donor.css"):
            self.assertRegex(tab, r"reports/donor_card/%s\?v=[0-9]{9,}" % name.replace(".", r"\."))

    def test_a_file_that_does_not_exist_still_gives_an_address(self):
        from reports.templatetags.donor_card import fresh_static

        self.assertEqual(fresh_static("reports/donor_card/nothing.js"), "/static/reports/donor_card/nothing.js?v=0")
