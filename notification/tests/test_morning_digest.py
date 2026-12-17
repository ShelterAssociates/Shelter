"""The 9 AM summary email: one email per person, holding only the sections they read."""

import os
import tempfile
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from component.models import ComponentChange
from notification.models import EmailContact, EmailPurpose, EmailRecipient, JobRequest, JobRun
from notification.services import morning_digest, reporting


def contact(slug):
    return EmailContact.objects.create(name=slug, email="{}@shelter-associates.org".format(slug))


def purpose(key, to=(), cc=()):
    row = EmailPurpose.objects.create(key=key, display_name=key)
    for kind, people in (("to", to), ("cc", cc)):
        for person in people:
            EmailRecipient.objects.create(purpose=row, contact=person, kind=kind)
    return row


@override_settings(DEBUG=False, BASE_APP_URL="https://app.test")
class MorningDigestTests(TestCase):
    def setUp(self):
        self.developer, self.data, self.gis = contact("developer"), contact("data"), contact("gis")
        purpose("kml_change", to=[self.gis], cc=[self.developer])
        purpose("avni_console_activity", to=[self.developer, self.data])
        purpose("avni_bulk_update", to=[self.developer, self.data])
        self.user = User.objects.create(username="priya", email="priya@shelter-associates.org")
        self.hour_ago = timezone.now() - timedelta(hours=1)
        handle, self.csv_path = tempfile.mkstemp(suffix=".csv")
        with os.fdopen(handle, "w") as out:
            out.write("uuid,field,old,new,status,error\nu1,Aadhaar number,1,2,updated,\n")
        self.changes = mock.patch.object(morning_digest.job_email, "changes_file_for", return_value=self.csv_path)
        self.changes.start()

    def tearDown(self):
        self.changes.stop()
        os.remove(self.csv_path)

    def kml_change(self, when=None, reason="Redrawn"):
        return ComponentChange.objects.create(
            kind=ComponentChange.DELETE, component_name="Drainage", reason=reason, changed_by=self.user,
            place={"city": "Pune", "slum": "Ganesh Nagar"}, details={"deleted_count": 3},
            created_on=when or self.hour_ago,
        )

    def request(self, job_key="rhs_sync", status="done", params=None, when=None):
        run = JobRun.objects.create(job_key=job_key, status="success" if status == "done" else "failed",
                                    trigger="manual", records_total=4, records_ok=4)
        return JobRequest.objects.create(job_key=job_key, params=params or {}, requested_by=self.user, status=status,
                                         job_run=run, finished_on=when or self.hour_ago, error="boom" if status == "failed" else None)

    def run_digest(self, params=None, trigger="cron"):
        recorder = reporting.start(morning_digest.JOB_KEY, trigger=trigger)
        morning_digest.run(recorder, params)
        return recorder.finish()

    def outbox_by_reader(self):
        return {tuple(message.to): message for message in mail.outbox}

    def gis_body(self):
        return next(m for m in mail.outbox if self.gis.email in m.to).alternatives[0][0]

    def desk_change(self, dry_run=False, status="done"):
        from sanitation_desk.models import ChangeSet

        return ChangeSet.objects.create(
            user=self.user, source="challan", token="t-{}-{}".format(dry_run, status), status=status, dry_run=dry_run,
            reason_category="missed_household", reason="Challan photo shows two more houses.", record_count=1,
            summary="1 saved and checked", confirmed_on=self.hour_ago, finished_on=self.hour_ago,
        )

    def test_changes_made_on_the_sanitation_desk_are_listed_with_the_avni_updates(self):
        change = self.desk_change()
        self.desk_change(dry_run=True)
        self.run_digest()
        message = next(m for m in mail.outbox if self.data.email in m.to)
        html = message.alternatives[0][0]
        self.assertIn("Sanitation desk: Challan editor", html)
        self.assertIn("Challan photo shows two more houses.", html)
        self.assertIn("/sanitation-desk/changes/{}/".format(change.pk), html)
        self.assertIn(">Open change</a>", html)
        self.assertEqual(html.count("Sanitation desk: Challan editor"), 1)       # the dry run is left out
        self.assertIn("Sanitation desk: Challan editor by priya: success", message.body)

    def test_each_person_gets_one_email_with_only_their_sections(self):
        self.kml_change()
        self.request("rhs_sync")
        self.request("avni_bulk_update", params={"bulk_update_id": 3, "dry_run": False})
        run = self.run_digest()
        self.assertEqual(run.status, "success")
        emails = self.outbox_by_reader()
        self.assertEqual(sorted(emails), [(self.data.email,), (self.developer.email,), (self.gis.email,)])

        developer = emails[(self.developer.email,)]
        body = developer.alternatives[0][0]
        for heading in ("KML changes (1)", "Runs from the console and shell (1)", "Data written into AVNI (1)"):
            self.assertIn(heading, body)
        self.assertEqual([name for name, _, _ in developer.attachments], ["avni_bulk_update-request{}.csv".format(
            JobRequest.objects.get(job_key="avni_bulk_update").pk)])
        self.assertIn("1 KML change, 1 run, 1 AVNI update", developer.subject)

        data = emails[(self.data.email,)]
        self.assertNotIn("KML changes", data.alternatives[0][0])
        self.assertNotIn("Ganesh Nagar", data.body)
        self.assertEqual(len(data.attachments), 1)

        gis = emails[(self.gis.email,)]
        gis_body = gis.alternatives[0][0]
        self.assertIn("Deleted Drainage (3 features)", gis_body)
        self.assertIn("Reason: Redrawn", gis_body)
        self.assertNotIn("Runs from the console", gis_body)
        self.assertNotIn("Data written into AVNI", gis_body)
        self.assertEqual(gis.attachments, [])
        self.assertEqual(gis.cc, [])

    def test_people_reading_the_same_sections_share_one_email(self):
        self.kml_change()
        self.run_digest()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(sorted(mail.outbox[0].to), [self.developer.email, self.gis.email])

    def test_quiet_day_sends_nothing(self):
        run = self.run_digest()
        self.assertEqual(mail.outbox, [])
        self.assertEqual(run.status, "success")

    def test_dry_runs_and_the_digest_itself_are_left_out(self):
        self.request("avni_bulk_update", params={"bulk_update_id": 3, "dry_run": True})
        self.request(morning_digest.JOB_KEY)
        self.request("design_batch")
        self.run_digest()
        self.assertEqual(mail.outbox, [])

    def test_period_starts_where_the_last_successful_scheduled_run_started(self):
        JobRun.objects.create(job_key=morning_digest.JOB_KEY, status="success", trigger="cron",
                              started_on=timezone.now() - timedelta(hours=2))
        JobRun.objects.create(job_key=morning_digest.JOB_KEY, status="success", trigger="manual",
                              started_on=timezone.now() - timedelta(minutes=30))
        self.kml_change(when=timezone.now() - timedelta(hours=3), reason="already mailed")
        self.kml_change(when=self.hour_ago, reason="new one")
        self.run_digest()
        body = self.gis_body()
        self.assertIn("new one", body)
        self.assertNotIn("already mailed", body)

    def test_failed_previous_run_rolls_its_period_into_this_one(self):
        JobRun.objects.create(job_key=morning_digest.JOB_KEY, status="failed", trigger="cron",
                              started_on=timezone.now() - timedelta(hours=10))
        self.kml_change(when=timezone.now() - timedelta(hours=20), reason="from the failed morning")
        self.run_digest()
        self.assertIn("from the failed morning", self.gis_body())

    def test_failed_run_is_listed_and_marked_as_already_emailed(self):
        self.request("rhs_sync", status="failed")
        self.run_digest()
        body = mail.outbox[0].alternatives[0][0]
        self.assertIn("boom", body)
        self.assertIn("Failure email sent at the time.", body)

    def test_changes_too_large_are_linked_not_attached(self):
        self.request("avni_bulk_update", params={"bulk_update_id": 3})
        with mock.patch.object(morning_digest, "MAX_ATTACH_TOTAL", 5):
            self.run_digest()
        message = mail.outbox[0]
        self.assertEqual(message.attachments, [])
        self.assertIn("too large to attach", message.alternatives[0][0])

    def test_send_failure_fails_the_run_and_other_emails_still_go(self):
        self.kml_change()
        self.request("rhs_sync")
        real_send = morning_digest.send_email

        def flaky(to, *args, **kwargs):
            if to == [self.gis.email]:
                raise RuntimeError("smtp down")
            return real_send(to, *args, **kwargs)

        with mock.patch.object(morning_digest, "send_email", side_effect=flaky):
            run = self.run_digest()
        self.assertIn(run.status, ("partial", "failed"))
        self.assertEqual(sorted(tuple(m.to) for m in mail.outbox), [(self.data.email,), (self.developer.email,)])

    def test_section_without_readers_fails_the_run(self):
        EmailPurpose.objects.filter(key="kml_change").delete()
        self.kml_change()
        with override_settings(KML_CHANGE_NOTIFY_EMAILS=[]):
            run = self.run_digest()
        self.assertEqual(run.status, "failed")

    def test_test_address_gets_every_email_marked_test(self):
        self.kml_change()
        self.request("rhs_sync")
        self.run_digest(params={"test_to": "tester@shelter-associates.org"}, trigger="manual")
        self.assertTrue(mail.outbox)
        for message in mail.outbox:
            self.assertEqual(message.to, ["tester@shelter-associates.org"])
            self.assertTrue(message.subject.startswith("[TEST] "))
