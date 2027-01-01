"""Conditions, marks and sending: worked out by hand here, and compared with what the site says."""

from decimal import Decimal

from appraisal import constants as c
from appraisal.models import Answer, Question, Review
from appraisal.services import answers, marks, rules
from appraisal.tests.support import Case


def question(code, kind=c.SCALE, needs=(), match=c.MATCH_ALL):
    return {"code": code, "kind": kind, "options": c.DEFAULT_OPTIONS.get(kind, []), "match": match,
            "rules": [{"source": source, "test": test, "value": value} for source, test, value in needs]}


class RuleTests(Case):
    def shown(self, test, value, answer, kind=c.SCALE):
        return rules.shown([question("1", kind), question("2", needs=[("1", test, value)])], {"1": answer}) == ["1", "2"]

    def test_every_comparison(self):
        for test, value, right, wrong in (("eq", "3", "3", "2"), ("ne", "3", "2", "3"), ("gt", "2", "3", "2"), ("gte", "2", "2", "1"), ("lt", "2", "1", "2"),
                                          ("lte", "2", "2", "3")):
            self.assertTrue(self.shown(test, value, right), test)
            self.assertFalse(self.shown(test, value, wrong), test)
        self.assertTrue(self.shown("gt", "9", "10", c.NUMBER), "numbers, not letters")
        self.assertTrue(self.shown("eq", "5", "5.0", c.NUMBER))
        self.assertTrue(self.shown("lt", "2026-10-01", "2026-09-30", c.DATE))
        self.assertTrue(self.shown("answered", "", "anything", c.TEXT))
        for test in ("eq", "ne", "gt", "lte", "answered"):
            self.assertFalse(self.shown(test, "2", ""), "an open question meets nothing")

    def test_all_any_and_a_hidden_source(self):
        both = [("1", "gte", "3"), ("2", "gte", "3")]
        self.assertEqual(rules.shown([question("1"), question("2"), question("3", needs=both)], {"1": "4", "2": "1"}), ["1", "2"])
        self.assertEqual(rules.shown([question("1"), question("2"), question("3", needs=both, match=c.MATCH_ANY)], {"1": "4", "2": "1"}), ["1", "2", "3"])
        chain = [question("1"), question("2", needs=[("1", "eq", "1")]), question("3", needs=[("2", "answered", "")])]
        self.assertEqual(rules.shown(chain, {"1": "4", "2": "2"}), ["1"], "an old answer of a hidden question opens nothing")


