"""360 feedback as staff see it: who opens what, what the pages hold, and what the person reads in the end."""

import json

from django.core import mail as outbox
from django.urls import reverse
from django.utils import timezone

from appraisal import constants as c
from appraisal.models import Event, Feedback, Person
from appraisal.services import feedback, mail, rounds
from appraisal.tests.test_feedback import Circle
from appraisal.words import WORDS

JSON_ACTIONS = ("feedback_save", "feedback_end", "feedback_send")


class FeedbackCase(Circle):
    def row(self, giver, about):
        return Feedback.objects.get(form=self.form(about), person=self.people[giver])

    def open(self, key, **query):
        return self.get("feedback", key, **query)

    def show(self):
        self.close()
        rounds.show_results("office", self.round.pk)

    def words_of(self, response):
        """The page without the words of every language that come along for the script."""
        return dict(response.context["data"], words=None)


class WritingPagesTests(FeedbackCase):
    def setUp(self):
        super().setUp()
        self.start()
        self.key = self.row("farhan", "deepak").key

    def answer_all(self, key):
        row = Feedback.objects.get(key=key)
        while feedback.missing(row):
            code = feedback.missing(row)[0]
            response = self.post_json("feedback_save", key, code=code, value="", na=True, base="")
            self.assertEqual(response.status_code, 200, response.content)
            row = Feedback.objects.get(key=key)
        return row

    def test_link_and_password_are_enough_for_all_of_it(self):
        self.enter("farhan")
        home = self.get("home")
        self.assertContains(home, reverse("appraisal:feedback", args=[self.key]))
        self.assertContains(home, "Your senior")
        self.assertContains(home, "at least 3 colleagues")
        start = self.open(self.key)
        self.assertTemplateUsed(start, "appraisal/feedback_start.html")
        for name in ("feedback_name", "feedback_texts", "feedback_office", "unknown_person"):
            self.assertContains(start, WORDS["en"][name])
        self.assertIsNotNone(Feedback.objects.get(key=self.key).opened_at)
        page = self.open(self.key, page="form")
        self.assertContains(page, "<b>Deepak Example</b>", html=True)
        self.assertNotContains(page, 'id="ap-name"')
        saved = self.post_json("feedback_save", self.key, code="1", value="3", base="").json()["answer"]
        self.assertEqual((saved["value"], saved["na"]), ("3", False))
        self.assertTemplateUsed(self.open(self.key), "appraisal/form.html")
        self.assertContains(self.get("home"), "1 of 6 answered")
        self.assertEqual(self.post_json("feedback_end", self.key, good="Plans well", better="").status_code, 200)
        self.assertEqual(self.post_json("feedback_send", self.key, seen={}).json()["name"], "no_elsewhere")
        row = self.answer_all(self.key)
        seen = {one.code: one.saved_at.isoformat() for one in row.answers.all()}
        following = self.post_json("feedback_send", self.key, seen=seen).json()["next"]
        self.assertEqual(Feedback.objects.get(key=self.key).state, c.SENT)
        self.assertTrue(following["url"].startswith("/appraisal/feedback/"))
        for asked in ("start", "form"):
            self.assertRedirects(self.open(self.key, page=asked), reverse("appraisal:home"))
        self.assertNotContains(self.get("home"), self.key)

    def test_nobody_opens_the_feedback_of_somebody_else_nor_the_forms_behind_it(self):
        self.give("esha", "deepak", good="Words of Esha")
        for name in ("esha", "deepak", "bharat", "asha"):
            self.enter(name)
            self.assertEqual(self.open(self.key).status_code, 404, name)
            self.assertEqual(self.client.post(reverse("appraisal:feedback_decline", args=[self.key])).status_code, 404, name)
            for view in JSON_ACTIONS:
                self.assertEqual(self.post_json(view, self.key, code="1", value="1").status_code, 404, (name, view))
        self.enter("farhan")
        for key in (self.row("esha", "deepak").key, self.review("deepak").key, self.review("deepak", "bharat").key, self.form("deepak").key):
            for view in ("feedback", "form", "my_result"):
                self.assertEqual(self.get(view, key).status_code, 404, view)
        self.assertEqual(self.get("result", self.form("deepak").key).status_code, 302)
        self.assertEqual(self.get("form", self.key).status_code, 404, "feedback is no form")
        self.assertFalse(Feedback.objects.get(key=self.key).answers.exists())

    def test_the_page_data_holds_no_marks_and_no_answer_of_anybody_else(self):
        self.give("esha", "deepak", good="Words of Esha", better="More words of Esha")
        self.fill("deepak")
        self.fill("deepak", "bharat")
        self.enter("farhan")
        self.post_json("feedback_save", self.key, code="1", value="2", base="")
        data = self.words_of(self.open(self.key))
        text = json.dumps(data)
        self.assertNotIn("points", text)
        for name in ("own", "below", "belowName"):
            self.assertNotIn(name, data)
        for words in ("Words of Esha", "Esha Example", "Bharat Example", "Seen at work", self.row("esha", "deepak").key):
            self.assertNotIn(words, text)
        self.assertEqual(list(data["answers"]), ["1"])
        self.assertEqual((data["checker"], data["rater"], data["lockEach"]), (False, True, False))
        self.assertTrue(all(one["na"] and one["most"] == 0 for one in data["questions"]))
        self.assertEqual([one["code"] for one in data["questions"]], ["1", "2", "3", "5", "7", "10"])

    def test_the_pages_of_the_person_and_of_a_senior_stay_as_they_were(self):
        self.enter("esha")
        data = self.words_of(self.get("form", self.review("esha").key))
        self.assertNotIn("rater", data)
        self.assertNotIn("end", data)
        self.assertNotIn("10", [one["code"] for one in data["questions"]])
        self.fill("esha")
        self.enter("deepak")
        data = self.words_of(self.get("form", self.review("esha", "deepak").key))
        self.assertTrue(data["checker"])
        self.assertEqual(set(data["end"]), {"usesOverall", "overall", "person", "office"})

    def test_an_answer_changed_on_another_phone_is_shown_and_not_overwritten(self):
        self.enter("farhan")
        self.post_json("feedback_save", self.key, code="1", value="2", base="")
        refused = self.post_json("feedback_save", self.key, code="1", value="4", base="")
        self.assertEqual((refused.status_code, refused.json()["answers"]["1"]["value"]), (409, "2"))

    def test_what_was_sent_or_closed_is_refused(self):
        self.give("farhan", "deepak")
        self.enter("farhan")
        for view in JSON_ACTIONS:
            refused = self.post_json(view, self.key, code="1", value="1", base="")
            self.assertEqual((refused.status_code, refused.json()["name"]), (409, "no_sent"), view)
        self.client.post(reverse("appraisal:feedback_decline", args=[self.key]))
        self.assertEqual(Feedback.objects.get(key=self.key).state, c.SENT)
        other = self.row("farhan", "esha").key
        self.sign_in("farhan-login", person="farhan")
        self.close()
        self.assertEqual(self.open(other).status_code, 404)
        for view in JSON_ACTIONS:
            self.assertEqual(self.post_json(view, other, code="1", value="1").status_code, 404, view)
        self.assertNotContains(self.get("home"), "/appraisal/feedback/")

    def test_json_addresses_only_take_posts(self):
        self.enter("farhan")
        for view in JSON_ACTIONS + ("feedback_decline",):
            self.assertEqual(self.get(view, self.key).status_code, 405, view)

    def test_not_knowing_somebody_takes_them_off_the_list(self):
        self.enter("farhan")
        self.post_json("feedback_save", self.key, code="1", value="2", base="")
        self.assertRedirects(self.client.post(reverse("appraisal:feedback_decline", args=[self.key])), reverse("appraisal:home"))
        self.assertEqual(self.row("farhan", "deepak").state, c.DECLINED)
        self.assertFalse(self.row("farhan", "deepak").answers.exists())
        self.assertEqual(self.open(self.key).status_code, 404)
        self.assertNotContains(self.get("home"), self.key)

    def test_somebody_who_now_marks_the_form_no_longer_gives_feedback(self):
        key = self.row("gauri", "esha").key
        rounds.set_path("office", self.form("esha").pk, [self.person("deepak"), self.person("gauri")], "Worked with both")
        self.enter("gauri")
        self.assertEqual(self.open(key).status_code, 404)
        self.assertNotContains(self.get("home"), key)

    def test_a_form_taken_out_is_no_longer_asked_about(self):
        rounds.take_out("office", self.form("deepak").pk, "Left")
        self.enter("farhan")
        self.assertEqual(self.open(self.key).status_code, 404)
        self.assertNotContains(self.get("home"), self.key)

    def test_open_feedback_comes_first_and_the_words_follow_the_language(self):
        self.give("esha", "deepak")
        self.enter("esha")
        page = self.get("home")
        states = [entry["sent"] for entry in page.context["colleagues"]]
        self.assertEqual(states, sorted(states))
        self.assertIn(True, states)
        for name in ("feedback", "feedback_name", "side_same", "feedback_more"):
            self.assertContains(page, WORDS["mr"][name])
            self.assertNotContains(page, WORDS["en"][name])
        self.assertContains(self.open(self.row("esha", "farhan").key), WORDS["mr"]["feedback_texts"])

    def test_feedback_alone_is_something_to_do(self):
        rounds.skip_answers("office", self.form("farhan").pk, "Joined late")
        self.enter("farhan")
        page = self.get("home")
        self.assertEqual(page.context["own"], [])
        self.assertNotContains(page, WORDS["en"]["nothing"])
        self.assertContains(page, self.key)

    def test_somebody_taken_out_of_the_round_gives_no_feedback(self):
        rounds.take_out("office", self.form("farhan").pk, "Has left")
        self.enter("farhan")
        self.assertEqual(self.open(self.key).status_code, 404)

    def test_half_a_sign_in_a_text_is_dropped(self):
        self.enter("farhan")
        self.assertEqual(self.post_json("feedback_end", self.key, good="Calm \ud800", better="").status_code, 200)
        self.assertEqual(Feedback.objects.get(key=self.key).good, "Calm")


