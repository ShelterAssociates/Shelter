"""Rounds where everybody counts together: what an evaluated office member, a broken download or an odd file cannot do."""

import io
import zipfile
from datetime import timedelta
from unittest import mock

import requests
from django.core import mail as outbox
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from appraisal import access
from appraisal import constants as c
from appraisal.models import Evaluator, Feedback, Form, PdfToEmpty, Person, Question
from appraisal.services import answers, feedback, mail, passwords, pdf, person_report, rounds
from appraisal.tests.test_report import Service
from appraisal.tests.test_together import Together
from utils.uploads import validate_spreadsheet


class RunTest(Together):
    def test_a_password_set_by_an_evaluated_person_ends_at_the_start(self):
        self.user("esha", c.FULL, person="esha")
        for name, who in (("hema", "Esha Example"), ("irfan", "esha"), ("farhan", "office"), ("jaya", "Esha Example")):
            passwords.save(self.people[name], "khr4-mw7p", who)
        self.begin()
        self.assertEqual([name for name in ("hema", "irfan", "farhan", "jaya") if passwords.kept(self.people[name])], ["farhan", "jaya"])

    def test_the_person_page_says_nothing_about_passwords(self):
        self.people["esha"].user = self.sign_in("esha", c.FULL)
        self.people["esha"].save()
        self.begin()
        for name in ("hema", "jaya"):
            passwords.save(self.people["hema"], "khr4-mw7p", "office")
            page = self.get("person", self.people[name].pk)
            self.assertIsNone(page.context["password"])
            self.assertContains(page, "does not say whether")
        self.close()
        self.assertIsNone(self.get("person", self.people["hema"].pk).context["password"])

    def test_the_mail_job_names_nobody(self):
        Person.objects.filter(pk__in=[self.people[name].pk for name in ("farhan", "hema", "jaya")]).update(personal_email="")
        for name in ("farhan", "hema"):
            Person.objects.filter(pk=self.people[name].pk).update(personal_email=name + "@example.org")
        self.begin()
        request = mail.queue(self.user("office", c.FULL), mail.LINK, self.round)
        self.assertNotIn("people", request.params)
        keys = []
        step = mock.MagicMock()
        step.record.side_effect = lambda key: keys.append(key) or mock.MagicMock(__exit__=lambda *args: False)
        recorder = mock.MagicMock()
        recorder.step.return_value.__enter__.return_value = step
        mail.run(recorder, request.params)
        self.assertEqual(keys, ["mail {}".format(number) for number in range(1, len(outbox.outbox) + 1)])
        self.assertGreaterEqual(len(outbox.outbox), 2)

    def test_somebody_taken_out_still_evaluates_others(self):
        Evaluator.objects.create(round=self.round, person=self.people["farhan"], giver=self.people["hema"])
        self.begin()
        rounds.take_out("office", self.form("farhan").pk, "On leave")
        self.assertEqual(access.my_feedback(access.Viewer(self.people["farhan"])).count(), 1)
        self.assertTrue(mail.open_feedback(self.round).filter(person=self.people["farhan"]).exists())
        self.assertEqual(access.my_feedback(access.Viewer(self.people["hema"])).count(), 1, "nobody evaluates who is out")
        self.assertIn(self.people["farhan"], feedback.in_round(self.round))

    def test_nobody_joins_after_the_evaluations_are_over(self):
        self.begin()
        self.close()
        rounds.open_again("office", self.round.pk)
        self.round.refresh_from_db()
        with self.assertRaisesMessage(answers.Refused, "are over"):
            rounds.add_late("office", self.round, self.people["gauri"])

    def test_logins_without_an_entry_are_said_before_the_start(self):
        self.round.together = True
        self.round.save()
        self.sign_in("loose-office", c.FULL)
        self.user("loose-boss", c.READS)
        self.user("known-office", c.FULL, person="asha")
        page = self.get("round", self.round.pk)
        self.assertEqual([one.username for one in page.context["no_entry"]], ["loose-boss", "loose-office"])
        self.assertContains(page, "belong to nobody on the staff list")


