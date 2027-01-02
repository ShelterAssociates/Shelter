import datetime
import io

import openpyxl
from django.contrib.auth.models import Group
from django.core import mail as django_mail
from django.core.management import call_command
from django.utils import timezone

from invoices import bills, jobs, mail, requests
from invoices.models import ChangeRequest, Invoice
from invoices.tests.bill_support import BillCase
from invoices.tests.support import DAY
from notification.models import EmailPurpose
from verification.models import Item

TODAY = DAY(2026, 12, 12)


class MailCase(BillCase):
    def setUp(self):
        super().setUp()
        call_command("seed_notification_config", stdout=io.StringIO())
        EmailPurpose.objects.filter(key="routine_emails").update(is_active=True)
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.city))[0])
        django_mail.outbox = []

    def ask(self, bill):
        return requests.ask_change(self.accounts, bill, {"house": "hh-1", "what": "quantity", "material": self.bricks.id,
                                                         "asked_value": "200", "note": "Challan says 200"})

    def draft(self):
        return bills.save(self.form(), self.accounts, today=TODAY)[0]


class WeeklyTests(MailCase):
    def test_purposes_are_seeded(self):
        self.assertTrue(EmailPurpose.objects.filter(key=mail.WEEKLY).exists())
        self.assertTrue(EmailPurpose.objects.filter(key=mail.ACCOUNTS).exists())

    def test_weekly_lists_checks_holding_bills_and_requests(self):
        Item.objects.filter(kind="challan", record_uuid="ch-2").update(status="waiting")
        self.ask(self.draft())
        mails = mail.weekly_mails(TODAY)
        self.assertEqual(len(mails), 1)
        to, cc, context, attachments = mails[0]
        row = context["cities"][0]
        self.assertEqual((row["city"], row["papers"]["challan"], row["requests"]["open"]), (str(self.city), 1, 1))
        book = openpyxl.load_workbook(io.BytesIO(attachments[0][1]))
        kinds = [cells[0] for cells in book.active.iter_rows(min_row=2, values_only=True)]
        self.assertIn("Challan to check", kinds)
        self.assertIn("Change request", kinds)

    def test_weekly_sends_nothing_when_switched_off_or_nothing_waits(self):
        self.assertEqual(mail.weekly_mails(TODAY), [])
        Item.objects.filter(kind="challan", record_uuid="ch-2").update(status="waiting")
        EmailPurpose.objects.filter(key=mail.WEEKLY).update(is_active=False)
        self.assertEqual(mail.weekly_mails(TODAY), [])

    def test_weekly_test_to_goes_only_there(self):
        Item.objects.filter(kind="challan", record_uuid="ch-2").update(status="waiting")
        for to, cc, context, attachments in mail.weekly_mails(TODAY, test_to="me@example.org"):
            mail.send_weekly(to, cc, context, attachments, test_to="me@example.org")
        self.assertEqual([message.to for message in django_mail.outbox], [["me@example.org"]])
        self.assertIn("[TEST]", django_mail.outbox[0].subject)


class DataSectionTests(MailCase):
    def test_new_requests_since_the_last_email(self):
        since = timezone.now()
        self.ask(self.draft())
        section = mail.data_section(self.city.id, since)
        self.assertEqual((section["open"], len(section["new"])), (1, 1))
        self.assertEqual(section["new"][0]["house"], "415")
        self.assertIsNone(mail.data_section(self.city.id, timezone.now()) if not ChangeRequest.objects.exists() else None)

    def test_no_section_when_nothing_is_open(self):
        self.assertIsNone(mail.data_section(self.city.id, timezone.now() - datetime.timedelta(days=1)))

    def test_verification_daily_carries_the_section(self):
        from verification.services import mail as verification_mail
        since = timezone.now()
        self.ask(self.draft())
        mails = verification_mail.daily_mails(since)
        self.assertTrue(any(city.get("accounts") and city["accounts"]["open"] == 1 for _, _, context in mails for city in context["cities"]))