class ChoosingTests(FeedbackCase):
    def pick(self, name):
        return self.client.post(reverse("appraisal:feedback_choose"), {"form": self.form(name).pk})

    def test_picking_somebody_opens_the_form_and_picking_again_opens_the_same(self):
        self.start(feedback_same=0)
        self.enter("farhan")
        self.assertContains(self.get("home"), reverse("appraisal:feedback_choose"))
        page = self.get("feedback_choose")
        self.assertContains(page, "Bharat Example")
        self.assertContains(page, "Programme manager")
        for name in ("Farhan Example</b>", "Deepak Example</b>"):
            self.assertNotContains(page, name)
        for form in self.round.forms.all():
            self.assertNotContains(page, form.key)
        first = self.pick("bharat")
        row = self.row("farhan", "bharat")
        self.assertEqual((first.url, row.chosen_by, row.side), (reverse("appraisal:feedback", args=[row.key]), c.BY_SELF, c.BELOW))
        self.assertEqual(self.pick("bharat").url, first.url)
        self.assertNotContains(self.get("feedback_choose"), "Bharat Example")

    def test_wrong_picks_are_refused_with_plain_words(self):
        self.start(feedback_same=0)
        self.enter("farhan")
        for value in ("", "x", "999999", "9" * 30, str(self.form("farhan").pk)):
            self.assertEqual(self.client.post(reverse("appraisal:feedback_choose"), {"form": value}).status_code, 409, value)
        self.assertFalse(Feedback.objects.filter(chosen_by=c.BY_SELF).exists())
        for name in ("bharat", "gauri", "chitra", "asha", "esha"):
            self.assertEqual(self.pick(name).status_code, 302, name)
        self.assertContains(self.pick("hema"), WORDS["en"]["feedback_enough"].format(n=5), status_code=409)
        self.assertNotContains(self.get("home"), WORDS["en"]["feedback_more"])

    def test_a_senior_of_the_path_is_not_offered_that_form(self):
        self.start(feedback_same=0)
        self.enter("deepak")
        self.assertNotContains(self.get("feedback_choose"), "Esha Example")
        self.assertEqual(self.pick("esha").status_code, 409)

    def test_nobody_picks_when_the_round_does_not_allow_it(self):
        self.start(feedback_same=0, feedback_choose=False)
        self.enter("gauri")
        self.assertNotContains(self.get("home"), WORDS["en"]["feedback_more"])
        self.assertContains(self.get("feedback_choose"), WORDS["en"]["choose_nobody"])
        self.assertEqual(self.pick("asha").status_code, 409)


