"""360 feedback: who is asked, what may be written, and that a result never tells who said what."""

import json
from decimal import Decimal

from appraisal import constants as c
from appraisal.models import Feedback, Form, Person, Question
from appraisal.services import answers, feedback, rounds
from appraisal.tests.support import Case


class Circle(Case):
    """The example office and three more field workers under Deepak, so a group can be large enough."""

    def setUp(self):
        super().setUp()
        for name in ("Hema", "Irfan", "Jaya"):
            esha = self.people["esha"]
            self.people[name.lower()] = Person.objects.create(name=name + " Example", boss=esha.boss, level=esha.level, team=esha.team)

    def asked(self, name):
        return {row.person.name.split()[0].lower(): row.side for row in self.form(name).feedback.select_related("person")}

    def give(self, giver, about, value="4", good="", better="", **values):
        row = Feedback.objects.get(form=self.form(about), person=self.people[giver])
        while feedback.missing(row):
            code = feedback.missing(row)[0]
            pick = values.get("q" + code) or ("no" if code == "3" else value)
            feedback.save(row.pk, code, pick, not_applicable=pick == "na")
            row = Feedback.objects.get(pk=row.pk)
        feedback.save_end(row.pk, good, better)
        return feedback.send(row.pk)

    def close(self):
        rounds.close("office", self.round.pk)

    def result(self, name):
        form = self.form(name)
        return form.feedback_result, form.percent_360


class WhoIsAskedTest(Circle):
    def test_people_below_and_of_the_same_level_are_asked_but_no_senior_of_the_path(self):
        self.start()
        self.assertEqual(self.asked("deepak"), {name: c.BELOW for name in ("esha", "farhan", "hema", "irfan", "jaya")})
        self.assertEqual(self.asked("esha"), {name: c.SAME for name in ("farhan", "hema", "irfan", "jaya", "gauri")})
        self.assertEqual(self.asked("bharat"), {"deepak": c.BELOW, "chitra": c.SAME})
        for form in Form.objects.all():
            self.assertFalse(form.feedback.filter(person__in=form.reviews.values("person")).exists())

    def test_the_number_of_the_same_level_is_kept_and_spread_evenly(self):
        self.start(feedback_same=2)
        given = [Feedback.objects.filter(person=self.people[name], side=c.SAME).count() for name in ("esha", "farhan", "hema", "irfan", "jaya")]
        self.assertLessEqual(max(given) - min(given), 1)
        self.assertEqual(len(self.asked("esha")), 2)

    def test_a_round_without_360_asks_nobody(self):
        self.start(feedback_on=False)
        self.assertFalse(Feedback.objects.exists())

    def test_somebody_left_out_is_not_asked_and_joins_later(self):
        rounds.start("office", self.round.pk, {self.people["esha"].pk})
        self.assertNotIn("esha", self.asked("deepak"))
        self.round.refresh_from_db()
        rounds.add_late("office", self.round, self.people["esha"])
        self.assertEqual(self.asked("deepak")["esha"], c.BELOW)
        self.assertIn("farhan", self.asked("esha"))

    def test_anybody_can_pick_somebody_above_below_or_beside(self):
        self.start(feedback_same=0)
        for name, side in (("bharat", c.BELOW), ("gauri", c.SAME)):
            self.assertEqual(feedback.pick(self.form(name).pk, self.people["farhan"]).side, side)
        self.assertEqual(feedback.pick(self.form("gauri").pk, self.people["bharat"]).side, c.HIGHER)
        with self.assertRaises(answers.Refused):
            feedback.pick(self.form("bharat").pk, self.people["farhan"])
        with self.assertRaises(answers.Refused):
            feedback.pick(self.form("farhan").pk, self.people["farhan"])
        with self.assertRaises(answers.Refused):
            feedback.pick(self.form("farhan").pk, self.people["deepak"])  # marks that form as a senior

    def test_nobody_picks_when_the_round_does_not_allow_it(self):
        self.start(feedback_choose=False)
        with self.assertRaises(answers.Refused):
            feedback.pick(self.form("asha").pk, self.people["esha"])


class WritingTest(Circle):
    def test_questions_for_colleagues_only_reach_no_form_and_the_others_reach_both(self):
        self.start()
        form = self.form("esha")
        self.assertEqual([one["code"] for one in form.feedback_questions], ["1", "2", "3", "5", "10"])
        self.assertNotIn("10", [one["code"] for one in form.questions])
        self.assertTrue(all(one["na"] for one in form.feedback_questions))

    def test_sent_feedback_is_locked_and_declined_feedback_is_empty(self):
        self.start()
        row = self.give("farhan", "esha")
        with self.assertRaises(answers.Refused):
            feedback.save(row.pk, "1", "1")
        other = Feedback.objects.get(form=self.form("esha"), person=self.people["hema"])
        feedback.save(other.pk, "1", "2")
        feedback.decline(other.pk)
        self.assertFalse(other.answers.exists())
        with self.assertRaises(answers.Refused):
            feedback.save(other.pk, "1", "2")

    def test_an_unfinished_one_cannot_be_sent(self):
        self.start()
        with self.assertRaises(answers.Refused):
            feedback.send(Feedback.objects.filter(form=self.form("esha")).first().pk)


