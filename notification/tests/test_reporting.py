import logging
import os
import shutil
import tempfile
from datetime import datetime, timedelta
from io import StringIO
from unittest import mock

from django.core import mail
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from notification.models import (
    DAY_KEYS,
    EmailContact,
    EmailPurpose,
    EmailRecipient,
    JobDefinition,
    JobRun,
)
from notification.services import contacts, reporting


class NoRunTests(SimpleTestCase):
    def test_helpers_are_noops_without_a_run(self):
        reporting.fail(ValueError("x"))
        reporting.expect(5)
        reporting.skip()
        with reporting.record(slum="a", household="1") as item:
            self.assertIsNone(item)


class FakeStep(object):
    def __init__(self):
        self.errors = []

    def note_error(self, message):
        self.errors.append(message)


class ErrorCaptureTests(SimpleTestCase):
    def test_malformed_logger_call_does_not_raise(self):
        step = FakeStep()
        handler = reporting._ErrorCapture(step)
        log = logging.getLogger("notification.tests.malformed")
        log.addHandler(handler)
        try:
            log.error(ValueError("boom"), "0042")
        finally:
            log.removeHandler(handler)
        self.assertEqual(len(step.errors), 1)
        self.assertIn("boom", step.errors[0])

    def test_error_inside_record_marks_record(self):
        step = FakeStep()
        handler = reporting._ErrorCapture(step)
        item = reporting._Record("slum", "hh", None)
        reporting._state.record = item
        try:
            handler.emit(logging.LogRecord("x", logging.ERROR, "", 0, "bad %s", ("y",), None))
        finally:
            reporting._state.record = None
        self.assertTrue(item.failed)
        self.assertEqual(item.reason, "bad y")
        self.assertEqual(step.errors, [])


class DetailWriterTests(SimpleTestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_creates_directory_and_writes_lines(self):
        path = os.path.join(self.dir, "run", "job.txt")
        writer = reporting._DetailWriter(path)
        writer.line("OK", "step", "Pune", "Ganesh Nagar", "0412")
        writer.line("FAIL", "step", "Thane", "Kisan", "0087", "KeyError: 'x'")
        writer.close()
        with open(path) as handle:
            content = handle.read()
        self.assertIn("OK", content)
        self.assertIn("KeyError", content)

    def test_unwritable_path_is_silent(self):
        writer = reporting._DetailWriter("/proc/definitely/not/writable.txt")
        writer.line("OK", "s", "c", "sl", "hh")
        writer.close()


class ScheduleParsingTests(SimpleTestCase):
    def test_times_and_days(self):
        d = JobDefinition(expected_times="02:00, 23:15,bad", expected_days="mon,Wed")
        self.assertEqual(d.expected_time_list(), [(2, 0), (23, 15)])
        self.assertEqual(d.expected_day_set(), {"mon", "wed"})
        self.assertEqual(JobDefinition(expected_days="*").expected_day_set(), set(DAY_KEYS))

    def test_month_days(self):
        d = JobDefinition(expected_days_of_month="1, 16,x")
        self.assertEqual(d.expected_month_day_set(), {1, 16})
        self.assertEqual(JobDefinition().expected_month_day_set(), set())


@override_settings(DEBUG=False)
class RecorderDbTests(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media)
        self.override.enable()

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)

    def test_full_run_rolls_up_counts_and_cities(self):
        recorder = reporting.start("unit", trigger="manual")
        with recorder.step("s1", loggers=["notification.tests.run"]) as step:
            step.expect(4)
            reporting.note(window_start="2026-09-01T00:00:00.000Z")
            with reporting.record(city="Pune", household="1"):
                pass
            with reporting.record(city="Pune", household="2"):
                reporting.fail(KeyError("k"))
            with reporting.record(city="Thane", household="3"):
                logging.getLogger("notification.tests.run").error("swallowed %s", "err")
            step.skip(reason="voided")
        run = recorder.finish()

        self.assertEqual(run.status, "partial")
        self.assertEqual((run.records_total, run.records_ok, run.records_failed), (3, 1, 2))
        step_model = run.steps.get()
        self.assertEqual(step_model.records_skipped, 2)
        stats = {c.city_name: (c.records_ok, c.records_failed) for c in step_model.city_stats.all()}
        self.assertEqual(stats, {"Pune": (1, 1), "Thane": (0, 1)})
        self.assertEqual(len(step_model.sample_failures), 2)
        self.assertEqual(step_model.extras, {"window_start": "2026-09-01T00:00:00.000Z"})
        self.assertTrue(os.path.exists(run.detail_file_path))
        self.assertIn("job_reports", run.detail_file_path)

    def test_exception_propagates_and_step_fails(self):
        recorder = reporting.start("unit2", trigger="manual")
        with self.assertRaises(RuntimeError):
            with recorder.step("boom"):
                with reporting.record(city="Pune", household="1"):
                    raise RuntimeError("bad")
        run = recorder.finish(status="failed", error="bad")
        self.assertEqual(run.status, "failed")
        self.assertEqual(run.steps.get().status, "failed")
        self.assertIsNone(reporting.active_run())


