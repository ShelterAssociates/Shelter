"""One switch stops every scheduled email: nothing leaves, the jobs still do their other work, no mail is recorded as
sent, and switching it on again brings no flood of old ones."""

import io
import os
import re
import subprocess
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.core import mail as django_mail
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from component.models import ComponentChange
from invoices.models import CheckRequest
from monitoring.models import CycleMail, Entry
from monitoring.services import mail as monitoring_mail
from monitoring.tests.support import ListCase
from notification.models import EmailContact, EmailPurpose, EmailRecipient, JobDefinition, JobRequest, JobRun
from notification.services import queue, registry, reporting, routine
from survey.models import SyncDuplicate
from verification.models import AGREEMENT, CHALLAN, VERIFIED, Item
from verification.services import decide
from verification.tests.support import DAY, Case

QUIET = io.StringIO
TEST_ADDRESS = "me@shelter-associates.org"


def switch(on):
    EmailPurpose.objects.update_or_create(key=routine.PURPOSE, defaults={"display_name": "All", "is_active": on})


def run(key, **params):
    """The mails of one scheduled run of a registry job."""
    django_mail.outbox = []
    recorder = reporting.start(key, trigger="cron")
    registry.resolve(key)(recorder, params)
    run.last = recorder.finish()
    return django_mail.outbox


class SwitchTests(TestCase):
    def test_the_row_in_admin_decides_and_without_it_the_setting(self):
        self.assertTrue(routine.switched_on())      # test settings
        with override_settings(ROUTINE_EMAILS_DEFAULT=False):
            self.assertFalse(routine.switched_on())
            switch(True)
            self.assertTrue(routine.switched_on())
        switch(False)
        self.assertFalse(routine.switched_on())

    def test_the_site_itself_starts_switched_off(self):
        text = open(os.path.join(settings.BASE_DIR, "shelter", "settings.py")).read()
        self.assertIn("\nROUTINE_EMAILS_DEFAULT = False\n", text)

    def test_a_test_address_always_passes_and_a_held_mail_is_one_log_line(self):
        switch(False)
        self.assertTrue(routine.may_send("x", "me@example.org"))
        with self.assertLogs("notification.services.routine", "INFO") as logs:
            self.assertFalse(routine.may_send("the morning mail"))
        self.assertEqual(len(logs.output), 1)
        self.assertIn("the morning mail", logs.output[0])

    def test_the_seed_adds_the_switch_off_and_never_touches_it_again(self):
        call_command("seed_notification_config", stdout=QUIET())
        row = EmailPurpose.objects.get(key=routine.PURPOSE)
        self.assertFalse(row.is_active)
        EmailPurpose.objects.filter(pk=row.pk).update(is_active=True)
        call_command("seed_notification_config", stdout=QUIET())
        self.assertTrue(EmailPurpose.objects.get(key=routine.PURPOSE).is_active)


class SenderTests(SimpleTestCase):
    """A new sender of mail has to be added here, as stopped by the switch or kept on purpose."""
    STOPPED = {"avni/jobs/duplicates.py", "deploy/reminder.sh", "invoices/mail.py", "monitoring/services/mail.py",
               "notification/services/morning_digest.py", "qgis_link/mail.py", "verification/services/mail.py"}
    BOTH = {"notification/services/email.py"}       # the nightly digest is stopped, failure alerts are kept
    KEPT = {"appraisal/services/mail.py", "component/views.py", "design_studio/services/email.py", "helpers/views.py",
            "helpers/services/send_email.py", "invoices/bills.py", "mastersheet/views.py", "photos/services/email.py",
            "qgis_link/alerts.py"}

    def test_every_sender_is_known(self):
        files = subprocess.check_output(["git", "ls-files", "-co", "--exclude-standard", "*.py", "*.sh"],
                                        cwd=settings.BASE_DIR).decode().split()
        sends = re.compile(r"import send_(email|mail)|EmailMultiAlternatives\(|EmailMessage\(|mail_admins|smtplib")
        found = set()
        for name in files:
            path = os.path.join(settings.BASE_DIR, name)
            if "/tests/" in name or "/test_" in name or not os.path.exists(path):
                continue
            with open(path, encoding="utf-8", errors="ignore") as handle:
                if sends.search(handle.read()):
                    found.add(name)
        self.assertEqual(found, self.STOPPED | self.BOTH | self.KEPT)

    def test_the_gis_reminder_asks_before_it_starts_a_tracker(self):
        text = open(os.path.join(settings.BASE_DIR, "deploy", "reminder.sh")).read()
        self.assertLess(text.index("routine.may_send"), text.index("ReminderTracker.objects"))