class ResultTest(Circle):
    def test_by_hand_the_360_mark_is_the_weighted_middle_of_the_sides(self):
        self.start()
        self.finish("deepak")  # the seniors give the best marks: 100 %
        for giver, value in (("esha", "4"), ("farhan", "2"), ("hema", "3")):
            self.give(giver, "deepak", value, q3="yes")
        self.close()
        # Questions 1, 2, 5, 7 and 10 out of 4 each, and question 3 "yes" = 1 of 4: 21, 11 and 16 of 24.
        found, percent = self.result("deepak")
        self.assertEqual(found["groups"], [{"group": c.BELOW, "people": 3, "percent": 66.67}])
        # Nobody of the same level, so only 50 for the seniors and 25 for below count: (100 * 50 + 66.67 * 25) / 75.
        self.assertEqual(percent, Decimal("88.89"))
        self.assertEqual(self.form("deepak").percent, Decimal("100"))

    def test_two_givers_show_nothing_at_all(self):
        self.start()
        self.finish("esha")
        for giver in ("farhan", "hema"):
            self.give(giver, "esha", good="Only I know this")
        self.close()
        found, percent = self.result("esha")
        self.assertEqual((found["groups"], found["good"], percent), ([], [], None))
        self.assertNotIn("Only I know this", json.dumps(found))
        self.assertTrue(all(not one["points"] for one in found["questions"]))

    def test_a_small_group_is_put_together_with_the_others(self):
        self.start()
        self.finish("deepak")
        feedback.pick(self.form("deepak").pk, self.people["gauri"])
        feedback.pick(self.form("deepak").pk, self.people["chitra"])
        for giver in ("esha", "farhan", "hema", "chitra"):
            self.give(giver, "deepak")
        self.close()
        found, _ = self.result("deepak")
        self.assertEqual([(one["group"], one["people"]) for one in found["groups"]], [(c.MIXED, 4)])

    def test_the_result_names_nobody_and_goes_when_the_round_opens_again(self):
        self.start()
        self.finish("esha")
        for giver in ("farhan", "hema", "irfan"):
            self.give(giver, "esha", good="Helps", better="Writes late")
        self.assertEqual(self.form("esha").feedback_result, {})
        self.close()
        text = json.dumps(self.form("esha").feedback_result)
        for giver in Feedback.objects.filter(form=self.form("esha")).select_related("person"):
            self.assertNotIn(giver.person.name, text)
            self.assertNotIn(giver.key, text)
        rounds.open_again("office", self.round.pk)
        self.assertIsNone(self.form("esha").percent_360)

    def test_after_the_first_close_no_giver_comes_or_goes_so_two_results_tell_nothing(self):
        self.start()
        self.finish("esha")
        for giver in ("farhan", "hema", "irfan", "jaya"):
            self.give(giver, "esha", good="t-" + giver)
        self.close()
        before = self.result("esha")
        rounds.open_again("office", self.round.pk)
        rounds.set_path("office", self.form("esha").pk, [self.people[name] for name in ("deepak", "bharat", "hema")], "test")
        with self.assertRaises(answers.Refused):
            self.give("gauri", "esha")
        with self.assertRaises(answers.Refused):
            feedback.pick(self.form("bharat").pk, self.people["esha"])
        self.close()
        self.assertEqual(self.result("esha")[0], before[0])

    def test_a_single_text_to_a_question_is_not_shown(self):
        Question.objects.filter(code="10").update(kind=c.TEXT, options=[], scored=False, required=False)
        self.start()
        self.finish("esha")
        for giver in ("farhan", "hema", "irfan"):
            if giver == "hema":
                row = Feedback.objects.get(form=self.form("esha"), person=self.people[giver])
                feedback.save(row.pk, "10", "Only me")
            self.give(giver, "esha")
        self.close()
        self.assertEqual(self.result("esha")[0]["texts"], [])

    def test_cannot_say_counts_neither_as_nought_nor_as_a_giver(self):
        self.start()
        self.finish("esha")
        for giver in ("farhan", "hema"):
            self.give(giver, "esha")
        self.give("irfan", "esha", **{"q" + code: "na" for code in ("1", "2", "3", "5", "10")})
        self.close()
        self.assertEqual(self.result("esha")[0]["groups"], [])

    def test_a_text_question_with_marks_for_seniors_is_still_read_in_the_result(self):
        Question.objects.filter(code="10").update(kind=c.TEXT, options=[], scored=True, max_mark=4)
        self.start()
        self.finish("esha")
        for giver in ("farhan", "hema", "irfan"):
            self.give(giver, "esha", q10="Calm with families")
        self.close()
        found, _ = self.result("esha")
        self.assertEqual(found["texts"], [{"code": "10", "texts": ["Calm with families"] * 3}])
        self.assertEqual(found["groups"][0]["percent"], 100.0)