class ContactsTests(TestCase):
    def test_resolves_active_rows_by_kind(self):
        purpose = EmailPurpose.objects.create(key="p", display_name="P")
        a = EmailContact.objects.create(name="A", email="a@example.org")
        b = EmailContact.objects.create(name="B", email="b@example.org")
        c = EmailContact.objects.create(name="C", email="c@example.org", is_active=False)
        EmailRecipient.objects.create(purpose=purpose, contact=a, kind="to")
        EmailRecipient.objects.create(purpose=purpose, contact=b, kind="cc")
        EmailRecipient.objects.create(purpose=purpose, contact=c, kind="to")
        self.assertEqual(contacts.recipients_for("p"), (["a@example.org"], ["b@example.org"], []))

    @override_settings(KML_CHANGE_NOTIFY_EMAILS=["fb@example.org"])
    def test_settings_fallback_when_empty(self):
        self.assertEqual(contacts.recipients_for("kml_change")[0], ["fb@example.org"])

    @override_settings(KML_CHANGE_NOTIFY_EMAILS=["fb@example.org"])
    def test_switched_off_purpose_sends_nothing_not_even_the_fallback(self):
        purpose = EmailPurpose.objects.create(key="kml_change", display_name="K", is_active=False)
        a = EmailContact.objects.create(name="A", email="a@example.org")
        EmailRecipient.objects.create(purpose=purpose, contact=a, kind="to")
        self.assertEqual(contacts.recipients_for("kml_change"), ([], [], []))


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class DevRedirectTests(TestCase):
    def setUp(self):
        from helpers.services.send_email import send_email

        self.send_email = send_email
        real = EmailPurpose.objects.create(key="p", display_name="P")
        r = EmailContact.objects.create(name="R", email="real@example.org")
        EmailRecipient.objects.create(purpose=real, contact=r, kind="to")

    @override_settings(DEBUG=True)
    def test_debug_redirects_to_dev_only(self):
        dev = EmailPurpose.objects.create(key="dev_redirect", display_name="Dev")
        d = EmailContact.objects.create(name="Dev", email="dev@example.org")
        EmailRecipient.objects.create(purpose=dev, contact=d, kind="to")
        self.send_email(["real@example.org"], "Hello", None, None, "plain", cc=["cc@example.org"])
        msg = mail.outbox[0]
        self.assertEqual(msg.to, ["dev@example.org"])
        self.assertEqual(msg.cc, [])
        self.assertTrue(msg.subject.startswith("[DEV] "))
        self.assertIn("real@example.org", msg.body)
        self.assertIn("cc@example.org", msg.alternatives[0][0])

    @override_settings(DEBUG=True, EMAIL_DEV_REDIRECT_TO=[])
    def test_debug_without_dev_contact_refuses(self):
        with self.assertRaises(RuntimeError):
            self.send_email(["real@example.org"], "Hello", None, None, "plain")
        self.assertEqual(mail.outbox, [])

    @override_settings(DEBUG=False)
    def test_production_untouched(self):
        self.send_email(["real@example.org"], "Hello", None, None, "plain")
        self.assertEqual(mail.outbox[0].to, ["real@example.org"])
        self.assertEqual(mail.outbox[0].subject, "Hello")


