"""Card settings on the project and the month, and the frozen versions of a month."""

from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.test import TestCase

from reports.models import SponsorProjectMonthlyReportVersion
from reports.tests.support import make_month


class CardModelTests(TestCase):
    def test_new_rows_start_with_empty_card_settings(self):
        month = make_month()

        self.assertEqual(month.card_settings, {})
        self.assertEqual(month.project_report.card_settings, {})

    def test_card_settings_come_back_as_saved(self):
        month = make_month()
        month.card_settings = {"layout": {"title": {"dx": 3, "dy": -2}}}
        month.save()
        month.refresh_from_db()

        self.assertEqual(month.card_settings["layout"]["title"], {"dx": 3, "dy": -2})

    def test_a_month_cannot_hold_the_same_version_number_twice(self):
        month = make_month()
        user = User.objects.get(username="shelter")
        SponsorProjectMonthlyReportVersion.objects.create(monthly_report=month, number=1, snapshot={}, created_by=user)

        with self.assertRaises(IntegrityError), transaction.atomic():
            SponsorProjectMonthlyReportVersion.objects.create(monthly_report=month, number=1, snapshot={}, created_by=user)

    def test_versions_list_newest_first(self):
        month = make_month()
        user = User.objects.get(username="shelter")
        for number in (1, 2, 3):
            SponsorProjectMonthlyReportVersion.objects.create(
                monthly_report=month, number=number, snapshot={"month": "Feb 2026"}, created_by=user)

        self.assertEqual([version.number for version in month.versions.all()], [3, 2, 1])

    def test_card_settings_are_not_typed_in_the_admin(self):
        month = make_month()
        self.client.force_login(User.objects.get(username="shelter"))

        for url in ("/accounts/reports/sponsorprojectmonthlyreportdetails/%d/change/" % month.id,
                    "/accounts/reports/sponsorprojectreportdetails/%d/change/" % month.project_report_id):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, 'name="card_settings"')
