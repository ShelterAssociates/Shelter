import io
from datetime import timedelta
from unittest import mock

from django.core import mail as outbox
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from openpyxl import load_workbook

from avni.jobs.duplicates import purpose_key
from avni.tests.support import make_city, make_slum
from graphs.models import HouseholdData
from notification.models import EmailContact, EmailPurpose, EmailRecipient, JobDefinition
from notification.services import registry, reporting
from qgis_link import jobs, mail, usage, workbook
from qgis_link.models import Activity, HouseCount

HEAD, PHONE = "Marker Head Name", "9876501234"


def run_job(params=None):
    recorder = reporting.start("qgis_house_gaps", "manual")
    jobs.house_gaps_monthly(recorder, params)
    return recorder.finish()


@override_settings(QGIS_MAIL_MARK_HOUSES=25, QGIS_MAIL_MARK_SHARE=5)
class HouseGapsMailTests(TestCase):
    def setUp(self):
        self.city = make_city("Thane")
        self.slum = make_slum(self.city)
        self.month = timezone.localtime().date().replace(day=1)
        for number in ("0012", "13"):
            self.household(self.slum, number)
        purpose = EmailPurpose.objects.create(key=purpose_key("Thane"), display_name="Duplicates Thane")
        for kind, address in (("to", "thane@example.org"), ("cc", "data@example.org")):
            contact = EmailContact.objects.create(name=address, email=address)
            EmailRecipient.objects.create(purpose=purpose, contact=contact, kind=kind)
        outbox.outbox.clear()

    def household(self, slum, number):
        city = slum.electoral_ward.administrative_ward.city
        HouseholdData.objects.create(household_number=number, slum=slum, city=city, submission_date=timezone.now(), rhs_data={
            "group_og5bx85/Full_name_of_the_head_of_the_household": HEAD, "group_el9cl08/Enter_the_10_digit_mobile_number": PHONE})

    def test_counts_are_stored_once_per_month(self):
        run_job()
        run_job()
        count = HouseCount.objects.get()
        self.assertEqual((count.slum, count.month, count.houses, count.households, count.surveyed_not_on_map),
                         (self.slum, self.month, 0, 2, 2))

    def test_mail_goes_to_the_duplicates_recipients(self):
        run = run_job()
        sent = outbox.outbox[0]
        self.assertEqual((sent.to, sent.cc), (["thane@example.org"], ["data@example.org"]))
        self.assertEqual(run.status, "success")

    def test_subject_and_first_line_carry_the_city_total(self):
        run_job()
        sent = outbox.outbox[0]
        self.assertEqual(sent.subject, "Thane: 2 surveyed houses are not on the map")
        self.assertIn("Thane: 2 surveyed houses are not on the map", sent.alternatives[0][0])

    def test_big_slums_are_marked(self):
        self.assertTrue(mail.marked(25, 10000))
        self.assertFalse(mail.marked(24, 600))
        self.assertTrue(mail.marked(10, 200))
        self.assertFalse(mail.marked(0, 0))

    def test_since_last_month(self):
        HouseCount.objects.create(slum=self.slum, month=usage.months_back(self.month, 1), households=5, surveyed_not_on_map=5)
        run_job()
        self.assertEqual(mail.rows_of(self.city, self.month)[0]["since"], "-3")
        self.assertIn("Since last month: -3", outbox.outbox[0].alternatives[0][0])

    def test_city_without_gaps_gets_no_mail(self):
        HouseholdData.objects.all().delete()
        run_job()
        self.assertEqual(outbox.outbox, [])

    def test_city_without_recipients_is_reported(self):
        self.household(make_slum(make_city("Pune"), name="Janata Nagar", code="JN1"), "7")
        run = run_job()
        self.assertEqual(run.steps.get(name="mail").extras["cities_without_mail_list"], "Pune")
        self.assertEqual((run.status, len(outbox.outbox)), ("success", 1))

    def test_mail_and_attachment_hold_numbers_only(self):
        run_job()
        sent = outbox.outbox[0]
        name, content, mimetype = sent.attachments[0]
        self.assertEqual(mimetype, workbook.XLSX)
        book = load_workbook(io.BytesIO(content))
        cells = [str(cell.value) for page in book for row in page.iter_rows() for cell in row if cell.value is not None]
        self.assertEqual([row[0].value for row in book[self.slum.name].iter_rows(min_row=2)], ["12", "13"])
        for marker in (HEAD, PHONE):
            self.assertNotIn(marker, sent.alternatives[0][0])
            self.assertNotIn(marker, " ".join(cells))

    def test_excel_cannot_start_a_formula(self):
        row = {"name": "=1+1", "surveyed_not_on_map": ["=1+1", "+2", "-3", "@x"], "on_map_not_surveyed": []}
        _, content, _ = workbook.house_gaps_workbook(self.city, [row, dict(row, name="=1+1")])
        book = load_workbook(io.BytesIO(content))
        self.assertEqual(len(set(book.sheetnames)), 3)
        for page in book:
            for cells in page.iter_rows():
                for cell in cells:
                    self.assertNotEqual(cell.data_type, "f")

    def test_test_to_overrides_recipients(self):
        old = timezone.now() - timedelta(days=500)
        Activity.objects.create(username="asha.gis", kind="sign_in", happened_on=old, received_on=old)
        run_job({"test_to": "me@example.org"})
        sent = outbox.outbox[0]
        self.assertEqual((sent.to, sent.cc), (["me@example.org"], []))
        self.assertTrue(sent.subject.startswith("[TEST] "))
        self.assertEqual(Activity.objects.count(), 1)

    def test_the_job_clears_old_usage_lines(self):
        old = timezone.now() - timedelta(days=500)
        Activity.objects.create(username="asha.gis", kind="sign_in", happened_on=old, received_on=old)
        run_job()
        self.assertEqual(Activity.objects.count(), 0)

    def test_one_city_failing_does_not_stop_the_others(self):
        with mock.patch("qgis_link.mail.send_email", side_effect=RuntimeError("mail broke")):
            run = run_job()
        self.assertEqual(run.steps.get(name="mail").records_failed, 1)
        self.assertEqual(HouseCount.objects.count(), 1)

    def test_the_jobs_are_registered_and_seeded(self):
        self.assertIs(registry.resolve("qgis_house_gaps"), jobs.house_gaps_monthly)
        call_command("seed_notification_config", stdout=io.StringIO())
        job = JobDefinition.objects.get(key="qgis_house_gaps")
        self.assertEqual((job.expected_times, job.expected_days_of_month), ("09:00", "1"))
        self.assertTrue(JobDefinition.objects.filter(key="qgis_latest", expected_times="").exists())
