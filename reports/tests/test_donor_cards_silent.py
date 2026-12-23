"""The donor cards' nightly job sends no email: not for a run, a failure or the 9 AM summary."""

import os
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from notification.models import JobDefinition, JobRequest, JobRun
from notification.services import email as job_email
from notification.services import morning_digest


@override_settings(DONOR_CARD_AUTOFILL=True)
class SilentJobTests(TestCase):
    def test_job_is_silent(self):
        self.assertIn("donor_cards", job_email.SILENT_JOB_KEYS)

    def test_seeded_job_never_alerts_or_digests(self):
        call_command("seed_notification_config", stdout=open(os.devnull, "w"))

        job = JobDefinition.objects.get(key="donor_cards")
        self.assertEqual((job.include_in_digest, job.alert_on_failure), (False, False))

    def test_failed_runs_send_no_mail(self):
        call_command("seed_notification_config", stdout=open(os.devnull, "w"))
        with mock.patch("reports.jobs.autofill.fill_project", side_effect=RuntimeError("boom")), \
                mock.patch("reports.jobs.autofill.months_to_fill", return_value=[object()]):
            for trigger in ("cron", "manual"):
                try:
                    call_command("run_job", "donor_cards", "--trigger", trigger, stdout=open(os.devnull, "w"))
                except Exception:  # noqa: BLE001 - a failed run may end the command; only the mail matters
                    pass
        self.assertEqual(len(mail.outbox), 0)

    def test_morning_digest_leaves_it_out(self):
        now = timezone.now()
        JobRequest.objects.create(job_key="donor_cards", params={}, status="done", scheduled_for=now,
                                  created_on=now, started_on=now, finished_on=now)

        items = morning_digest.run_items(now - timedelta(hours=1), now + timedelta(hours=1))

        self.assertEqual((items["runs"], items["writes"]), ([], []))

    def test_sync_script_runs_it_without_email(self):
        with open(os.path.join(settings.BASE_DIR, "deploy", "AVNI_DAILY_SYNC.sh")) as script:
            self.assertIn("run_job donor_cards --trigger cron --no-email", script.read())

    @override_settings(DEBUG=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                       JOB_NOTIFY_FALLBACK_EMAILS=["ops@example.org"])
    def test_nightly_status_email_leaves_it_out_even_without_its_definition(self):
        JobDefinition.objects.create(key="job_digest", display_name="D", expected_times="06:00")
        JobRun.objects.create(job_key="donor_cards", status="failed", trigger="cron", started_on=timezone.now())

        call_command("send_job_digest", stdout=open(os.devnull, "w"))

        self.assertTrue(all("donor_cards" not in message.body and "Donor" not in message.subject
                            for message in mail.outbox))
        self.assertIsNone(JobRun.objects.get(job_key="donor_cards").included_in_digest_at)
