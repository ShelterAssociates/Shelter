"""The 10 AM mail about bills whose material was shifted: once for each news, to the four readers."""

import io
import json
from unittest import mock

from django.core import mail as django_mail
from django.core.management import call_command

from invoices import jobs, mail
from invoices.models import Invoice, ShiftedBill
from invoices.tests.test_shifted_bills import BillCase
from notification.models import EmailPurpose
from notification.services import registry

READERS = ["{}@shelter-associates.org".format(name) for name in ("accounts1", "data", "developer", "sunita")]


class ShiftedMailTests(BillCase):
    def setUp(self):
        super().setUp()
        call_command("seed_notification_config", stdout=io.StringIO())
        EmailPurpose.objects.filter(key="routine_emails").update(is_active=True)
        self.shift()
        django_mail.outbox = []

    def run_job(self, **params):
        django_mail.outbox = []
        call_command("run_job", "invoices_shifted", "--trigger", "manual", "--params", json.dumps(params), stdout=io.StringIO(), stderr=io.StringIO())
        return django_mail.outbox

    def test_one_mail_to_the_four_readers_says_what_was_changed(self):
        self.follow()
        sent = self.run_job()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sorted(sent[0].to), READERS)
        self.assertEqual(sent[0].subject, "Material shifted: 1 invoice changed to the new house")
        text = sent[0].alternatives[0][0]
        for words in ("201", "B/1", "Krupa", "Phase 1", "43", "161", "08-Dec-2026", "/invoices/{}/".format(self.saved.pk)):
            self.assertIn(words, text)
        self.assertIn("only to let you know", text)
        self.assertIn("the invoices that have it are now changed to the new house too", text)
        self.assertEqual(self.flag().told, "changed")

    def test_it_is_said_once_and_again_only_when_something_new_happens(self):
        self.paid()
        self.follow()
        sent = self.run_job()[0]
        self.assertEqual(sent.subject, "Material shifted: 1 invoice changed to the new house")
        self.assertIn("Paid", sent.alternatives[0][0])
        self.assertEqual(self.run_job(), [])
        ShiftedBill.objects.update(state="check", reason="Compare the dates in AVNI with the bill")
        sent = self.run_job()[0]
        self.assertEqual(sent.subject, "Material shifted: 1 invoice to look at")
        self.assertIn("Compare the dates", sent.alternatives[0][0])
        self.assertNotIn("Nothing needs to be done", sent.alternatives[0][0])

    def test_nothing_to_say_sends_nothing(self):
        self.assertEqual(self.run_job(), [])

    def test_a_mail_that_did_not_go_is_sent_the_next_day(self):
        self.follow()
        with mock.patch("invoices.mail.send_email", side_effect=OSError("no mail server")):
            self.run_job()
        self.assertEqual(self.flag().told, "")
        self.assertEqual(len(self.run_job()), 1)

    def test_the_switches_hold_it_back_and_keep_the_news(self):
        self.follow()
        for key in ("routine_emails", mail.SHIFTED):
            EmailPurpose.objects.filter(key=key).update(is_active=False)
            self.assertEqual(self.run_job(), [], key)
            EmailPurpose.objects.filter(key=key).update(is_active=True)
        self.assertEqual(self.flag().told, "")

    def test_a_test_goes_to_that_address_only_and_keeps_the_news(self):
        self.follow()
        sent = self.run_job(test_to="me@example.org")
        self.assertEqual((sent[0].to, sent[0].cc, self.flag().told), (["me@example.org"], [], ""))

    def test_a_cancelled_bill_is_no_news(self):
        self.follow()
        Invoice.objects.update(status="cancelled")
        self.assertEqual(self.run_job(), [])
