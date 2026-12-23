from django.conf import settings
from django.db import models
from django.core.exceptions import ValidationError
from django.utils import timezone
from jsonfield import JSONField
from sponsor.models import SponsorProject
from master.models import Slum
import uuid

STATUS_CHOICES = (
    ("draft", "Draft"),
    ("completed", "Completed"),
)


# The figures reports/services/autofill.py can count from the synced records, for a donor card line.
RULE_CHOICES = (
    ("agreements", "Agreements signed and not cancelled"),
    ("material", "Households given phase 1 material"),
    ("completed", "Toilets completed"),
    ("building", "Toilets under construction"),
    ("factsheets", "Family factsheets filled"),
    ("activities", "Mobilization activities held"),
    ("attended", "Members present at mobilization activities"),
    ("cups", "Menstrual cups given"),
    ("individuals", "People in the homes completed"),
    ("male", "Men and boys in the homes completed"),
    ("female", "Women and girls in the homes completed"),
    ("disabled", "People with a disability in the homes completed"),
    ("over_60", "People over 60 in the homes completed"),
    ("under_5", "Children under 5 in the homes completed"),
)


def sponsor_project_photo_upload_path(instance, filename):
    """
    Upload path structure:
    sponsor_projects/<sponsor_project_id>/<YYYY-MM>/<unique_filename>
    """

    # generate safe unique filename
    ext = filename.split(".")[-1]
    filename = f"{uuid.uuid4()}.{ext}"

    project = instance.monthly_report.project_report.sponsor_project
    month = instance.monthly_report.month.strftime("%Y-%m")

    return f"sponsor_projects/{project.id}/{month}/{filename}"


# =================================================
# MASTER TABLES
# These define reusable indicators and deliverables.
# No transactional data should be stored here.
# =================================================


class Deliverable(models.Model):
    """
    Master table for project deliverables.
    Examples:
    - Spatial Mapping
    - One Home One Toilet
    - Menstrual Hygiene Management
    - Community Mobilization

    This table defines WHAT can be delivered.
    Actual targets and achievements are stored elsewhere.
    """

    name = models.CharField(max_length=255, unique=True)
    abbrevation = models.CharField(max_length=50, blank=True, null=True)
    description = models.TextField(blank=True, null=True)
    is_active = models.BooleanField(default=True)
    icon = models.ImageField(upload_to="deliverable_icons/", blank=True, null=True)

    rule = models.CharField(
        max_length=20, blank=True, default="", choices=RULE_CHOICES,
        help_text="Which figure from the records can fill this line. Empty: it is always typed.")

    class Meta:
        verbose_name = "Deliverable"
        verbose_name_plural = "08. Deliverables"

    def __str__(self):
        return self.name


class WorkProgressParameter(models.Model):
    """
    Master table for monthly work progress parameters.

    These represent operational activities tracked every month.
    Examples:
    - Total Agreements
    - Toilets Completed
    - Toilets Under Construction
    - Mobilization Activities Conducted

    These parameters are NOT fixed to a project or month.
    They are selected dynamically per month.
    """

    name = models.CharField(max_length=255, unique=True)
    description = models.TextField(blank=True, null=True)
    unit = models.CharField(max_length=50, blank=True, null=True)
    is_active = models.BooleanField(default=True)

    rule = models.CharField(
        max_length=20, blank=True, default="", choices=RULE_CHOICES,
        help_text="Which figure from the records can fill this line. Empty: it is always typed.")

    class Meta:
        verbose_name = "Work progress parameter"
        verbose_name_plural = "09. Work progress parameters"

    def __str__(self):
        return self.name


class BeneficiaryIndicator(models.Model):
    """
    Master table for beneficiary indicators.

    These represent who benefited from the project.
    Examples:
    - Total Households Benefited
    - Total Individuals Benefited
    - Female Beneficiaries
    - Disabled Beneficiaries

    Indicators are flexible and can change over time
    without changing the database schema.
    """

    name = models.CharField(max_length=255, unique=True)
    description = models.TextField(blank=True, null=True)
    unit = models.CharField(max_length=50, blank=True, null=True)
    is_active = models.BooleanField(default=True)
    icon = models.ImageField(
        upload_to="beneficiary_indicator_icons/", blank=True, null=True
    )

    rule = models.CharField(
        max_length=20, blank=True, default="", choices=RULE_CHOICES,
        help_text="Which figure from the records can fill this line. Empty: it is always typed.")

    class Meta:
        verbose_name = "Beneficiary indicator"
        verbose_name_plural = "10. Beneficiary indicators"

    def __str__(self):
        return self.name