class FormTests(Case):
    def setUp(self):
        super().setUp()
        self.start()

    def refused(self, words, work, *args, **more):
        with self.assertRaises(answers.Refused) as caught:
            work(*args, **more)
        self.assertIn(words, str(caught.exception))

    def test_a_person_gets_the_parts_of_their_level(self):
        self.assertEqual([one["code"] for one in self.form("esha").questions], ["1", "2", "3", "4", "5", "6", "8", "9"])
        self.assertIn("7", [one["code"] for one in self.form("deepak").questions])
        self.assertIn("7", [one["code"] for one in self.form("asha").questions])

    def test_marks_and_final_mark(self):
        """Counted: 1, 2, 3, 5, 9 with 4 marks each. Deepak 3+2+4+1+4 = 14 of 20; Bharat changes 5 to 4: 17 of 20."""
        self.fill("esha")
        self.fill("esha", "deepak", q1="3", q2="2", q3="no", q5="1", q9="4")
        form = self.form("esha")
        self.assertEqual(form.percent, Decimal("70.00"), "the first senior's mark stands until the final one sends")
        bharat = self.review("esha", "bharat")
        answers.keep_marks(bharat.pk)
        self.assertEqual(bharat.answers.filter(agreed=True).count(), 5)
        answers.save(bharat.pk, "5", "4")
        self.refused("still to do", answers.send, bharat.pk)
        answers.save(bharat.pk, "5", "4", remark="Helped in June")
        answers.send(bharat.pk)
        form.refresh_from_db()
        self.assertEqual((form.state, form.percent, form.points, form.out_of, form.counted, form.countable),
                         (c.DONE, Decimal("85.00"), Decimal("17"), Decimal("20"), 5, 5))
        reviews = list(form.reviews.all())
        self.assertEqual(marks.own_percent(form, reviews[0]), Decimal("100.00"), "own answers are shown beside, never counted")

    def test_hidden_and_not_known_are_left_out_never_zero(self):
        self.fill("farhan")
        self.assertNotIn("4", [row.code for row in self.review("farhan").answers.all()])
        review = self.review("farhan", "deepak")
        for code, value in (("1", "2"), ("2", "2"), ("3", "no"), ("9", "2")):
            answers.save(review.pk, code, value)
        answers.save(review.pk, "5", "", not_applicable=True)
        self.refused("needs an answer", answers.save, review.pk, "1", "", not_applicable=True)
        answers.send(review.pk)
        form = self.form("farhan")
        self.assertEqual((form.percent, form.counted, form.countable, form.state), (Decimal("62.50"), 4, 5, c.DONE), "10 of 16; one step is enough for him")
        self.assertFalse(marks.few_answers(form))

    def test_one_overall_mark_replaces_the_question_marks_and_needs_a_remark(self):
        self.fill("farhan")
        review = self.review("farhan", "deepak")
        answers.save_end(review.pk, True, "73.5", "", "")
        self.refused("still to do", answers.send, review.pk)
        for bad in ("-1", "101", "abc", "NaN", "1e9999", "5.555"):
            with self.assertRaises(answers.Refused, msg=bad):
                answers.save_end(review.pk, True, bad, "", "Good year")
        answers.save_end(review.pk, True, "73.5", "", "Good year")
        answers.send(review.pk)
        self.assertEqual(self.form("farhan").percent, Decimal("73.50"))

    def test_sent_is_locked_for_good(self):
        review = self.fill("esha")
        self.refused("sent", answers.save, review.pk, "1", "1")
        self.refused("sent", answers.send, review.pk)
        self.assertFalse(Answer.objects.filter(review=review, locked_at__isnull=True).exists())

    def test_a_changed_answer_drops_the_hidden_one_at_send(self):
        review = self.review("esha")
        answers.save(review.pk, "3", "yes")
        answers.save(review.pk, "4", "The bus")
        answers.save(review.pk, "3", "no")
        self.refused("does not belong", answers.save, review.pk, "4", "again")
        self.fill("esha")
        self.assertFalse(Answer.objects.filter(review=review, code="4").exists())

    def test_limits_of_every_kind(self):
        review = self.review("esha")
        answers.save(review.pk, "3", "yes")
        answers.save(review.pk, "4", "क" * 300)
        self.refused("At most 300", answers.save, review.pk, "4", "क" * 301)
        for bad in ("61", "-1", "abc", "1.234", "inf"):
            with self.assertRaises(answers.Refused, msg=bad):
                answers.save(review.pk, "6", bad)
        for code, bad in (("1", "9"), ("1", "<script>"), ("3", "maybe")):
            self.refused("Pick one", answers.save, review.pk, code, bad)
        self.refused("does not belong", answers.save, review.pk, "9", "4")
        self.refused("does not belong", answers.save, review.pk, "no such", "4")

    def test_an_answer_changed_on_another_phone_is_not_overwritten_unseen(self):
        review = self.review("esha")
        row = answers.save(review.pk, "1", "2", base="")
        answers.save(review.pk, "1", "3", base=answers.stamp(row))
        self.refused("another page or phone", answers.save, review.pk, "1", "1", base=answers.stamp(row))
        self.refused("another page or phone", answers.send, review.pk, seen={"1": answers.stamp(row)})
        self.enter("esha")
        found = self.post_json("save", review.key, code="1", value="1", base="old")
        self.assertEqual((found.status_code, found.json()["answers"]["1"]["value"]), (409, "3"))
        self.assertIn("दुसऱ्या", found.json()["text"], "in the language of the person")

    def test_spaces_and_unreadable_signs_are_no_answer(self):
        review = self.review("esha")
        answers.save(review.pk, "3", "yes")
        self.assertIsNone(answers.save(review.pk, "4", "   \n"))
        self.assertEqual(answers.save(review.pk, "4", "a\x00b").value, "ab")
        self.assertIsNone(answers.save(review.pk, "1", "  "))

    def test_marks_under_a_changed_seniors_only_answer_no_longer_count(self):
        """9 is only for seniors and 10 shows if 9 is 4. The first senior gives both, the final one changes 9 to 1."""
        form = self.form("esha")
        extra = dict(next(one for one in form.questions if one["code"] == "9"), code="10", rules=[{"source": "9", "test": "eq", "value": "4"}])
        form.questions = form.questions + [extra]
        form.save()
        self.fill("esha")
        self.fill("esha", "deepak")
        bharat = self.review("esha", "bharat")
        self.assertEqual(answers.keep_marks(bharat.pk), 6, "the question that opens only then is taken over too")
        answers.save(bharat.pk, "9", "1", remark="Not again")
        answers.send(bharat.pk)
        form.refresh_from_db()
        self.assertEqual((form.points, form.out_of, form.countable), (Decimal("17"), Decimal("20"), 5))

    def test_a_senior_only_reads_what_is_for_the_person(self):
        self.fill("farhan")
        self.refused("Only to read", answers.save, self.review("farhan", "deepak").pk, "6", "3")

    def test_lock_each_answer(self):
        self.round.lock_each = True
        self.round.save()
        review = self.review("esha")
        answers.save(review.pk, "1", "2", lock=True)
        self.refused("locked", answers.save, review.pk, "1", "3")
        answers.save(review.pk, "2", "2", lock=False)
        answers.save(review.pk, "2", "3", lock=False)

    def test_a_later_change_of_a_question_does_not_reach_a_running_form(self):
        Question.objects.filter(code="1").update(title_en="Something else", options=[])
        self.assertEqual(self.form("esha").questions[0]["title"], "Plans the day before starting")
        self.fill("esha")
        self.assertEqual(Review.objects.get(form=self.form("esha"), step=0).state, c.SENT)