class NumbersTest(Together):
    def test_only_shared_questions_count(self):
        Question.objects.filter(code="1").update(asked=c.BOTH)
        Question.objects.filter(code="2").update(asked=c.COLLEAGUES)
        Question.objects.filter(code="3").update(asked=c.EVERYBODY)
        self.begin()
        form = self.form("esha")
        for asked in (form.questions, form.feedback_questions):
            self.assertFalse([one["code"] for one in asked if one["scored"] and one["code"] in ("1", "2")])

    def test_everybody_who_sent_or_declined_is_counted(self):
        self.begin()
        for name in ("deepak", "farhan", "hema"):
            self.give(name, "esha")
        feedback.decline(Feedback.objects.get(form=self.form("esha"), person=self.people["irfan"]).pk)
        self.close()
        result = self.result("esha")[0]
        self.assertEqual((result["sent"], result["asked"], result["groups"][0]["people"]), (3, 4, 3))

    def test_a_hidden_question_with_only_a_comment_stays(self):
        self.begin()
        for name in ("deepak", "farhan", "hema", "irfan"):
            self.give(name, "esha")
        self.close()
        form = Form.objects.get(pk=self.form("esha").pk)
        question = next(one for one in form.feedback_questions if one["kind"] in c.PICK_KINDS)
        question["rules"] = question["rules"] or [{"source": "1"}]
        line = next(one for one in form.feedback_result["questions"] if one["code"] == question["code"])
        for found in (form.questions, form.feedback_questions):
            for one in found:
                if one["code"] == question["code"]:
                    one["rules"] = question["rules"]
        line.update(counts={code: 0 for code in line["counts"]}, comments=["Only words"], cannot_say=0)
        rows = [row for group in person_report.data(form)["rated"] for row in group["rows"]]
        self.assertIn(["Only words"], [row["comments"] for row in rows])


class LeftoverTest(Together):
    def service(self, **more):
        service = Service(**more)
        for name in ("post", "get"):
            patch = mock.patch("appraisal.services.pdf.requests." + name, getattr(service, name))
            patch.start()
            self.addCleanup(patch.stop)
        return service

    def old(self):
        return PdfToEmpty.objects.create(report_id="a" * 48, made_at=timezone.now() - timedelta(minutes=6))

    def test_nothing_is_noted_after_a_good_download(self):
        self.service()
        pdf.made("<p>x</p>")
        self.assertFalse(PdfToEmpty.objects.exists())

    def test_what_a_broken_download_left_is_emptied_later(self):
        self.old()
        fresh = PdfToEmpty.objects.create(report_id="b" * 48)
        service = self.service()
        pdf.made("<p>x</p>")
        self.assertEqual(service.kept["appraisal", "a" * 48, "report"], pdf.EMPTY)
        self.assertEqual(list(PdfToEmpty.objects.all()), [fresh], "another download may still be at work on it")

    def test_a_post_without_an_answer_stays_noted(self):
        service, calls = self.service(), []

        def first_times_out(url, **more):
            calls.append(more)
            if len(calls) == 1:
                raise requests.exceptions.Timeout()
            return service.post(url, **more)

        with mock.patch("appraisal.services.pdf.requests.post", first_times_out), self.assertLogs("appraisal.services.pdf", "ERROR"):
            with self.assertRaises(pdf.NotMade):
                pdf.made("<p>x</p>")
        self.assertEqual(PdfToEmpty.objects.count(), 1)


class InputTest(Together):
    def test_a_damaged_workbook_is_refused_in_words(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("xl/workbook.xml", "<a>" + "word " * 200 + "</a>")
        content = stream.getvalue().replace(b"word word", b"WORD WORD", 1)
        with self.assertRaisesMessage(ValidationError, "damaged"):
            validate_spreadsheet(SimpleUploadedFile("t.xlsx", content))

    def test_deep_json_is_refused_like_any_other_nonsense(self):
        self.begin()
        self.enter("hema")
        row = Feedback.objects.get(form=self.form("esha"), person=self.people["hema"])
        codes = [self.client.post(reverse("appraisal:feedback_save", args=[row.key]), body, content_type="application/json").status_code for body in ("[" * 100000, "nonsense")]
        self.assertEqual(codes, [409, 409])