# =================================================
# PROJECT LEVEL
# These models define project configuration.
# Data here changes rarely.
# =================================================


class SponsorProjectReportDetails(models.Model):
    """
    Project-level reporting configuration.

    This represents ONE sponsor project and defines:
    - Which slums are covered
    - Project duration (month-wise)
    - Which deliverables are part of the project

    No monthly data should be stored here.
    """

    sponsor_project = models.ForeignKey(
        SponsorProject, on_delete=models.CASCADE, related_name="project_reports"
    )

    project_locations = models.ManyToManyField(
        Slum, related_name="sponsor_project_reports"
    )

    # Stored as DateField but ALWAYS normalized to first day of month
    start_month = models.DateField()
    end_month = models.DateField()

    # Deliverables selected for this project with targets
    deliverables = models.ManyToManyField(
        Deliverable, through="SponsorProjectDeliverable", related_name="project_reports"
    )

    # Donor card: shown parameters and indicators, names, wording, layout
    card_settings = JSONField(default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Sponsor project report"
        verbose_name_plural = "01. Sponsor project reports"

    def clean(self):
        """
        Ensures:
        - Only month/year is meaningful
        - Start month is before end month
        """
        if self.start_month and self.start_month.day != 1:
            self.start_month = self.start_month.replace(day=1)
        if self.end_month and self.end_month.day != 1:
            self.end_month = self.end_month.replace(day=1)
        if self.start_month and self.end_month and self.start_month > self.end_month:
            raise ValidationError("Start month cannot be after end month")

    def __str__(self):
        return f"{self.sponsor_project} ({self.start_month.strftime('%m/%Y')} - {self.end_month.strftime('%m/%Y')})"


class SponsorProjectDeliverable(models.Model):
    """
    Intermediate table linking a project to its deliverables.

    Stores:
    - Deliverable target value
    - Unit of measurement

    Example:
    - Deliverable: Toilets Completed
    - Target: 500
    - Unit: Toilets
    """

    project_report = models.ForeignKey(
        SponsorProjectReportDetails,
        on_delete=models.CASCADE,
        related_name="project_deliverables",
    )

    deliverable = models.ForeignKey(Deliverable, on_delete=models.CASCADE)

    target_value = models.PositiveIntegerField(blank=True, null=True)
    unit = models.CharField(max_length=100, blank=True, null=True)

    class Meta:
        unique_together = ("project_report", "deliverable")
        verbose_name = "Project deliverable"
        verbose_name_plural = "02. Project deliverables"

    def __str__(self):
        return f"{self.project_report} | {self.deliverable.name}"


# =================================================
# MONTHLY LEVEL
# These models store transactional reporting data.
# This is the MOST important section.
# =================================================


class SponsorProjectMonthlyReportDetails(models.Model):
    """
    Monthly report header.

    One record per:
    - Project
    - Month

    Acts as the anchor for:
    - Work progress
    - Beneficiary data
    - Deliverable achievements
    - Photos
    """

    project_report = models.ForeignKey(
        SponsorProjectReportDetails,
        on_delete=models.CASCADE,
        related_name="monthly_reports",
    )

    # Always stored as first day of the month
    month = models.DateField()

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="draft")
    # Many-to-many for easy access to parameters,
    # actual values stored in through table
    work_parameters = models.ManyToManyField(
        WorkProgressParameter,
        through="SponsorProjectMonthlyWorkProgress",
        related_name="monthly_reports",
    )

    remarks = models.TextField(blank=True, null=True)

    # Donor card: this month's layout, photo order and photo positions
    card_settings = JSONField(default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("project_report", "month")
        indexes = [models.Index(fields=["project_report", "month"])]
        verbose_name = "Monthly report"
        verbose_name_plural = "03. Monthly reports"

    def clean(self):
        """
        Normalize month to first day to avoid duplicates like:
        2024-01-01 and 2024-01-15
        """
        if self.month and self.month.day != 1:
            self.month = self.month.replace(day=1)

    def __str__(self):
        return f"{self.month.strftime('%b %Y')} - {self.project_report.sponsor_project}"


# =================================================
# 4️⃣ MONTHLY TRANSACTIONAL TABLES
# =================================================


class SponsorProjectMonthlyWorkProgress(models.Model):
    """
    Stores location-wise monthly work progress values.

    Each row represents:
    - One month
    - One location
    - One parameter
    """

    monthly_report = models.ForeignKey(
        SponsorProjectMonthlyReportDetails,
        on_delete=models.CASCADE,
        related_name="work_progress",
    )

    location = models.ForeignKey(
        Slum, on_delete=models.CASCADE, related_name="monthly_work_progress"
    )

    parameter = models.ForeignKey(WorkProgressParameter, on_delete=models.CASCADE)

    value = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = ("monthly_report", "location", "parameter")
        indexes = [
            models.Index(fields=["monthly_report", "location"]),
            models.Index(fields=["parameter"]),
        ]
        verbose_name = "Monthly work progress"
        verbose_name_plural = "04. Monthly work progress"

    def __str__(self):
        return f"{self.monthly_report} | {self.location} | {self.parameter.name}"


class SponsorProjectMonthlyBeneficiaryValue(models.Model):
    """
    Stores month-wise beneficiary statistics.

    Flexible design allows:
    - New beneficiary types
    - Donor-specific reporting
    - No schema change

    Example:
    Month: Feb 2024
    Indicator: Female Beneficiaries
    Value: 340
    """

    monthly_report = models.ForeignKey(
        SponsorProjectMonthlyReportDetails,
        on_delete=models.CASCADE,
        related_name="beneficiary_values",
    )

    indicator = models.ForeignKey(BeneficiaryIndicator, on_delete=models.CASCADE)

    value = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = ("monthly_report", "indicator")
        indexes = [
            models.Index(fields=["monthly_report"]),
            models.Index(fields=["indicator"]),
        ]
        verbose_name = "Monthly beneficiary value"
        verbose_name_plural = "05. Monthly beneficiary values"

    def __str__(self):
        return f"{self.monthly_report} | {self.indicator.name}"


class SponsorProjectMonthlyDeliverableAchievement(models.Model):
    """
    Stores month-wise deliverable achievements.

    This is the ONLY place where achievement numbers are entered.
    Project-level achievement is always calculated by summing this table.

    Example:
    Month: Mar 2024
    Deliverable: Toilets Completed
    Value: 40
    """

    monthly_report = models.ForeignKey(
        SponsorProjectMonthlyReportDetails,
        on_delete=models.CASCADE,
        related_name="deliverable_achievements",
    )

    deliverable = models.ForeignKey(Deliverable, on_delete=models.CASCADE)

    value = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = ("monthly_report", "deliverable")
        indexes = [
            models.Index(fields=["monthly_report"]),
            models.Index(fields=["deliverable"]),
        ]
        verbose_name = "Monthly deliverable achievement"
        verbose_name_plural = "06. Monthly deliverable achievements"

    def __str__(self):
        return f"{self.monthly_report} | {self.deliverable.name}"


class SponsorProjectMonthlyPhoto(models.Model):
    """
    Stores photographic evidence for monthly reports.

    Images are stored:
    sponsor_projects/<project>/<YYYY-MM>/<image>
    """

    monthly_report = models.ForeignKey(
        SponsorProjectMonthlyReportDetails,
        on_delete=models.CASCADE,
        related_name="photos",
    )

    image = models.ImageField(upload_to=sponsor_project_photo_upload_path)

    caption = models.CharField(max_length=255, blank=True, null=True)

    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Monthly photo"
        verbose_name_plural = "07. Monthly photos"

    def __str__(self):
        return f"Photo | {self.monthly_report}"


class SponsorProjectMonthlyReportVersion(models.Model):
    """A finished donor card, frozen: everything the card showed when the month was finished."""

    monthly_report = models.ForeignKey(
        SponsorProjectMonthlyReportDetails,
        on_delete=models.CASCADE,
        related_name="versions",
    )

    number = models.PositiveIntegerField()

    snapshot = JSONField()

    note = models.CharField(max_length=255, blank=True)

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["monthly_report", "number"], name="reports_month_version_number"),
        ]
        verbose_name = "Monthly report version"
        verbose_name_plural = "11. Monthly report versions"

    def __str__(self):
        return f"{self.monthly_report} | v{self.number}"


