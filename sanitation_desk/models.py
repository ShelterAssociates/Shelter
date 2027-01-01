"""The sanitation desk's own records: what was changed in AVNI, by whom, when and why. Internal only.

AVNI records every desk change against the web app's API account, so these
tables are the only place the real person, the reason and the before/after
values are kept. They are append-only: rows are added, and afterwards only the
fields the write pipeline moves (status, results) may change.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone
from jsonfield import JSONField

SOURCES = (("challan", "Challan editor"), ("tracking", "Tracking editor"), ("daily", "Daily reporting editor"),
           ("factsheet", "Family factsheet editor"), ("grid", "Grid"), ("avni_void", "Voided in AVNI (nightly sync)"))
REASON_CATEGORIES = (
    ("missed_household", "Missed household"),
    ("wrong_material", "Wrong material"),
    ("wrong_phase", "Wrong phase"),
    ("wrong_date", "Wrong date"),
    ("wrong_number", "Wrong number"),
    ("duplicate_cleanup", "Duplicate clean-up"),
    ("undo", "Undo an earlier change"),
    ("old_date", "Allow old-date corrections"),
    ("shifted", "Material shifted to another house"),
    ("other", "Other"),
)
SET_STATUSES = (
    ("draft", "Previewed, not confirmed"),
    ("pending", "Confirmed, not started"),
    ("running", "Running"),
    ("done", "Done"),
    ("partly_failed", "Partly failed"),
    ("unchecked", "Written, not checked"),
    ("failed", "Failed"),
)
RECORD_STATUSES = (
    ("pending", "Not written yet"),
    ("written", "Written, not checked"),
    ("verified", "Saved and checked"),
    ("unchanged", "Nothing to change"),
    ("conflict", "Changed by someone else, nothing written"),
    ("failed", "Failed"),
    ("unverified", "Written, but the read-back differs"),
    ("dry_run", "Dry run, nothing sent"),
)
ACTIONS = (("set", "Set"), ("clear", "Removed"), ("add", "Added"), ("remove", "Taken off"))
MIN_REASON_LENGTH = 10


class AppendOnlyError(Exception):
    """Raised when code tries to rewrite or delete a row of the change log."""


class AppendOnly(models.Model):
    """A row that is written once. Afterwards only the fields in MUTABLE may move, and only by name."""

    MUTABLE = ()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            update_fields = kwargs.get("update_fields")
            if update_fields is None or set(update_fields) - set(self.MUTABLE):
                raise AppendOnlyError("{} rows are append-only; only {} may change".format(
                    type(self).__name__, ", ".join(self.MUTABLE) or "nothing"))
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("{} rows are never deleted".format(type(self).__name__))


class ChangeSet(AppendOnly):
    """One save by one user: a preview that was (or was not yet) confirmed with a reason."""

    MUTABLE = ("status", "reason_category", "reason", "confirmed_on", "finished_on", "record_count", "summary",
               "job_request", "dry_run", "rule_notice", "token_spent")

    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_on = models.DateTimeField(default=timezone.now, db_index=True)
    confirmed_on = models.DateTimeField(null=True, blank=True)
    finished_on = models.DateTimeField(null=True, blank=True)
    slum = models.ForeignKey("master.Slum", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    city = models.ForeignKey("master.City", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    source = models.CharField(max_length=20, choices=SOURCES)
    reason_category = models.CharField(max_length=30, choices=REASON_CATEGORIES, blank=True)
    reason = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=SET_STATUSES, default="draft", db_index=True)
    record_count = models.IntegerField(default=0)
    summary = models.TextField(blank=True)
    job_request = models.ForeignKey("notification.JobRequest", null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")
    token = models.CharField(max_length=64, unique=True)
    token_spent = models.BooleanField(default=False)
    dry_run = models.BooleanField(default=False)
    rule_notice = models.TextField(blank=True, help_text="Shown when the form's rules had changed in AVNI at the time")

    class Meta:
        ordering = ("-created_on", "-id")
        indexes = [
            models.Index(fields=["slum", "created_on"], name="sd_set_slum_idx"),
            models.Index(fields=["user", "created_on"], name="sd_set_user_idx"),
        ]
        verbose_name = "Sanitation desk change"

    def __str__(self):
        return "Change #{} by {} ({})".format(self.pk, self.user, self.status)


class RecordChange(AppendOnly):
    """One AVNI record inside a change set, with what it held before and after."""

    MUTABLE = ("status", "error", "before", "after", "avni_modified_after", "started_on", "finished_on", "acknowledged")

    change_set = models.ForeignKey(ChangeSet, on_delete=models.PROTECT, related_name="records")
    kind = models.CharField(max_length=20, choices=(("subject", "Subject"), ("program_encounter", "Program encounter")))
    record_uuid = models.CharField(max_length=100, db_index=True)
    form_uuid = models.CharField(max_length=100, blank=True)
    label = models.CharField(max_length=300)
    household_uuids = models.TextField(blank=True, help_text="Space-separated uuids of the households this change touches")
    household_numbers = models.CharField(max_length=1000, blank=True)
    slum = models.ForeignKey("master.Slum", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    plan = JSONField(default=dict, blank=True, help_text="What the user asked for and the changes planned from it")
    before = JSONField(null=True, blank=True)
    after = JSONField(null=True, blank=True)
    avni_modified_before = models.CharField(max_length=40, blank=True)
    avni_modified_after = models.CharField(max_length=40, blank=True)
    warnings = JSONField(default=list, blank=True)
    acknowledged = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=RECORD_STATUSES, default="pending", db_index=True)
    error = models.TextField(blank=True)
    started_on = models.DateTimeField(null=True, blank=True)
    finished_on = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("id",)
        verbose_name = "Sanitation desk record change"

    def __str__(self):
        return "{} ({})".format(self.label, self.status)


class FieldChange(AppendOnly):
    """One question on one record: the old value and the new one."""

    record_change = models.ForeignKey(RecordChange, on_delete=models.PROTECT, related_name="fields")
    concept_name = models.CharField(max_length=500)
    concept_uuid = models.CharField(max_length=100, blank=True)
    old_value = JSONField(null=True, blank=True)
    new_value = JSONField(null=True, blank=True)
    action = models.CharField(max_length=10, choices=ACTIONS)
    automatic = models.BooleanField(default=False, help_text="A lock field the system moved along")
    target = models.CharField(max_length=20, default="avni", choices=(("avni", "AVNI"), ("web_app", "Web app table")))

    class Meta:
        ordering = ("id",)
        verbose_name = "Sanitation desk field change"

    def __str__(self):
        return "{}: {}".format(self.concept_name, self.action)


class HouseholdNote(AppendOnly):
    """A message against a household, for the team. Stays in this database; never sent to AVNI."""

    MUTABLE = ("status", "closed_by", "closed_on")

    slum = models.ForeignKey("master.Slum", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    household_uuid = models.CharField(max_length=100, db_index=True)
    household_number = models.CharField(max_length=30, blank=True)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_on = models.DateTimeField(default=timezone.now, db_index=True)
    text = models.TextField()
    record_uuid = models.CharField(max_length=100, blank=True, help_text="The challan or tracking entry it is about")
    change_set = models.ForeignKey(ChangeSet, null=True, blank=True, on_delete=models.PROTECT, related_name="notes")
    status = models.CharField(max_length=10, choices=(("open", "Open"), ("done", "Done")), default="open")
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name="+")
    closed_on = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_on", "-id")
        verbose_name = "Household note"

    def __str__(self):
        return "{}: {}".format(self.household_number or self.household_uuid, self.text[:40])


class FormRuleSnapshot(models.Model):
    """One version of one rule of an AVNI form, kept so rule changes can be traced by date."""

    form_uuid = models.CharField(max_length=100, db_index=True)
    form_name = models.CharField(max_length=300, blank=True)
    place = models.CharField(max_length=150, help_text="form:<rule>, page:<uuid> or question:<uuid>")
    label = models.CharField(max_length=500, blank=True)
    rule_text = models.TextField()
    sha256 = models.CharField(max_length=64)
    first_seen = models.DateTimeField(default=timezone.now)
    last_seen = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("form_uuid", "place", "-first_seen")
        constraints = [
            models.UniqueConstraint(fields=["form_uuid", "place", "sha256"], name="sd_rule_snapshot_once"),
        ]
        verbose_name = "AVNI form rule snapshot"

    def __str__(self):
        return "{} / {} ({})".format(self.form_name, self.label or self.place, self.first_seen.date())


class SlumSync(models.Model):
    """One "sync this slum now" from the desk: who brought the copy up to date, and when."""

    slum = models.ForeignKey("master.Slum", on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    finished_on = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ("-finished_on",)


class ShiftedChallan(models.Model):
    """One line of the list "Shifted houses": a challan that still names a house whose material was shifted, or a shift
    no challan could be found for. Made again from the web app's copy (services/shifted_challans.refresh)."""

    slum = models.ForeignKey("master.Slum", on_delete=models.CASCADE, related_name="+")
    challan_uuid = models.CharField(max_length=100, blank=True)
    challan_number = models.CharField(max_length=300, blank=True)
    challan_day = models.DateField(null=True, blank=True)
    phase = models.CharField(max_length=30)
    giver_uuid = models.CharField(max_length=100)
    giver_number = models.CharField(max_length=100, blank=True)
    receivers = JSONField(default=list, blank=True, help_text="[{uuid, number}]; empty when the material left the slum")
    shifted_on = models.DateField(null=True, blank=True)
    reason = models.TextField(blank=True, help_text="Why it cannot be done by button; blank when it can")
    without_doubt = models.BooleanField(default=False, help_text="The automatic run may do it")
    change_set = models.ForeignKey(ChangeSet, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                   help_text="An earlier change of this challan that the reason speaks of")
    stamp = models.CharField(max_length=64, db_index=True, help_text="Changes when anything the line says changes")
    listed_on = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("slum", "id")
        verbose_name = "Shifted house on a challan"

    def __str__(self):
        return "Challan {}: {} ({})".format(self.challan_number or "-", self.giver_number, self.phase)


class CallMinute(models.Model):
    """AVNI calls the desk made in one minute, shared by every web worker and the queue runner."""

    minute = models.DateTimeField(unique=True)
    count = models.IntegerField(default=0)

    class Meta:
        ordering = ("-minute",)
