"""Which laptops get a key, the daily number of slums, and the mails about both. Every laptop and address is made up."""

import threading
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import caches
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from avni.tests.support import make_slum
from notification.models import EmailContact, EmailPurpose, EmailRecipient
from qgis_link import alerts, laptops
from qgis_link.answers import Refused
from qgis_link.models import Activity, DayLift, Download, Laptop, SignIn
from qgis_link.tests.support import PASSWORD, fingerprint_of, headers_for, make_person, only_own_tables, signed_in
from qgis_link.tests.test_gaps import register
from qgis_link.tests.test_rows import SlumCase

SIGN_IN, CITIES = "/qgis/api/sign-in/", "/qgis/api/cities/"
HEAD, PHONE = "Zubeida Marker", "9876500001"
SEND = "qgis_link.alerts.send_email"
REALLY_IN_BACKGROUND = alerts.in_background


class LaptopCase(SlumCase):
    """asha.gis of Thane. A mail leaves at once here, not in a thread of its own, so a test can count it."""

    def setUp(self):
        super().setUp()
        caches["qgis"].clear()
        self.boss = User.objects.create_superuser("boss", "boss@example.org", PASSWORD)
        self.ravi = make_person("ravi.gis")
        purpose = EmailPurpose.objects.create(key=alerts.PURPOSE, display_name="QGIS")
        contact = EmailContact.objects.create(name="Developer", email="developer@example.org")
        EmailRecipient.objects.create(purpose=purpose, contact=contact, kind="to")
        at_once = mock.patch("qgis_link.alerts.in_background", side_effect=lambda work: work())
        at_once.start()
        self.addCleanup(at_once.stop)

    def sign_in_from(self, machine, person=None, **fields):
        body = dict({"username": (person or self.ravi).username, "password": PASSWORD, "laptop": fingerprint_of(machine),
                     "laptop_name": machine, "plugin_version": "1.0.0"}, **fields)
        return self.client.post(SIGN_IN, body, content_type="application/json")

    def assert_refused(self, response, status, kind):
        self.assertEqual((response.status_code, response.json()), (status, {"error": kind}))

    def laptop(self, name, person=None):
        return Laptop.objects.get(user=person or self.ravi, name=name)

    def state(self, name):
        return self.laptop(name).state

    def cities_with(self, headers):
        return self.client.get(CITIES, **headers)