# =================================================
# DONOR CARD: HISTORY, SPONSOR LINK, FIGURES FROM THE RECORDS
# =================================================


class AppendOnlyError(Exception):
    """History rows are written once: never changed, never deleted."""


class AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyError("%s rows are never changed" % self.model.__name__)

    def delete(self):
        raise AppendOnlyError("%s rows are never deleted" % self.model.__name__)


class DonorCardEvent(models.Model):
    """One line of a donor card's history: who did or changed what, and when.

    The links to the project, month and user carry no database constraint and are left as they are when those
    rows go, so the history outlives them and never stops anyone from deleting a project. `who` keeps the name.
    """

    KINDS = (
        ("number", "Number"), ("remarks", "Remarks"), ("caption", "Caption"), ("photo", "Photo"),
        ("layout", "Layout"), ("setting", "Project setting"), ("tick", "Checked"), ("pdf", "PDF"),
        ("finish", "Finished"), ("refused", "Finish refused"), ("copy", "Version copied"),
        ("sponsor", "Sponsor"), ("status", "Status"), ("reading", "From the records"), ("seen", "Seen"),
    )
    SOURCES = (
        ("editor", "Editor"), ("admin", "Admin screen"), ("records", "From the records"),
        ("earlier", "From the month before"), ("version", "From a version"),
    )

    project_report = models.ForeignKey(
        SponsorProjectReportDetails, on_delete=models.DO_NOTHING, db_constraint=False, null=True, blank=True,
        related_name="card_events", help_text="Empty: the change is about every project")
    monthly_report = models.ForeignKey(
        SponsorProjectMonthlyReportDetails, on_delete=models.DO_NOTHING, db_constraint=False, null=True, blank=True,
        related_name="card_events")
    version = models.PositiveIntegerField(null=True, blank=True)
    kind = models.CharField(max_length=10, choices=KINDS)
    source = models.CharField(max_length=10, choices=SOURCES, default="editor")
    # The box on the editor, as its data-field ("work:12"); empty when the line is not about one box
    field = models.CharField(max_length=60, blank=True)
    label = models.CharField(max_length=500, blank=True)
    before = models.TextField(blank=True)
    after = models.TextField(blank=True)
    reason = models.CharField(max_length=255, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.DO_NOTHING, db_constraint=False, null=True, blank=True,
        related_name="+")
    who = models.CharField(max_length=150, blank=True)
    at = models.DateTimeField(default=timezone.now)

    objects = AppendOnlyQuerySet.as_manager()

    class Meta:
        ordering = ["-id"]
        indexes = [
            models.Index(fields=["monthly_report", "kind"], name="reports_event_month_kind"),
            models.Index(fields=["project_report"], name="reports_event_project"),
        ]
        verbose_name = "Donor card history line"
        verbose_name_plural = "12. Donor card history"

    def save(self, *args, **kwargs):
        if self.pk is not None and not self._state.adding:
            raise AppendOnlyError("DonorCardEvent rows are never changed")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("DonorCardEvent rows are never deleted")

    def __str__(self):
        return f"{self.at:%d %b %Y %H:%M} | {self.who} | {self.get_kind_display()} | {self.label}"


