"""Verification of challans, agreements and factsheets before a household goes to a donor. Internal only."""

from django.contrib.auth.models import Group, User
from django.db import models
from django.utils import timezone
from jsonfield import JSONField

from master.models import City, Slum
from utils.dated import Dated

CHALLAN, CHALLAN_HOUSE, AGREEMENT, FACTSHEET, MONITORING = "challan", "challan_house", "agreement", "factsheet", "monitoring"
KINDS = (
    (CHALLAN, "Challan"),
    (CHALLAN_HOUSE, "Household on a challan"),
    (AGREEMENT, "Agreement"),
    (FACTSHEET, "Family factsheet"),
    (MONITORING, "Monitoring visit"),
)
KIND_NAMES = dict(KINDS)

WAITING, VERIFIED, REJECTED, SENT_AGAIN, CHANGED, WITHDRAWN = (
    "waiting", "verified", "rejected", "sent_again", "changed", "withdrawn",
)
STATUSES = (
    (WAITING, "Waiting"),
    (VERIFIED, "Verified"),
    (REJECTED, "Rejected"),
    (SENT_AGAIN, "Sent again"),
    (CHANGED, "Changed after a check"),
    (WITHDRAWN, "Withdrawn"),
)
STATUS_NAMES = dict(STATUSES)
OPEN_STATUSES = (WAITING, SENT_AGAIN, CHANGED)

DONOR_RULES = (("off", "Off"), ("warn", "Warn"), ("block", "Block"))
MONITORING_RULES = (("checked", "Visited, and the visit checked by the data team"), ("visit", "Visited"))

EVENT_KINDS = (
    ("arrived", "Arrived"),
    ("verified", "Verified"),
    ("verified_exception", "Verified with exception"),
    ("verified_direct", "Verified directly by Accounts"),
    ("rejected", "Rejected"),
    ("reopened", "Reopened"),
    ("sent_again", "Sent again"),
    ("changed", "Changed in AVNI"),
    ("withdrawn", "Withdrawn"),
    ("reminded", "Reminder sent"),
    ("note", "Note"),
    ("linked", "Linked to a household"),
    ("unlinked", "Link removed"),
    ("told_avni", "Written in AVNI"),
)
EVENT_NAMES = dict(EVENT_KINDS)
PASSES = ("verified", "verified_exception", "verified_direct")

EXCEPTION_CATEGORIES = (
    ("paper_lost", "Paper lost or damaged"),
    ("no_challan_given", "Vendor gave no challan"),
    ("no_retake", "Photo cannot be taken again"),
    ("management", "Approved by management"),
    ("other", "Other"),
)
EXCEPTION_NAMES = dict(EXCEPTION_CATEGORIES)

GAP_KINDS = (
    ("no_challan", "Material given, no challan"),
    ("challan_no_delivery", "Challan, not marked as given"),
    ("date_mismatch", "Dates differ"),
    ("no_photo", "No photo"),
    ("no_factsheet", "No factsheet"),
    ("no_monitoring", "Material given, not monitored"),
)
GAP_NAMES = dict(GAP_KINDS)


class AppendOnlyError(Exception):
    pass


class AppendOnly(models.Model):
    """A row is written once: never changed, never deleted."""

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.pk is not None and not self._state.adding:
            raise AppendOnlyError("{} rows are never changed".format(type(self).__name__))
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("{} rows are never deleted".format(type(self).__name__))


class CitySetting(models.Model):
    city = models.OneToOneField(City, on_delete=models.CASCADE, related_name="verification_setting")
    is_on = models.BooleanField(default=True, help_text="Off: nothing new of this city is collected for checking")
    verify_from = models.DateField(help_text="Challans and agreements on or after this day are checked")
    donor_rule = models.CharField(
        max_length=8, choices=DONOR_RULES, default="off",
        help_text="What happens when a household that is not fully verified is allocated to a donor",
    )
    monitoring_rule = models.CharField(
        max_length=8, choices=MONITORING_RULES, default="checked",
        help_text="When a phase counts as monitored, for the levels that need it and for bills",
    )
    bill_needs_agreement = models.BooleanField(
        default=True, help_text="A house goes on a bill only after its agreement is verified")
    updated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_on = models.DateTimeField(auto_now=True)

    def __str__(self):
        return "{} from {}".format(self.city, self.verify_from)