class MissedSlotTests(TestCase):
    def _cmd(self):
        from notification.management.commands.send_job_digest import Command

        return Command()

    def _aware(self, y, m, d, hh, mm):
        return timezone.make_aware(datetime(y, m, d, hh, mm))

    def test_missed_and_seen_slots(self):
        job = JobDefinition.objects.create(
            key="j", display_name="J", expected_times="23:00", grace_minutes=60
        )
        since = self._aware(2026, 9, 8, 6, 0)
        until = self._aware(2026, 9, 10, 6, 0)
        JobRun.objects.create(job=job, job_key="j", started_on=self._aware(2026, 9, 8, 23, 10))
        with mock.patch("django.utils.timezone.now", return_value=until):
            missed = self._cmd().missed_slots(job, since, until)
        self.assertEqual([m["expected_at"] for m in missed], [self._aware(2026, 9, 9, 23, 0)])

    def test_month_day_filter(self):
        job = JobDefinition.objects.create(
            key="f", display_name="F", expected_times="23:00",
            expected_days_of_month="1,16", grace_minutes=60,
        )
        since = self._aware(2026, 9, 1, 0, 0)
        until = self._aware(2026, 9, 20, 0, 0)
        with mock.patch("django.utils.timezone.now", return_value=until):
            missed = self._cmd().missed_slots(job, since, until)
        self.assertEqual(
            [m["expected_at"].day for m in missed], [1, 16]
        )

    def test_slot_still_within_grace_is_not_missed(self):
        job = JobDefinition.objects.create(
            key="g", display_name="G", expected_times="23:00", grace_minutes=120
        )
        until = self._aware(2026, 9, 9, 23, 30)
        with mock.patch("django.utils.timezone.now", return_value=until):
            missed = self._cmd().missed_slots(job, until - timedelta(days=1), until)
        self.assertEqual(missed, [])


@override_settings(DEBUG=False)
class ReportExternalJobTests(TestCase):
    def test_creates_completed_run_with_metrics(self):
        from django.core.management import call_command

        JobDefinition.objects.create(key="ext", display_name="Ext", runner="external")
        call_command(
            "report_external_job", "ext", "--exit-code", "0",
            "--metric", "dirs_removed=3", "--metric", "mb_reclaimed=12", "--no-email",
        )
        run = JobRun.objects.get(job_key="ext")
        self.assertEqual(run.status, "success")
        self.assertEqual(run.steps.get().extras, {"dirs_removed": "3", "mb_reclaimed": "12"})

    def test_nonzero_exit_is_failed(self):
        from django.core.management import call_command

        call_command("report_external_job", "ext2", "--exit-code", "1", "--no-email")
        run = JobRun.objects.get(job_key="ext2")
        self.assertEqual(run.status, "failed")
        self.assertIn("exit code 1", run.error)
        self.assertFalse(JobDefinition.objects.get(key="ext2").is_active)


@override_settings(DEBUG=False)
class AdminSwitchTests(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media)
        self.override.enable()

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)

    def test_disabled_step_is_recorded_not_run(self):
        job = JobDefinition.objects.create(key="sw", display_name="Sw")
        job.step_configs.create(step_name="b", is_enabled=False)
        ran = []
        recorder = reporting.start("sw", trigger="manual", definition=job)
        for name in ("a", "b"):
            with recorder.step(name) as step:
                if step.disabled:
                    continue
                ran.append(name)
                with reporting.record(city="Pune", household="1"):
                    pass
        run = recorder.finish()
        self.assertEqual(ran, ["a"])
        self.assertEqual(run.status, "success")
        self.assertEqual(
            list(run.steps.values_list("name", "status")), [("a", "success"), ("b", "disabled")]
        )
        self.assertEqual(set(job.step_configs.values_list("step_name", flat=True)), {"a", "b"})

    def test_inactive_job_does_nothing(self):
        from django.core.management import call_command
        from io import StringIO

        JobDefinition.objects.create(key="selftest", display_name="S", is_active=False)
        out = StringIO()
        call_command("run_job", "selftest", "--no-email", stdout=out)
        self.assertIn("switched off", out.getvalue())
        self.assertFalse(JobRun.objects.filter(job_key="selftest").exists())