class ApprovalTests(LaptopCase):
    def test_new_laptop_waits_and_sends_one_mail(self):
        with only_own_tables():
            for _ in range(3):
                self.assert_refused(self.sign_in_from("GIS-PC-7"), 403, "laptop_waiting")
        laptop = self.laptop("GIS-PC-7")
        self.assertEqual((laptop.state, laptop.asked_from), ("waiting", "127.0.0.1"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["developer@example.org"])
        self.assertNotIn("ravi", mail.outbox[0].subject)
        for body in (mail.outbox[0].body, mail.outbox[0].alternatives[0][0]):
            for text in ("ravi.gis", "GIS-PC-7", alerts.people_page()):
                self.assertIn(text, body)
        self.assertEqual(Activity.objects.filter(kind="laptop", user=self.ravi).count(), 1)
        self.assertEqual(Activity.objects.filter(kind="refused", user=self.ravi).count(), 1)

    def test_only_a_digest_of_the_machine_is_kept(self):
        self.sign_in_from("GIS-PC-7")
        self.assertEqual(self.laptop("GIS-PC-7").machine_digest, laptops.digest_of(fingerprint_of("GIS-PC-7")))
        for line in list(Laptop.objects.values()) + list(Activity.objects.values()):
            self.assertNotIn(fingerprint_of("GIS-PC-7"), str(line))

    def test_waiting_and_refused_laptops_get_no_key(self):
        self.assert_refused(self.sign_in_from("GIS-PC-7"), 403, "laptop_waiting")
        laptops.refuse(self.laptop("GIS-PC-7"), self.boss, timezone.now())
        for _ in range(2):
            self.assert_refused(self.sign_in_from("GIS-PC-7"), 403, "laptop_refused")
        self.assertFalse(SignIn.objects.filter(user=self.ravi).exists())
        self.assertEqual(len(mail.outbox), 1)

    def test_approved_laptop_signs_in(self):
        self.sign_in_from("GIS-PC-7")
        laptops.approve(self.laptop("GIS-PC-7"), self.boss, timezone.now())
        response = self.sign_in_from("GIS-PC-7")
        self.assertEqual(response.status_code, 200)
        headers = headers_for(response.json()["token"], "GIS-PC-7")
        self.assertEqual(self.cities_with(headers).status_code, 200)
        self.assertEqual(self.laptop("GIS-PC-7").decided_by, self.boss)
        self.assertEqual(len(mail.outbox), 1)

    def test_wrong_password_never_makes_a_laptop(self):
        self.assert_refused(self.sign_in_from("GIS-PC-7", password="not-the-pass-word"), 401, "wrong_password")
        self.assertFalse(Laptop.objects.filter(user=self.ravi).exists())
        self.assertEqual(mail.outbox, [])

    def test_the_same_machine_waits_for_each_person(self):
        self.sign_in_from("GIS-PC-7")
        laptops.approve(self.laptop("GIS-PC-7"), self.boss, timezone.now())
        self.assert_refused(self.sign_in_from("GIS-PC-7", make_person("lata.gis")), 403, "laptop_waiting")

    def test_a_stolen_password_cannot_fill_the_page_or_the_mailbox(self):
        for number in range(laptops.WAITING_AT_MOST + 3):
            self.assert_refused(self.sign_in_from("PC-{}".format(number)), 403, "laptop_waiting")
        self.assertEqual(Laptop.objects.filter(user=self.ravi).count(), laptops.WAITING_AT_MOST)
        self.assertEqual(len(mail.outbox), laptops.WAITING_AT_MOST)

    def test_laptop_name_is_kept_as_one_plain_line(self):
        self.sign_in_from("GIS-PC-7", laptop_name="PC\r\nBcc: x@example.org\u202e\x07" + "x" * 200)
        name = Laptop.objects.get(user=self.ravi).name
        self.assertTrue(name.startswith("PC Bcc: x@example.org x"), name)
        self.assertEqual(len(name), 80)

    def test_laptop_name_is_escaped_in_the_mail(self):
        self.sign_in_from("GIS-PC-7", laptop_name="<b>pc</b>")
        self.assertIn("&lt;b&gt;pc&lt;/b&gt;", mail.outbox[0].alternatives[0][0])

    def test_admin_list_approves_and_edits_nothing_else(self):
        self.sign_in_from("GIS-PC-7")
        laptop = self.laptop("GIS-PC-7")
        address = reverse("admin:qgis_link_laptop_changelist")
        plain = make_person("office", profile=False, is_staff=True, permissions=("qgis_link.view_laptop",))
        for user, state in ((plain, "waiting"), (self.boss, "approved")):
            client = Client()
            client.force_login(user)
            client.post(address, {"action": "approve", "_selected_action": [laptop.pk]})
            laptop.refresh_from_db()
            self.assertEqual(laptop.state, state)
        client.post(reverse("admin:qgis_link_laptop_change", args=[laptop.pk]), {"state": "refused"})
        laptop.refresh_from_db()
        self.assertEqual(laptop.state, "approved")


class SecondLaptopTests(LaptopCase):
    def two(self, **options):
        _, self.first = signed_in(self.ravi, "GIS-PC-1")
        self.sign_in_from("GIS-PC-2")
        laptops.approve(self.laptop("GIS-PC-2"), self.boss, timezone.now(), **options)
        self.second = headers_for(self.sign_in_from("GIS-PC-2").json()["token"], "GIS-PC-2")

    def test_second_laptop_ends_the_first(self):
        self.two()
        self.assertEqual((self.state("GIS-PC-1"), self.state("GIS-PC-2")), ("ended", "approved"))
        self.assert_refused(self.cities_with(self.first), 401, "ended")
        self.assertEqual(self.cities_with(self.second).status_code, 200)

    def test_keep_both(self):
        self.two(keep_others=True)
        self.assertEqual((self.state("GIS-PC-1"), self.state("GIS-PC-2")), ("approved", "approved"))
        for headers in (self.first, self.second):
            self.assertEqual(self.cities_with(headers).status_code, 200)

    @override_settings(QGIS_LAPTOPS_PER_PERSON=2)
    def test_two_laptops_when_the_setting_allows_it(self):
        self.two()
        self.assertEqual(self.cities_with(self.first).status_code, 200)

    def test_an_ended_laptop_asks_again(self):
        self.two()
        mail.outbox.clear()
        self.assert_refused(self.sign_in_from("GIS-PC-1"), 403, "laptop_waiting")
        self.assertEqual((self.state("GIS-PC-1"), len(mail.outbox)), ("waiting", 1))
        self.assertEqual(Laptop.objects.filter(user=self.ravi).count(), 2)

    def test_approving_again_ends_nothing(self):
        self.two(keep_others=True)
        laptops.approve(self.laptop("GIS-PC-2"), self.boss, timezone.now())
        self.assertEqual(self.cities_with(self.first).status_code, 200)

    def test_another_persons_laptop_is_left_alone(self):
        self.two()
        self.assertEqual(self.cities_with(self.headers).status_code, 200)

    def test_refusing_an_approved_laptop_ends_its_key(self):
        _, headers = signed_in(self.ravi)
        laptops.refuse(self.laptop("GIS-PC-1"), self.boss, timezone.now())
        self.assert_refused(self.cities_with(headers), 401, "ended")

    def test_end_all(self):
        self.two(keep_others=True)
        self.sign_in_from("GIS-PC-3")
        laptops.refuse(self.laptop("GIS-PC-3"), self.boss, timezone.now())
        self.assertEqual(laptops.end_all(self.ravi, self.boss, timezone.now()), 2)
        for headers in (self.first, self.second):
            self.assert_refused(self.cities_with(headers), 401, "ended")
        self.assertEqual(self.state("GIS-PC-3"), "refused")

    def test_key_on_another_machine_is_refused_and_ended(self):
        sign_in, headers = signed_in(self.ravi)
        copied = dict(headers, HTTP_X_SHELTER_LAPTOP=fingerprint_of("COPIED-PC"))
        self.assert_refused(self.cities_with(copied), 401, "ended")
        sign_in.refresh_from_db()
        self.assertIsNotNone(sign_in.ended_on)
        self.assert_refused(self.cities_with(headers), 401, "ended")
        self.assertEqual(Activity.objects.get(kind="refused").detail, {"why": "other_machine"})
        self.assertFalse(Laptop.objects.filter(user=self.ravi).exclude(name="GIS-PC-1").exists())

    def test_key_without_the_laptop_header_is_ended(self):
        _, headers = signed_in(self.ravi)
        del headers["HTTP_X_SHELTER_LAPTOP"]
        self.assert_refused(self.cities_with(headers), 401, "ended")


@override_settings(QGIS_SLUMS_A_DAY=2, QGIS_SLUMS_A_DAY_ALERT=50)
class DayLimitTests(LaptopCase):
    def setUp(self):
        super().setUp()
        self.slums = [self.slum] + [make_slum(self.city, "Slum {}".format(n), "S{}".format(n)) for n in range(2, 5)]
        self.noon = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)

    def download(self, slum, when=None, kind="data", sign_in=None):
        Download.objects.create(sign_in=sign_in or self.sign_in, slum=slum, slum_name=slum.name, kind=kind,
                                created_on=when or self.noon)

    def allowed(self, slum, when=None):
        try:
            laptops.check_day_limit(self.person, slum, when or self.noon)
        except Refused as refusal:
            self.assertEqual((refusal.status_code, refusal.kind), (429, "enough_today"))
            return False
        return True

    def test_day_limit_counts_different_slums(self):
        one, two, three, _ = self.slums
        for _ in range(3):
            self.download(one)
        self.assertTrue(self.allowed(two))
        self.download(two)
        self.assertFalse(self.allowed(three))
        self.assertTrue(self.allowed(one))

    def test_houses_other_days_and_other_people_do_not_count(self):
        one, two, three, four = self.slums
        midnight = self.noon.replace(hour=0)
        self.download(one, kind="houses")
        self.download(two, midnight - timedelta(seconds=1))
        self.download(three, sign_in=signed_in(self.ravi)[0])
        self.download(one, midnight)
        self.assertTrue(self.allowed(four))
        self.download(two, midnight + timedelta(hours=23, minutes=59))
        self.assertFalse(self.allowed(four))

    def test_a_second_laptop_gives_no_extra_slums(self):
        one, two, three, _ = self.slums
        self.download(one)
        self.download(two, sign_in=signed_in(self.person, "GIS-PC-2")[0])
        self.assertFalse(self.allowed(three))

    def test_the_data_route_stops_at_the_limit(self):
        answers = [self.get("slums/{}/data/".format(slum.pk)) for slum in self.slums[:3]]
        self.assertEqual([answer.status_code for answer in answers], [200, 200, 429])
        self.assertEqual(answers[2].json(), {"error": "enough_today"})
        self.assertEqual(self.get("slums/{}/data/".format(self.slums[0].pk)).status_code, 200)
        self.assertEqual(self.get("slums/{}/houses/".format(self.slums[2].pk)).status_code, 200)

    def test_lift_works_for_that_day_only(self):
        for slum in self.slums[:2]:
            self.download(slum)
            self.download(slum, self.noon + timedelta(days=1))
        self.assertFalse(self.allowed(self.slums[2]))
        for _ in range(2):
            laptops.lift_today(self.person, self.boss, self.noon)
        self.assertEqual(DayLift.objects.values_list("day", "lifted_by").get(), (self.noon.date(), self.boss.pk))
        self.assertTrue(self.allowed(self.slums[2]))
        self.assertFalse(self.allowed(self.slums[2], self.noon + timedelta(days=1)))

    def test_lift_is_for_one_person(self):
        laptops.lift_today(self.ravi, self.boss, self.noon)
        for slum in self.slums[:2]:
            self.download(slum)
        self.assertFalse(self.allowed(self.slums[2]))


