import re
from io import BytesIO
from unittest import mock

from django.contrib.auth.models import Group, User
from django.core import mail as outbox
from django.test import override_settings
from openpyxl import load_workbook

from monitoring import cycles
from monitoring.models import CycleMail, Entry, Holiday
from monitoring.services import mail, plan
from monitoring.tests.support import DAY, ListCase
from notification.models import EmailContact, EmailPurpose, EmailRecipient

D = DAY


class DueTests(ListCase):
    cycle = cycles.cycle_of(D(2026, 12, 10))

    def due(self, day, sent=(), changed=True, off=frozenset()):
        return plan.due(day, self.cycle, off, set(sent), changed)

    def test_first_on_the_first_mail_day_and_second_on_the_next(self):
        self.assertIsNone(self.due(D(2026, 12, 21)))
        self.assertEqual(self.due(D(2026, 12, 22)), "first")
        self.assertIsNone(self.due(D(2026, 12, 22), {"first"}))
        self.assertEqual(self.due(D(2026, 12, 23), {"first"}), "second")
        self.assertIsNone(self.due(D(2026, 12, 23), {"first", "second"}))

    def test_a_missed_first_day_is_made_good_with_one_second_mail(self):
        self.assertEqual(self.due(D(2026, 12, 23)), "second")

    def test_one_update_in_its_window_only_when_the_list_changed(self):
        sent = {"first", "second"}
        self.assertEqual(self.due(D(2026, 12, 24), sent), "update")
        self.assertIsNone(self.due(D(2026, 12, 24), sent, changed=False))
        self.assertIsNone(self.due(D(2026, 12, 24), sent | {"update"}))
        self.assertIsNone(self.due(D(2026, 12, 29), sent))

    def test_friday_closing_goes_monday_and_tuesday(self):
        cycle = cycles.Cycle(D(2026, 8, 6), D(2026, 8, 20))
        self.assertIsNone(plan.due(D(2026, 8, 22), cycle, frozenset(), set(), True))
        self.assertEqual(plan.due(D(2026, 8, 24), cycle, frozenset(), set(), True), "first")
        self.assertEqual(plan.due(D(2026, 8, 25), cycle, frozenset(), {"first"}, True), "second")

    def test_a_holiday_moves_the_days(self):
        off = {D(2026, 12, 22)}
        self.assertIsNone(self.due(D(2026, 12, 22), off=off))
        self.assertEqual(self.due(D(2026, 12, 23), off=off), "first")

    def test_fingerprint_follows_houses_phases_and_dates(self):
        self.sample()
        from monitoring.services import summary
        cycle = cycles.cycle_of(D(2026, 12, 10))
        first = plan.fingerprint(summary.households(summary.entries_for(cycle, D(2026, 11, 21)), cycle))
        Entry.objects.filter(household_uuid="hh-14").update(given=D(2026, 12, 11))
        second = plan.fingerprint(summary.households(summary.entries_for(cycle, D(2026, 11, 21)), cycle))
        self.assertNotEqual(first, second)