class Step(Dated):
    """One level of the chain an item of a kind passes through."""

    kind = models.CharField(max_length=20, choices=KINDS)
    order = models.PositiveSmallIntegerField(default=1)
    name = models.CharField(max_length=60)
    group = models.ForeignKey(Group, on_delete=models.PROTECT, related_name="+", help_text="Who may decide at this level")
    city = models.ForeignKey(
        City, null=True, blank=True, on_delete=models.CASCADE, related_name="+",
        help_text="Blank: every city. A city with levels of its own uses only those.",
    )
    due_days = models.PositiveSmallIntegerField(default=3, help_text="Waiting longer than this is overdue")
    allow_exception = models.BooleanField(default=True, help_text="Verify with exception is offered at this level")
    needs_monitoring = models.BooleanField(
        default=False, help_text="Challans only: every house on the challan needs a monitoring visit for its phase first")
    needs_agreement = models.BooleanField(
        default=False, help_text="Challans only: the agreement of every house on the challan must be verified first")
    people = models.ManyToManyField(User, blank=True, related_name="+",
                                    help_text="Only these people decide at this level. Nobody chosen: everyone in the team")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("kind", "order", "id")
        unique_together = (("kind", "city", "order"),)
        # The pair above does not stop two levels of one order for every city (city is null), so this does.
        constraints = [models.UniqueConstraint(fields=["kind", "order"], condition=models.Q(city__isnull=True),
                                               name="vf_step_one_order_for_every_city")]

    def __str__(self):
        return "{} {}: {}".format(self.get_kind_display(), self.order, self.name)


class LevelChange(AppendOnly):
    """Who changed the levels, when and how."""

    kind = models.CharField(max_length=20, choices=KINDS)
    city = models.ForeignKey(City, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    step = models.ForeignKey(Step, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    created_on = models.DateTimeField(default=timezone.now)
    what = models.CharField(max_length=200)
    detail = JSONField(default=dict)

    class Meta:
        ordering = ("-id",)

    def __str__(self):
        return self.what


class Responsible(Dated):
    """Who gets the emails of a level."""

    step = models.ForeignKey(Step, on_delete=models.CASCADE, related_name="responsible")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    city = models.ForeignKey(City, null=True, blank=True, on_delete=models.CASCADE, related_name="+",
                             help_text="Blank: every city")
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name_plural = "Responsible people"
        unique_together = (("step", "user", "city"),)

    def __str__(self):
        return "{} for {}".format(self.user, self.step)


class CheckPoint(Dated):
    """One thing that can be wrong with a kind of item. A rejection names the ones found; a verification clears them all."""

    kind = models.CharField(max_length=20, choices=KINDS)
    code = models.CharField(max_length=12, unique=True)
    text = models.CharField(max_length=200)
    text_mr = models.CharField(max_length=300, blank=True, help_text="Marathi wording for the team's email")
    order = models.PositiveSmallIntegerField(default=1)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("kind", "order", "id")

    def __str__(self):
        return "{} {}".format(self.code, self.text)


class Item(models.Model):
    """One thing to check. `facts` is exactly what a checker confirms; `info` is shown beside it."""

    kind = models.CharField(max_length=20, choices=KINDS, db_index=True)
    slum = models.ForeignKey(Slum, on_delete=models.PROTECT, related_name="+")
    city = models.ForeignKey(City, on_delete=models.PROTECT, related_name="+")
    record_uuid = models.CharField(max_length=64, db_index=True, help_text="The challan, or the household for its own papers")
    household_uuid = models.CharField(max_length=64, blank=True, db_index=True)
    household_number = models.CharField(max_length=20, blank=True)
    phase = models.CharField(max_length=4, blank=True)
    label = models.CharField(max_length=120, blank=True)
    status = models.CharField(max_length=12, choices=STATUSES, default=WAITING)
    step_order = models.PositiveSmallIntegerField(default=1)
    facts = JSONField(default=dict)
    info = JSONField(default=dict)
    fingerprint = models.CharField(max_length=64)
    findings = JSONField(default=list)
    uploaded_by = models.CharField(max_length=150, blank=True)
    uploaded_on = models.DateTimeField(null=True, blank=True)
    first_seen = models.DateTimeField(default=timezone.now)
    due_since = models.DateTimeField(default=timezone.now)
    decided_on = models.DateTimeField(null=True, blank=True)
    rejected_on = models.DateTimeField(null=True, blank=True)
    reminded_on = models.DateTimeField(null=True, blank=True)
    reminder_count = models.PositiveSmallIntegerField(default=0)
    escalated = models.BooleanField(default=False)
    exception = models.BooleanField(default=False)

    class Meta:
        unique_together = (("kind", "record_uuid", "household_uuid"),)
        indexes = [
            models.Index(fields=["status", "step_order", "city"], name="vf_item_queue_idx"),
            models.Index(fields=["slum", "household_number"], name="vf_item_house_idx"),
        ]

    def __str__(self):
        return self.label or "{} {}".format(self.kind, self.record_uuid)

    @property
    def is_open(self):
        return self.status in OPEN_STATUSES


class Event(AppendOnly):
    """One line of an item's history."""

    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=20, choices=EVENT_KINDS)
    step_order = models.PositiveSmallIntegerField(default=0)
    step_name = models.CharField(max_length=60, blank=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    created_on = models.DateTimeField(default=timezone.now, db_index=True)
    points = JSONField(default=dict)
    seen = JSONField(default=list)
    category = models.CharField(max_length=20, blank=True)
    comment = models.TextField(blank=True)
    fingerprint = models.CharField(max_length=64, blank=True)
    facts = JSONField(default=dict)
    changes = JSONField(default=list)

    class Meta:
        ordering = ("id",)

    def __str__(self):
        return "{} {}".format(self.get_kind_display(), self.item_id)


class AgreementCheck(models.Model):
    """What AVNI must say about an agreement after its check, and whether it says it. One row per agreement."""

    item = models.OneToOneField(Item, on_delete=models.PROTECT, related_name="agreement_check")
    record_uuid = models.CharField(max_length=64)
    state = models.CharField(max_length=40)
    reason = models.TextField(blank=True)
    days = models.PositiveSmallIntegerField(default=0, help_text="Days the team may enter older delivery dates")
    lifted_until = models.DateField(null=True, blank=True)
    asked_on = models.DateTimeField(default=timezone.now)
    tried_on = models.DateTimeField(null=True, blank=True)
    sent_on = models.DateTimeField(null=True, blank=True, db_index=True)
    avni_modified = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True)

    def __str__(self):
        return "{}: {}".format(self.item, self.state)


class Gap(models.Model):
    """Something that should be there and is not."""

    kind = models.CharField(max_length=20, choices=GAP_KINDS)
    slum = models.ForeignKey(Slum, on_delete=models.PROTECT, related_name="+")
    city = models.ForeignKey(City, on_delete=models.PROTECT, related_name="+")
    household_uuid = models.CharField(max_length=64, blank=True, db_index=True)
    household_number = models.CharField(max_length=20, blank=True)
    phase = models.CharField(max_length=4, blank=True)
    record_uuid = models.CharField(max_length=64, blank=True)
    detail = JSONField(default=dict)
    first_seen = models.DateTimeField(default=timezone.now)
    closed_on = models.DateTimeField(null=True, blank=True)
    closed_as = models.CharField(max_length=10, blank=True, choices=(("corrected", "Corrected"), ("excepted", "Exception")))
    excepted_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    exception_category = models.CharField(max_length=20, blank=True)
    exception_reason = models.TextField(blank=True)
    reminded_on = models.DateTimeField(null=True, blank=True)
    reminder_count = models.PositiveSmallIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["closed_on", "city"], name="vf_gap_open_idx")]

    def __str__(self):
        return "{} {} {}".format(self.get_kind_display(), self.household_number, self.phase)

    @property
    def key(self):
        return (self.kind, self.household_uuid, self.phase, self.record_uuid)