@override_settings(QGIS_SLUMS_A_DAY_ALERT=2)
class MailTests(LaptopCase):
    def setUp(self):
        super().setUp()
        self.slums = [self.slum] + [make_slum(self.city, "Slum {}".format(n), "S{}".format(n)) for n in range(2, 6)]

    def data_of(self, *slums):
        for slum in slums:
            self.assertEqual(self.get("slums/{}/data/".format(slum.pk)).status_code, 200)

    def test_alert_is_sent_once_a_day(self):
        self.data_of(self.slums[0])
        self.assertEqual(mail.outbox, [])
        self.data_of(*self.slums[1:])
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("asha.gis", mail.outbox[0].body)
        self.assertNotIn("asha", mail.outbox[0].subject)

    def test_alert_that_could_not_leave_is_tried_again(self):
        with mock.patch(SEND, side_effect=OSError("mail server is away")):
            self.data_of(*self.slums[:2])
        self.data_of(self.slums[2])
        self.data_of(self.slums[3])
        self.assertEqual(len(mail.outbox), 1)

    def test_mail_failure_does_not_break_sign_in(self):
        for place in (SEND, "qgis_link.alerts.contacts.recipients_for"):
            with mock.patch(place, side_effect=OSError("mail server is away")):
                self.assert_refused(self.sign_in_from(place), 403, "laptop_waiting")
            laptop = self.laptop(place)
            laptops.approve(laptop, self.boss, timezone.now())
            self.assertEqual(self.sign_in_from(place).status_code, 200)

    def test_no_recipient_does_not_break_sign_in(self):
        EmailRecipient.objects.all().delete()
        self.assert_refused(self.sign_in_from("GIS-PC-7"), 403, "laptop_waiting")
        self.assertEqual((self.state("GIS-PC-7"), len(mail.outbox)), ("waiting", 0))

    def test_a_slow_mail_server_holds_nobody(self):
        go_on, asked, before = threading.Event(), threading.Event(), set(threading.enumerate())

        def slow(*args, **kwargs):
            asked.set()
            go_on.wait(20)

        with mock.patch(SEND, side_effect=slow), mock.patch("qgis_link.alerts.in_background", REALLY_IN_BACKGROUND):
            try:
                self.assert_refused(self.sign_in_from("GIS-PC-7"), 403, "laptop_waiting")
                self.assertTrue(asked.wait(20))
                self.assertFalse(go_on.is_set())
            finally:
                go_on.set()
                for thread in set(threading.enumerate()) - before:
                    thread.join(20)

    def test_mails_hold_no_household_data(self):
        for slum in self.slums[:2]:
            register(slum, "35", **{"group_og5bx85/Full_name_of_the_head_of_the_household": HEAD,
                                    "group_el9cl08/Enter_the_10_digit_mobile_number": PHONE})
        self.data_of(*self.slums[:2])
        self.sign_in_from("GIS-PC-7")
        self.assertEqual(len(mail.outbox), 2)
        secrets = [HEAD, PHONE, PASSWORD, fingerprint_of("GIS-PC-7"), self.laptop("GIS-PC-7").machine_digest,
                   self.sign_in.key_digest] + [slum.name for slum in self.slums]
        for message in mail.outbox:
            for text in (message.subject, message.body, message.alternatives[0][0]):
                for secret in secrets:
                    self.assertNotIn(secret, text)
            self.assertEqual(message.attachments, [])

    def test_limits_are_in_the_settings(self):
        self.assertGreater(settings.QGIS_SLUMS_A_DAY, settings.QGIS_SLUMS_A_DAY_ALERT)
