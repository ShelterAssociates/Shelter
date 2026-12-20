import io
from unittest import mock

from django.contrib.auth.models import Group, User
from django.core import mail as outbox
from django.core.management import call_command
from django.test import override_settings

from monitoring import jobs
from monitoring.models import CycleMail, Entry, Holiday
from monitoring.services import mail
from monitoring.tests.support import DAY, ListCase
from notification.models import EmailPurpose, EmailRecipient, JobDefinition, JobStepConfig
from notification.services import reporting, registry


def run_job(params):
    recorder = reporting.start("monitoring_daily", "manual")
    jobs.daily(recorder, params)
    return recorder.finish()


@override_settings(BASE_APP_URL="https://app.example.org")
class JobTests(ListCase):
    def setUp(self):
        super().setUp()
        self.toilet(p1=DAY(2026, 12, 8))
        self.refresh()
        EmailPurpose.objects.create(key=mail.purpose_key("Thane"), display_name="Monitoring Thane", is_active=True)
        outbox.outbox.clear()

    def test_the_job_is_registered(self):
        self.assertEqual(registry.JOBS["monitoring_daily"], "monitoring.jobs:daily")
        self.assertTrue(callable(registry.resolve("monitoring_daily")))

    def test_the_test_run_builds_the_list_and_mails_one_address_as_on_that_day(self):
        run_job({"test_to": "me@x.org", "today": "2026-12-22", "city": "Thane"})
        self.assertEqual(Entry.objects.get().state, "missing")
        self.assertEqual(outbox.outbox[0].to, ["me@x.org"])
        self.assertTrue(outbox.outbox[0].subject.startswith("[TEST] Thane: monitoring to do, 6-20 Dec 2026"))
        self.assertEqual(CycleMail.objects.count(), 0)

    def test_a_real_run_on_a_non_mail_day_builds_and_sends_nothing(self):
        with mock.patch("monitoring.jobs.timezone.localdate", return_value=DAY(2026, 12, 20)):
            run_job({})
        self.assertEqual(Entry.objects.count(), 1)
        self.assertEqual(outbox.outbox, [])

    def test_a_real_run_on_the_22nd_sends_once(self):
        with mock.patch("monitoring.jobs.timezone.localdate", return_value=DAY(2026, 12, 22)):
            run_job({})
            run_job({})
        self.assertEqual(len(outbox.outbox), 1)
        self.assertEqual(CycleMail.objects.get().kind, "first")

    def test_one_city_failing_is_reported_and_the_run_goes_on(self):
        with mock.patch("monitoring.jobs.timezone.localdate", return_value=DAY(2026, 12, 22)), \
                mock.patch("monitoring.services.mail.run_city", side_effect=RuntimeError("mail broke")):
            run = run_job({})
        self.assertEqual(run.steps.get(name="mail").records_failed, 1)


class CommandTests(ListCase):
    def test_holidays_are_added_once(self):
        call_command("seed_monitoring_holidays", stdout=io.StringIO())
        call_command("seed_monitoring_holidays", stdout=io.StringIO())
        self.assertTrue(Holiday.objects.filter(date=DAY(2026, 12, 25)).exists())
        self.assertEqual(Holiday.objects.count(), 6)

    def test_the_seed_creates_the_cycle_purposes_switched_off_and_the_job(self):
        call_command("seed_notification_config", stdout=io.StringIO())
        purpose = EmailPurpose.objects.get(key="monitoring-team-thane")
        self.assertFalse(purpose.is_active)
        self.assertEqual(sorted(EmailRecipient.objects.filter(purpose=purpose, kind="cc").values_list("contact__email", flat=True)),
                         ["data@shelter-associates.org", "developer@shelter-associates.org"])
        job = JobDefinition.objects.get(key="monitoring_daily")
        self.assertEqual(list(JobStepConfig.objects.filter(job=job).order_by("order").values_list("step_name", flat=True)), ["build", "mail"])

    def test_the_switch_on_command_needs_somebody_to_send_to(self):
        from avni.tests.support import make_city
        make_city("Kalyan")
        make_city("Pune")
        EmailPurpose.objects.filter(key=mail.purpose_key("Thane")).delete()
        call_command("seed_notification_config", stdout=io.StringIO())
        self.assertFalse(EmailPurpose.objects.filter(key="monitoring-team-kalyan").exists())
        self.assertFalse(EmailPurpose.objects.get(key="monitoring-team-pune").is_active)
        out = io.StringIO()
        call_command("monitoring_team_emails", stdout=out)
        self.assertIn("switched on 2:", out.getvalue())
        self.assertTrue(EmailPurpose.objects.get(key="monitoring-team-pune").is_active)

    def test_the_refresh_and_mail_commands_run(self):
        self.toilet(p1=DAY(2026, 12, 8))
        self.refresh()
        out = io.StringIO()
        call_command("monitoring_refresh", stdout=out)
        self.assertIn("Thane:", out.getvalue())
        call_command("monitoring_mail", "--today", "2026-12-22", "--city", "Thane", "--to", "me@x.org", stdout=out)
        self.assertIn("test mail sent to me@x.org", out.getvalue())
        self.assertEqual(CycleMail.objects.count(), 0)
