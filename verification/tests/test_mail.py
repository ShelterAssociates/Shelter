"""Who gets which email, what it says, and that nothing goes out until it is switched on."""

import io
import re
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail as django_mail
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from avni.tests.support import make_city, make_slum
from notification.models import EmailPurpose, EmailRecipient, JobRun
from notification.services import reporting
from verification.models import AGREEMENT, CHALLAN, Gap, Item, Responsible, Step
from verification.services import decide, jobs, mail
from verification.management.commands.seed_verification import seed
from verification.tests.support import DAY, Case


@override_settings(DEBUG=False, BASE_APP_URL="https://app.test", VERIFICATION_ESCALATE_AFTER=2)
class MailCase(Case):
    def setUp(self):
        super().setUp()
        call_command("seed_notification_config", stdout=open("/dev/null", "w"))
        # The teams' emails are seeded on; the tests of one email switch on only what they test.
        EmailPurpose.objects.filter(key__startswith="verification-team-").update(is_active=False)
        EmailPurpose.objects.filter(key="routine_emails").update(is_active=True)
        self.household()
        self.toilet(p1=DAY(2026, 12, 5), p2=DAY(2026, 12, 9))
        self.challan()
        self.refresh(timezone.now())

    def on(self, *keys):
        EmailPurpose.objects.filter(key__in=keys).update(is_active=True)

    def run_job(self, job, **params):
        django_mail.outbox = []
        recorder = reporting.start("verification_" + job, trigger="cron")
        getattr(jobs, job)(recorder, params)
        self.run = recorder.finish()
        return django_mail.outbox

    def html(self, message):
        """The email's HTML without the inline styles, so tests read its words and structure."""
        html = re.sub(r' style="[^"]*"', "", message.alternatives[0][0])
        return html.replace(' cellpadding="0" cellspacing="0" width="100%"', "")

    def reject_agreement(self):
        item = self.item(AGREEMENT)
        decide.reject(self.data, item.pk, item.fingerprint, 1, comment="The back side of the agreement is missing")

    def reject_challan(self):
        item = self.item(CHALLAN)
        decide.reject(self.data, item.pk, item.fingerprint, 1, points=["CH1"], comment="The photo is too dark to read")


class SwitchTests(MailCase):
    def test_every_verification_email_is_seeded_on_and_off_means_nothing_is_sent(self):
        from notification.management.commands.seed_notification_config import verification_purposes
        self.assertTrue(all(spec["is_active"] for spec in verification_purposes()))
        EmailPurpose.objects.filter(key__in=("verification_daily", "verification_status")).update(is_active=False)
        self.reject_challan()
        self.assertEqual(self.run_job("daily"), [])
        self.assertEqual(self.run_job("weekly"), [])
        self.assertEqual(self.run.status, "success")
        self.assertEqual(self.item(CHALLAN).reminder_count, 0)

    def test_test_to_works_while_switched_off_and_stamps_nothing(self):
        self.reject_challan()
        sent = self.run_job("weekly", test_to="me@shelter-associates.org")
        self.assertTrue(sent)
        for message in sent:
            self.assertEqual((message.to, message.cc), (["me@shelter-associates.org"], []))
            self.assertTrue(message.subject.startswith("[TEST]"))
        self.assertEqual(self.item(CHALLAN).reminder_count, 0)