class PersonReadsTests(FeedbackCase):
    def setUp(self):
        super().setUp()
        self.start()
        Person.objects.filter(pk=self.people["esha"].pk).update(language="en")

    def test_before_results_are_shown_the_person_reads_only_how_many_were_asked(self):
        self.enter("esha")
        before = self.get("home")
        self.assertContains(before, WORDS["en"]["feedback_asked"].format(n=5))
        self.give("farhan", "esha", good="Very kind")
        feedback.decline(self.row("hema", "esha").pk)
        self.assertContains(self.get("home"), WORDS["en"]["feedback_asked"].format(n=5), msg_prefix="a declined one is not told")
        for name in ("irfan", "jaya"):
            self.give(name, "esha")
        self.finish("esha")
        self.sign_in("esha-login", person="esha")
        self.close()
        page = self.get("my_result", self.form("esha").key)
        self.assertIsNone(page.context["circle"])
        for words in ("Very kind", "360", "3 people"):
            self.assertNotContains(page, words)

    def test_shown_results_hold_groups_and_texts_but_no_giver(self):
        self.finish("esha")
        for name, value in (("farhan", "4"), ("hema", "3"), ("irfan", "3")):
            self.give(name, "esha", value, good="<b>Good</b> of it", better="Be early")
        self.show()
        self.enter("esha")
        page = self.get("my_result", self.form("esha").key)
        circle = page.context["circle"]
        self.assertEqual([(one["count"], one["group"]) for one in circle["groups"]], [("3 people", c.SAME)])
        self.assertEqual(circle["own"], 100)
        lines = next(row["lines"] for row in circle["rows"] if row["title"] == "Plans the day before starting")
        self.assertEqual(lines, [("Your answer", "Always"), ("Your seniors", "4 of 4"), ("Colleagues of your level", "3.33 of 4")])
        only = next(row["lines"] for row in circle["rows"] if row["title"] == "Is easy to work with")
        self.assertEqual([name for name, _ in only], ["Colleagues of your level"])
        self.assertContains(page, "&lt;b&gt;Good&lt;/b&gt; of it")
        self.assertContains(page, "Final mark of your seniors 50, Colleagues of your level 25")
        self.assertContains(page, "{:.0f}%".format(self.form("esha").percent_360))
        for row in self.form("esha").feedback.select_related("person"):
            self.assertNotContains(page, row.person.name)
            self.assertNotContains(page, row.key)

    def test_too_few_givers_are_one_plain_line(self):
        self.finish("esha")
        for name in ("farhan", "hema"):
            self.give(name, "esha", good="Only I know this")
        self.show()
        self.enter("esha")
        page = self.get("my_result", self.form("esha").key)
        self.assertContains(page, WORDS["en"]["feedback_few"])
        for words in ("Only I know this", "2 people", WORDS["en"]["mark_360"]):
            self.assertNotContains(page, words)

    def test_a_result_without_any_mark_says_so(self):
        self.show()
        self.enter("esha")
        page = self.get("my_result", self.form("esha").key)
        self.assertContains(page, WORDS["en"]["no_final"])
        self.assertNotContains(page, "{most}")


