"""The plugin's own tables: nobody and no slum is ever locked in by them."""

import os
from datetime import timedelta

from django.apps import apps
from django.conf import settings
from django.db import models
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from avni.tests.support import make_city, make_slum
from master.models import Slum
from notification.models import JobRequest
from qgis_link.models import (
    Activity, BuildLock, ChangeAccess, ChangeRequest, CheckSetting, DayLift, Download, HouseCount, LatestRequest,
    PluginRelease, ProblemReport, Profile, SignIn, SlumVerdict, UsageMonth,
)
from qgis_link.tests.support import make_person, signed_in
from survey import merging

LONGEST_NAME_IN_POSTGRES = 63


def own_models():
    return list(apps.get_app_config("qgis_link").get_models(include_auto_created=True))


class LinkTests(SimpleTestCase):
    def test_no_protecting_links(self):
        links = [field for model in own_models() for field in model._meta.get_fields()
                 if isinstance(field, models.ForeignKey)]
        self.assertGreater(len(links), 20)
        for field in links:
            self.assertIn(field.remote_field.on_delete, (models.CASCADE, models.SET_NULL), str(field))
            if field.remote_field.on_delete is models.SET_NULL:
                self.assertTrue(field.null, str(field))

    def test_unique_rules_are_named_constraints(self):
        """Django can't drop an unnamed one on the old production database."""
        for model in own_models():
            if model._meta.auto_created:
                continue
            self.assertFalse(model._meta.unique_together, model)
            for field in model._meta.local_fields:
                if field.unique and not field.primary_key:
                    self.assertTrue(field.one_to_one, str(field))
            for constraint in model._meta.constraints:
                self.assertLessEqual(len(constraint.name), LONGEST_NAME_IN_POSTGRES)

    def test_release_folder_is_not_written_into_a_migration(self):
        path, args, kwargs = PluginRelease._meta.get_field("file").storage.deconstruct()
        self.assertEqual((args, kwargs), ((), {}))
        self.assertEqual(PluginRelease._meta.get_field("file").storage.location, os.path.abspath(settings.QGIS_RELEASE_DIR))


class TableTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.city = make_city()
        self.slum = make_slum(self.city)
        self.month = timezone.localdate().replace(day=1)
        self.asha = make_person("asha.gis")
        self.sign_in, _ = signed_in(self.asha)

    def one_of_each(self):
        asha, slum, now = self.asha, self.slum, self.now
        job = JobRequest.objects.create(job_key="avni_sync", requested_by=asha)
        self.sign_in.ended_on, self.sign_in.ended_by = now, asha
        self.sign_in.save()
        DayLift.objects.create(user=asha, day=now.date(), lifted_by=asha)
        Download.objects.create(sign_in=self.sign_in, slum=slum, slum_name=slum.name, kind="data", created_on=now)
        CheckSetting.objects.create(key="dates", show_to_gis=True, needs_care=False)
        SlumVerdict.objects.create(slum=slum, verdict="verified", set_by=asha, set_on=now)
        ProblemReport.objects.create(slum=slum, kind="other", sent_by=asha, sent_on=now, answered_by=asha)
        ChangeAccess.objects.create(user=asha, given_by=asha, given_on=now, ends_on=now, ended_by=asha)
        ChangeRequest.objects.create(user=asha, username="asha.gis", slum=slum, house_no="35", group="rhs", column_key="a",
                                     column_title="A", reason="Seen", sent_on=now, answered_by=asha)
        Activity.objects.create(user=asha, username="asha.gis", kind="download", slum=slum, city=self.city,
                                happened_on=now, received_on=now)
        UsageMonth.objects.create(username="asha.gis", city=self.city, month=self.month, kind="download", count=3)
        HouseCount.objects.create(slum=slum, month=self.month, houses=4)
        LatestRequest.objects.create(sign_in=self.sign_in, slum_ids=[slum.pk], job_request=job, created_on=now)
        release = PluginRelease.objects.create(version="1.0.0", file="a.zip", sha256="0" * 64, size=1, created_on=now)
        release.pilot_users.add(asha)
        BuildLock.objects.create(pk=1)

    def test_deleting_a_user_and_a_slum_still_works(self):
        self.one_of_each()
        for model in own_models():
            self.assertTrue(model.objects.exists(), model)
        self.asha.delete()
        for model in (SignIn, DayLift, Download, ChangeAccess, LatestRequest):
            self.assertFalse(model.objects.exists(), model)
        for model in (SlumVerdict, ProblemReport, ChangeRequest, Activity, UsageMonth, HouseCount, PluginRelease, Profile):
            self.assertTrue(model.objects.exists(), model)
        self.assertEqual(Activity.objects.values_list("user", "username").get(), (None, "asha.gis"))
        self.slum.delete()
        for model in (SlumVerdict, ProblemReport, ChangeRequest, HouseCount):
            self.assertFalse(model.objects.exists(), model)
        self.assertEqual(Activity.objects.values_list("slum", "city").get(), (None, self.city.pk))

    def test_a_deleted_slum_leaves_the_download_line(self):
        Download.objects.create(sign_in=self.sign_in, slum=self.slum, slum_name=self.slum.name, kind="data", created_on=self.now)
        name = self.slum.name
        self.slum.delete()
        self.assertEqual(Download.objects.values_list("slum", "slum_name").get(), (None, name))

    def test_sign_in_live(self):
        self.assertTrue(self.sign_in.live(self.now))
        self.assertFalse(self.sign_in.live(self.sign_in.expires_on))
        self.assertTrue(self.sign_in.live(self.sign_in.expires_on - timedelta(seconds=1)))
        self.sign_in.ended_on = self.now
        self.assertFalse(self.sign_in.live(self.now))

    def test_two_slums_with_counts_can_still_be_merged(self):
        target = make_slum(self.city, "Shivaji Nagar", "SN1")
        for slum in (self.slum, target):
            HouseCount.objects.create(slum=slum, month=self.month, houses=4)
            SlumVerdict.objects.create(slum=slum, verdict="verified", set_on=self.now)
        report = ProblemReport.objects.create(slum=self.slum, kind="other", sent_by=self.asha, sent_on=self.now)
        plan = merging.plan_merge(self.slum.pk, target.pk)
        self.assertEqual((plan["blocked"], plan["unreadable"]), ({}, {}))
        self.assertEqual(plan["moving"]["qgis_link.problemreport"], 1)
        merging.merge(self.slum.pk, target.pk)
        report.refresh_from_db()
        self.assertEqual(report.slum_id, target.pk)
        self.assertFalse(Slum.objects.filter(pk=self.slum.pk).exists())
        self.assertEqual((HouseCount.objects.get().slum_id, SlumVerdict.objects.get().slum_id), (target.pk, target.pk))
