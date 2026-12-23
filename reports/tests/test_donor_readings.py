"""Every reading of the records goes into the History, and old months typed by hand are only read, never filled."""

from datetime import date

from django.test import override_settings

from reports.models import DonorCardEvent, MonthlyFigure, SponsorProjectReportDetails, WorkProgressParameter
from reports.services import autofill, donor_readings
from reports.services.monthly_report_service import initialize_monthly_work_progress
from reports.tests.test_donor_autofill import NOV, AutofillCase
from verification.tests.support import DAY

OCT = date(2026, 10, 1)


def readings(month, **filters):
    return DonorCardEvent.objects.filter(monthly_report=month, kind="reading", **filters)


@override_settings(DONOR_CARD_AUTOFILL=True)
class ReadingTests(AutofillCase):
    def setUp(self):
        super().setUp()
        self.house("1", listed=True, agreement=DAY(2026, 10, 2), p1=DAY(2026, 10, 9), completed=DAY(2026, 11, 5))
        self.house("2", listed=True, agreement=DAY(2026, 11, 2))

    def months(self, today, **project):
        project = self.make_project(self.sponsor_project, self.slum, **project) if project else self.project
        return [month.month for month in autofill.months_to_fill(project, today)]

    def test_whole_period_is_read_while_running(self):
        months = self.months(date(2026, 12, 1), start=date(2026, 4, 1), end=date(2027, 3, 1))

        self.assertEqual(months, [date(2026, number, 1) for number in range(4, 12)])

    def test_watching_stops_a_month_after_the_end(self):
        self.assertEqual(self.months(date(2027, 1, 20)), [OCT, NOV, date(2026, 12, 1)])
        self.assertEqual(self.months(date(2027, 2, 1)), [])

    def test_first_reading_writes_every_box_with_its_mode(self):
        self.fill()

        lines = readings(self.month)
        self.assertTrue(lines.filter(field=self.key("agreements"), before="", after="2").exists())
        self.assertEqual(set(lines.values_list("before", flat=True)), {""})
        self.assertEqual(donor_readings.mode(self.month), donor_readings.FILLS)
        self.assertEqual(lines.first().who, "Nightly job")

    def test_same_records_twice_write_one_reading(self):
        self.fill()
        count = readings(self.month).count()

        self.fill()

        self.assertEqual(readings(self.month).count(), count)

    def test_changed_box_writes_before_and_after(self):
        self.fill()
        count = readings(self.month).count()
        self.house("3", listed=True, agreement=DAY(2026, 11, 28))

        self.fill()

        new = readings(self.month).order_by("id")[count:]
        self.assertEqual([(line.field, line.before, line.after) for line in new], [(self.key("agreements"), "2", "3")])
        self.assertEqual(donor_readings.last_readings(self.month)[self.key("agreements")].after, "3")

    def test_old_typed_draft_is_read_only_even_a_typed_zero(self):
        october = self.project.monthly_reports.get(month=OCT)
        initialize_monthly_work_progress(october)
        october.work_progress.filter(parameter=self.parameters["agreements"]).update(value=0)
        october.work_progress.filter(parameter=self.parameters["completed"]).update(value=5)
        type(october).objects.filter(pk=october.pk).update(remarks="Typed by hand before auto-fill.")
        october.refresh_from_db()

        self.fill()

        self.assertEqual(donor_readings.mode(october), donor_readings.READ_ONLY)
        self.assertEqual((self.value("agreements", october), self.value("completed", october)), (0, 5))
        self.assertFalse(DonorCardEvent.objects.filter(monthly_report=october, kind="number").exists())
        self.assertFalse(MonthlyFigure.objects.filter(monthly_report=october).exists())
        self.assertTrue(readings(october, field=self.key("agreements", october), after="1").exists())

    def test_month_filled_before_this_change_keeps_filling(self):
        october = self.project.monthly_reports.get(month=OCT)
        type(october).objects.filter(pk=october.pk).update(remarks="Worked on.")
        MonthlyFigure.objects.create(monthly_report=october, line=self.line("agreements"), rule="agreements")

        self.fill()

        self.assertEqual(donor_readings.mode(october), donor_readings.FILLS)
        self.assertEqual(self.value("agreements", october), 1)

    def test_finished_month_gets_readings_but_card_unchanged(self):
        self.fill()
        self.month.versions.create(number=1, snapshot={}, created_by=self.admin)
        type(self.month).objects.filter(pk=self.month.pk).update(status="completed")
        self.house("3", listed=True, agreement=DAY(2026, 11, 28))

        self.fill()

        self.assertEqual((self.value("agreements"), self.month.status), (2, "completed"))
        self.assertTrue(readings(self.month, field=self.key("agreements"), before="2", after="3").exists())

    def test_read_only_and_finished_months_get_no_new_rows(self):
        october = self.project.monthly_reports.get(month=OCT)
        initialize_monthly_work_progress(october)
        type(october).objects.filter(pk=october.pk).update(remarks="Typed by hand.")
        self.fill()
        added = WorkProgressParameter.objects.create(name="Added later", rule="agreements")
        rows = october.work_progress.count()

        self.fill()

        self.assertEqual(october.work_progress.count(), rows)
        self.assertTrue(self.month.work_progress.filter(parameter=added).exists())

    def test_mode_is_decided_once(self):
        self.fill()
        type(self.month).objects.filter(pk=self.month.pk).update(remarks="Typed later.")

        autofill.fill_project(SponsorProjectReportDetails.objects.get(pk=self.project.pk), date(2027, 1, 5))

        self.assertEqual(donor_readings.mode(self.month), donor_readings.FILLS)


class SwitchedOffTests(AutofillCase):
    @override_settings(DONOR_CARD_AUTOFILL=False)
    def test_switched_off_writes_nothing(self):
        self.house("1", listed=True, agreement=DAY(2026, 10, 2))

        self.fill()

        self.assertFalse(DonorCardEvent.objects.filter(kind="reading").exists())