@override_settings(
    DEBUG=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    JOB_NOTIFY_FALLBACK_EMAILS=["ops@example.org"],
)
class DigestSelfRecordTests(TestCase):
    def test_digest_records_its_own_run(self):
        from django.core.management import call_command

        JobDefinition.objects.create(key="job_digest", display_name="D", expected_times="06:00")
        call_command("send_job_digest")
        self.assertEqual(len(mail.outbox), 1)
        own = JobRun.objects.get(job_key="job_digest")
        self.assertEqual(own.status, "success")
        self.assertIsNotNone(own.included_in_digest_at)


@override_settings(
    DEBUG=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    JOB_NOTIFY_FALLBACK_EMAILS=["ops@example.org"],
)
class DigestContentTests(TestCase):
    def setUp(self):
        from django.core.management import call_command

        call_command("send_job_digest", "--no-email", stdout=StringIO())  # nothing pending
        self.quiet = JobDefinition.objects.create(key="selftest", display_name="Self test", include_in_digest=False)
        self.nightly = JobDefinition.objects.create(key="avni_daily_sync", display_name="Nightly")
        self.stamp = timezone.now() - timedelta(hours=1)

    def run_of(self, definition, key=None):
        return JobRun.objects.create(job=definition, job_key=key or definition.key, status="success",
                                     started_on=self.stamp, finished_on=self.stamp)

    def test_runs_of_jobs_kept_out_of_the_digest_are_neither_listed_nor_marked(self):
        from django.core.management import call_command

        quiet_run = self.run_of(self.quiet)
        listed_run = self.run_of(self.nightly)
        orphan_run = self.run_of(None, key="dashboard_update")
        call_command("send_job_digest")
        body = mail.outbox[-1].body
        self.assertIn("Nightly", body)
        self.assertIn("dashboard_update", body)
        self.assertNotIn("selftest", body)
        listed_run.refresh_from_db(); orphan_run.refresh_from_db(); quiet_run.refresh_from_db()
        self.assertIsNotNone(listed_run.included_in_digest_at)
        self.assertIsNotNone(orphan_run.included_in_digest_at)
        self.assertIsNone(quiet_run.included_in_digest_at)

    def test_manual_runs_are_left_to_their_activity_mail(self):
        from django.core.management import call_command

        manual = JobRun.objects.create(job=self.nightly, job_key="rhs_sync", status="failed", trigger="manual",
                                       started_on=self.stamp, finished_on=self.stamp, error="manual boom")
        self.run_of(self.nightly)
        call_command("send_job_digest")
        body = mail.outbox[-1].body
        self.assertNotIn("manual boom", body)
        self.assertIn("Status: OK", body)
        manual.refresh_from_db()
        self.assertIsNone(manual.included_in_digest_at)

    def test_step_headline_shows_created_and_updated_separately(self):
        from django.core.management import call_command

        from notification.models import JobStep

        run = self.run_of(self.nightly)
        JobStep.objects.create(run=run, name="households:Household", status="success", records_ok=4,
                               extras={"created": "3", "updated": "1", "window_start": "2018-01-01T00:00:00.000Z"})
        JobStep.objects.create(run=run, name="rim", status="success", records_ok=2, order=1, extras=None)
        call_command("send_job_digest")
        body = mail.outbox[-1].body
        self.assertIn("households:Household — 4 synced (3 created, 1 updated), 0 failed, 0 skipped", body)
        self.assertIn("rim — 2 synced, 0 failed, 0 skipped", body)

    def test_city_table_and_cause_lines_are_plain_text(self):
        from django.core.management import call_command

        from notification.models import JobStep, JobStepCityStat

        run = JobRun.objects.create(job=self.nightly, job_key="avni_daily_sync", status="partial",
                                    started_on=self.stamp, finished_on=self.stamp)
        step = JobStep.objects.create(run=run, name="members", status="failed", records_ok=70, records_failed=2,
                                      error="Traceback (most recent call last):\n  boom\nKeyError: 'uuid'")
        JobStepCityStat.objects.create(step=step, city_name="Navi Mumbai", records_ok=70, records_skipped=3)
        JobStepCityStat.objects.create(step=step, city_name="Pune", records_ok=0, records_failed=2)
        call_command("send_job_digest")
        message = mail.outbox[-1]
        self.assertEqual(message.subject, "Shelter Nightly Sync - {} - PARTIAL".format(
            timezone.localtime().strftime("%d %b %Y")))
        self.assertIn("Status: PARTIAL (members: KeyError: 'uuid')", message.body)
        self.assertIn("    City         Synced  Failed  Skipped\n"
                      "    Navi Mumbai  70      0       3\n"
                      "    Pune         0       2       0\n", message.body)
        self.assertIn("    Cause: KeyError: 'uuid'", message.body)
        self.assertNotIn("Traceback", message.body)
        self.assertNotIn("<table", message.body)
        self.assertEqual(message.attachments, [])
        html = message.alternatives[0][0]
        self.assertIn("<table", html)
        self.assertIn("Navi Mumbai", html)
        self.assertIn("Cause: KeyError", html)
        self.assertNotIn("Traceback", html)

    def test_hung_run_names_the_step_that_never_finished(self):
        from django.core.management import call_command

        from notification.models import JobStep

        run = JobRun.objects.create(job=self.nightly, job_key="avni_daily_sync", status="running",
                                    started_on=timezone.now() - timedelta(hours=9))
        JobStep.objects.create(run=run, name="households:Household", status="success", records_ok=5)
        JobStep.objects.create(run=run, name="household_encounters", status="running", order=1)
        call_command("send_job_digest")
        body = mail.outbox[-1].body
        self.assertIn("Status: FAILED (household_encounters hung: Still running after 360 minutes.)", body)
        self.assertIn("Nightly — CRASHED", body)