class RoundWithoutFeedbackTests(FeedbackCase):
    def test_nothing_of_it_shows(self):
        self.start(feedback_on=False)
        self.finish("esha")
        self.enter("esha")
        self.assertNotContains(self.get("home"), WORDS["mr"]["feedback"])
        self.show()
        self.enter("esha")
        self.assertNotContains(self.get("my_result", self.form("esha").key), WORDS["mr"]["feedback_360"])


class QuietTests(FeedbackCase):
    def test_sending_leaves_no_trace_in_the_history_or_the_log(self):
        self.start()
        self.enter("farhan")
        key, before = self.row("farhan", "deepak").key, Event.objects.count()
        with self.assertLogs("request_logger", level="DEBUG") as log:
            self.post_json("feedback_save", key, code="1", value="2", base="")
            self.post_json("feedback_end", key, good="Private words", better="")
        self.give("farhan", "esha", good="Private words")
        self.assertEqual(Event.objects.count(), before)
        self.assertNotIn("Private words", "\n".join(log.output))

    def test_a_reminder_counts_the_colleagues_and_names_nobody(self):
        self.start()
        self.assertEqual(mail.task_counts(self.round, self.people["farhan"]), (True, 0, 6))
        self.assertEqual(mail.send_to(mail.REMINDER, self.round, self.person("farhan"), "office"), "")
        body = outbox.outbox[-1].body
        self.assertIn("Colleagues waiting for your feedback: 6", body)
        for name, person in self.people.items():
            if name != "farhan":
                self.assertNotIn(person.name, body)
        self.assertEqual(Feedback.objects.filter(person=self.people["farhan"], reminders=1, reminded_at__lte=timezone.now()).count(), 6)
        self.assertFalse(Feedback.objects.exclude(person=self.people["farhan"]).filter(reminders=1).exists())
