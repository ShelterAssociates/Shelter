"""360 feedback on the results pages and in Excel: who sees it from when, the right numbers, and never who wrote it."""

import io
from decimal import Decimal

import openpyxl
from django.db import connection
from django.test.utils import CaptureQueriesContext

from appraisal import constants as c
from appraisal.models import Feedback, Form, Round
from appraisal.services import report, rounds
from appraisal.tests.test_feedback import Circle

SHEETS = ["360 by question", "360 texts"]


class FeedbackResultsTest(Circle):
    def setUp(self):
        super().setUp()
        self.start()
        self.finish("deepak")
        for giver, value, good in (("esha", "4", "Zealous"), ("farhan", "2", "=Calm(1)"), ("hema", "3", "Makes time")):
            self.give(giver, "deepak", value, good=good, better="Late plans" if giver == "esha" else "", q3="yes")

    def row(self, name="deepak", **query):
        return next((row for row in self.get("results", **query).context["page"] if row["form"].person_id == self.people[name].pk), None)

    def page(self, name="deepak"):
        return self.get("result", self.form(name).key)

    def book(self, view="results_export", *args, **query):
        response = self.get(view, *args, **query)
        self.assertEqual(response.status_code, 200)
        return openpyxl.load_workbook(io.BytesIO(response.content))

    def rows(self, book, name):
        lines = list(book[name].iter_rows(values_only=True))
        return [dict(zip(lines[0], line)) for line in lines[1:]]

    def nothing_shows(self, words):
        row = self.row()
        self.assertEqual((row["percent_360"], row["groups"], row["feedback"], row["feedback_later"]), (None, [], {}, words))
        page = self.page()
        self.assertContains(page, "What colleagues say shows " + words)
        for text in ("Zealous", "Late plans", "360 mark"):
            self.assertNotContains(page, text)

    def test_nobody_sees_anything_before_the_round_closes(self):
        self.sign_in("boss", c.READS)
        self.nothing_shows("after the evaluation closes")
        book = self.book()
        self.assertFalse(set(SHEETS) & set(book.sheetnames))
        row = next(row for row in self.rows(book, "Summary") if row["Name"] == "Deepak Example")
        self.assertEqual({row[name] for name in ("360 %", "Same level %", "Below %", "Colleagues together %", "Colleagues asked", "Colleagues sent")}, {None})
        self.assertIsNone(self.row(**{"mark": "360", "from": "0"}))
        self.sign_in("bharat", person="bharat")
        self.nothing_shows("when results are shown")

    def test_management_after_the_close_and_seniors_only_when_results_are_shown(self):
        self.close()
        self.sign_in("bharat", person="bharat")
        self.nothing_shows("when results are shown")
        self.sign_in("boss", c.READS)
        self.assertEqual(self.row()["percent_360"], Decimal("88.89"))
        self.assertContains(self.page(), "Zealous")
        rounds.show_results("office", self.round.pk)
        self.client.force_login(self.person("bharat").user)
        self.assertEqual(self.row()["percent_360"], Decimal("88.89"))
        self.assertContains(self.page(), "Zealous")

    def test_a_colleague_never_and_nobody_their_own(self):
        self.close()
        rounds.show_results("office", self.round.pk)
        self.sign_in("farhan", person="farhan")
        self.assertEqual(self.get("results").status_code, 403)
        self.assertEqual(self.page().status_code, 403)
        self.sign_in("chitra", person="chitra")  # leads others, but not him
        self.assertIsNone(self.row())
        self.assertEqual(self.page().status_code, 404)
        self.sign_in("deepak", c.FULL, person="deepak")
        self.assertIsNone(self.row())
        self.assertEqual(self.page().status_code, 404)
        self.assertEqual(self.get("result_export", self.form("deepak").key).status_code, 404)
        book = self.book()
        for name in SHEETS + ["Summary"]:
            self.assertNotIn("Deepak Example", [row["Name"] for row in self.rows(book, name)])

    def test_by_hand_on_the_page(self):
        """Own answers and seniors 4 each; below gave 4, 2, 3 and "yes" (1 mark) on question 3."""
        self.close()
        self.sign_in("boss", c.READS)
        page = self.page()
        lines = {line["question"]["code"]: line for line in page.context["feedback_lines"]}
        self.assertEqual(set(lines), {"1", "2", "3", "5", "7", "10"})
        self.assertEqual((lines["1"]["own"], lines["1"]["final"], lines["1"]["groups"], lines["1"]["most"]), (4, 4, [("Below", 3.0)], 4))
        self.assertEqual({key: lines["3"]["apart"][key] for key in ("number", "higher", "name")}, {"number": 3.0, "higher": False, "name": "Below"})
        self.assertEqual((lines["10"]["own"], lines["10"]["final"], lines["10"]["only_colleagues"]), (None, None, True))
        self.assertEqual(page.context["furthest"]["question"]["code"], "3")
        for text in ("Below, 3 people", "67%", "89%", "(weight 50) and Below (weight 25); no marks came from Same level, so that weight is left out.", "3 of 5 colleagues sent",
                     "3 lower (Below)", "only colleagues answer this", "Goes well", "Could be better"):
            self.assertContains(page, text)
        words = page.content.decode()
        self.assertTrue(words.index("=Calm(1)") < words.index("Makes time") < words.index("Zealous"), "in the order of the alphabet")

    def test_too_few_say_so_with_the_least_number(self):
        self.finish("esha")
        for giver in ("farhan", "hema"):
            self.give(giver, "esha", good="Only I know this")
        self.close()
        self.sign_in("boss", c.READS)
        page = self.page("esha")
        self.assertContains(page, "At least 3 are needed")
        self.assertNotContains(page, "Only I know this")
        self.assertNotContains(page, "360 mark")
        self.assertContains(self.get("results"), "too few colleagues")
        book = self.book()
        self.assertEqual({row["Name"] for name in SHEETS for row in self.rows(book, name)}, {"Deepak Example"})
        row = next(row for row in self.rows(book, "Summary") if row["Name"] == "Esha Example")
        self.assertEqual((row["360 %"], row["Same level %"], row["Colleagues asked"], row["Colleagues sent"]), (None, None, 5, 2))

    def test_the_file_says_the_same_as_the_form(self):
        self.close()
        form, result = self.form("deepak"), self.form("deepak").feedback_result
        self.sign_in("boss", c.READS)
        for book in (self.book(), self.book("result_export", form.key)):
            row = next(row for row in self.rows(book, "Summary") if row["Name"] == form.name)
            self.assertEqual((row["360 %"], row["Below %"], row["Same level %"], row["Colleagues together %"]), (89, 67, None, None))
            self.assertEqual((row["Colleagues asked"], row["Colleagues sent"]), (result["asked"], result["sent"]))
            self.assertEqual({row["Question"]: (row["Below"], row["Same level"], row["Out of"]) for row in self.rows(book, "360 by question")},
                             {one["code"]: (one["points"][c.BELOW], None, one["most"]) for one in result["questions"]})
            self.assertEqual([(row["Kind"], row["Text"]) for row in self.rows(book, "360 texts")],
                             [("Goes well", "=Calm(1)"), ("Goes well", "Makes time"), ("Goes well", "Zealous"), ("Could be better", "Late plans")])
            self.assertEqual({cell.data_type for line in book["360 texts"].iter_rows() for cell in line}, {"s"}, "no formula")
            about = " ".join(str(row["Text"]) for row in self.rows(book, "About"))
            for text in ("seniors 50, same level 25, below 25", "at least 3 colleagues", "never says who wrote what"):
                self.assertIn(text, about)

    def test_no_giver_stands_anywhere_in_the_360_parts(self):
        self.close()
        self.sign_in("boss", c.READS)
        rows = Feedback.objects.filter(form=self.form("deepak")).select_related("person")
        givers = [word for row in rows for word in (row.person.name, row.key)]
        self.assertEqual(len(givers), 10)
        page = self.page().content.decode()
        for book in (self.book(), self.book("result_export", self.form("deepak").key)):
            words = " ".join(str(cell) for name in SHEETS for line in book[name].iter_rows(values_only=True) for cell in line)
            for giver in givers:
                self.assertNotIn(giver, words)
                self.assertNotIn(giver, page)

    def test_the_mark_filter_can_use_the_360_mark(self):
        self.close()
        self.sign_in("boss", c.READS)
        self.assertIsNone(self.row(to="95"), "the final mark is 100")
        self.assertIsNotNone(self.row(to="95", mark="360"))
        self.assertIsNone(self.row(**{"from": "95", "mark": "360"}))
        self.assertIn("mark=360", self.get("results", to="95", mark="360").context["kept"])
        about = {row["What"]: row["Text"] for row in self.rows(self.book(to="95", mark="360"), "About")}
        self.assertIn("Mark used: 360 mark", about["Filters"])

    def test_old_rounds_without_any_result_open_and_export(self):
        self.close()
        Form.objects.update(feedback_result={}, percent_360=None, feedback_questions=[])
        self.sign_in("boss", c.READS)
        self.assertNotContains(self.page(), "360 feedback")
        self.assertEqual(self.row()["feedback_later"], "")
        for book in (self.book(), self.book("result_export", self.form("deepak").key)):
            self.assertFalse(set(SHEETS) & set(book.sheetnames))
            self.assertIn("Final %", [cell.value for cell in book["Summary"][1]])

    def test_two_years_stand_side_by_side(self):
        self.close()
        now = self.round
        self.round = Round.objects.create(name="Before", year=now.year - 1, answers_due=now.answers_due, checks_due=now.checks_due, papers_from=now.papers_from,
                                          papers_until=now.papers_until, feedback_on=False)
        self.start()
        self.finish("deepak")
        self.close()
        self.sign_in("boss", c.READS)
        row = next(row for row in self.rows(self.book(year=""), "Year to year") if row["Name"] == "Deepak Example")
        self.assertEqual((row["Final %"], row["360 %"], row["360 % after"]), (100, None, 89))
        self.assertContains(self.get("result", self.form("deepak").key), "360 mark 89%")

    def test_more_people_need_no_more_questions_to_the_database(self):
        self.close()
        self.sign_in("boss", c.READS)
        counts = []
        for query in ({"q": "deepak"}, {"q": "example"}):
            with CaptureQueriesContext(connection) as found:
                self.assertEqual(self.get("results", **query).status_code, 200)
            counts.append(len(found))
        self.assertEqual(counts[0], counts[1])

    def test_a_row_asks_the_database_nothing(self):
        self.close()
        self.sign_in("boss", c.READS)
        viewer = self.get("results").context["viewer"]
        form = report.loaded(Form.objects.filter(person=self.people["deepak"]))[0]
        with self.assertNumQueries(0):
            report.feedback_lines(report.row_of(viewer, form, {}))
