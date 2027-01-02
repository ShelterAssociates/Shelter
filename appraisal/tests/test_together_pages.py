"""Rounds where supervisor and colleagues evaluate together, as staff see them, and the pages and mails in Hindi."""

import json
import re
from urllib.parse import unquote

from django.core import mail as outbox
from django.urls import reverse

from appraisal import constants as c
from appraisal.models import Evaluator, Feedback, Form, Person, Question, Round
from appraisal.services import answers, feedback, mail, rounds
from appraisal.tests.support import Case
from appraisal.tests.test_feedback_pages import FeedbackCase
from appraisal.words import HINDI_TEXTS, MONTHS, TEXTS, TOGETHER, TOGETHER_HINDI, TOGETHER_WORDS, WORDS, by_language, words_for

# Who evaluates whom. Deepak is Esha's supervisor; he and Gauri have no form of their own.
NAMED = (("esha", "deepak", c.HIGHER), ("esha", "farhan", c.SAME), ("esha", "hema", c.SAME), ("farhan", "deepak", c.HIGHER), ("farhan", "gauri", c.SAME))


class TogetherCase(FeedbackCase):
    def setUp(self):
        super().setUp()
        Question.objects.filter(code="10").update(kind=c.TEXT, options=[], scored=False, required=False, asked=c.EVERYBODY, max_chars=3000, title_en="Strengths", title_mr="बलस्थाने")
        Person.objects.update(language=c.ENGLISH)
        self.round.together = True
        self.round.save()
        for order, (person, giver, role) in enumerate(NAMED, 1):
            Evaluator.objects.create(round=self.round, person=self.people[person], giver=self.people[giver], role=role, order=order)

    def evaluate(self, giver, about, value="4", comment=None, strengths=""):
        row = self.row(giver, about)
        if strengths:
            feedback.save(row.pk, "10", strengths)
        while feedback.missing(row):
            code = feedback.missing(row)[0]
            feedback.save(row.pk, code, value if code != "3" else "no", comment=comment if code == "1" else None)
            row = self.row(giver, about)
        return feedback.send(row.pk)

    def assertTellsNobody(self, text, but=()):
        """No name of anybody else, and no word for the role somebody evaluates in."""
        for name, person in self.people.items():
            if name not in but:
                self.assertNotIn(person.name, text)
        for role in ("Supervisor", "supervisor", "Colleague", "colleague", "senior", "वरिष्ठ", "सहकारी", "सहकर्मी", "Same level", "below you"):
            self.assertNotIn(role, text)

    def seen(self, response):
        """What a page holds, without the words of every language that come along for the script."""
        text = response.content.decode()
        return re.sub(r'<script id="ap-data".*?</script>', "", text, flags=re.S)


