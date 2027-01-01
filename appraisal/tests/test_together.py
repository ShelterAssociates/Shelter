"""Rounds where supervisor and colleagues count as one: who is asked, what a result holds, and that it names nobody."""

import json

from appraisal import access
from appraisal import constants as c
from appraisal.models import Evaluator, Feedback, Form, Question, Round
from appraisal.services import answers, feedback, rounds
from appraisal.services.audit import note
from appraisal.tests.test_feedback import Circle


class Together(Circle):
    """Esha is evaluated by Deepak (supervisor), Farhan, Hema and Irfan."""

    EVALUATORS = (("deepak", c.HIGHER), ("farhan", c.SAME), ("hema", c.SAME), ("irfan", c.SAME))

    def begin(self, evaluators=EVALUATORS, **settings):
        Question.objects.filter(title_mr="").update(title_mr="प्रश्न")
        Round.objects.filter(pk=self.round.pk).update(together=True, **settings)
        for order, (name, role) in enumerate(evaluators, 1):
            Evaluator.objects.create(round=self.round, person=self.people["esha"], giver=self.people[name], role=role, order=order)
        rounds.start("office", self.round.pk, set())
        self.round.refresh_from_db()


class TogetherTest(Together):
    def test_only_the_named_are_asked_and_only_the_evaluated_get_a_form(self):
        self.begin()
        self.assertEqual([form.name for form in Form.objects.all()], ["Esha Example"])
        self.assertEqual(self.asked("esha"), dict(self.EVALUATORS))
        self.assertEqual(self.form("esha").reviews.count(), 1)
        self.assertFalse(feedback.may_choose(self.round, self.people["gauri"]).exists())

    def test_all_count_the_same_and_the_result_names_nobody(self):
        self.begin()
        for name, value in (("deepak", "1"), ("farhan", "4"), ("hema", "4"), ("irfan", "3")):
            self.give(name, "esha", value, q3="no")
        self.close()
        result, percent = self.result("esha")
        self.assertEqual([(one["group"], one["people"]) for one in result["groups"]], [(c.MIXED, 4)])
        self.assertEqual(float(percent), result["groups"][0]["percent"])
        first = next(one for one in result["questions"] if one["code"] == "1")
        self.assertEqual((first["counts"], first["points"]), ({"1": 1, "2": 0, "3": 1, "4": 2}, {c.MIXED: 3.0}))
        words = json.dumps(result)
        for hidden in ("Deepak", "Farhan", c.HIGHER, "office", *Feedback.objects.values_list("key", flat=True)):
            self.assertNotIn(hidden, words)

    def test_a_comment_shows_without_its_writer_also_where_no_marks_count(self):
        Question.objects.filter(code="2").update(scored=False)
        self.begin()
        for name in ("deepak", "farhan", "hema", "irfan"):
            row = Feedback.objects.get(form=self.form("esha"), person=self.people[name])
            if name == "hema":
                feedback.save(row.pk, "2", "3", comment=" Always on time ")
            self.give(name, "esha")
        self.close()
        line = next(one for one in self.result("esha")[0]["questions"] if one["code"] == "2")
        self.assertEqual(sum(line["counts"].values()), 4)
        self.assertEqual(line["comments"], ["Always on time"])

    def test_too_few_show_nothing_and_two_are_enough_only_when_set(self):
        self.begin(self.EVALUATORS[:2])
        for name in ("deepak", "farhan"):
            self.give(name, "esha")
        self.close()
        result, percent = self.result("esha")
        self.assertEqual((result["groups"], percent, result["sent"]), ([], None, 2))
        self.assertTrue(all(not any(one["counts"].values()) and not one["comments"] for one in result["questions"]))

    def test_two_when_set(self):
        self.begin(self.EVALUATORS[:2], feedback_least=2)
        for name in ("deepak", "farhan"):
            self.give(name, "esha")
        self.close()
        self.assertEqual(self.result("esha")[0]["groups"][0]["people"], 2)

    def test_one_is_never_enough(self):
        self.begin(self.EVALUATORS[:1], feedback_least=1)
        self.give("deepak", "esha")
        self.close()
        self.assertEqual(self.result("esha")[0]["groups"], [])

    def test_the_supervisor_reads_no_result(self):
        self.begin()
        self.close()
        viewer = access.Viewer(self.people["deepak"], user=self.sign_in("deepak"))
        self.assertFalse(access.results(viewer).exists())

    def test_nobody_gets_a_checking_path_later(self):
        self.begin()
        with self.assertRaises(answers.Refused):
            rounds.set_path("office", self.form("esha").pk, [self.people["bharat"]], "reason")


class NoHintTest(Together):
    """An office member who is evaluated cannot tell from any other page who evaluates them."""

    def setUp(self):
        super().setUp()
        self.people["esha"].user = self.sign_in("esha", c.FULL)
        self.people["esha"].save()

    def page(self, name):
        return self.get("person", self.people[name].pk)

    def test_everybody_looks_the_same_to_them(self):
        self.begin()
        note("office", "password set", person=self.people["hema"], round=self.round)
        asked, not_asked = self.page("hema"), self.page("gauri")
        for page in (asked, not_asked):
            self.assertEqual((page.context["near"], list(page.context["visits"]), list(page.context["history"])), (True, [], []))
        self.close()
        self.assertEqual(list(self.page("hema").context["history"]), [])

    def test_another_office_member_reaches_an_evaluator_without_a_form(self):
        self.begin()
        self.sign_in("office", c.FULL)
        self.assertEqual([one["round"] for one in self.page("hema").context["visits"]], [self.round])

    def test_somebody_added_late_gets_the_evaluators_of_the_table(self):
        Evaluator.objects.create(round=self.round, person=self.people["gauri"], giver=self.people["chitra"], role=c.HIGHER)
        Question.objects.filter(title_mr="").update(title_mr="प्रश्न")
        Round.objects.filter(pk=self.round.pk).update(together=True)
        Evaluator.objects.create(round=self.round, person=self.people["esha"], giver=self.people["hema"])
        rounds.start("office", self.round.pk, {self.people["gauri"].pk})
        self.round.refresh_from_db()
        rounds.add_late("office", self.round, self.people["gauri"])
        self.assertEqual(self.asked("gauri"), {"chitra": c.HIGHER})
