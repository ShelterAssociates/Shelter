"""The donor card's history: one line for every change and step, kept for good, seen by staff only."""

from datetime import date, timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.db import transaction
from django.utils import timezone

from reports.models import AppendOnlyError, DonorCardEvent, SponsorProjectMonthlyReportDetails
from reports.services import donor_history
from reports.services.donor_card import (
    add_photo, card_data, card_html, carry_forward, copy_into_draft, remove_photo, save_draft, save_project_settings,
    seen_mark,
)
from reports.services.donor_pdf import UNREACHABLE
from reports.services.donor_setup import update_project
from reports.tests.support import add_photo_row, image_bytes, make_months
from reports.tests.test_donor_card import CardTestCase
from reports.tests.test_donor_card_photos import upload
from reports.tests.test_donor_card_versions import FETCH, SEND, VersionTestCase


class HistoryTests(VersionTestCase):
    def setUp(self):
        super().setUp()
        self.clerk = User.objects.create_user("asha", password="x", is_staff=True)

    def save(self, body, user=None):
        self.month.refresh_from_db()
        return save_draft(self.month, body, seen_mark(self.month), user or self.clerk)

    def lines(self, **filters):
        return [(event.who, event.label, event.before, event.after)
                for event in DonorCardEvent.objects.filter(**filters).order_by("id")]

    def test_a_number_keeps_who_what_before_and_after(self):
        cell = self.month.work_progress.get(parameter__name="Toilets Completed", location__name="Gholai Nagar")

        self.save({"values": {"work:%d" % cell.id: "23"}})

        event = DonorCardEvent.objects.get()
        self.assertEqual((event.kind, event.source, event.user, event.field), ("number", "editor", self.clerk, "work:%d" % cell.id))
        self.assertEqual(self.lines(), [("asha", "Toilets Completed · Gholai Nagar", "0", "23")])

    def test_only_real_changes_get_a_line(self):
        row = self.month.deliverable_achievements.get()
        photo = add_photo_row(self.month, "Toilet")

        self.save({"values": {"deliverable:%d" % row.id: "0"}, "remarks": "", "captions": {str(photo.id): "Toilet"},
                   "layout": {}, "photo_order": [photo.id]})

        self.assertEqual(self.lines(), [])

    def test_card_content_photos_and_layout_get_lines(self):
        photo = add_photo(self.month, upload("p.jpg", image_bytes()), self.clerk)
        self.save({"remarks": "On track", "captions": {str(photo.id): "New toilet"},
                   "layout": {"title": {"dx": 4, "dy": 0}}, "photo_positions": {str(photo.id): [10, 20]}})
        remove_photo(self.month, photo.id, self.clerk)

        self.assertEqual(self.lines(), [
            ("asha", "Photo added", "0 on the card", "1 on the card"),
            ("asha", "Photo caption", "", "New toilet"),
            ("asha", "Remarks", "", "On track"),
            ("asha", "Part of photo 1 that shows, moved", "50% across, 50% down", "10% across, 20% down"),
            ("asha", "Card layout", "As designed", "Title: 4 across, 0 down"),
            ("asha", "Photo 1 removed", "New toilet", ""),
        ])

    def test_project_settings_get_one_line_each(self):
        project = self.month.project_report
        target = project.project_deliverables.get()
        shown = self.month.work_progress.filter(parameter__name="Toilets Completed").first().parameter

        save_project_settings(project, {
            "parameters": [shown.id], "wording": {"title": "Monthly card"}, "names": {"parameter:%d" % shown.id: "Toilets"},
            "targets": {str(target.id): {"target_value": "300", "unit": "toilets"}}}, self.clerk)
        update_project(self.clerk, project, {"period": {"start": "2026-02", "end": "2026-03"}})

        self.assertEqual(self.lines(kind="setting"), [
            ("asha", "Target · One Home One Toilet", "226", "300 toilets"),
            ("asha", "Work progress rows on the card", "Factsheets Assigned; Toilets Completed", "Toilets Completed"),
            ("asha", "Wording · Monthly Progress Updates", "Monthly Progress Updates", "Monthly card"),
            ("asha", "Name on the card · Toilets Completed", "", "Toilets"),
            ("asha", "Period, slums and deliverables",
             "Feb 2026 to Feb 2026 · Gholai Nagar; Shastri Nagar; One Home One Toilet",
             "Feb 2026 to Mar 2026 · Gholai Nagar; Shastri Nagar; One Home One Toilet"),
        ])

    def test_steps_get_lines(self):
        self.make_ready()
        version = self.finish(note="Sent")
        copy_into_draft(version, self.clerk)

        self.assertEqual([(event.kind, event.version, event.label) for event in DonorCardEvent.objects.order_by("id")], [
            ("finish", 1, "Finished as version 1"), ("pdf", 1, "PDF of version 1"),
            ("copy", 1, "Version 1 copied into the draft")])

    def test_a_download_and_a_failed_pdf_get_lines(self):
        self.make_ready()
        self.finish()
        self.client.force_login(self.user)
        base = "/reports/donor-report/%d/" % self.month.id

        with mock.patch(FETCH, return_value=b"%PDF"):
            self.client.get(base + "versions/1/pdf/")
        with mock.patch(SEND, return_value=UNREACHABLE):
            self.client.post(base + "check-pdf/", '{"page": 100}', content_type="application/json")

        self.assertEqual(self.lines(kind="pdf")[1:], [
            ("shelter", "PDF of version 1 downloaded", "", "Made"),
            ("shelter", "PDF of the draft", "", "The PDF service could not be reached.")])

    def test_a_change_and_its_line_are_saved_together_or_not_at_all(self):
        row = self.month.deliverable_achievements.get()

        with mock.patch("reports.services.donor_history.save_all", side_effect=RuntimeError), \
                self.assertRaises(RuntimeError), transaction.atomic():
            self.save({"values": {"deliverable:%d" % row.id: "9"}})

        row.refresh_from_db()
        self.assertEqual((row.value, self.lines()), (0, []))

    def test_lines_cannot_be_changed_or_deleted(self):
        self.save({"remarks": "x"})
        event = DonorCardEvent.objects.get()

        event.after = "y"
        for action in (event.save, event.delete, DonorCardEvent.objects.all().delete,
                       lambda: DonorCardEvent.objects.update(after="y")):
            with self.assertRaises(AppendOnlyError):
                action()
        self.assertEqual(self.lines(), [("asha", "Remarks", "", "x")])

    def test_the_history_outlives_the_project_and_the_user(self):
        self.save({"remarks": "x"})

        self.month.project_report.delete()
        self.clerk.delete()

        self.assertEqual(self.lines(), [("asha", "Remarks", "", "x")])
        self.assertEqual(SponsorProjectMonthlyReportDetails.objects.count(), 0)

    def test_typing_in_one_box_shows_as_one_line(self):
        row = self.month.deliverable_achievements.get()
        for value in ("2", "22", "226"):
            self.save({"values": {"deliverable:%d" % row.id: value}})
        self.save({"values": {"deliverable:%d" % row.id: "230"}}, self.user)

        rows, older = donor_history.history(self.month)

        self.assertEqual([(line["who"], line["before"], line["after"]) for line in rows],
                         [("shelter", "226", "230"), ("asha", "0", "226")])
        self.assertEqual(DonorCardEvent.objects.count(), 4)

    def test_changes_more_than_ten_minutes_apart_stay_apart(self):
        key = "deliverable:%d" % self.month.deliverable_achievements.get().id
        now = timezone.now()
        for minutes, before, after in ((30, 0, 5), (5, 5, 6), (1, 6, 7)):
            donor_history.log_month(self.month, "number", self.clerk, field=key, label="Toilets", before=before,
                                    after=after, at=now - timedelta(minutes=minutes))

        self.assertEqual([(line["before"], line["after"]) for line in donor_history.history(self.month)[0]],
                         [("5", "7"), ("0", "5")])


    def test_a_line_never_joins_across_another_person_or_a_finish(self):
        key = "deliverable:%d" % self.month.deliverable_achievements.get().id
        for user, before, after in ((self.clerk, 5, 6), (self.user, 6, 7), (self.clerk, 7, 5)):
            donor_history.log_month(self.month, "number", user, field=key, before=before, after=after)
        donor_history.log_month(self.month, "finish", self.clerk, version=1)
        donor_history.log_month(self.month, "number", self.clerk, field=key, before=5, after=12)

        self.assertEqual([(line["before"], line["after"]) for line in donor_history.history(self.month, numbers_only=True)[0]], [("5", "12"), ("7", "5"), ("6", "7"), ("5", "6")])

    def test_the_box_says_when_there_are_older_lines(self):
        for number in range(4):
            donor_history.log_month(self.month, "setting", self.clerk, label="Line %d" % number)

        rows, older = donor_history.history(self.month, most=3)
        self.assertEqual((len(rows), older), (3, True))
        self.assertEqual((len(donor_history.history(self.month, most=4)[0]), donor_history.history(self.month, most=4)[1]),
                         (4, False))