class EvaluatorTests(TogetherCase):
    def test_somebody_without_a_form_opens_the_link_and_sees_only_whom_to_evaluate(self):
        self.start()
        self.assertFalse(Form.objects.filter(person=self.people["deepak"]).exists())
        self.assertEqual(self.enter("deepak").url, reverse("appraisal:home"))
        home = self.get("home")
        self.assertEqual((home.context["own"], home.context["others"], home.context["colleagues"]), ([], [], []))
        self.assertEqual([entry["row"].form.name for entry in home.context["evaluations"]], ["Esha Example", "Farhan Example"])
        for words in (WORDS["en"]["nothing"], WORDS["en"]["my_form"], WORDS["en"]["feedback_more"]):
            self.assertNotContains(home, words)
        self.assertContains(home, TOGETHER_WORDS["en"]["feedback"])
        self.assertTellsNobody(self.seen(home), but=("deepak", "esha", "farhan"))
        for key in (self.review("esha").key, self.form("esha").key, self.row("farhan", "esha").key):
            for view in ("form", "feedback", "my_result"):
                self.assertEqual(self.get(view, key).status_code, 404)

    def test_no_page_tells_an_evaluator_who_else_evaluates(self):
        self.start()
        self.evaluate("hema", "esha", comment="Words of Hema")
        self.enter("farhan")
        row = self.row("farhan", "esha")
        for response in (self.open(row.key), self.open(row.key, page="form")):
            self.assertTellsNobody(self.seen(response), but=("esha",))
            self.assertNotContains(response, "Words of Hema")
        text = json.dumps(self.words_of(self.open(row.key, page="form")), ensure_ascii=False)
        self.assertTellsNobody(text, but=("esha",))
        self.assertNotIn("points", text)
        self.assertNotIn("Words of Hema", text)

    def test_pages_are_the_same_whatever_the_role(self):
        self.start()
        found = []
        for role in (c.HIGHER, c.SAME, c.BELOW):
            Feedback.objects.update(side=role)
            self.enter("farhan")
            pages = [self.get("home"), self.open(self.row("farhan", "esha").key, page="start")]
            found.append([re.sub(r'value="\w{64}"|data-token="\w+"', "", self.seen(page)) for page in pages])
        self.assertEqual(found[0], found[1])
        self.assertEqual(found[0], found[2])

    def test_the_notice_says_what_holds_in_this_round(self):
        for least in (2, 3):
            Round.objects.filter(pk=self.round.pk).update(started_at=None, feedback_least=least)
            Form.objects.all().delete()
            self.round.refresh_from_db()
            self.start()
            self.enter("hema")
            for page in (self.get("home"), self.open(self.row("hema", "esha").key)):
                self.assertContains(page, "at least {} people".format(least))
                self.assertContains(page, "never shown with your evaluation")
                self.assertContains(page, "who was asked and who has sent")
                self.assertContains(page, "word for word")

    def test_a_round_of_before_beside_it_keeps_its_own_words(self):
        self.start()
        other = Round.objects.create(name="Older", year=self.round.year - 1, answers_due=self.round.answers_due, checks_due=self.round.checks_due,
                                     papers_from=self.round.papers_from, papers_until=self.round.papers_until)
        rounds.start("office", other.pk, set())
        self.enter("hema")
        home = self.get("home")
        self.assertEqual({entry["row"].form.round_id for entry in home.context["colleagues"]}, {other.pk})
        self.assertEqual({entry["row"].form.round_id for entry in home.context["evaluations"]}, {self.round.pk})
        for words in (WORDS["en"]["feedback"], WORDS["en"]["feedback_name"], TOGETHER_WORDS["en"]["feedback"], TOGETHER_WORDS["en"]["feedback_name"]):
            self.assertContains(home, words)


class MailsTests(TogetherCase):
    def test_link_and_reminder_go_to_evaluators_without_a_form_too(self):
        self.start()
        everybody = {self.people[name] for name in ("esha", "farhan", "deepak", "hema", "gauri")}
        self.assertEqual(set(mail.people_for(mail.LINK, self.round)), everybody)
        self.assertEqual(set(mail.people_for(mail.REMINDER, self.round)), everybody)
        self.assertEqual(mail.task_counts(self.round, self.people["deepak"]), (False, 0, 2))
        self.evaluate("gauri", "farhan")
        self.assertNotIn(self.people["gauri"], mail.people_for(mail.REMINDER, self.round))

    def test_mails_and_whatsapp_speak_of_evaluating_and_name_nobody(self):
        self.start()
        for language in (c.ENGLISH, c.MARATHI, c.HINDI):
            Person.objects.update(language=language)
            for name in ("deepak", "farhan"):
                for kind in (mail.LINK, mail.REMINDER, mail.RESULT):
                    self.assertEqual(mail.send_to(kind, self.round, self.person(name), "office"), "")
                    sent = outbox.outbox[-1]
                    self.assertTellsNobody(sent.subject + sent.body + sent.alternatives[0][0], but=(name,))
                text = unquote(mail.whatsapp(self.link(name)))
                self.assertTellsNobody(text, but=(name,))
        Person.objects.update(language=c.ENGLISH)
        mail.send_to(mail.LINK, self.round, self.person("deepak"), "office")
        body = outbox.outbox[-1].body
        self.assertIn("People waiting for your evaluation: 2", body)
        self.assertNotIn("Your own form", body)


