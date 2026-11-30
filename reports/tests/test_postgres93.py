"""Production runs PostgreSQL 9.3, which has no INSERT ... ON CONFLICT (added in 9.5)."""

from datetime import date
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from reports.models import (
    BeneficiaryIndicator,
    Deliverable,
    SponsorProjectDeliverable,
    SponsorProjectMonthlyBeneficiaryValue,
    SponsorProjectMonthlyDeliverableAchievement,
    SponsorProjectMonthlyReportDetails,
    SponsorProjectMonthlyWorkProgress,
    SponsorProjectReportDetails,
    WorkProgressParameter,
)
from reports.services.monthly_report_service import (
    initialize_beneficiary_values,
    initialize_deliverables,
    initialize_monthly_work_progress,
)
from sponsor.models import Sponsor, SponsorProject
from survey.tests.support import make_city, make_slum
from utils.db_compat import match_server_features


def fake_connection(pg_version):
    return SimpleNamespace(
        vendor="postgresql",
        pg_version=pg_version,
        features=SimpleNamespace(supports_ignore_conflicts=True),
    )


class ServerFeatureTests(TestCase):
    def test_postgres_93_has_no_ignore_conflicts(self):
        conn = fake_connection(90324)
        match_server_features(sender=None, connection=conn)
        self.assertFalse(conn.features.supports_ignore_conflicts)

    def test_postgres_95_and_later_keep_ignore_conflicts(self):
        conn = fake_connection(90500)
        match_server_features(sender=None, connection=conn)
        self.assertTrue(conn.features.supports_ignore_conflicts)


def without_on_conflict():
    """Behave like the production server: Django must not emit ON CONFLICT."""
    return mock.patch.object(connection.features, "supports_ignore_conflicts", False)


class ReportsOnPostgres93Tests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("shelter", "s@example.org", "x")
        sponsor = Sponsor.objects.create(organization_name="HDFCLife", address="Pune", user=self.admin)
        self.project = SponsorProject.objects.create(
            name="Toilet facilitation", project_type="1", funds_sponsored=100, status="2",
            created_by=self.admin, sponsor=sponsor,
        )
        city = make_city()
        self.slums = [make_slum(city, "Lokmanya Nagar", "LN1"), make_slum(city, "Shastri Nagar", "SN1")]
        WorkProgressParameter.objects.create(name="Toilets built")
        WorkProgressParameter.objects.create(name="Households mapped")
        BeneficiaryIndicator.objects.create(name="Women reached")
        self.deliverable = Deliverable.objects.create(name="One Home One Toilet")

    def make_report(self):
        report = SponsorProjectReportDetails.objects.create(
            sponsor_project=self.project, start_month=date(2026, 1, 1), end_month=date(2026, 2, 1),
        )
        SponsorProjectDeliverable.objects.create(project_report=report, deliverable=self.deliverable)
        report.project_locations.add(*self.slums)
        return report

    def test_initializing_twice_adds_each_row_once(self):
        with without_on_conflict():
            report = self.make_report()
            monthly = report.monthly_reports.first()
            for run in range(2):
                initialize_monthly_work_progress(monthly)
                initialize_beneficiary_values(monthly)
                initialize_deliverables(monthly)

        self.assertEqual(SponsorProjectMonthlyWorkProgress.objects.filter(monthly_report=monthly).count(), 4)
        self.assertEqual(SponsorProjectMonthlyBeneficiaryValue.objects.filter(monthly_report=monthly).count(), 1)
        self.assertEqual(SponsorProjectMonthlyDeliverableAchievement.objects.filter(monthly_report=monthly).count(), 1)

    def test_initializing_keeps_values_already_entered(self):
        with without_on_conflict():
            monthly = self.make_report().monthly_reports.first()
            SponsorProjectMonthlyWorkProgress.objects.filter(monthly_report=monthly).update(value=7)
            initialize_monthly_work_progress(monthly)

        self.assertEqual(
            set(SponsorProjectMonthlyWorkProgress.objects.filter(monthly_report=monthly).values_list("value", flat=True)),
            {7},
        )

    def test_admin_adds_a_project_report_without_on_conflict(self):
        self.client.force_login(self.admin)
        with without_on_conflict(), CaptureQueriesContext(connection) as queries:
            response = self.client.post("/accounts/reports/sponsorprojectreportdetails/add/", {
                "sponsor_project": self.project.pk,
                "start_month": "2026-01-01",
                "end_month": "2026-03-01",
                "project_locations": [slum.pk for slum in self.slums],
                "project_deliverables-TOTAL_FORMS": "1",
                "project_deliverables-INITIAL_FORMS": "0",
                "project_deliverables-MIN_NUM_FORMS": "0",
                "project_deliverables-MAX_NUM_FORMS": "1000",
                "project_deliverables-0-deliverable": self.deliverable.pk,
                "project_deliverables-0-target_value": "50",
            })

        self.assertEqual(response.status_code, 302)
        self.assertFalse([q["sql"] for q in queries if "ON CONFLICT" in q["sql"]])
        self.assertEqual(SponsorProjectMonthlyReportDetails.objects.count(), 3)
        self.assertEqual(SponsorProjectMonthlyWorkProgress.objects.count(), 3 * 2 * 2)
        self.assertEqual(SponsorProjectMonthlyBeneficiaryValue.objects.count(), 3)
