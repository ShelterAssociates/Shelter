"""Monitoring by billing cycle: the list of households still to monitor, the mails sent about it, and the holidays
the mail days skip. Internal only."""

from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone
from jsonfield import JSONField

from master.models import City, Slum
from utils.dated import Dated

PHASES = ("p1", "p2", "p3")
STATES = (("missing", "No visit"), ("rejected", "Visit sent back"), ("waiting", "Visit waiting for check"),
          ("ok", "Monitored"), ("exception", "Accepted without a visit"))
REMAINING = ("missing", "rejected")
CHALLAN_STATES = (("no_challan", "No challan"), ("not_checked", "Not checked"), ("checked", "Checked"),
                  ("sent_back", "Sent back"), ("n/a", "Not applicable"))
MAIL_KINDS = (("first", "First"), ("second", "Second"), ("update", "Update"))


class Holiday(Dated):
    """A day with no mail. Saturdays and Sundays are never working days; add the other days here."""

    date = models.DateField(unique=True)
    note = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ("date",)

    def __str__(self):
        return "{} {}".format(self.date.isoformat(), self.note).strip()


class TeamCity(Dated):
    """A city assigned to a team leader. A city may have several leaders and a leader several cities; a team leader
    sees every slum of their cities."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    city = models.ForeignKey(City, on_delete=models.CASCADE, related_name="+")

    class Meta:
        unique_together = (("user", "city"),)
        verbose_name_plural = "team cities"

    def __str__(self):
        return "{} - {}".format(self.user, self.city)


class Entry(models.Model):
    """One phase of one household: the material was given on `given` and the monitoring visit is or is not done."""

    household_uuid = models.CharField(max_length=64, db_index=True)
    phase = models.CharField(max_length=2)
    slum = models.ForeignKey(Slum, on_delete=models.PROTECT, related_name="+")
    city = models.ForeignKey(City, on_delete=models.PROTECT, related_name="+")
    house_number = models.CharField(max_length=20, blank=True)
    given = models.DateField()
    cycle_start = models.DateField()
    state = models.CharField(max_length=12, choices=STATES)
    visit_day = models.DateField(null=True, blank=True)
    visit_uuid = models.CharField(max_length=64, blank=True)
    linked = models.BooleanField(default=False)
    exception = models.BooleanField(default=False)
    challan_state = models.CharField(max_length=12, choices=CHALLAN_STATES, default="no_challan")
    first_given = models.DateField()
    previous_given = models.DateField(null=True, blank=True)
    changed_on = models.DateTimeField(null=True, blank=True)
    changes = models.PositiveSmallIntegerField(default=0)
    first_seen_on = models.DateTimeField(default=timezone.now)
    filed_on = models.DateTimeField(null=True, blank=True, help_text="When the date was typed, as AVNI saved it")
    baseline = models.BooleanField(default=False, help_text="Already there when the list was first built")
    created_by = models.CharField(max_length=150, blank=True)
    modified_by = models.CharField(max_length=150, blank=True)
    modified_at = models.DateTimeField(null=True, blank=True)
    changed = models.BooleanField(default=False, help_text="The date is not the one first seen")
    backend = models.BooleanField(default=False, help_text="Edited by someone else after the cycle closed")
    is_current = models.BooleanField(default=True)
    built_on = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = (("household_uuid", "phase"),)
        verbose_name_plural = "entries"
        indexes = [
            models.Index(fields=["city", "cycle_start", "is_current"], name="mo_entry_list_idx"),
            models.Index(fields=["slum", "house_number"], name="mo_entry_house_idx"),
        ]

    def __str__(self):
        return "House {} {} given {}".format(self.house_number, self.phase, self.given)

    @property
    def remaining(self):
        return self.is_current and self.state in REMAINING


class CycleMail(models.Model):
    """A mail sent for a city and cycle: makes sending once-only and lets the update mail say what changed."""

    city = models.ForeignKey(City, on_delete=models.PROTECT, related_name="+")
    cycle_start = models.DateField()
    kind = models.CharField(max_length=8, choices=MAIL_KINDS)
    run_day = models.DateField()
    sent_on = models.DateTimeField(default=timezone.now)
    recipients = models.TextField(blank=True)
    houses = models.PositiveIntegerField(default=0)
    fingerprint = models.CharField(max_length=64, blank=True)
    listed = JSONField(default=list)

    class Meta:
        unique_together = (("city", "cycle_start", "kind"),)

    def __str__(self):
        return "{} {} {}".format(self.city_id, self.cycle_start, self.kind)