class HistoryBoxTests(VersionTestCase):
    def setUp(self):
        super().setUp()
        self.url = "/reports/donor-report/%d/history/" % self.month.id

    def test_the_box_shows_everything_or_numbers_only(self):
        self.client.force_login(self.user)
        self.set_value("5")
        save_project_settings(self.month.project_report, {"wording": {"title": "Card"}}, self.user)
        donor_history.log(None, "setting", self.user, label="Icon · Toilet (every project)")

        everything = self.client.get(self.url).json()["rows"]
        numbers = self.client.get(self.url, {"show": "numbers"}).json()["rows"]

        self.assertEqual([row["label"] for row in everything],
                         ["Icon · Toilet (every project)", "Wording · Monthly Progress Updates", "One Home One Toilet"])
        self.assertEqual([row["label"] for row in numbers], ["One Home One Toilet"])

    def test_another_projects_history_is_not_shown(self):
        self.client.force_login(self.user)
        other = type(self.month.project_report).objects.create(
            sponsor_project=self.month.project_report.sponsor_project, start_month=self.month.month, end_month=self.month.month)
        donor_history.log(other, "setting", self.user, label="Theirs")

        self.assertEqual(self.client.get(self.url).json()["rows"], [])

    def test_only_staff_see_it(self):
        self.client.force_login(User.objects.create_user("visitor", password="x"))
        self.assertNotEqual(self.client.get(self.url).status_code, 200)

    def test_it_is_never_on_the_card(self):
        self.set_value("5")
        save_draft(self.month, {"remarks": "Secret draft"}, seen_mark(self.month), self.user)
        save_draft(self.month, {"remarks": "Final"}, seen_mark(self.month), self.user)

        for for_pdf in (False, True):
            self.assertNotIn("Secret draft", card_html(card_data(self.month), for_pdf=for_pdf))

    def test_each_box_says_who_changed_it_last(self):
        row = self.month.deliverable_achievements.get()
        save_draft(self.month, {"values": {"deliverable:%d" % row.id: "5"}}, seen_mark(self.month), self.user)
        self.client.force_login(self.user)

        self.assertContains(self.client.get("/reports/donor-report/%d/" % self.month.id), 'title="Last changed by shelter, ')