class GapNote(AppendOnly):
    """What the data team tells the city team about a missing paper; it goes in the team's email with that paper."""

    gap = models.ForeignKey(Gap, on_delete=models.PROTECT, related_name="notes")
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    created_on = models.DateTimeField(default=timezone.now)
    text = models.TextField()

    class Meta:
        ordering = ("id",)

    def __str__(self):
        return "Note on {}".format(self.gap_id)


class MonitoringLink(models.Model):
    """The data team's word that a monitoring visit covers phases of a household the form did not tick for it
    (two phases on one visit, a phase forgotten, the visit entered under another house). Removed, never deleted."""

    slum = models.ForeignKey(Slum, on_delete=models.PROTECT, related_name="+")
    city = models.ForeignKey(City, on_delete=models.PROTECT, related_name="+")
    household_uuid = models.CharField(max_length=64, db_index=True)
    household_number = models.CharField(max_length=20)
    visit_uuid = models.CharField(max_length=64, db_index=True)
    phases = JSONField(default=list)
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    created_on = models.DateTimeField(default=timezone.now)
    comment = models.TextField()
    removed_on = models.DateTimeField(null=True, blank=True)
    removed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    removed_reason = models.TextField(blank=True)

    class Meta:
        ordering = ("-created_on",)

    def __str__(self):
        return "Visit {} for house {} {}".format(self.visit_uuid, self.household_number, self.phases)


class Clearance(AppendOnly):
    """What an allocation to a donor rested on."""

    slum = models.ForeignKey(Slum, on_delete=models.PROTECT, related_name="+")
    household_number = models.CharField(max_length=20)
    sponsor_project = models.ForeignKey("sponsor.SponsorProject", on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(User, null=True, on_delete=models.PROTECT, related_name="+")
    created_on = models.DateTimeField(default=timezone.now)
    rule = models.CharField(max_length=8, choices=DONOR_RULES)
    ready = models.BooleanField(null=True, blank=True, help_text="Blank: the household is outside the rule")
    missing = JSONField(default=list)
    basis = JSONField(default=list)

    class Meta:
        ordering = ("-created_on",)

    def __str__(self):
        return "{} {}".format(self.slum_id, self.household_number)
