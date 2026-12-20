from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from avni.tests.support import make_city
from monitoring.management.commands.monitoring_setup import STEPS
from notification.models import EmailPurpose, JobDefinition


class SetupCommandTests(TestCase):
    def test_runs_the_five_steps_in_order(self):
        called = []
        with mock.patch("monitoring.management.commands.monitoring_setup.call_command",
                        side_effect=lambda name, **kwargs: called.append(name)):
            call_command("monitoring_setup", stdout=StringIO())
        self.assertEqual(called, ["verification_refresh", "seed_notification_config", "seed_monitoring_holidays", "seed_menu",
                                  "monitoring_refresh"])
        self.assertEqual(called, [name for name, _ in STEPS])

    def test_stops_at_the_failing_step(self):
        called = []

        def fake(name, **kwargs):
            called.append(name)
            if name == "seed_notification_config":
                raise ValueError("boom")

        with mock.patch("monitoring.management.commands.monitoring_setup.call_command", side_effect=fake):
            with self.assertRaises(CommandError) as caught:
                call_command("monitoring_setup", stdout=StringIO())
        self.assertIn("seed_notification_config", str(caught.exception))
        self.assertEqual(called, ["verification_refresh", "seed_notification_config"])

    def test_really_runs_twice_and_leaves_mails_off(self):
        make_city("Thane")
        out = StringIO()
        call_command("monitoring_setup", stdout=out)
        first = (JobDefinition.objects.count(), EmailPurpose.objects.count())
        call_command("monitoring_setup", stdout=out)
        self.assertEqual((JobDefinition.objects.count(), EmailPurpose.objects.count()), first)
        self.assertTrue(JobDefinition.objects.filter(key="monitoring_daily").exists())
        self.assertTrue(JobDefinition.objects.filter(key="monitoring_sync").exists())
        self.assertFalse(EmailPurpose.objects.filter(key__startswith="monitoring", is_active=True).exists())
        self.assertIn("step 5 of 5", out.getvalue())
