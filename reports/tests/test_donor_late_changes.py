"""A number the records change after the month's first reading is highlighted until the data team has seen it."""

import json
from datetime import date

from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.test import override_settings

from reports.models import BeneficiaryIndicator, DonorCardEvent, SponsorProjectReportDetails
from reports.services import autofill, donor_figures, donor_readings
from reports.services.donor_card import month_state, save_draft, seen_mark
from reports.services.donor_setup import project_overview
from reports.services.monthly_report_service import initialize_monthly_work_progress
from reports.tests.test_donor_autofill import TODAY, AutofillCase
from verification.tests.support import DAY

OCT = date(2026, 10, 1)


def late(month):
    return donor_readings.late_changes(type(month).objects.get(pk=month.pk))


@override_settings(DONOR_CARD_AUTOFILL=True)
class LateChangeTests(AutofillCase):
    def setUp(self):
        super().setUp()
        self.house("1", listed=True, agreement=DAY(2026, 10, 2), p1=DAY(2026, 10, 9), completed=DAY(2026, 11, 5))
        self.house("2", listed=True, agreement=DAY(2026, 11, 2))
        self.fill()
        self.client.force_login(self.checker)

    def another(self, number, day=28):
        self.house(number, listed=True, agreement=DAY(2026, 11, day))
        self.fill()

    def seen(self, field="", user=None):
        if user is not None:
            self.client.force_login(user)
        return self.client.post("/reports/donor-report/%d/seen/" % self.month.id, json.dumps({"field": field}),
                                content_type="application/json")

    def finish(self):
        self.month.versions.create(number=1, snapshot={}, created_by=self.admin)
        type(self.month).objects.filter(pk=self.month.pk).update(status="completed")
        self.month.refresh_from_db()

    def test_first_reading_highlights_nothing(self):
        self.assertEqual(late(self.month), {})

    def test_untyped_box_change_is_highlighted_with_was_now_and_date(self):
        self.another("3")

        change = late(self.month)[self.key("agreements")]
        self.assertEqual((change["was"], change["now"]), (2, 3))
        self.assertTrue(change["words"].startswith("Changed from 2 to 3 on "), change["words"])
        self.assertEqual(self.value("agreements"), 3)

    def test_two_late_changes_show_the_oldest_was(self):
        self.another("3")
        self.another("4", day=29)

        change = late(self.month)[self.key("agreements")]
        self.assertEqual((change["was"], change["now"]), (2, 4))

    def test_typed_box_shows_records_now_and_keeps_the_number(self):
        save_draft(self.month, {"values": {self.key("agreements"): "44"}}, seen_mark(self.month), self.checker)
        self.another("3")

        self.assertEqual(self.value("agreements"), 44)
        self.assertTrue(late(self.month)[self.key("agreements")]["words"].startswith("Records now say 3 (card has 44)"))

    def test_seen_box_and_seen_all_clear_and_a_later_change_returns(self):
        self.another("3")
        self.assertEqual(self.seen(self.key("agreements")).status_code, 200)
        self.assertEqual(late(self.month), {})

        self.another("4", day=29)
        self.assertEqual(late(self.month)[self.key("agreements")]["was"], 3)
        answer = self.seen().json()

        self.assertEqual((answer["late"], answer["to_see"], late(self.month)), ({}, 0, {}))

    def test_tick_counts_as_seen(self):
        self.another("3")

        donor_figures.tick(self.month, self.line("agreements"), "agreements", self.checker)

        self.assertEqual(late(self.month), {})

    def test_a_tick_still_counts_after_the_job_takes_it_off(self):
        self.another("3")
        donor_figures.tick(self.month, self.line("agreements"), "agreements", self.checker)

        self.another("4", day=29)

        change = late(self.month)[self.key("agreements")]
        self.assertEqual((change["was"], change["now"]), (3, 4))

    def test_records_catching_up_with_a_typed_number_is_not_a_change(self):
        save_draft(self.month, {"values": {self.key("agreements"): "3"}}, seen_mark(self.month), self.checker)

        self.another("3")

        self.assertEqual(late(self.month), {})

    def test_seen_covers_only_what_the_page_showed(self):
        self.another("3")
        shown = late(self.month)[self.key("agreements")]["upto"]
        self.another("4", day=29)

        self.client.post("/reports/donor-report/%d/seen/" % self.month.id,
                         json.dumps({"field": "", "upto": shown}), content_type="application/json")

        change = late(self.month)[self.key("agreements")]
        self.assertEqual((change["was"], change["now"]), (3, 4))

    def test_a_line_the_editor_does_not_show_is_not_counted(self):
        hidden = BeneficiaryIndicator.objects.create(name="Not chosen", rule="individuals")
        SponsorProjectReportDetails.objects.filter(pk=self.project.pk).update(
            card_settings={"indicators": [self.people["over_60"].id]})
        self.house("3", listed=True, agreement=DAY(2026, 11, 28), completed=DAY(2026, 11, 29),
                   factsheet=DAY(2026, 11, 29), people={"Number of household members": 4})
        self.fill()

        fields = set(late(self.month))

        self.assertFalse(any(field.startswith("beneficiary:") and self.month.beneficiary_values.filter(
            id=int(field.split(":")[1]), indicator=hidden).exists() for field in fields))
        self.assertEqual(month_state(late_month(self.month))[1].count("change"), 1 if fields else 0)

    def test_tiles_take_a_fixed_number_of_queries(self):
        self.another("3")
        months = list(self.project.monthly_reports.values("id", "status", "project_report_id"))
        november = [month for month in months if month["id"] == self.month.id]
        october = self.project.monthly_reports.exclude(pk=self.month.pk).order_by("month").first()
        self.house("4", listed=True, agreement=DAY(2026, 10, 20))
        autofill.fill_project(SponsorProjectReportDetails.objects.get(pk=self.project.pk), TODAY, months=[october])

        with CaptureQueriesContext(connection) as one:
            donor_readings.late_by_month(november)
        with CaptureQueriesContext(connection) as many:
            found = donor_readings.late_by_month(months)

        self.assertEqual(len(found), 2)
        self.assertEqual(len(one), len(many))

    def test_seen_refused_to_staff_outside_the_data_team(self):
        self.another("3")
        staff = User.objects.create_user("office", password="x", is_staff=True)

        self.assertEqual(self.seen(self.key("agreements"), user=staff).status_code, 403)
        self.assertFalse(DonorCardEvent.objects.filter(kind="seen").exists())
        page = self.client.get("/reports/donor-report/%d/" % self.month.id).content.decode()
        self.assertIn("Changed from 2 to 3", page)
        self.assertNotIn("data-seen", page)

    def test_checker_sees_the_seen_buttons(self):
        self.another("3")

        page = self.client.get("/reports/donor-report/%d/" % self.month.id).content.decode()

        self.assertIn('data-seen="%s"' % self.key("agreements"), page)
        self.assertIn('Mark all seen (<span id="dc-late-button-count">1</span>)', page)

    def test_a_field_not_on_the_card_is_refused(self):
        self.assertEqual(self.seen("work:999999").status_code, 400)

    def test_seen_on_finished_month_keeps_it_finished(self):
        self.finish()
        self.another("3")
        self.month.refresh_from_db()
        mark = seen_mark(self.month)
        self.assertTrue(late(self.month)[self.key("agreements")]["words"].startswith(
            "Records now say 3; the card was finished with 2"))

        self.seen(self.key("agreements"))

        self.month.refresh_from_db()
        self.assertEqual((self.month.status, seen_mark(self.month), late(self.month)), ("completed", mark, {}))

    def test_box_off_the_card_is_not_counted(self):
        self.another("3")

        SponsorProjectReportDetails.objects.get(pk=self.project.pk).project_locations.remove(self.slum)

        self.assertEqual(late(self.month), {})

    def test_tile_counts_changes_to_see(self):
        self.another("3")
        tiles = {tile["month"]: tile["label"] for tile in project_overview(self.project)["months"]}

        self.assertEqual(month_state(late_month(self.month))[1], "Ready to check · 1 change to see")
        self.assertEqual(tiles["Nov 2026"], "Ready to check · 1 change to see")

    def test_finished_tile_counts_until_seen(self):
        self.finish()
        self.another("3")
        self.assertEqual(month_state(late_month(self.month))[1], "Completed v1 · 1 number changed since")

        self.seen()

        tiles = {tile["month"]: tile["label"] for tile in project_overview(self.project)["months"]}
        self.assertEqual((month_state(late_month(self.month))[1], tiles["Nov 2026"]), ("Completed v1", "Completed v1"))

    @override_settings(DONOR_CARD_AUTOFILL=False)
    def test_switched_off_shows_nothing(self):
        self.house("3", listed=True, agreement=DAY(2026, 11, 28))

        self.assertEqual(late(self.month), {})
        page = self.client.get("/reports/donor-report/%d/" % self.month.id).content.decode()
        self.assertNotIn("Changed from", page)
        self.assertIn('id="dc-late-summary" hidden', page.replace("\n", " "))


def late_month(month):
    return type(month).objects.get(pk=month.pk)


@override_settings(DONOR_CARD_AUTOFILL=True)
class ReadOnlyMonthTests(AutofillCase):
    def test_read_only_month_highlights_without_writing(self):
        october = self.project.monthly_reports.get(month=OCT)
        initialize_monthly_work_progress(october)
        type(october).objects.filter(pk=october.pk).update(remarks="Typed by hand.")
        self.house("1", listed=True, agreement=DAY(2026, 10, 2))
        self.fill()
        self.house("2", listed=True, agreement=DAY(2026, 10, 20))

        self.fill()

        self.assertEqual(self.value("agreements", october), 0)
        words = late(october)[self.key("agreements", october)]["words"]
        self.assertTrue(words.startswith("Records now say 2 (card has 0)"), words)