class CarriedNumbersTests(CardTestCase):
    def test_numbers_brought_from_the_month_before_say_so(self):
        first, second = make_months(end=date(2026, 3, 1))
        first.deliverable_achievements.update(value=180)

        carry_forward(second, User.objects.get(username="shelter"))

        event = DonorCardEvent.objects.get()
        self.assertEqual((event.monthly_report_id, event.source, event.before, event.after), (second.id, "earlier", "0", "180"))


class AdminHistoryTests(VersionTestCase):
    """The admin can change the same numbers; those saves write a line too."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def test_a_number_changed_on_its_own_admin_page(self):
        row = self.month.beneficiary_values.get(indicator__name="Female Beneficiaries")

        response = self.client.post("/accounts/reports/sponsorprojectmonthlybeneficiaryvalue/%d/change/" % row.id, {
            "monthly_report": self.month.id, "indicator": row.indicator_id, "value": "31"})

        self.assertEqual(response.status_code, 302)
        event = DonorCardEvent.objects.get()
        self.assertEqual((event.kind, event.source, event.who, event.field, event.label, event.before, event.after),
                         ("number", "admin", "shelter", "beneficiary:%d" % row.id, "Female Beneficiaries", "0", "31"))

    def month_form(self, **changes):
        """The month's admin form as the page itself would send it back."""
        page = self.client.get("/accounts/reports/sponsorprojectmonthlyreportdetails/%d/change/" % self.month.id)
        fields = {}
        forms = [page.context["adminform"].form]
        for inline in page.context["inline_admin_formsets"]:
            forms += [inline.formset.management_form] + list(inline.formset.forms)
        for form in forms:
            for field in form:
                value = field.value()
                fields[field.html_name] = "" if value is None or field.name == "image" else value
        fields.update(changes)
        return self.client.post("/accounts/reports/sponsorprojectmonthlyreportdetails/%d/change/" % self.month.id, fields)

    def test_numbers_remarks_and_status_changed_on_the_months_admin_page(self):
        response = self.month_form(**{"work_progress-0-value": "12", "remarks": "From the admin", "status": "completed"})

        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["errors"])
        self.assertEqual({(event.kind, event.before, event.after) for event in DonorCardEvent.objects.all()},
                         {("number", "0", "12"), ("remarks", "", "From the admin"), ("status", "Draft", "Completed")})

    def test_saving_the_month_unchanged_writes_nothing(self):
        self.assertEqual(self.month_form().status_code, 302)
        self.assertEqual(DonorCardEvent.objects.count(), 0)

    def test_the_history_is_read_only_in_the_admin(self):
        self.set_value("5")
        event = DonorCardEvent.objects.get()

        self.assertContains(self.client.get("/accounts/reports/donorcardevent/"), "One Home One Toilet")
        self.assertEqual(self.client.get("/accounts/reports/donorcardevent/add/").status_code, 403)
        self.assertEqual(self.client.post("/accounts/reports/donorcardevent/%d/delete/" % event.id, {"post": "yes"}).status_code, 403)

    def test_a_deleted_month_leaves_a_line(self):
        self.client.post("/accounts/reports/sponsorprojectmonthlyreportdetails/%d/delete/" % self.month.id, {"post": "yes"})

        self.assertEqual(SponsorProjectMonthlyReportDetails.objects.count(), 0)
        self.assertIn("Deleted · Feb 2026", DonorCardEvent.objects.get().label)