@override_settings(DEBUG=False, BASE_APP_URL="https://app.test", JOB_NOTIFY_FALLBACK_EMAILS=["ops@example.org"],
                   KML_CHANGE_NOTIFY_EMAILS=["gis@example.org"])
class SummaryTests(TestCase):
    def change(self, name):
        ComponentChange.objects.create(kind=ComponentChange.DELETE, component_name=name, place={}, details={},
                                       created_on=timezone.now())

    def test_the_9_am_summary_waits_and_old_days_are_not_mailed_later(self):
        switch(False)
        self.change("Old drain")
        self.assertEqual(run("morning_digest"), [])
        self.assertEqual((run.last.status, run.last.records_ok), ("success", 0))
        self.change("Trial drain")
        self.assertTrue(run("morning_digest", test_to=TEST_ADDRESS))
        run.last.delete()
        switch(True)
        self.change("New road")
        message, = run("morning_digest")
        self.assertIn("New road", message.body)
        self.assertNotIn("Old drain", message.body)

    def nightly(self, name):
        job = JobDefinition.objects.get_or_create(key=name, defaults={"display_name": name})[0]
        return JobRun.objects.create(job=job, job_key=name, status="success", finished_on=timezone.now())

    def test_the_job_digest_waits_still_closes_stuck_runs_and_lists_only_later_runs(self):
        switch(False)
        old = self.nightly("old_job")
        stuck = JobRun.objects.create(job_key="stuck", status="running", started_on=timezone.now() - timedelta(days=2))
        call_command("send_job_digest", stdout=QUIET())
        self.assertEqual(django_mail.outbox, [])
        old.refresh_from_db(), stuck.refresh_from_db()
        self.assertIsNone(old.included_in_digest_at)
        self.assertEqual(stuck.status, "crashed")
        self.assertIsNotNone(JobDefinition.objects.get(key="old_job").last_digest_checked_at)
        switch(True)
        self.nightly("new_job")
        call_command("send_job_digest", stdout=QUIET())
        message, = django_mail.outbox
        self.assertIn("new_job", message.body)
        self.assertNotIn("old_job", message.body)
        self.assertNotIn("stuck", message.body)

    def test_a_digest_that_could_not_be_sent_still_goes_into_the_next(self):
        self.nightly("old_job")
        with mock.patch("notification.services.email.send_digest", return_value=None):
            call_command("send_job_digest", stdout=QUIET(), stderr=QUIET())
        call_command("send_job_digest", stdout=QUIET())
        self.assertIn("old_job", django_mail.outbox[0].body)

    def test_failures_are_still_mailed_at_once(self):
        switch(False)
        with mock.patch("notification.services.registry.resolve", side_effect=registry.JobUnavailable("gone")):
            try:
                call_command("run_job", "rhs_sync", stdout=QUIET())
            except Exception:  # noqa: BLE001 - run_job also ends with an error
                pass
        self.assertIn("FAILED", django_mail.outbox[0].subject)
        django_mail.outbox = []
        request = JobRequest.objects.create(job_key="rhs_sync", params={}, status="failed", error="boom")
        queue.report(request)
        self.assertEqual(len(django_mail.outbox), 1)

    def test_a_password_mail_and_a_mail_from_a_button_still_go(self):
        from helpers.services.send_email import send_email

        switch(False)
        send_email(["someone@example.org"], "Your export is ready", plain_message="Ready")
        self.assertEqual(len(django_mail.outbox), 1)