class CommentTests(TogetherCase):
    def setUp(self):
        super().setUp()
        self.start()
        self.enter("hema")
        self.key = self.row("hema", "esha").key

    def save(self, **body):
        return self.post_json("feedback_save", self.key, **dict({"code": "1", "value": "", "na": False, "note": "", "base": ""}, **body))

    def stored(self):
        return self.row("hema", "esha").answers.filter(code="1").first()

    def test_a_comment_is_saved_with_the_answer_and_stands_only_on_ones_own_page(self):
        saved = self.save(value="3", note=" Plans well\n").json()["answer"]
        self.assertEqual((saved["value"], saved["note"]), ("3", "Plans well"))
        data = self.open(self.key, page="form").context["data"]
        self.assertEqual(data["answers"]["1"]["note"], "Plans well")
        self.assertTrue(data["together"])
        self.assertNotIn("end", data)
        self.enter("farhan")
        self.assertNotIn("Plans well", json.dumps(self.open(self.row("farhan", "esha").key, page="form").context["data"]))

    def test_a_comment_before_the_answer_stays_but_answers_nothing(self):
        first = self.save(note="Plans well").json()["answer"]
        self.assertEqual((self.stored().note, self.stored().value), ("Plans well", ""))
        self.assertIn("1", feedback.missing(self.row("hema", "esha")))
        self.assertContains(self.get("home"), "0 of 5 answered")
        self.assertEqual(self.post_json("feedback_send", self.key, seen={"1": first["saved"]}).json()["name"], "no_still")
        self.save(value="2", note="Plans well", base=first["saved"])
        self.assertEqual((self.stored().note, self.stored().value, self.stored().points), ("Plans well", "2", 2))
        self.save(value="", note="", base=answers.stamp(self.stored()))
        self.assertIsNone(self.stored())

    def test_a_comment_changed_on_another_phone_is_not_overwritten_nor_sent_unseen(self):
        first = self.save(value="3", note="One").json()["answer"]["saved"]
        second = self.save(value="3", note="Two", base=first).json()["answer"]["saved"]
        self.assertNotEqual(first, second)
        refused = self.save(value="3", note="Three", base=first)
        self.assertEqual((refused.status_code, refused.json()["name"], refused.json()["answers"]["1"]["note"]), (409, "no_elsewhere", "Two"))
        self.assertEqual(self.post_json("feedback_send", self.key, seen={"1": first}).json()["name"], "no_elsewhere")

    def test_too_long_is_refused_and_exactly_enough_is_not(self):
        self.assertEqual(self.save(value="3", note="म" * c.NOTE_LENGTH).status_code, 200)
        self.assertEqual(self.save(value="3", note="म" * (c.NOTE_LENGTH + 1), base=answers.stamp(self.stored())).json()["name"], "no_long")

    def test_a_save_without_a_comment_leaves_it(self):
        row = self.row("hema", "esha")
        feedback.save(row.pk, "1", "3", comment="Stays")
        feedback.save(row.pk, "1", "4")
        self.assertEqual(self.stored().note, "Stays")

    def test_rounds_of_before_take_no_comment(self):
        Round.objects.filter(pk=self.round.pk).update(together=False)
        self.assertIsNone(self.save(note="Plans well").json()["answer"])
        self.assertEqual(self.save(value="3", note="Plans well").json()["answer"]["note"], "")
        data = self.open(self.key, page="form").context["data"]
        self.assertFalse(data["together"])
        self.assertIn("end", data)


class OwnFormTests(TogetherCase):
    def test_the_person_reads_how_many_are_asked_but_never_who_or_in_what_role(self):
        self.start()
        self.enter("esha")
        home = self.get("home")
        self.assertContains(home, TOGETHER_WORDS["en"]["feedback_asked"].format(n=3))
        self.assertTellsNobody(self.seen(home), but=("esha",))
        self.assertTellsNobody(json.dumps(self.words_of(self.get("form", self.review("esha").key)), ensure_ascii=False), but=("esha",))
        self.evaluate("deepak", "esha", comment="Seen")
        self.assertEqual(self.get("home").context["own"][0]["asked"], home.context["own"][0]["asked"])

    def test_the_notice_says_who_really_reads_it_and_keeps_the_offices_own_words(self):
        self.start(notice_en="Write it at home, in peace.")
        self.enter("esha")
        home = self.get("home")
        self.assertContains(home, TOGETHER_WORDS["en"]["own_read"])
        self.assertContains(home, "Write it at home, in peace.")
        Round.objects.filter(pk=self.round.pk).update(notice_en=c.NOTICE_EN)
        self.assertNotContains(self.get("home"), "seniors named")
        data = self.get("form", self.review("esha").key).context["data"]
        self.assertEqual(data["words"]["en"]["sent_text"], TOGETHER["sent_text"][0])


