"""Saving a month's draft from the editor."""

from datetime import date

from django.test import TestCase

from reports.models import SponsorProjectMonthlyReportDetails, WorkProgressParameter
from reports.services.donor_card import (
    StaleDraft, card_data, editor_data, save_draft, save_project_settings, seen_mark,
)
from reports.services.monthly_report_service import initialize_monthly_work_progress
from reports.tests.support import add_photo_row, make_month, make_months


class SaveDraftTests(TestCase):
    def setUp(self):
        self.month = make_month()
        self.achievement = self.month.deliverable_achievements.get()
        self.cell = self.month.work_progress.order_by("id").first()
        self.people = self.month.beneficiary_values.order_by("id").first()

    def save(self, payload, month=None):
        month = month or self.month
        return save_draft(month, payload, seen_mark(month))

    def test_values_are_written_to_their_rows(self):
        problems = self.save({"values": {
            "deliverable:%d" % self.achievement.id: "226",
            "work:%d" % self.cell.id: 23,
            "beneficiary:%d" % self.people.id: " 189 ",
        }, "remarks": "Done."})

        for row in (self.achievement, self.cell, self.people, self.month):
            row.refresh_from_db()
        self.assertEqual(problems, {})
        self.assertEqual((self.achievement.value, self.cell.value, self.people.value), (226, 23, 189))
        self.assertEqual(self.month.remarks, "Done.")

    def test_a_bad_number_is_refused_and_the_rest_saved(self):
        bad = "deliverable:%d" % self.achievement.id
        problems = self.save({"values": {bad: "12a", "beneficiary:%d" % self.people.id: "5"}})

        self.achievement.refresh_from_db()
        self.people.refresh_from_db()
        self.assertEqual(problems, {bad: "One Home One Toilet: whole numbers only, from 0 to 999,999."})
        self.assertEqual((self.achievement.value, self.people.value), (0, 5))

    def test_negative_decimal_and_huge_numbers_are_refused(self):
        key = "work:%d" % self.cell.id
        for value in ("-1", "2.5", "10000000", "", None, True, [1]):
            self.assertIn("whole numbers only, from 0 to 999,999.", self.save({"values": {key: value}})[key], value)
            self.month.refresh_from_db()

    def test_a_row_of_another_month_is_never_written(self):
        first, second = make_months_again()
        foreign = second.deliverable_achievements.get()

        problems = save_draft(first, {"values": {"deliverable:%d" % foreign.id: "77", "nonsense:1": "5", "work": "5"}},
                              seen_mark(first))

        foreign.refresh_from_db()
        self.assertEqual(problems, {})
        self.assertEqual(foreign.value, 0)

    def test_someone_elses_save_refuses_mine(self):
        mine = seen_mark(self.month)
        self.save({"remarks": "Theirs"})

        with self.assertRaises(StaleDraft):
            save_draft(self.month, {"remarks": "Mine"}, mine)

        self.month.refresh_from_db()
        self.assertEqual(self.month.remarks, "Theirs")

    def test_every_save_moves_the_seen_mark(self):
        before = seen_mark(self.month)
        self.save({"remarks": "x"})

        self.assertNotEqual(seen_mark(self.month), before)

    def test_editing_a_completed_month_makes_it_a_draft(self):
        SponsorProjectMonthlyReportDetails.objects.filter(id=self.month.id).update(status="completed")
        self.month.refresh_from_db()

        self.save({"remarks": "One more thing"})

        self.month.refresh_from_db()
        self.assertEqual(self.month.status, "draft")

    def test_long_remarks_and_captions_are_refused(self):
        photo = add_photo_row(self.month, "Toilet")

        problems = self.save({"remarks": "x" * 1001, "captions": {str(photo.id): "y" * 61}})

        photo.refresh_from_db()
        self.month.refresh_from_db()
        self.assertEqual(problems, {"remarks": "Remarks: at most 1000 characters. This has 1001.",
                                    "caption:%d" % photo.id: "Photo caption: at most 60 characters. This has 61."})
        self.assertEqual((photo.caption, self.month.remarks), ("Toilet", None))

    def test_captions_are_saved_for_this_months_photos_only(self):
        photo = add_photo_row(self.month, "")

        self.save({"captions": {str(photo.id): "  Gholai Nagar — toilet ", "999999": "x"}})

        photo.refresh_from_db()
        self.assertEqual(photo.caption, "Gholai Nagar — toilet")

    def test_photo_order_and_position_are_kept(self):
        first, second = add_photo_row(self.month, "A"), add_photo_row(self.month, "B")

        self.save({"photo_order": [second.id, first.id, 999999],
                   "photo_positions": {str(first.id): [20, 80], str(second.id): [500, "x"], "999999": [1, 1]}})

        photos = card_data(self.month)["photos"]
        self.assertEqual([(photo["caption"], photo["slot"], photo["position"]) for photo in photos],
                         [("B", 1, "50% 50%"), ("A", 2, "20% 80%")])

    def test_moving_one_photo_keeps_the_others_where_they_were(self):
        first, second = add_photo_row(self.month, "A"), add_photo_row(self.month, "B")
        self.save({"photo_positions": {str(first.id): [20, 80]}})

        self.save({"photo_positions": {str(second.id): [0, 100]}})

        self.assertEqual([photo["position"] for photo in card_data(self.month)["photos"]], ["20% 80%", "0% 100%"])

    def test_a_payload_that_is_not_a_dict_saves_nothing(self):
        self.assertEqual(self.save(["x"]), {})
        self.assertEqual(self.save({"values": "x", "captions": 3, "remarks": 5, "photo_order": "a", "photo_positions": []}), {})