class DailyTests(MailCase):
    def test_a_level_with_nobody_named_goes_to_the_data_team(self):
        self.on("verification_daily")
        message, = self.run_job("daily")
        self.assertEqual(message.to, ["data@shelter-associates.org"])
        self.assertEqual(message.cc, ["developer@shelter-associates.org"])
        html = self.html(message)
        self.assertRegex(html, r"<strong>Thane</strong></td><td><a [^>]*>3</a></td><td>3</td>")
        self.assertNotIn("Challan 351", html)
        self.assertIn("https://app.test/verification/?tab=challan", html)

    def test_the_named_person_alone_gets_it(self):
        self.on("verification_daily")
        meera = self.user("meera", "Data", "Thane")
        for step in Step.objects.filter(group__name="Data"):
            Responsible.objects.create(step=step, user=meera)
        message, = self.run_job("daily")
        self.assertRegex(self.html(message), r"<strong>Thane</strong></td><td><a [^>]*>3</a></td><td>3</td>")
        self.assertEqual((message.to, message.cc), ([meera.email], ["developer@shelter-associates.org"]))

    def test_accounts_hear_about_a_challan_only_when_it_reaches_them(self):
        self.on("verification_daily")
        anil = self.user("anil", "Account", "Thane")
        Responsible.objects.create(step=Step.objects.get(kind=CHALLAN, order=2), user=anil)
        self.assertNotIn([anil.email], [message.to for message in self.run_job("daily")])
        item = self.item(CHALLAN)
        decide.verify(self.data, item.pk, item.fingerprint, 1)
        message = next(message for message in self.run_job("daily") if message.to == [anil.email])
        self.assertIn("passed by the level before", self.html(message))

    def test_several_responsible_people_of_a_level_share_one_email(self):
        self.on("verification_daily")
        for name in ("meera", "ravi"):
            person = self.user(name, "Data", "Thane")
            Responsible.objects.create(step=Step.objects.get(kind=AGREEMENT), user=person)
        message = next(message for message in self.run_job("daily") if "meera@shelter-associates.org" in message.to)
        self.assertEqual(sorted(message.to), ["meera@shelter-associates.org", "ravi@shelter-associates.org"])
        self.assertEqual(message.cc, ["developer@shelter-associates.org"])

    def test_nobody_to_mail_fails_the_city_and_sends_nothing(self):
        self.on("verification_daily")
        EmailRecipient.objects.filter(purpose__key="verification_daily", kind="to").delete()
        self.assertEqual(self.run_job("daily"), [])
        self.assertIn(self.run.status, ("partial", "failed"))

    def test_what_still_waits_is_not_mailed_again_until_something_new_comes(self):
        self.on("verification_daily")
        self.assertEqual(self.run_job("daily")[0].subject, "Data verification: 3 waiting for you, 3 new")
        self.assertEqual(self.run_job("daily"), [], "nothing new since")
        self.challan("ch-352", number="352")
        self.refresh(timezone.now())
        message, = self.run_job("daily")
        self.assertEqual(message.subject, "Data verification: 5 waiting for you, 2 new")
        self.assertRegex(self.html(message), r"<strong>Thane</strong></td><td><a [^>]*>5</a></td><td>2</td>")

    def test_a_later_level_gets_only_what_reached_it_since_its_last_email(self):
        self.on("verification_daily")
        anil = self.user("anil", "Account", "Thane")
        Responsible.objects.create(step=Step.objects.get(kind=CHALLAN, order=2), user=anil)
        for number in ("351", "352"):
            if number == "352":
                self.challan("ch-352", number="352")
                self.refresh(timezone.now())
            item = Item.objects.get(kind=CHALLAN, label="Challan " + number)
            decide.verify(self.data, item.pk, item.fingerprint, 1)
            message, = [message for message in self.run_job("daily") if message.to == [anil.email]]
            self.assertIn("Challan " + number, self.html(message))
        self.assertNotIn("Challan 351", self.html(message))
        self.assertEqual(self.run_job("daily"), [])

    def test_an_email_that_failed_or_was_held_back_is_new_again_the_next_day(self):
        self.on("verification_daily")
        with mock.patch.object(mail, "send_email", side_effect=OSError("mail server away")):
            self.run_job("daily")
        EmailPurpose.objects.filter(key="routine_emails").update(is_active=False)
        self.assertEqual(self.run_job("daily"), [])
        EmailPurpose.objects.filter(key="routine_emails").update(is_active=True)
        JobRun.objects.update(started_on=timezone.now() + timedelta(hours=1))
        with mock.patch.object(jobs, "timedelta", lambda hours: timedelta(hours=2 * hours)):
            self.assertEqual(self.run_job("daily")[0].subject, "Data verification: 3 waiting for you, 3 new")

    def test_every_city_is_in_one_email(self):
        self.on("verification_daily")
        self.run_job("daily")
        self.city = make_city("Pune")
        self.slum = make_slum(self.city)
        seed()
        self.household("hh-9", "9")
        self.toilet("hh-9")
        self.refresh(timezone.now())
        message, = self.run_job("daily")
        html = self.html(message)
        self.assertEqual(message.subject, "Data verification: 4 waiting for you, 1 new")
        self.assertRegex(html, r"<strong>Pune</strong></td><td><a [^>]*>1</a></td><td>1</td>")
        self.assertRegex(html, r"<strong>Thane</strong></td><td><a [^>]*>3</a></td><td>0</td>")

    def test_the_email_links_to_your_list_and_to_challans_checked_and_not_checked(self):
        self.on("verification_daily")
        anil = self.user("anil", "Account", "Thane")
        Responsible.objects.create(step=Step.objects.get(kind=CHALLAN, order=2), user=anil)
        item = self.item(CHALLAN)
        decide.verify(self.data, item.pk, item.fingerprint, 1)
        html = self.html(next(message for message in self.run_job("daily") if message.to == [anil.email]))
        self.assertIn("Open your list", html)
        self.assertIn("status=todo", html)
        self.assertIn("Checked by the data team, waiting for Accounts</a></td><td>1</td>", html)
        self.assertIn("status=next_level", html)
        self.assertIn("Not checked yet</a></td><td>0</td>", html)

    def test_nothing_waiting_sends_nothing(self):
        self.on("verification_daily")
        Item.objects.update(status="verified")
        self.assertEqual(self.run_job("daily"), [])