@override_settings(BASE_APP_URL="https://app.example.org")
class SendTests(ListCase):
    def setUp(self):
        super().setUp()
        self.sample()
        self.purpose = EmailPurpose.objects.create(key=mail.purpose_key("Thane"), display_name="Monitoring Thane", is_active=True)
        team = EmailContact.objects.create(name="Thane team", email="lead@x.org")
        EmailRecipient.objects.create(purpose=self.purpose, contact=team, kind="to")
        data = EmailContact.objects.create(name="Data", email="data@x.org")
        EmailRecipient.objects.create(purpose=self.purpose, contact=data, kind="cc")
        Holiday.objects.create(date=D(2026, 12, 25), note="Christmas")
        outbox.outbox.clear()

    def run_day(self, day):
        return mail.run_city(self.city, day)

    def test_recipients_are_the_city_team_contact_with_data_and_developer_in_cc(self):
        to, cc = mail.recipients("Thane")
        self.assertEqual(to, ["lead@x.org"])
        self.assertEqual(cc, ["data@x.org", "developer@shelter-associates.org"])

    def test_first_mail_on_the_22nd_lists_the_exact_combinations_with_the_excel(self):
        self.assertEqual(self.run_day(D(2026, 12, 22)), 3)
        message = outbox.outbox[0]
        self.assertEqual(message.subject, "Thane: monitoring to do, 6-20 Dec 2026 (P1(1), P2(1), P1+P2(1))")
        self.assertEqual(message.to, ["lead@x.org"])
        self.assertEqual(message.attachments[0][0], "monitoring-thane-6-20-dec-2026.xlsx")
        sheet = load_workbook(BytesIO(message.attachments[0][1]))["Remaining"]
        self.assertEqual(sheet.max_row, 4)
        html = message.alternatives[0][0]
        for text in ("P1(1)", "P2(1)", "P1+P2(1)", "To do: 3 houses", "Open the monitoring list",
                     "https://app.example.org/monitoring/?cycle=2026-12-06"):
            self.assertIn(text, html)
        self.assertIn("color:#a14a4a", html)
        self.assertFalse(re.search("[\u0900-\u097F]", html))
        self.assertIn("Lokmanya Nagar", html)
        self.assertEqual(CycleMail.objects.get().kind, "first")

    def test_running_the_job_twice_sends_once(self):
        self.run_day(D(2026, 12, 22))
        self.assertEqual(self.run_day(D(2026, 12, 22)), 0)
        self.assertEqual(len(outbox.outbox), 1)

    def test_second_mail_on_the_23rd_and_an_update_on_the_24th_only_when_something_changed(self):
        self.run_day(D(2026, 12, 22))
        self.run_day(D(2026, 12, 23))
        self.assertEqual(outbox.outbox[1].subject.split(" (")[0], "Thane: monitoring to do, 6-20 Dec 2026, updated 23 Dec")
        self.assertEqual(self.run_day(D(2026, 12, 24)), 0)
        self.put("hh-31", "p1", D(2026, 12, 19))
        Entry.objects.filter(household_uuid="hh-14").update(state="ok")
        self.run_day(D(2026, 12, 24))
        update = outbox.outbox[2]
        self.assertEqual(update.subject, "Thane: monitoring changes since 23 Dec, 6-20 Dec 2026")
        html = update.alternatives[0][0]
        self.assertIn("31", html)
        self.assertIn("Monitored since that mail: 1", html)
        self.assertEqual(self.run_day(D(2026, 12, 24)), 0)

    def test_the_update_mail_names_a_changed_date_with_old_and_new(self):
        self.run_day(D(2026, 12, 22))
        self.run_day(D(2026, 12, 23))
        Entry.objects.filter(household_uuid="hh-14").update(
            changed=True, previous_given=D(2026, 12, 10), given=D(2026, 12, 19), changed_on=self.sent_after())
        self.run_day(D(2026, 12, 24))
        self.assertIn("P1 was 10 Dec, now 19 Dec", outbox.outbox[2].alternatives[0][0])

    def sent_after(self):
        from datetime import timedelta
        return CycleMail.objects.order_by("-sent_on").first().sent_on + timedelta(minutes=5)

    def test_a_city_that_is_switched_off_gets_nothing(self):
        self.purpose.is_active = False
        self.purpose.save()
        self.assertEqual(self.run_day(D(2026, 12, 22)), 0)
        self.assertEqual(outbox.outbox, [])

    def test_all_done_sends_a_short_mail_once_and_nothing_after(self):
        Entry.objects.update(state="ok")
        self.run_day(D(2026, 12, 22))
        self.assertEqual(outbox.outbox[0].subject, "Thane: all monitoring done, 6-20 Dec 2026")
        self.assertEqual(outbox.outbox[0].attachments, [])
        self.run_day(D(2026, 12, 23))
        self.assertEqual(len(outbox.outbox), 1)

    def test_a_city_with_nothing_at_all_is_skipped(self):
        Entry.objects.all().delete()
        self.assertEqual(self.run_day(D(2026, 12, 22)), 0)
        self.assertEqual(outbox.outbox, [])

    def test_no_team_contact_goes_to_the_copy_list_with_a_note(self):
        EmailRecipient.objects.filter(kind="to").delete()
        self.run_day(D(2026, 12, 22))
        message = outbox.outbox[0]
        self.assertIn("(no team leader address)", message.subject)
        self.assertEqual(sorted(message.to), ["data@x.org", "developer@shelter-associates.org"])
        self.assertIn("No team leader address is set", message.alternatives[0][0])

    def test_a_failed_send_leaves_no_record_and_the_next_run_sends(self):
        with mock.patch("monitoring.services.mail.send_email", side_effect=RuntimeError("smtp down")):
            with self.assertRaises(RuntimeError):
                self.run_day(D(2026, 12, 22))
        self.assertEqual(CycleMail.objects.count(), 0)
        self.run_day(D(2026, 12, 22))
        self.assertEqual(CycleMail.objects.count(), 1)

    def test_a_test_mail_goes_to_one_address_and_writes_no_record(self):
        mail.send_city(self.city, cycles.cycle_of(D(2026, 12, 10)), "first", D(2026, 12, 22), "me@x.org")
        message = outbox.outbox[0]
        self.assertEqual((message.to, message.cc), (["me@x.org"], []))
        self.assertTrue(message.subject.startswith("[TEST] "))
        self.assertIn("It would go to lead@x.org", message.alternatives[0][0])
        self.assertEqual(CycleMail.objects.count(), 0)

    def test_a_date_in_the_future_is_left_out_of_the_mail(self):
        self.put("hh-55", "p1", D(2026, 12, 30))
        self.run_day(D(2026, 12, 22))
        self.assertNotIn(">55<", outbox.outbox[0].alternatives[0][0])

    def test_a_long_list_is_capped_in_the_body_and_complete_in_the_excel(self):
        for number in range(100, 190):
            self.put("hh-{}".format(number), "p3", D(2026, 12, 12), number=str(number))
        self.run_day(D(2026, 12, 22))
        html = outbox.outbox[0].alternatives[0][0]
        self.assertIn("50 more houses", html)
        sheet = load_workbook(BytesIO(outbox.outbox[0].attachments[0][1]))["Remaining"]
        self.assertEqual(sheet.max_row, 94)

    def test_the_mail_carries_no_phone_number_or_head_of_household_name(self):
        self.run_day(D(2026, 12, 22))
        self.assertNotIn("Sunita", outbox.outbox[0].alternatives[0][0])

    @override_settings(BASE_APP_URL="")
    def test_without_a_base_url_there_is_no_link(self):
        self.run_day(D(2026, 12, 22))
        self.assertNotIn("http", outbox.outbox[0].body)

    def test_the_sync_line_warns_when_last_night_did_not_finish(self):
        from django.utils import timezone
        line = mail.sync_line(timezone.now())
        self.assertIn("No finished sync", line)
