"""Opening a month in the admin gives it every row it should have; rows are never typed in by hand."""

from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase

from reports.models import (
    BeneficiaryIndicator,
    Deliverable,
    SponsorProjectDeliverable,
    SponsorProjectMonthlyBeneficiaryValue,
    SponsorProjectMonthlyDeliverableAchievement,
    SponsorProjectMonthlyWorkProgress,
    SponsorProjectReportDetails,
    WorkProgressParameter,
)
from sponsor.models import Sponsor, SponsorProject
from survey.tests.support import make_city, make_slum


class MonthlyReportAdminTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("shelter", "s@example.org", "x")
        self.client.force_login(self.admin)
        sponsor = Sponsor.objects.create(organization_name="WP&E", address="Pune", user=self.admin)
        project = SponsorProject.objects.create(
            name="Toilet facilitation", project_type="1", funds_sponsored=100, status="2",
            created_by=self.admin, sponsor=sponsor,
        )
        city = make_city()
        self.report = SponsorProjectReportDetails.objects.create(
            sponsor_project=project, start_month=date(2026, 11, 1), end_month=date(2026, 11, 1),
        )
        self.report.project_locations.add(make_slum(city, "Lokmanya Nagar", "LN1"), make_slum(city, "Shastri Nagar", "SN1"))
        self.month = self.report.monthly_reports.get()

    def open_month(self):
        return self.client.get("/accounts/reports/sponsorprojectmonthlyreportdetails/%s/change/" % self.month.pk)

    def test_opening_a_month_adds_rows_for_items_created_after_the_project(self):
        WorkProgressParameter.objects.create(name="Toilets Completed")
        WorkProgressParameter.objects.create(name="Total Agreements")
        BeneficiaryIndicator.objects.create(name="Female Beneficiaries")
        deliverable = Deliverable.objects.create(name="One Home One Toilet")
        SponsorProjectDeliverable.objects.create(project_report=self.report, deliverable=deliverable, target_value=50)

        self.assertEqual(self.open_month().status_code, 200)

        self.assertEqual(SponsorProjectMonthlyWorkProgress.objects.filter(monthly_report=self.month).count(), 4)
        self.assertEqual(SponsorProjectMonthlyBeneficiaryValue.objects.filter(monthly_report=self.month).count(), 1)
        self.assertEqual(SponsorProjectMonthlyDeliverableAchievement.objects.filter(monthly_report=self.month).count(), 1)

    def test_work_progress_rows_cannot_be_added_by_hand(self):
        response = self.open_month()

        inline = next(
            f for f in response.context["inline_admin_formsets"]
            if f.formset.model is SponsorProjectMonthlyWorkProgress
        )
        self.assertFalse(inline.has_add_permission)

    def test_values_already_entered_survive_opening_the_month(self):
        WorkProgressParameter.objects.create(name="Toilets Completed")
        self.open_month()
        SponsorProjectMonthlyWorkProgress.objects.filter(monthly_report=self.month).update(value=9)

        self.open_month()

        self.assertEqual(
            set(SponsorProjectMonthlyWorkProgress.objects.filter(monthly_report=self.month).values_list("value", flat=True)),
            {9},
        )
