"""Mails: who gets one, when a password goes along, and that a test machine reaches nobody."""

from unittest import mock
from urllib.parse import unquote

from django.core import mail as outbox
from django.test import override_settings
from django.urls import reverse

from appraisal import constants as c
from appraisal.models import Event, Feedback, Link, Password, Person, Review
from appraisal.services import feedback, links, mail, passwords, rounds
from appraisal.tests.support import WORD, Case
from notification.models import JobRequest
from notification.services import queue as jobs


class MailTests(Case):
    def setUp(self):
        super().setUp()
        self.start()
        self.office = self.sign_in("office", c.FULL)

    def press(self, kind, password=mail.MISSING):
        self.client.post(reverse("appraisal:round_act", args=[self.round.pk]), {"act": "mail", "kind": kind, "password": password})

    def work(self):
        """What the queue does every two minutes."""
        request = jobs.claim_next()
        while request:
            jobs.run(request)
            self.assertEqual(JobRequest.objects.get(pk=request.pk).status, "done")
            request = jobs.claim_next()
        sent, outbox.outbox[:] = list(outbox.outbox), []
        return sent

    def password_in(self, message):
        line = next((line for line in message.body.splitlines() if line.startswith(("Your password", "तुमचा पासवर्ड"))), "")
        return line.partition(": ")[2]

    def test_the_first_mail_has_the_link_and_a_password_that_opens_it(self):
        self.press(mail.LINK)
        sent = self.work()
        self.assertEqual(sorted(message.to[0] for message in sent), sorted(person.personal_email for person in self.people.values()))
        self.assertEqual(len({self.password_in(message) for message in sent}), 7)
        esha = next(message for message in sent if message.to == ["esha@example.org"])
        self.assertIn("नमस्कार Esha Example", esha.body)
        self.assertIn(links.address(self.link("esha")), esha.body)
        self.client.logout()
        self.post_json("open", token=links.secret_of(self.link("esha")))
        response = self.client.post(reverse("appraisal:password"), {"password": self.password_in(esha)})
        self.assertEqual(response.url, reverse("appraisal:home"))
        request = JobRequest.objects.get()
        for message in sent:
            word = self.password_in(message)
            self.assertNotIn(word, str(request.params))
            self.assertFalse(Event.objects.filter(detail__contains=word).exists())
            self.assertNotIn(word, "".join(Password.objects.values_list("hash", flat=True)))

    def test_later_mails_have_the_link_only_unless_a_new_password_is_asked_for(self):
        self.press(mail.LINK)
        self.work()
        before = set(Password.objects.values_list("hash", flat=True))
        self.press(mail.REMINDER)
        sent = self.work()
        self.assertEqual(len(sent), 7)
        self.assertEqual([self.password_in(message) for message in sent], [""] * 7)
        self.assertEqual(set(Password.objects.values_list("hash", flat=True)), before)
        self.press(mail.LINK, mail.NEW)
        sent = self.work()
        self.assertEqual(len([message for message in sent if self.password_in(message)]), 7)
        self.assertFalse(set(Password.objects.values_list("hash", flat=True)) & before)

    def test_link_only(self):
        self.press(mail.LINK, mail.NO)
        self.assertEqual({self.password_in(message) for message in self.work()}, {""})
        self.assertFalse(Password.objects.exists())

    def test_pressing_twice_mails_nobody_twice(self):
        self.press(mail.LINK)
        self.press(mail.LINK)
        self.assertEqual(JobRequest.objects.count(), 1)
        self.assertEqual(len(self.work()), 7)
        self.press(mail.LINK)
        self.assertEqual(len(self.work()), 0)
        request = JobRequest.objects.first()
        JobRequest.objects.filter(pk=request.pk).update(status="queued")
        self.assertEqual(len(self.work()), 0, "a job that runs again sends nothing again")

    def test_a_mail_that_cannot_go_leaves_the_old_password_working_and_says_so(self):
        passwords.save(self.person("esha"), WORD, "office")
        with mock.patch("appraisal.services.mail.EmailMultiAlternatives.send", side_effect=OSError("esha@example.org refused")):
            problem = mail.send_to(mail.LINK, self.round, self.person("esha"), "office", "a-new-word-5")
        self.assertEqual(problem, "not sent (OSError)")
        self.assertTrue(passwords.is_right(self.person("esha"), WORD))
        self.assertEqual(Link.objects.get(person=self.people["esha"]).mail_error, "Not sent (OSError)")
        self.assertEqual(mail.send_to(mail.LINK, self.round, self.person("esha"), "office"), "")

    def test_reminders_go_only_to_people_with_something_to_do(self):
        self.assertEqual(mail.people_for(mail.REMINDER, self.round).count(), 7)
        self.finish("farhan")
        self.assertIn(self.people["farhan"], mail.people_for(mail.REMINDER, self.round), "colleagues still wait for feedback")
        for row in Feedback.objects.filter(person=self.people["farhan"]):
            feedback.decline(row.pk)
        self.assertNotIn(self.people["farhan"], mail.people_for(mail.REMINDER, self.round))
        self.press(mail.REMINDER)
        self.assertEqual(len(self.work()), 6)
        self.press(mail.REMINDER)
        self.assertEqual(JobRequest.objects.count(), 1, "nobody is reminded twice within hours")

    def test_somebody_with_only_feedback_left_is_reminded_once(self):
        gauri = self.people["gauri"]
        self.finish("gauri")
        Feedback.objects.exclude(person=gauri).delete()
        Review.objects.exclude(person=gauri).update(state=c.SENT)
        self.assertEqual(list(mail.people_for(mail.REMINDER, self.round)), [gauri])
        self.assertIn(gauri, mail.people_for(mail.LINK, self.round))
        self.assertEqual(mail.have_it(mail.REMINDER, self.round), set())
        mail.send_to(mail.REMINDER, self.round, gauri, "office")
        self.assertEqual(mail.have_it(mail.REMINDER, self.round), {gauri.pk})

    def test_feedback_about_a_form_taken_out_or_checked_now_counts_no_more(self):
        gauri = self.people["gauri"]
        before = mail.task_counts(self.round, gauri)[2]
        names = [name for name in ("esha", "farhan") if self.form(name).feedback.filter(person=gauri).exists()]
        self.assertEqual(names, ["esha", "farhan"])
        rounds.take_out("office", self.form("farhan").pk, "Left")
        self.assertEqual(mail.task_counts(self.round, gauri)[2], before - 1)
        rounds.set_path("office", self.form("esha").pk, [self.person("deepak"), self.person("gauri")], "Worked with both")
        self.assertEqual(mail.task_counts(self.round, gauri)[2], before - 2)

    def test_results_are_mailed_only_once_shown(self):
        self.press(mail.RESULT)
        self.assertFalse(JobRequest.objects.exists())
        self.finish("esha")
        rounds.close("office", self.round.pk)
        rounds.show_results("office", self.round.pk)
        self.press(mail.RESULT, mail.NO)
        sent = self.work()
        self.assertEqual([message.to for message in sent], [["esha@example.org"]], "only people with a result")
        self.assertNotIn("%", sent[0].body, "the mark itself is never in a mail")
        rounds.open_again("office", self.round.pk)
        rounds.close("office", self.round.pk)
        rounds.show_results("office", self.round.pk)
        self.press(mail.RESULT)
        self.assertEqual(len(self.work()), 1, "told again after the round was opened again")

    def test_office_buttons_for_one_person(self):
        person = self.people["esha"].pk
        address = reverse("appraisal:person_act", args=[person])
        self.client.post(address, {"act": "mail_password", "round": self.round.pk})
        self.assertTrue(self.password_in(outbox.outbox[-1]))
        self.client.post(address, {"act": "mail_password", "round": self.round.pk, "password": "typed-by-office-7"})
        self.assertEqual(self.password_in(outbox.outbox[-1]), "typed-by-office-7")
        self.client.post(address, {"act": "mail", "round": self.round.pk})
        self.assertEqual(self.password_in(outbox.outbox[-1]), "")
        self.assertTrue(passwords.is_right(self.person("esha"), "typed-by-office-7"))
        count = len(outbox.outbox)
        self.client.post(address, {"act": "mail_password", "round": self.round.pk, "password": "12345678"})
        self.assertEqual(len(outbox.outbox), count, "a password that is too easy is not set")
        self.assertTrue(passwords.is_right(self.person("esha"), "typed-by-office-7"))
        page = self.get("person", person)
        self.assertNotContains(page, "typed-by-office-7")
        self.assertContains(page, links.address(self.link("esha")))

    def test_whatsapp_has_the_link_and_never_a_password(self):
        passwords.save(self.person("esha"), WORD, "office")
        response = self.get("whatsapp", self.people["esha"].pk, self.round.pk)
        self.assertTrue(response.url.startswith("https://wa.me/910000000005?text="))
        text = unquote(response.url)
        self.assertIn(links.address(self.link("esha")), text)
        self.assertNotIn(WORD, text)
        Person.objects.filter(pk=self.people["farhan"].pk).update(personal_email="")
        self.assertIn("The appraisal office tells you the password", unquote(self.get("whatsapp", self.people["farhan"].pk, self.round.pk).url))
        Person.objects.filter(pk=self.people["esha"].pk).update(mobile="")
        self.assertEqual(self.get("whatsapp", self.people["esha"].pk, self.round.pk).url, reverse("appraisal:person", args=[self.people["esha"].pk]))

    def test_a_test_machine_mails_only_the_development_address(self):
        with override_settings(DEBUG=True), mock.patch("appraisal.services.mail.contacts.recipients_for", return_value=(["dev@example.org"], [], [])):
            mail.send_to(mail.LINK, self.round, self.person("esha"), "office")
        self.assertEqual(outbox.outbox[-1].to, ["dev@example.org"])
        with override_settings(DEBUG=True), mock.patch("appraisal.services.mail.contacts.recipients_for", return_value=([], [], [])):
            self.assertIn("not sent", mail.send_to(mail.LINK, self.round, self.person("esha"), "office"))

    def test_made_passwords(self):
        words = {passwords.make() for _ in range(300)}
        self.assertEqual(len(words), 300)
        for word in words:
            self.assertRegex(word, r"^[a-z0-9]{4}-[a-z0-9]{4}$")
            passwords.check(word)