class TeamTests(MailCase):
    """The city team's email, Monday to Friday with the checkers' daily list."""

    def team_mails(self):
        return [message for message in self.run_job("daily") if "arvind@shelter-associates.org" in message.to]

    def test_new_and_still_pending_are_listed_apart(self):
        self.on("verification-team-thane")
        self.reject_challan()
        first, = self.team_mails()
        self.assertIn("(4 new, 0 still from before)", first.subject, "the paper sent back and 3 found missing")
        self.assertIn("Sent back since the last email: 1", self.html(first))
        self.assertNotIn("Still to correct from before", self.html(first))
        self.assertEqual(self.team_mails(), [], "nothing new since: no email, the older ones were in the last")
        self.reject_agreement()
        third, = self.team_mails()
        self.assertIn("(1 new, 4 still from before)", third.subject)
        html = self.html(third)
        self.assertIn("Sent back since the last email: 1", html)
        self.assertIn("Still to correct from before: 1", html)
        self.assertIn("in 1 email so far", html)

    def test_a_paper_uploaded_again_leaves_the_list_and_is_thanked_for(self):
        self.on("verification-team-thane")
        self.reject_challan()
        self.team_mails()
        Item.objects.filter(kind=CHALLAN).update(status="sent_again")
        self.reject_agreement()
        message, = self.team_mails()
        html = self.html(message)
        self.assertNotIn("Still to correct from before", html)
        self.assertIn("Thank you: 1 paper you corrected is back with the data team for checking.", html)
        self.assertIn("developer@shelter-associates.org", message.cc)

    def test_who_filled_most_and_where_is_said_gently_only_for_a_pattern(self):
        self.on("verification-team-thane")
        self.reject_challan()
        self.assertNotIn("Most of these were filled by", self.html(self.team_mails()[0]), "one paper is no pattern")
        for number in ("352", "353"):
            self.challan("ch-" + number, number=number)
        self.refresh()
        for item in Item.objects.filter(kind=CHALLAN).exclude(status="rejected"):
            decide.reject(self.data, item.pk, item.fingerprint, 1, points=["CH1"], comment="The photo is too dark")
        Item.objects.filter(kind=CHALLAN).update(uploaded_by="ravi.k")
        html = self.html(self.team_mails()[0])
        self.assertIn("Most of these were filled by ravi.k (3 of 3); going through them together once may help.", html)
        self.assertIn("Most of them are in Lokmanya Nagar (3).", html)

    def test_the_weekly_job_no_longer_mails_the_team(self):
        self.on("verification-team-thane")
        self.reject_challan()
        self.assertFalse([message for message in self.run_job("weekly") if "arvind@shelter-associates.org" in message.to])

    def test_the_switch_command_turns_on_teams_with_a_contact_only(self):
        EmailRecipient.objects.filter(purpose__key="verification-team-pune", kind="to").delete()
        call_command("verification_team_emails", stdout=open("/dev/null", "w"))
        self.assertTrue(EmailPurpose.objects.get(key="verification-team-thane").is_active)
        self.assertFalse(EmailPurpose.objects.get(key="verification-team-pune").is_active)


