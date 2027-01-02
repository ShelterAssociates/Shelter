"""The plugin's own tables. Nothing here changes an existing table, and no link protects a user or a slum from deletion.

Unique rules are named constraints: production runs PostgreSQL 9.3, where Django cannot drop an unnamed one.
"""

import os

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.storage import FileSystemStorage
from django.db import models
from django.db.models import Q
from django.utils.deconstruct import deconstructible
from jsonfield import JSONField

from master.models import City, Slum
from notification.models import JobRequest


@deconstructible
class ReleaseStorage(FileSystemStorage):
    """Beside the media folder and never inside it, so no web address reaches a plugin file.

    Takes no arguments, so a server's own folder is never written into a migration.
    """

    @property
    def base_location(self):
        return settings.QGIS_RELEASE_DIR

    @property
    def location(self):
        return os.path.abspath(self.base_location)

    def url(self, name):
        raise ValueError("A plugin file has no web address")


def person(related_name, **options):
    """A link to a person that stays empty when the account is deleted."""
    return models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name=related_name, **options)


class Profile(models.Model):
    """What one kind of person may receive."""

    name = models.CharField(max_length=80)
    users = models.ManyToManyField(User, blank=True, related_name="qgis_profiles")
    groups = JSONField(default=list, blank=True)
    columns = JSONField(default=list, blank=True)
    personal = JSONField(default=list, blank=True)
    may_make_maps = models.BooleanField(default=False)
    may_get_latest = models.BooleanField(default=False)
    latest_gap_minutes = models.PositiveIntegerField(default=60)
    latest_daily_limit = models.PositiveIntegerField(default=5)
    changed_on = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name",)
        constraints = [models.UniqueConstraint(fields=["name"], name="qgis_profile_name")]
        permissions = (
            ("can_manage_qgis", "Can manage QGIS sharing and sign-ins"),
            ("can_view_qgis_usage", "Can view QGIS usage"),
            ("can_review_qgis_data", "Can set slum verdicts and answer QGIS reports"),
        )

    def __str__(self):
        return self.name


class Laptop(models.Model):
    STATES = (("waiting", "Waiting for approval"), ("approved", "Approved"), ("refused", "Refused"), ("ended", "Ended"))

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="qgis_laptops")
    machine_digest = models.CharField(max_length=64)
    name = models.CharField(max_length=80, blank=True)
    state = models.CharField(max_length=10, choices=STATES, default="waiting")
    asked_on = models.DateTimeField()
    asked_from = models.CharField(max_length=64, blank=True)
    decided_by = person("+")
    decided_on = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-asked_on",)
        constraints = [models.UniqueConstraint(fields=["user", "machine_digest"], name="qgis_laptop_user_machine")]

    def __str__(self):
        return self.name or "Laptop {}".format(self.pk)


class DayLift(models.Model):
    """The daily slum limit is lifted for one person on one day."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="qgis_day_lifts")
    day = models.DateField()
    lifted_by = person("+")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "day"], name="qgis_day_lift_user_day")]


class SignIn(models.Model):
    """One key on one laptop. Only the key's SHA-256 is kept."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="qgis_sign_ins")
    laptop = models.ForeignKey(Laptop, on_delete=models.CASCADE, related_name="sign_ins")
    key_digest = models.CharField(max_length=64)
    plugin_version = models.CharField(max_length=20, blank=True)
    password_on = models.DateTimeField()
    password_mark = models.CharField(max_length=128)
    created_on = models.DateTimeField()
    last_used_on = models.DateTimeField()
    expires_on = models.DateTimeField()
    ended_on = models.DateTimeField(null=True, blank=True)
    ended_by = person("+")

    class Meta:
        ordering = ("-last_used_on",)
        constraints = [models.UniqueConstraint(fields=["key_digest"], name="qgis_sign_in_key")]

    def live(self, now):
        return self.ended_on is None and now < self.expires_on


class Download(models.Model):
    KINDS = (("houses", "Houses"), ("data", "Household data"))

    sign_in = models.ForeignKey(SignIn, on_delete=models.CASCADE, related_name="downloads")
    slum = models.ForeignKey(Slum, on_delete=models.SET_NULL, null=True, blank=True, related_name="qgis_downloads")
    slum_name = models.CharField(max_length=300)
    kind = models.CharField(max_length=10, choices=KINDS)
    groups = JSONField(default=list, blank=True)
    rows = models.PositiveIntegerField(default=0)
    has_personal = models.BooleanField(default=False)
    created_on = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ("-created_on", "-id")


class CheckSetting(models.Model):
    key = models.CharField(max_length=60)
    show_to_gis = models.BooleanField()
    needs_care = models.BooleanField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["key"], name="qgis_check_setting_key")]


class SlumVerdict(models.Model):
    """Not listed on the slum (related_name '+'), so the slum merge page leaves it out and it goes with the old slum."""

    VERDICTS = (("not_reviewed", "Not reviewed"), ("verified", "Verified"),
                ("under_review", "Under review"), ("do_not_use", "Do not use"))

    slum = models.OneToOneField(Slum, on_delete=models.CASCADE, related_name="+")
    verdict = models.CharField(max_length=20, choices=VERDICTS, default="not_reviewed")
    note = models.CharField(max_length=500, blank=True)
    set_by = person("+")
    set_on = models.DateTimeField()