class ResultPageTests(TogetherCase):
    def setUp(self):
        super().setUp()
        self.start()

    def page_of(self, name="esha"):
        self.enter(name)
        return self.get("my_result", self.form(name).key)

    def give_all(self):
        for giver, value in (("deepak", "2"), ("farhan", "4"), ("hema", "4")):
            self.evaluate(giver, "esha", value, comment="c-" + giver, strengths="s-" + giver)

    def test_own_and_others_stand_side_by_side_without_a_name_or_role(self):
        self.fill("esha")
        self.give_all()
        self.show()
        page = self.page_of()
        form = self.form("esha")
        self.assertIsNone(form.percent)
        self.assertEqual(page.context["others"]["people"], 3)
        self.assertContains(page, "{:.0f}%".format(form.percent_360))
        self.assertContains(page, "100%")
        self.assertContains(page, "3 people evaluated you")
        self.assertTellsNobody(self.seen(page), but=("esha",))
        for words in (WORDS["en"]["no_final"], WORDS["en"]["final_mark"], "360"):
            self.assertNotContains(page, words)
        for row in form.feedback.all():
            self.assertNotContains(page, row.key)

    def test_the_report_button_shows_once_there_is_a_result(self):
        self.fill("esha")
        self.give_all()
        self.show()
        self.assertContains(self.page_of(), 'href="{}"'.format(reverse("appraisal:my_report", args=[self.form("esha").key])))
        self.assertNotContains(self.page_of("farhan"), TOGETHER_WORDS["en"]["report"])

    def test_too_few_are_one_plain_sentence(self):
        self.fill("esha")
        for giver in ("deepak", "farhan"):
            self.evaluate(giver, "esha", comment="Only I know this", strengths="Or this")
        self.show()
        page = self.page_of()
        self.assertContains(page, TOGETHER_WORDS["en"]["feedback_few"])
        for words in ("Only I know this", "Or this", "2 people", TOGETHER_WORDS["en"]["report"], TOGETHER_WORDS["en"]["others_answers"]):
            self.assertNotContains(page, words)

    def test_nothing_of_it_before_results_are_shown(self):
        self.fill("esha")
        self.give_all()
        self.sign_in("esha-login", person="esha")
        self.close()
        page = self.get("my_result", self.form("esha").key)
        self.assertContains(page, WORDS["en"]["no_result_yet"])
        for words in ("3 people", TOGETHER_WORDS["en"]["others_answers"], TOGETHER_WORDS["en"]["report"], "%<"):
            self.assertNotContains(page, words)

    def test_somebody_who_only_evaluated_finds_no_result(self):
        self.give_all()
        self.show()
        self.enter("deepak")
        self.assertEqual(self.get("my_result", self.form("esha").key).status_code, 404)
        self.assertEqual(mail.people_for(mail.RESULT, self.round).count(), 1)