class WeeklyTests(MailCase):
    def team_mails(self):
        return [message for message in self.run_job("daily") if "arvind@shelter-associates.org" in message.to]

    def test_the_team_gets_what_was_sent_back_and_the_missing_challans(self):
        self.on("verification-team-thane")
        self.reject_challan()
        message, = self.team_mails()
        self.assertEqual(message.to, ["arvind@shelter-associates.org"])
        html = self.html(message)
        self.assertIn("The photo is too dark to read", html)
        self.assertIn("Photo is blurred, dark or cut off", html)
        self.assertIn("फोटो अस्पष्ट, अंधुक किंवा अर्धवट आहे", html)
        self.assertIn("Material given, no challan", html)
        self.assertIn("09-12-2026", html)
        self.assertNotIn("Sunita", html, "house numbers only, no names")

    def listed(self):
        return {(row["house"], row["gap"].phase) for group in mail.gap_groups(self.city.id)
                if group["kind"] == "no_challan" for row in group["rows"]}

    def test_a_challan_photo_in_daily_reporting_is_left_out_phase_by_phase(self):
        self.daily_house("50", ("p1", "p2"))
        self.daily_house("51", ("p1",))
        self.daily_house("52")
        self.refresh()
        self.assertEqual(Gap.objects.filter(kind="no_challan", closed_on=None).count(), 7, "still open for donors and bills")
        self.assertEqual(self.listed(), {("42", "p2"), ("51", "p2"), ("52", "p1"), ("52", "p2")})
        self.on("verification-team-thane")
        message, = self.team_mails()
        houses = {row[2] for row in self.excel_rows(message)[1][1:] if row[7] == "Material given, no challan"}
        self.assertEqual(houses, {"42", "51", "52"})
        self.assertEqual(Gap.objects.filter(household_uuid="hh-50", reminder_count__gt=0).exclude(kind="no_monitoring").count(), 0)

    def test_a_note_reaches_the_team_once_as_new_and_stays_with_its_paper(self):
        self.daily_house("50", ("p1", "p2"))
        self.refresh()
        self.on("verification-team-thane")
        self.assertNotIn("Data team: ", self.html(self.team_mails()[0]))
        self.assertEqual(self.team_mails(), [], "nothing new, no email")
        gap = Gap.objects.get(household_uuid="hh-50", kind="no_challan", phase="p1")
        decide.note_gap(self.data, gap.pk, "=Vendor <name> is not on it")
        message, = self.team_mails()
        self.assertIn("Data team: =Vendor &lt;name&gt; is not on it", self.html(message))
        row, = [row for row in self.excel_rows(message)[1] if row[2] == "50" and row[7].startswith("Challan came in Daily Reporting")]
        self.assertEqual((row[6], row[8], row[11]), ("Phase 1", "'=Vendor <name> is not on it", "New"))
        self.assertEqual(self.team_mails(), [], "the note was told already")

    def test_a_photo_in_a_voided_daily_entry_does_not_count(self):
        entry = self.daily_house("50", ("p1", "p2"))
        self.refresh()
        entry.is_voided = True
        entry.save()
        self.assertIn(("50", "p1"), self.listed())

    def test_reminders_are_counted_and_then_escalated(self):
        self.on("verification-team-thane")
        self.reject_challan()
        self.run_job("daily")
        self.assertEqual((self.item(CHALLAN).reminder_count, self.item(CHALLAN).escalated), (1, False))
        self.run_job("daily")
        self.assertEqual(self.item(CHALLAN).reminder_count, 1, "no email with nothing new, so no reminder counted")
        self.reject_agreement()
        self.run_job("daily")
        self.assertEqual((self.item(CHALLAN).reminder_count, self.item(CHALLAN).escalated), (2, True))
        self.assertEqual(Gap.objects.get(kind="no_challan").reminder_count, 2)
        self.assertEqual(self.item(CHALLAN).events.filter(kind="reminded").count(), 2)

    def excel_rows(self, message):
        from openpyxl import load_workbook
        name, content, _ = message.attachments[0]
        sheet = load_workbook(io.BytesIO(content), read_only=True)["To do"]
        return name, [list(row) for row in sheet.iter_rows(values_only=True)]

    def test_every_email_carries_the_excel_with_everything_still_to_do(self):
        self.on("verification-team-thane")
        self.reject_challan()
        message, = self.team_mails()
        self.assertIn("Please check the attached Excel.", self.html(message))
        name, rows = self.excel_rows(message)
        self.assertTrue(name.startswith("to-do-thane-") and name.endswith(".xlsx"))
        self.assertEqual(rows[0][:5], ["Slum", "City", "Household number", "What to update", "काय करायचे"])
        sent_back = [row for row in rows[1:] if row[7] == "Sent back after checking"]
        self.assertEqual(len(sent_back), 1)
        self.assertEqual(sent_back[0][:3], ["Lokmanya Nagar", "Thane", "42"], "a challan is found by its households")
        self.assertIn("Photo is blurred, dark or cut off", sent_back[0][3])
        self.assertTrue(any(row[3].startswith("Upload the challan for this phase") for row in rows[1:]))

        self.reject_agreement()
        _, rows = self.excel_rows(self.team_mails()[0])
        kinds = {(row[5], row[11]) for row in rows[1:] if row[7] == "Sent back after checking"}
        self.assertEqual(kinds, {("Challan 351", "From before"), ("Agreement, house 42", "New")},
                         "the file has what came before as well as what is new")

    def test_a_team_with_no_contact_fails_that_city_only(self):
        self.on("verification-team-thane")
        EmailRecipient.objects.filter(purpose__key="verification-team-thane", kind="to").delete()
        EmailPurpose.objects.filter(key="verification_daily").update(is_active=False)
        self.assertEqual(self.run_job("daily"), [])
        self.assertIn(self.run.status, ("partial", "failed"))

    def test_the_status_lists_exceptions_and_households_held_back(self):
        self.on("verification_status")
        item = self.item(AGREEMENT)
        decide.verify_with_exception(self.data, item.pk, item.fingerprint, 1, "paper_lost", "The agreement was lost in the flood")
        message, = self.run_job("weekly")
        self.assertEqual((sorted(message.to), message.cc), (["data@shelter-associates.org", "developer@shelter-associates.org"],
                                                            ["dhana@shelter-associates.org"]))
        self.assertEqual(message.subject, "Data verification: weekly overview, 2 waiting")
        html = self.html(message)
        self.assertIn("The agreement was lost in the flood", html)
        self.assertIn("Not ready for a donor: 1 household", html)
        self.assertIn("Material given, no challan", html)