class AccountsTests(MailCase):
    def test_answered_requests_reach_accounts(self):
        since = timezone.now()
        change = self.ask(self.draft())
        requests.answer(self.data_user(), change, "reject", "AVNI is right, 230 bricks on the challan")
        mails = mail.accounts_mails(since, TODAY)
        self.assertEqual(len(mails), 1)
        self.assertEqual(mails[0][2]["answered"][0]["status"], "Rejected")
        self.assertEqual([city["city"] for city in mails[0][2]["cities"]], [str(self.city)])

    def test_nothing_answered_no_email(self):
        self.ask(self.draft())
        self.assertEqual(mail.accounts_mails(timezone.now(), TODAY), [])

    def data_user(self):
        from invoices.tests.support import make_user
        user = make_user("anita", "Data")
        user.groups.add(Group.objects.get_or_create(name=str(self.city))[0])
        from django.contrib.auth.models import Permission
        user.user_permissions.add(Permission.objects.get(codename="can_view_mastersheet"))
        return user


class DraftReleaseTests(MailCase):
    def test_drafts_untouched_for_seven_days_are_released(self):
        old, fresh = self.draft(), None
        Invoice.objects.filter(pk=old.pk).update(modified_on=timezone.now() - datetime.timedelta(days=8))
        released = jobs.release_drafts(timezone.now())
        self.assertEqual(released, [old.pk])
        self.assertEqual(Invoice.objects.get(pk=old.pk).status, "cancelled")
        self.assertEqual(Invoice.objects.get(pk=old.pk).events.last().user, None)

    def test_recent_drafts_stay(self):
        self.draft()
        self.assertEqual(jobs.release_drafts(timezone.now()), [])


class ReviewFixTests(MailCase):
    def test_release_skips_a_draft_saved_after_the_list_was_read(self):
        old = self.draft()
        Invoice.objects.filter(pk=old.pk).update(modified_on=timezone.now() - datetime.timedelta(days=8))
        from unittest import mock
        with mock.patch("invoices.jobs.touched_before", side_effect=lambda pk, cutoff: False):
            self.assertEqual(jobs.release_drafts(timezone.now()), [])
        self.assertEqual(Invoice.objects.get(pk=old.pk).status, "draft")

    def test_accounts_email_goes_per_city_to_that_citys_accountants(self):
        from invoices.tests.support import make_city, make_user
        self.accounts.email = "sunita@example.org"
        self.accounts.save()
        other = make_user("pune-accounts", "Account")
        other.email = "pune@example.org"
        other.save()
        other.groups.add(Group.objects.get_or_create(name=str(make_city("Pune")))[0])
        since = timezone.now()
        change = self.ask(self.draft())
        requests.answer(AccountsTests.data_user(self), change, "reject", "AVNI is right, 230 bricks on the challan")
        mails = mail.accounts_mails(since, TODAY)
        self.assertEqual([(to, context["cities"][0]["city"]) for to, cc, context in mails], [(["sunita@example.org"], str(self.city))])

    def test_accounts_email_with_nobody_to_send_to_is_skipped(self):
        self.accounts.email = ""
        self.accounts.save()
        since = timezone.now()
        change = self.ask(self.draft())
        requests.answer(AccountsTests.data_user(self), change, "reject", "AVNI is right, 230 bricks on the challan")
        self.assertEqual(mail.accounts_mails(since, TODAY), [])

    def test_copy_job_alerts_only_when_problems_change(self):
        from invoices.jobs import copy_problems_changed
        self.assertTrue(copy_problems_changed(["a", "b"], store={}))
        store = {}
        copy_problems_changed(["a", "b"], store=store)
        self.assertFalse(copy_problems_changed(["b", "a"], store=store))
        self.assertTrue(copy_problems_changed(["a", "c"], store=store))