class SeedTests(TestCase):
    def test_seed_kept_jobs_out_of_the_digest(self):
        from django.core.management import call_command

        call_command("seed_notification_config", stdout=StringIO())
        for key in ("selftest", "avni_bulk_update"):
            self.assertFalse(JobDefinition.objects.get(key=key).include_in_digest, key)
        self.assertFalse(JobDefinition.objects.get(key="selftest").alert_on_failure)
        self.assertTrue(JobDefinition.objects.get(key="dashboard_update").include_in_digest)

    def test_seed_sets_up_the_9am_emails(self):
        from django.core.management import call_command

        call_command("seed_notification_config", stdout=StringIO())
        self.assertEqual(JobDefinition.objects.get(key="job_digest").expected_times, "09:00")
        self.assertEqual(JobDefinition.objects.get(key="morning_digest").expected_times, "09:00")
        self.assertEqual(sorted(contacts.recipients_for("job_digest")[1]),
                         ["dhana@shelter-associates.org", "info@shelter-associates.org"])
        self.assertFalse(EmailPurpose.objects.get(key="design_studio_batch").is_active)

    def test_seed_switches_the_digest_off_for_jobs_already_created_on_first_sight(self):
        from django.core.management import call_command

        JobDefinition.objects.create(key="avni_bulk_update", display_name="Avni Bulk Update")
        call_command("seed_notification_config", stdout=StringIO())
        self.assertFalse(JobDefinition.objects.get(key="avni_bulk_update").include_in_digest)

    def test_seed_creates_the_survey_jobs_and_nightly_steps(self):
        from io import StringIO

        from django.core.management import call_command

        from notification.models import JobDefinition, JobStepConfig

        call_command("seed_notification_config", stdout=StringIO())
        nightly = JobDefinition.objects.get(key="avni_daily_sync")
        steps = list(JobStepConfig.objects.filter(job=nightly).order_by("order").values_list("step_name", flat=True))
        self.assertEqual(steps, [
            "households:Household", "households:Structure", "households:Detailed Socio Economic Survey",
            "daily_reporting", "family_factsheets", "material_challans", "mobilization", "household_encounters",
            "members", "shifted_challans", "verification",
        ])
        self.assertEqual(nightly.max_runtime_minutes, 480)
        for key, minutes in (("household_encounter_sync", 600), ("member_sync", 180), ("subject_sync", 240)):
            job = JobDefinition.objects.get(key=key)
            self.assertEqual((job.expected_times, job.max_runtime_minutes), ("", minutes))
        call_command("seed_notification_config", stdout=StringIO())
        self.assertEqual(JobStepConfig.objects.filter(job=nightly).count(), 11, "idempotent")