class PeopleTests(MailCase):
    def name_the_team(self):
        for name in ("Pratik", "Anita"):
            User.objects.create_user(name, email="data@shelter-associates.org", is_superuser=True)
        User.objects.create_user("Sunita", email="sunita@shelter-associates.org")
        return seed()

    def test_the_seed_names_the_data_team_and_accounts_once(self):
        made = self.name_the_team()
        self.assertEqual(made["missing"], "nobody")
        accounts = Step.objects.get(kind=CHALLAN, order=2)
        self.assertEqual([row.user.username for row in accounts.responsible.all()], ["Sunita"])
        for step in Step.objects.filter(group__name="Data"):
            self.assertEqual(sorted(row.user.username for row in step.responsible.all()), ["Anita", "Pratik"])
        self.assertTrue(User.objects.get(username="Pratik").groups.filter(name="Data").exists())
        self.assertTrue(User.objects.get(username="Sunita").groups.filter(name="Account").exists())
        Responsible.objects.filter(user__username="Anita").delete()
        self.assertEqual(seed()["people"], 0)

    def test_the_data_team_and_accounts_each_get_their_own_email(self):
        self.on("verification_daily")
        self.name_the_team()
        message, = self.run_job("daily")
        self.assertEqual(message.to, ["data@shelter-associates.org"])
        item = self.item(CHALLAN)
        decide.verify(self.data, item.pk, item.fingerprint, 1)
        sent = {tuple(message.to): message for message in self.run_job("daily")}
        accounts = sent[("sunita@shelter-associates.org",)]
        self.assertIn("Challan 351", self.html(accounts))
        self.assertNotIn("Agreement, house 42", self.html(accounts))
        self.assertEqual(accounts.cc, ["developer@shelter-associates.org"])

    def test_the_team_email_goes_to_the_duplicates_city_team_with_the_usual_cc(self):
        emails = lambda key, kind: sorted(EmailRecipient.objects.filter(purpose__key=key, kind=kind)
                                          .values_list("contact__email", flat=True))
        self.assertEqual(emails(mail.team_purpose("Thane"), "to"), emails("duplicates-thane", "to"))
        self.assertEqual(emails(mail.team_purpose("Thane"), "cc"), ["developer@shelter-associates.org"])

    def test_the_data_team_has_what_is_left_with_each_team_in_its_one_email(self):
        self.on("verification_daily", "verification-team-thane")
        self.name_the_team()
        self.run_job("daily")
        self.assertEqual(self.run_job("daily"), [])
        self.reject_challan()
        sent = self.run_job("daily")
        message, = [message for message in sent if "data@shelter-associates.org" in message.to + message.cc]
        self.assertIn(", 1 new for the city teams", message.subject)
        html = self.html(message)
        self.assertRegex(html, r"<strong>Thane</strong></td><td><a [^>]*>1</a></td><td>0</td><td><a [^>]*>1</a></td>")
        self.assertEqual(self.run_job("daily"), [])

    def test_accounts_do_not_get_the_teams_table(self):
        self.on("verification_daily")
        self.name_the_team()
        item = self.item(CHALLAN)
        decide.verify(self.data, item.pk, item.fingerprint, 1)
        message = next(message for message in self.run_job("daily") if message.to == ["sunita@shelter-associates.org"])
        self.assertNotIn("Team corrects", self.html(message))

    def test_the_team_email_leaves_data_accounts_and_dhana_out(self):
        self.on("verification-team-thane")
        self.name_the_team()
        self.reject_challan()
        message = next(message for message in self.run_job("daily") if message.to == ["arvind@shelter-associates.org"])
        self.assertEqual(message.cc, ["developer@shelter-associates.org"])

    def test_dhana_is_on_no_daily_email(self):
        keys = EmailRecipient.objects.filter(contact__email="dhana@shelter-associates.org").values_list("purpose__key", flat=True)
        daily = [key for key in keys if key in ("job_digest", "verification_daily") or key.startswith("verification-team-")]
        self.assertEqual(daily, [])
        self.assertIn("verification_status", keys)


class OverviewTests(MailCase):
    def test_the_overview_counts_the_week_and_who_gets_sent_back_most(self):
        self.on("verification_status")
        Item.objects.filter(kind=CHALLAN).update(uploaded_by="ravi.k")
        Item.objects.filter(kind=AGREEMENT).update(uploaded_by="asha.p")
        self.reject_challan()
        agreement = self.item(AGREEMENT)
        decide.verify(self.data, agreement.pk, agreement.fingerprint, 1)
        html = self.html(self.run_job("weekly")[0])
        self.assertIn("<td><strong>Challans</strong></td><td>1</td><td>0</td><td>0</td><td>0</td><td>1</td>", html)
        self.assertIn("<td><strong>Agreements</strong></td><td>1</td><td>1</td><td>1</td>", html)
        self.assertIn("Sent back most, by who filled it", html)
        self.assertIn("<td>ravi.k</td><td>1</td><td>1</td><td>0</td><td>0</td><td>1</td><td>100%</td>", html)
        self.assertNotIn("<td>asha.p</td>", html)
        self.assertIn("Photo is blurred, dark or cut off (1)", html)