class SponsorCard(models.Model):
    """The finished version of a month that its sponsor may see, once settings.SPONSOR_CARDS_VISIBLE is on.

    The sponsor is stored here, so a project that later moves to another sponsor does not take old cards along.
    """

    monthly_report = models.OneToOneField(
        SponsorProjectMonthlyReportDetails, on_delete=models.CASCADE, related_name="sponsor_card")
    version = models.ForeignKey(SponsorProjectMonthlyReportVersion, on_delete=models.CASCADE, related_name="+")
    sponsor = models.ForeignKey("sponsor.Sponsor", on_delete=models.CASCADE, related_name="donor_cards")
    attached_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    attached_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "Card attached to a sponsor"
        verbose_name_plural = "13. Cards attached to sponsors"

    def __str__(self):
        return f"{self.monthly_report} | v{self.version.number} | {self.sponsor}"


class MonthlyFigure(models.Model):
    """What the records say for one line of a month's card, and whether the data team has checked it.

    `line` is "deliverable:<deliverable id>", "work:<parameter id>" or "beneficiary:<indicator id>". `records` holds
    {"cells": {field key: number}, "before": number, "notes": [...], "by_hand": {field key: why}}, all plain counts:
    never a household number or a name.
    """

    monthly_report = models.ForeignKey(
        SponsorProjectMonthlyReportDetails, on_delete=models.CASCADE, related_name="figures")
    line = models.CharField(max_length=40)
    rule = models.CharField(max_length=20, choices=RULE_CHOICES)
    records = JSONField(default=dict, blank=True)
    read_at = models.DateTimeField(default=timezone.now)
    is_checked = models.BooleanField(default=False)
    checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    checked_at = models.DateTimeField(null=True, blank=True)
    # The numbers on the card and in the records when the line was ticked: {"card": {...}, "records": {...}}
    checked_values = JSONField(default=dict, blank=True)
    reason = models.CharField(max_length=255, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["monthly_report", "line"], name="reports_figure_month_line"),
        ]
        verbose_name = "Figure from the records"
        verbose_name_plural = "14. Figures from the records"

    def __str__(self):
        return f"{self.monthly_report} | {self.line}"