class ProblemReport(models.Model):
    KINDS = (("map_number", "Wrong number on the map"), ("answer", "Wrong answer"), ("missing_house", "House is missing"),
             ("gone", "House is gone"), ("other", "Something else"))
    STATUSES = (("open", "Open"), ("fixed", "Fixed"), ("not_a_problem", "Not a problem"))

    slum = models.ForeignKey(Slum, on_delete=models.CASCADE, related_name="qgis_reports")
    house_number = models.CharField(max_length=60, blank=True)
    kind = models.CharField(max_length=20, choices=KINDS)
    column_key = models.CharField(max_length=200, blank=True)
    note = models.CharField(max_length=1000, blank=True)
    sent_by = person("qgis_reports_sent")
    sent_on = models.DateTimeField()
    status = models.CharField(max_length=20, choices=STATUSES, default="open")
    answer = models.CharField(max_length=1000, blank=True)
    answered_by = person("+")
    answered_on = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-sent_on",)


class ChangeAccess(models.Model):
    """One switch-on: this person may send change requests until ends_on."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="qgis_change_access")
    given_by = person("+")
    given_on = models.DateTimeField()
    ends_on = models.DateTimeField()
    ended_on = models.DateTimeField(null=True, blank=True)
    ended_by = person("+")

    class Meta:
        ordering = ("-given_on",)

    def live(self, now):
        return self.ended_on is None and now < self.ends_on


class ChangeRequest(models.Model):
    """A changed answer waiting for the data team. It is never written into AVNI or the web app's own data."""

    STATES = (("waiting", "Waiting"), ("accepted", "Accepted, to be corrected in AVNI"), ("done", "Done"),
              ("refused", "Refused"), ("withdrawn", "Withdrawn"), ("data_changed", "Field data changed since"))
    OPEN = ("waiting", "accepted", "data_changed")

    user = person("qgis_change_requests")
    username = models.CharField(max_length=150)
    laptop_name = models.CharField(max_length=80, blank=True)
    slum = models.ForeignKey(Slum, on_delete=models.CASCADE, related_name="qgis_change_requests")
    house_no = models.CharField(max_length=60)
    group = models.CharField(max_length=60)
    column_key = models.CharField(max_length=200)
    column_title = models.CharField(max_length=500)
    old_value = models.TextField(blank=True)
    new_value = models.TextField(blank=True)
    reason = models.CharField(max_length=500)
    sent_on = models.DateTimeField()
    state = models.CharField(max_length=20, choices=STATES, default="waiting")
    note = models.CharField(max_length=1000, blank=True)
    answered_by = person("+")
    answered_on = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("sent_on",)


class Activity(models.Model):
    """The usage log. Lines are only added; `usage.clear_old` turns old ones into monthly totals."""

    SOURCES = (("server", "Server"), ("plugin", "Plugin"))

    user = person("qgis_activity")
    username = models.CharField(max_length=150)
    laptop_name = models.CharField(max_length=80, blank=True)
    kind = models.CharField(max_length=20)
    slum = models.ForeignKey(Slum, on_delete=models.SET_NULL, null=True, blank=True, related_name="qgis_activity")
    city = models.ForeignKey(City, on_delete=models.SET_NULL, null=True, blank=True, related_name="qgis_activity")
    detail = JSONField(default=dict, blank=True)
    happened_on = models.DateTimeField(db_index=True)
    received_on = models.DateTimeField()
    source = models.CharField(max_length=10, choices=SOURCES, default="server")

    class Meta:
        ordering = ("-happened_on", "-id")
        verbose_name_plural = "Activity"


class UsageMonth(models.Model):
    """Totals that stay when the lines of a month are cleared."""

    username = models.CharField(max_length=150)
    city = models.ForeignKey(City, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    month = models.DateField()
    kind = models.CharField(max_length=20)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["username", "city", "month", "kind"], name="qgis_usage_month_line"),
            models.UniqueConstraint(fields=["username", "month", "kind"], condition=Q(city__isnull=True),
                                    name="qgis_usage_month_no_city"),
        ]


class HouseCount(models.Model):
    """One slum's counts on the first of a month. Not listed on the slum, for the same reason as SlumVerdict."""

    slum = models.ForeignKey(Slum, on_delete=models.CASCADE, related_name="+")
    month = models.DateField()
    houses = models.PositiveIntegerField(default=0)
    households = models.PositiveIntegerField(default=0)
    surveyed_not_on_map = models.PositiveIntegerField(default=0)
    on_map_not_surveyed = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["slum", "month"], name="qgis_house_count_slum_month")]


class LatestRequest(models.Model):
    sign_in = models.ForeignKey(SignIn, on_delete=models.CASCADE, related_name="latest_requests")
    slum_ids = JSONField(default=list)
    job_request = models.ForeignKey(JobRequest, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_on = models.DateTimeField(db_index=True)


class PluginRelease(models.Model):
    STAGES = (("pilot", "Pilot"), ("everyone", "Everyone"), ("withdrawn", "Withdrawn"))

    version = models.CharField(max_length=20)
    min_version = models.CharField(max_length=20, blank=True)
    message = models.CharField(max_length=500, blank=True)
    file = models.FileField(storage=ReleaseStorage(), upload_to="")
    sha256 = models.CharField(max_length=64)
    size = models.PositiveIntegerField()
    stage = models.CharField(max_length=10, choices=STAGES, default="pilot")
    pilot_users = models.ManyToManyField(User, blank=True, related_name="qgis_pilot_releases")
    created_on = models.DateTimeField()

    class Meta:
        ordering = ("-created_on",)
        constraints = [models.UniqueConstraint(fields=["version"], name="qgis_release_version")]


class BuildLock(models.Model):
    """One row for each place in `busy`, used only for select_for_update: one such build at a time on the whole server."""