def make_months_again():
    """Two projects cannot be built by make_months twice; reuse the one project with a second month."""
    month = SponsorProjectMonthlyReportDetails.objects.get()
    from reports.services.monthly_report_service import initialize_deliverables
    second = SponsorProjectMonthlyReportDetails.objects.create(project_report=month.project_report, month=date(2026, 3, 1))
    initialize_deliverables(second)
    return month, second


class EditorDataTests(TestCase):
    def test_previous_month_values_come_back_as_hints(self):
        january, february = make_months(start=date(2026, 1, 1), end=date(2026, 2, 1))
        old = january.deliverable_achievements.get()
        old.value = 180
        old.save()
        january.work_progress.update(value=7)
        january.beneficiary_values.update(value=40)

        data = editor_data(february)

        now = february.deliverable_achievements.get()
        cell = february.work_progress.first()
        people = february.beneficiary_values.first()
        self.assertEqual(data["previous"]["deliverable:%d" % now.id], 180)
        self.assertEqual(data["previous"]["work:%d" % cell.id], 7)
        self.assertEqual(data["previous"]["beneficiary:%d" % people.id], 40)
        self.assertEqual(data["seen"], seen_mark(february))
        self.assertEqual(data["card"]["month"], "Feb 2026")

    def test_the_first_month_has_no_hints(self):
        self.assertEqual(editor_data(make_month())["previous"], {})

    def test_internal_rows_hold_only_unshown_parameters(self):
        month = make_month()
        shown = WorkProgressParameter.objects.get(name="Toilets Completed")
        save_project_settings(month.project_report, {"parameters": [shown.id]})

        data = editor_data(month)

        self.assertEqual([row["name"] for row in data["card"]["work"]["rows"]], ["Toilets Completed"])
        self.assertEqual([row["name"] for row in data["internal_rows"]], ["Factsheets Assigned"])
        self.assertEqual(len(data["internal_rows"][0]["cells"]), 2)


class CarryForwardTests(TestCase):
    """Numbers on the card are totals so far, so an untouched month starts from the month before."""

    def setUp(self):
        from reports.services.donor_card import carry_forward
        self.carry_forward = carry_forward
        self.january, self.february = make_months(start=date(2026, 1, 1), end=date(2026, 2, 1))

    def fill_january(self):
        self.january.deliverable_achievements.update(value=180)
        self.january.work_progress.update(value=7)
        self.january.beneficiary_values.update(value=40)

    def test_an_untouched_month_starts_from_the_month_before(self):
        self.fill_january()

        brought = self.carry_forward(self.february)

        self.assertEqual(brought, "Jan 2026")
        self.assertEqual(self.february.deliverable_achievements.get().value, 180)
        self.assertEqual(set(self.february.work_progress.values_list("value", flat=True)), {7})
        self.assertEqual(set(self.february.beneficiary_values.values_list("value", flat=True)), {40})

    def test_each_row_takes_its_own_rows_value(self):
        first, second = self.january.work_progress.order_by("id")[:2]
        first.value, second.value = 3, 9
        first.save()
        second.save()

        self.carry_forward(self.february)

        self.assertEqual(self.february.work_progress.get(location=first.location, parameter=first.parameter).value, 3)
        self.assertEqual(self.february.work_progress.get(location=second.location, parameter=second.parameter).value, 9)

    def test_a_month_already_started_is_left_alone(self):
        self.fill_january()
        row = self.february.work_progress.first()
        row.value = 2
        row.save()

        self.assertEqual(self.carry_forward(self.february), "")
        self.assertEqual(self.february.deliverable_achievements.get().value, 0)

    def test_a_month_with_remarks_or_a_version_is_left_alone(self):
        self.fill_january()
        self.february.remarks = "Nothing this month."
        self.february.save()

        self.assertEqual(self.carry_forward(self.february), "")

    def test_a_month_is_brought_forward_once_and_never_mixes_two_months(self):
        """The third month takes January's totals; when February is typed later, its numbers do not land beside them."""
        first, second = self.january.work_progress.order_by("id")[:2]
        type(first).objects.filter(pk=first.pk).update(value=10)
        march = SponsorProjectMonthlyReportDetails.objects.create(
            project_report=self.january.project_report, month=date(2026, 3, 1))
        initialize_monthly_work_progress(march)
        self.assertEqual(self.carry_forward(march), "Jan 2026")
        self.february.work_progress.filter(location=second.location, parameter=second.parameter).update(value=7)

        self.assertEqual(self.carry_forward(march), "")

        self.assertEqual(sorted(march.work_progress.values_list("value", flat=True))[-2:], [0, 10])

    def test_an_old_number_over_the_limit_is_brought_forward_whole(self):
        self.fill_january()
        self.january.deliverable_achievements.update(value=1500000)

        self.carry_forward(self.february)

        self.assertEqual(self.february.deliverable_achievements.get().value, 1500000)

    def test_the_first_month_and_an_empty_month_before_bring_nothing(self):
        self.assertEqual(self.carry_forward(self.january), "")
        self.assertEqual(self.carry_forward(self.february), "")

    def test_the_month_before_is_the_latest_one_with_numbers(self):
        self.fill_january()
        march = SponsorProjectMonthlyReportDetails.objects.create(
            project_report=self.january.project_report, month=date(2026, 3, 1))
        from reports.services.monthly_report_service import initialize_deliverables
        initialize_deliverables(march)

        self.assertEqual(self.carry_forward(march), "Jan 2026")
        self.assertEqual(march.deliverable_achievements.get().value, 180)