@override_settings(DEBUG=False, BASE_APP_URL="https://app.test")
class VerificationAndInvoicesTests(Case):
    def setUp(self):
        super().setUp()
        call_command("seed_notification_config", stdout=QUIET())
        self.household()
        self.toilet(p1=DAY(2026, 12, 5), p2=DAY(2026, 12, 9))
        self.challan()
        self.refresh(timezone.now())
        for city_purpose in EmailPurpose.objects.filter(key="verification-team-thane"):
            contact = EmailContact.objects.get(email="arvind@shelter-associates.org")
            EmailRecipient.objects.get_or_create(purpose=city_purpose, contact=contact, kind="to")

    def reject(self):
        item = self.item(AGREEMENT)
        decide.reject(self.data, item.pk, item.fingerprint, 1, comment="The back side of the agreement is missing")

    def test_no_daily_or_weekly_mail_goes_and_no_reminder_is_counted(self):
        self.reject()
        for key in ("verification_daily", "verification_weekly", "invoices_daily", "invoices_weekly"):
            self.assertEqual(run(key), [], key)
            self.assertEqual((run.last.status, run.last.records_ok), ("success", 0), key)
        item = self.item(AGREEMENT)
        self.assertEqual((item.reminder_count, item.reminded_on), (0, None))
        self.assertFalse(item.events.filter(kind="reminded").exists())

    def test_a_test_address_still_gets_them(self):
        self.reject()
        for key in ("verification_daily", "verification_weekly"):
            sent = run(key, test_to=TEST_ADDRESS)
            self.assertTrue(sent, key)
            self.assertEqual({tuple(message.to) for message in sent}, {(TEST_ADDRESS,)})

    def test_requests_of_accounts_still_close(self):
        item = self.item(CHALLAN)
        check = CheckRequest.objects.create(item=item, kind=CheckRequest.PAPER, asked_by=self.accounts)
        Item.objects.filter(pk=item.pk).update(status=VERIFIED)
        run("verification_daily")
        check.refresh_from_db()
        self.assertIsNotNone(check.closed_on)

    def test_old_drafts_are_still_released(self):
        with mock.patch("invoices.jobs.release_drafts", return_value=[]) as release:
            run("invoices_daily")
        self.assertEqual(release.call_count, 1)

    def test_switched_on_again_each_reader_gets_one_mail_of_what_is_still_open(self):
        self.reject()
        for _ in range(3):
            run("verification_daily")
        switch(True)
        sent = run("verification_daily")
        team = [message for message in sent if "arvind@shelter-associates.org" in message.to]
        self.assertEqual(len(team), 1)
        self.assertEqual(self.item(AGREEMENT).reminder_count, 1)
        checkers = [message for message in sent if message not in team]
        self.assertEqual(len(checkers), 1)
        self.assertIn(" new", checkers[0].subject, "what came while it was off was never mailed, so it is new now")


class MonitoringTests(ListCase):
    def setUp(self):
        super().setUp()
        self.toilet(p1=DAY(2026, 12, 8))
        self.refresh()
        EmailPurpose.objects.create(key=monitoring_mail.purpose_key("Thane"), display_name="Monitoring Thane")
        EmailRecipient.objects.create(purpose=EmailPurpose.objects.get(key=monitoring_mail.purpose_key("Thane")),
                                      contact=EmailContact.objects.create(name="t", email="t@example.org"))

    def test_the_list_is_built_no_mail_goes_and_later_the_city_gets_one(self):
        switch(False)
        with mock.patch("monitoring.jobs.timezone.localdate", return_value=DAY(2026, 12, 22)):
            self.assertEqual(run("monitoring_daily"), [])
        self.assertTrue(Entry.objects.exists())
        self.assertFalse(CycleMail.objects.exists())
        switch(True)
        with mock.patch("monitoring.jobs.timezone.localdate", return_value=DAY(2026, 12, 23)):
            self.assertEqual(len(run("monitoring_daily")), 1)
            self.assertEqual(run("monitoring_daily"), [])


class DuplicateTests(Case):
    def setUp(self):
        super().setUp()
        from avni.jobs import duplicates

        self.job = duplicates
        purpose = EmailPurpose.objects.create(key=duplicates.purpose_key("Thane"), display_name="Duplicates Thane")
        EmailRecipient.objects.create(purpose=purpose, contact=EmailContact.objects.create(name="t", email="t@example.org"))
        self.group = SyncDuplicate.objects.create(
            provider="avni", kind=SyncDuplicate.HOUSEHOLD, key="k", city=self.city, slum=self.slum, household_number="42",
            external_ids=["a", "b"], in_mail=True, details={"alerts": [{"kind": "encounter", "id": "e1", "what": "Old form", "day": ""}]})

    def alert(self, work, external_id):
        from survey import duplicates

        duplicates.hold(self.group.pk, "encounter", external_id, work)

    def test_the_weekly_list_waits_and_marks_nobody_told(self):
        switch(False)
        self.assertEqual(run("duplicate_digest"), [])
        self.group.refresh_from_db()
        self.assertIsNone(self.group.notified_on)
        switch(True)
        self.assertEqual(len(run("duplicate_digest")), 1)

    def test_the_nightly_alert_of_the_days_off_is_kept_as_not_mailed(self):
        switch(False)
        self.assertEqual(self.job.alert_step(), {})
        self.group.refresh_from_db()
        self.assertEqual(self.group.details["alerts"], [])
        self.assertEqual(self.group.details["not_mailed"][0]["id"], "e1")
        self.assertNotIn("alerted", self.group.details)
        self.alert("Old form", "e1")         # read again by a later sync: not queued twice
        switch(True)
        self.assertEqual(self.job.alert_step(), {})
        self.alert("New form", "e2")
        self.assertEqual(self.job.alert_step(), {"Thane": 1})
        self.assertNotIn("Old form", django_mail.outbox[0].alternatives[0][0])