class HindiTests(TogetherCase):
    def offered(self, response):
        """The languages the switch of a page offers, beside the one it is in."""
        if "data" in response.context:
            return [code for code, _ in response.context["data"]["languages"]]
        return re.findall(r'name="language" value="(\w\w)"', response.content.decode())

    def translate(self, *codes):
        for question in Question.objects.filter(code__in=codes) if codes else Question.objects.all():
            question.title_hi = "प्रश्न " + question.code
            question.save()

    def test_every_word_is_there_with_the_same_gaps(self):
        for pairs, hindi in ((TEXTS, HINDI_TEXTS), (TOGETHER, TOGETHER_HINDI)):
            self.assertEqual(set(pairs), set(hindi))
            for name, text in hindi.items():
                self.assertEqual(sorted(re.findall(r"{(\w+)}", text)), sorted(re.findall(r"{(\w+)}", pairs[name][0])), name)
                self.assertRegex(text, "[\u0900-\u097f]", name)
        for name, (english, marathi) in TOGETHER.items():
            self.assertEqual(sorted(re.findall(r"{(\w+)}", english)), sorted(re.findall(r"{(\w+)}", marathi)), name)
            self.assertRegex(marathi, "[\u0900-\u097f]", name)
        self.assertEqual(len(MONTHS[c.HINDI]), 12)

    def test_a_missing_word_is_english(self):
        found = by_language({"one": ("One", "एक"), "two": ("Two", "")}, {"one": "एक ही"})
        self.assertEqual((found[c.HINDI], found[c.MARATHI]), ({"one": "एक ही", "two": "Two"}, {"one": "एक", "two": "Two"}))
        for language, _ in c.LANGUAGES:
            for together in (False, True):
                self.assertTrue(all(words_for(language, together).values()))

    def test_hindi_is_offered_only_where_every_question_has_it(self):
        self.translate("1", "2", "3", "5")
        self.start()
        self.enter("hema")
        key = self.row("hema", "esha").key
        for response in (self.get("home"), self.open(key), self.open(key, page="form")):
            self.assertNotIn(c.HINDI, self.offered(response))
            self.assertIn(c.MARATHI, self.offered(response))
        row = self.form("esha")
        for question in row.feedback_questions:
            question["title_hi"] = "प्रश्न"
        row.save()
        for response in (self.get("home"), self.open(key), self.open(key, page="form")):
            self.assertIn(c.HINDI, self.offered(response))
        self.enter("deepak")
        self.assertNotIn(c.HINDI, self.offered(self.open(self.row("deepak", "farhan").key)))
        self.assertIn(c.HINDI, self.offered(self.get("home")), "one form with Hindi is enough on the list")

    def test_changing_the_language_stays_on_the_same_page(self):
        self.start()
        self.enter("hema")
        key = self.row("hema", "esha").key
        self.post_json("feedback_save", key, code="1", value="2", base="", note="Kept")
        back = reverse("appraisal:feedback", args=[key]) + "?page=start"
        self.assertContains(self.open(key, page="start"), 'name="back" value="{}"'.format(back))
        self.assertRedirects(self.client.post(reverse("appraisal:language"), {"language": c.MARATHI, "back": back}), back)
        self.assertEqual(self.open(key, page="form").context["data"]["answers"]["1"]["note"], "Kept")

    def test_choosing_hindi_changes_the_words_and_is_remembered(self):
        self.translate()
        self.start()
        self.enter("hema")
        self.client.post(reverse("appraisal:language"), {"language": c.HINDI, "back": "/appraisal/"})
        self.assertEqual(self.person("hema").language, c.HINDI)
        home = self.get("home")
        self.assertContains(home, '<html lang="hi">')
        self.assertContains(home, TOGETHER_HINDI["feedback"])
        self.assertEqual(self.offered(home), [c.ENGLISH, c.MARATHI])
        data = self.open(self.row("hema", "esha").key, page="form").context["data"]
        self.assertEqual(data["language"], c.HINDI)
        self.assertEqual(data["questions"][0]["title_hi"], "प्रश्न 1")
        self.assertEqual(data["words"][c.HINDI]["next"], "आगे")

    def test_somebody_who_reads_hindi_meets_no_gap_where_nothing_has_hindi(self):
        Person.objects.update(language=c.HINDI)
        self.start()
        for form in Form.objects.all():  # as a round that began before there was any Hindi
            form.questions = [{name: value for name, value in question.items() if not name.endswith("_hi")} for question in form.questions]
            form.feedback_questions = [{name: value for name, value in question.items() if not name.endswith("_hi")} for question in form.feedback_questions]
            form.save()
        self.enter("esha")
        self.assertContains(self.get("home"), TOGETHER_HINDI["own_read"])
        self.assertEqual(self.get("form", self.review("esha").key).status_code, 200)
        self.fill("esha")
        for giver in ("deepak", "farhan", "hema"):
            self.enter(giver)
            self.assertEqual(self.open(self.row(giver, "esha").key).status_code, 200)
            self.assertEqual(self.open(self.row(giver, "esha").key, page="form").status_code, 200)
            self.evaluate(giver, "esha")
        for kind in (mail.LINK, mail.REMINDER, mail.RESULT):
            self.assertEqual(mail.send_to(kind, self.round, self.person("farhan"), "office", "a-new-word-5"), "")
            self.assertIn("नमस्ते Farhan Example", outbox.outbox[-1].body)
        self.assertIn("नमस्ते", unquote(mail.whatsapp(self.link("farhan"))))
        self.show()
        self.enter("esha")
        page = self.get("my_result", self.form("esha").key)
        self.assertContains(page, "Plans the day before starting")
        self.assertContains(page, "Always")
        self.assertContains(page, TOGETHER_HINDI["others_answers"])

    def test_refusals_speak_hindi_too(self):
        Person.objects.update(language=c.HINDI)
        self.start()
        self.enter("hema")
        refused = self.post_json("feedback_save", self.row("hema", "esha").key, code="1", value="99", base="")
        self.assertEqual(refused.json()["text"], HINDI_TEXTS["no_pick"])

    def test_the_link_page_has_every_language(self):
        page = self.client.get(reverse("appraisal:open"))
        for language, _ in c.LANGUAGES:
            self.assertContains(page, '<span lang="{}">{}</span>'.format(language, WORDS[language]["opening"]), html=True)


class HindiInRoundsOfBeforeTests(Case):
    def test_forms_marks_and_results_open_in_hindi(self):
        Person.objects.update(language=c.HINDI)
        self.start()
        self.enter("esha")
        self.assertContains(self.get("home"), HINDI_TEXTS["notice"])
        self.finish("esha")
        self.enter("deepak")
        self.assertContains(self.get("home"), HINDI_TEXTS["to_check"])
        self.fill("farhan")
        self.assertEqual(self.get("form", self.review("farhan", "deepak").key).status_code, 200)
        rounds.close("office", self.round.pk)
        rounds.show_results("office", self.round.pk)
        self.enter("esha")
        self.assertContains(self.get("my_result", self.form("esha").key), HINDI_TEXTS["final_mark"])
