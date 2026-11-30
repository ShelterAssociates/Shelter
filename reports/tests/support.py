"""Shared fixtures for the donor report card tests."""

import io
from datetime import date

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from PIL import Image

from reports.models import (
    BeneficiaryIndicator,
    Deliverable,
    SponsorProjectDeliverable,
    SponsorProjectMonthlyPhoto,
    SponsorProjectReportDetails,
    WorkProgressParameter,
)
from reports.services.donor_card import card_html
from reports.services.monthly_report_service import (
    initialize_beneficiary_values,
    initialize_deliverables,
    initialize_monthly_work_progress,
)
from sponsor.models import Sponsor, SponsorProject
from survey.tests.support import make_city, make_slum

def image_bytes(size=(40, 30), mode="RGB", image_format="JPEG", colour=(120, 140, 160), exif=None):
    buffer = io.BytesIO()
    options = {"exif": exif} if exif else {}
    Image.new(mode, size, colour).save(buffer, image_format, **options)
    return buffer.getvalue()


def make_months(start=date(2026, 2, 1), end=date(2026, 2, 1), sponsor=True, target=226):
    """A project like the HDFC Life one; returns its monthly reports, oldest first, every row created."""
    admin = User.objects.create_superuser("shelter", "s@example.org", "x")
    donor = Sponsor.objects.create(organization_name="HDFCLife", address="Pune", user=admin) if sponsor else None
    project = SponsorProject.objects.create(
        name="Toilet facilitation HDFC Life 2025_26", project_type="1", funds_sponsored=100, status="2",
        created_by=admin, sponsor=donor,
    )
    city = make_city()
    WorkProgressParameter.objects.create(name="Toilets Completed")
    WorkProgressParameter.objects.create(name="Factsheets Assigned")
    BeneficiaryIndicator.objects.create(name="Households Benefited")
    BeneficiaryIndicator.objects.create(name="Female Beneficiaries")
    deliverable = Deliverable.objects.create(name="One Home One Toilet", abbrevation="OHOT")
    report = SponsorProjectReportDetails.objects.create(sponsor_project=project, start_month=start, end_month=end)
    SponsorProjectDeliverable.objects.create(project_report=report, deliverable=deliverable, target_value=target)
    report.project_locations.add(make_slum(city, "Shastri Nagar", "SN1"), make_slum(city, "Gholai Nagar", "GN1"))
    months = list(report.monthly_reports.order_by("month"))
    for month in months:
        initialize_monthly_work_progress(month)
        initialize_beneficiary_values(month)
        initialize_deliverables(month)
    return months


def make_month(**options):
    return make_months(**options)[0]


def add_photo_row(month, caption=""):
    photo = SponsorProjectMonthlyPhoto(monthly_report=month, caption=caption)
    photo.image.save("photo.jpg", ContentFile(image_bytes()))
    return photo


def draw(card, for_pdf=False):
    return card_html(card, for_pdf)
