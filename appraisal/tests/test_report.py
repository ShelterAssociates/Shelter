"""The report of one person where everybody is counted together: what it says, who may have it, and that the PDF service keeps nothing."""

import io
import json
import re
from unittest import mock
from urllib.parse import unquote

import openpyxl
import requests

from appraisal import constants as c
from appraisal.models import Access, Event, Feedback, Form, Person, Question
from appraisal.services import pdf, person_report, rounds
from appraisal.tests.test_feedback import Circle
from appraisal.tests.test_together_pages import TogetherCase

MADE = b"%PDF-1.7 made up"


class Service:
    """Stands in for the PDF service: keeps what it is given under id and name, as the real one does."""

    def __init__(self, post=200, get=200, content=MADE):
        self.kept, self.calls, self.answers, self.content = {}, [], (post, get), content

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append(json)
        code = self.answers[0]
        if isinstance(code, Exception):
            raise code
        if code == 200:
            self.kept[json["report_type"], json["report_id"], json["file_name"]] = json["html"]
        return mock.Mock(status_code=code, content=b"{}")

    def get(self, url, headers=None, params=None, timeout=None):
        code = self.answers[1]
        if isinstance(code, Exception):
            raise code
        there = (params["report_type"], params["report_id"], params["file_name"]) in self.kept
        return mock.Mock(status_code=code if there else 404, content=self.content)


class ReportCase(TogetherCase):
    """Esha rates herself 3 of 4; Deepak, her supervisor, gives 4, Farhan 2, Hema 4."""

    def setUp(self):
        super().setUp()
        self.start()
        self.fill("esha", q1="3", q2="3", q3="no", q5="3")
        self.evaluate("deepak", "esha", "4", comment="Zealous & <b>calm</b>", strengths="खूप मदत करते")
        self.evaluate("farhan", "esha", "2", comment="Comes late\nsometimes")
        self.evaluate("hema", "esha", "4")

    def over(self, shown=False):
        rounds.close("office", self.round.pk)
        if shown:
            rounds.show_results("office", self.round.pk)
        self.round.refresh_from_db()

    def data(self, name="esha"):
        return person_report.data(self.form(name))

    def service(self, **more):
        service = Service(**more)
        for name in ("post", "get"):
            patch = mock.patch("appraisal.services.pdf.requests." + name, getattr(service, name))
            patch.start()
            self.addCleanup(patch.stop)
        return service

    def rated(self, report):
        return {row["code"]: row for group in report["rated"] for row in group["rows"]}


class DataTest(ReportCase):
    def test_by_hand(self):
        self.over()
        report = self.data()
        rows = self.rated(report)
        one = rows["1"]
        self.assertEqual((one["own"], one["others"], one["difference"]), ("3", "3.3", "+0.3"))
        self.assertEqual([(option["said"][0]["text"], option["count"], option["own"]) for option in one["options"]],
                         [("Rarely", 0, False), ("Sometimes", 1, False), ("Usually", 0, True), ("Always", 2, False)])
        self.assertEqual((one["cannot_say"], one["comments"]), (0, ["Comes late\nsometimes", "Zealous & <b>calm</b>"]))
        # Questions 1, 2, 3 and 5 out of 4: own 3, 3, 4, 3 of 16; the others (16 + 10 + 16) / 48.
        self.assertEqual((report["index"]["own"], report["index"]["others"], report["index"]["difference"]), ("81.2", "87.5", "+6.3"))
        self.assertEqual((report["asked"], report["sent"], report["enough"]), (3, 3, True))
        written = {row["code"]: row for row in report["written"]}
        self.assertEqual([text[0]["text"] for text in written["10"]["others"]], ["खूप मदत करते"])
        self.assertTrue(written["6"]["asked_person"] and not written["6"]["asked_others"])

    def test_every_language_a_question_has_and_no_empty_line(self):
        question = {"title": "Plans", "title_mr": "नियोजन", "title_hi": ""}
        self.assertEqual([one["lang"] for one in person_report.asked_in(question, "title")], ["en", "mr"])
        self.assertEqual([one["text"] for one in person_report.asked_in(dict(question, title_hi="योजना"), "title")], ["Plans", "नियोजन", "योजना"])
        self.assertEqual([one["text"] for one in person_report.asked_in({"part": "Work", "part_mr": "Work"}, "part")], ["Work"])
        self.assertEqual([one["text"] for one in person_report.option_words({"code": "1", "en": "Yes", "mr": "हो", "hi": "हाँ"})], ["Yes", "हो", "हाँ"])
        self.assertEqual(set(person_report.WORDS[c.ENGLISH]), set(person_report.WORDS[c.MARATHI]))

    def test_nobody_who_evaluated_can_be_found_in_it(self):
        self.over()
        report = self.data()
        for text in (json.dumps(report, default=str), pdf.html_of(self.form("esha"))):
            for row in Feedback.objects.filter(form=self.form("esha")).select_related("person"):
                for secret in (row.person.name, row.key):
                    self.assertNotIn(secret, text)
            self.assertTellsNobody(re.sub(r"base64,[A-Za-z0-9+/=]+", "", text), but=("esha",))

    def test_before_the_close_it_holds_only_the_own_part(self):
        report = self.data()
        self.assertEqual((report["enough"], report["index"]["others"], report["higher"], report["lower"]), (False, "", [], []))
        self.assertNotIn("Zealous", json.dumps(report, default=str))
        self.assertEqual(report["index"]["own"], "81.2")

    def test_too_few_say_so_and_hold_only_the_own_part(self):
        self.round.feedback_least = 4
        self.round.save()
        self.over()
        report, html = self.data(), pdf.html_of(self.form("esha"))
        self.assertFalse(report["enough"])
        self.assertIn("Fewer than 4 people answered", html)
        for text in ("Zealous", "खूप मदत करते", "Evaluated by", "Comes late"):
            self.assertNotIn(text, html)
        self.assertIn("81.2", html)

    def test_the_average_fits_the_counts(self):
        self.fill("farhan")
        self.evaluate("deepak", "farhan", "1")
        self.evaluate("gauri", "farhan", "4")
        self.round.feedback_least = 2
        self.round.save()
        self.over()
        one = self.rated(self.data("farhan"))["1"]
        self.assertEqual((one["others"], one["difference"]), ("2.5", "\u22121.5"))
        self.assertEqual([row["code"] for row in self.data("farhan")["lower"]][:1], ["1"])
        self.assertEqual(person_report.average({"options": [{"code": "a", "points": 4}, {"code": "b", "points": 1}]}, {"a": 1, "b": 0}), 4)
        self.assertIsNone(person_report.average({"options": [{"code": "a", "points": 4}]}, {"a": 0}))

    def test_an_own_form_never_sent_shows_nothing_of_it(self):
        self.fill("farhan", send=False)
        self.evaluate("deepak", "farhan", "1")
        self.over()
        self.assertEqual(self.data("farhan")["index"]["own"], "")
        self.assertIn("No answers sent", pdf.html_of(self.form("farhan")))


class NotCountedTest(ReportCase):
    """Question 2 does not count in the mark; question 5 has answers without any marks."""

    def start(self, **more):
        Question.objects.filter(code="2").update(scored=False)
        Question.objects.filter(code="5").update(scored=False, options=[{"code": str(number), "en": name, "mr": marathi, "points": 0} for number, name, marathi in ((2, "Blue", "निळा"), (3, "Green", "हिरवा"), (4, "Red", "लाल"))])
        super().start(**more)

    def test_shown_like_the_others_but_neither_in_the_index_nor_in_the_largest_differences(self):
        self.over()
        report = self.data()
        rows = self.rated(report)
        self.assertEqual((rows["2"]["own"], rows["2"]["others"], rows["2"]["difference"], rows["2"]["counted"]), ("3", "3.3", "+0.3", False))
        self.assertEqual([option["count"] for option in rows["2"]["options"]], [0, 1, 0, 2])
        self.assertEqual([row["code"] for row in report["higher"] + report["lower"]], ["1"])
        # Only questions 1 and 3 count: the others (8 + 6 + 8) / 24.
        self.assertEqual(report["index"]["others"], "91.7")
        self.assertNotIn("2", [row["code"] for row in report["written"]])
        html = pdf.html_of(self.form("esha"))
        self.assertIn("Does not count in the mark.", html)
        self.assertIn("हा प्रश्न गुणांत धरला जात नाही.", html)
        self.sign_in("boss", c.READS)
        self.assertContains(self.get("result", self.form("esha").key), "Does not count in the mark", count=2)

    def test_answers_without_marks_show_how_many_chose_each_and_no_figures(self):
        self.over()
        report = self.data()
        row = self.rated(report)["5"]
        self.assertEqual((row["own"], row["others"], row["difference"], row["most"]), ("", "", "", ""))
        self.assertEqual([(option["said"][0]["text"], option["count"], option["own"]) for option in row["options"]], [("Blue", 1, False), ("Green", 0, True), ("Red", 2, False)])
        self.assertNotIn("5", [one["code"] for group in report["overview"] for one in group["rows"]])

    def test_with_too_few_the_own_answers_still_show_and_nothing_of_the_others(self):
        self.round.feedback_least = 4
        self.round.save()
        self.over()
        report = self.data()
        self.assertEqual((self.rated(report)["2"]["own"], self.rated(report)["2"]["line"]), ("3", False))
        self.assertEqual(next(row["own"][0]["text"] for row in report["written"] if row["code"] == "5"), "Green")
        self.assertNotIn(">Red", pdf.html_of(self.form("esha")).partition("</style>")[2])


class DocumentTest(ReportCase):
    def test_the_document_stands_alone_and_everything_stored_is_escaped(self):
        self.over()
        Form.objects.filter(pk=self.form("esha").pk).update(name="Esha <script>alert(1)</script>", designation='"><img src=x>')
        html = pdf.html_of(self.form("esha"))
        for text in ("<script", "<img src=x>", "<b>calm</b>"):
            self.assertNotIn(text, html)
        self.assertIn("Zealous &amp; &lt;b&gt;calm&lt;/b&gt;", html)
        sources = re.findall(r'(?:src="|url\(")([^"]*)', html)
        self.assertEqual(len(sources), 7)
        self.assertTrue(all(source.startswith("data:") for source in sources))
        self.assertNotIn("http", re.sub(r"base64,[A-Za-z0-9+/=]+", "", html))
        for text in ("Appraisal report", "मूल्यमापन अहवाल", "Confidential", "गोपनीय", "Plans the day before starting", "काम सुरू करण्यापूर्वी", "How to read this report", "हा अहवाल कसा वाचावा"):
            self.assertIn(text, html)

    def test_the_pages_hold_no_dash_as_a_punctuation_mark(self):
        for words in person_report.WORDS.values():
            for text in words.values():
                self.assertNotRegex(text, "[\u2013\u2014]| - ")

    def test_the_file_name(self):
        form = self.form("esha")
        for name, wanted in (("Esha Example", "Esha Example"), ('../E"sha\r\nX: y', "E sha X y"), ("आशा", "आशा"), ("///", "person")):
            form.name = name
            self.assertEqual(pdf.file_name(form), "Appraisal report {} - {}.pdf".format(self.round.year_label, wanted))


class ServiceTest(ReportCase):
    def setUp(self):
        super().setUp()
        self.over()

    def test_nothing_readable_stays_with_the_service_and_no_name_reaches_it_outside_the_page(self):
        service = self.service()
        self.assertEqual(pdf.made("<p>Esha</p>"), MADE)
        self.assertEqual(list(service.kept.values()), [pdf.EMPTY])
        ids = {call["report_id"] for call in service.calls}
        self.assertEqual(len(ids), 1)
        self.assertRegex(ids.pop(), "^[0-9a-f]{48}$")
        self.assertTrue(all(call["force_generate"] for call in service.calls))
        pdf.made("<p>Esha</p>")
        self.assertEqual(len(service.kept), 2, "another id every time")

    def test_whatever_goes_wrong_the_copy_is_written_over(self):
        for more, problem in (({"get": 500}, pdf.NotMade), ({"get": requests.exceptions.Timeout()}, pdf.NotMade), ({"content": b"<html>no</html>"}, pdf.NotMade), ({"get": ValueError()}, ValueError)):
            service = self.service(**more)
            with self.assertRaises(problem):
                pdf.made("<p>Esha</p>")
            self.assertEqual(set(service.kept.values()), {pdf.EMPTY}, more)

    def test_a_copy_that_could_not_be_written_over_is_logged_without_a_name(self):
        self.service(post=requests.exceptions.ConnectionError("Esha Example"))
        with self.assertLogs("appraisal.services.pdf", "ERROR") as log:
            with self.assertRaises(pdf.NotMade):
                pdf.download(self.form("esha"))
        self.assertIn("may still be on the disk", log.output[-1])
        self.assertNotIn("Esha", "".join(log.output))


class AccessTest(ReportCase):
    def report(self, view="report_pdf", name="esha"):
        return self.get(view, self.form(name).key)

    def test_the_office_and_management_after_the_close_only(self):
        service = self.service()
        for name, group in (("office", c.FULL), ("boss", c.READS)):
            self.sign_in(name, group)
            self.assertEqual(self.report().status_code, 404)
        self.assertEqual(service.calls, [])
        self.over()
        for name in ("office", "boss"):
            self.sign_in(name)
            response = self.report()
            self.assertEqual((response.status_code, response["Content-Type"], response.content), (200, "application/pdf", MADE))
            self.assertEqual((response["Cache-Control"], response["X-Content-Type-Options"]), ("no-store, private", "nosniff"))
            self.assertTrue(response["Content-Disposition"].startswith('attachment; filename="Appraisal report '))
            self.assertIn("Esha Example.pdf", unquote(response["Content-Disposition"]))
        self.assertEqual(Event.objects.filter(what="report downloaded", form=self.form("esha")).count(), 2)
        self.assertEqual(Event.objects.filter(what="report downloaded").first().detail, {})

    def test_never_an_evaluator_nor_ones_own_from_the_results(self):
        self.service()
        self.over(shown=True)
        for name, wanted in (("deepak", 403), ("bharat", 403), ("asha", 403), ("farhan", 403), ("esha", 403)):
            self.sign_in(name + "-login", person=name)
            self.assertEqual(self.report().status_code, wanted, name)
        Access.objects.create(user=self.sign_in("esha-login"), given_by="test")
        self.assertEqual(self.report().status_code, 404)
        self.client.logout()
        self.assertEqual(self.report().status_code, 302)
        self.enter("deepak")
        self.assertEqual(self.report().status_code, 302, "a mailed link opens no results")

    def test_ones_own_exactly_when_the_result_shows_also_by_mailed_link(self):
        self.service()
        self.sign_in("esha-login", person="esha")
        self.assertEqual(self.report("my_report").status_code, 404)
        self.over()
        self.assertEqual(self.report("my_report").status_code, 404)
        rounds.show_results("office", self.round.pk)
        self.assertEqual(self.report("my_report").content, MADE)
        self.assertEqual(self.report("my_report", "farhan").status_code, 404)
        self.enter("esha")
        self.assertEqual(self.report("my_report").content, MADE)
        self.enter("farhan")
        self.assertEqual(self.report("my_report").status_code, 404)
        self.client.logout()
        self.assertIn(self.report("my_report").status_code, (302, 401))

    def test_a_service_that_fails_gives_a_plain_message(self):
        self.service(post=500)
        self.over(shown=True)
        self.sign_in("boss", c.READS)
        response = self.report()
        self.assertContains(response, "could not be made just now", status_code=503)
        self.assertNotIn("Content-Disposition", response)
        for language, words in (("en", "could not be made just now"), ("mr", "तयार करता आला नाही"), ("hi", "could not be made just now")):
            Person.objects.filter(pk=self.people["esha"].pk).update(language=language)
            self.client.logout()
            self.enter("esha")
            self.assertContains(self.report("my_report"), words, status_code=503)
        self.assertFalse(Event.objects.filter(what="report downloaded").exists())


class OldRoundTest(Circle):
    def test_a_round_checked_step_by_step_has_no_report(self):
        self.start()
        self.finish("esha")
        self.close()
        rounds.show_results("office", self.round.pk)
        key = self.form("esha").key
        self.sign_in("boss", c.READS)
        self.assertEqual(self.get("report_pdf", key).status_code, 404)
        for page in (self.get("results"), self.get("result", key)):
            self.assertNotContains(page, "Report (PDF)")
            self.assertNotContains(page, "reports.js")
        self.enter("esha")
        self.assertEqual(self.get("my_report", key).status_code, 404)


class PagesAndExcelTest(ReportCase):
    def test_list_and_page_speak_of_self_and_others_only(self):
        self.sign_in("boss", c.READS)
        self.assertNotContains(self.get("results"), "Report (PDF)")
        self.assertContains(self.get("result", self.form("esha").key), "shows after the evaluation closes")
        self.assertNotContains(self.get("result", self.form("esha").key), "Zealous")
        self.over()
        page = self.get("results")
        self.assertEqual(len(page.context["reports"]), 2)
        for text in ("Download all reports (2)", "Report (PDF)", "reports.js", "81.2", "87.5"):
            self.assertContains(page, text)
        body = page.content.decode()
        body = body[body.index('class="ph-page ao-page"'):]
        for text in ("Seniors", "Final mark", "360 mark", "Checked by", "Supervisor", "Colleague"):
            self.assertNotIn(text, body)
        page = self.get("result", self.form("esha").key)
        for text in ("Zealous &amp; &lt;b&gt;calm&lt;/b&gt;", "खूप मदत करते", "81.2", "3 of 3"):
            self.assertContains(page, text)
        body = page.content.decode()
        body = body[body.index('class="ph-page ao-page"'):]
        for text in ("Seniors", "Final mark", "360", "Supervisor", "Colleague", "Deepak", "Farhan", "Hema"):
            self.assertNotIn(text, body)

    def test_the_mark_filter_uses_the_others(self):
        self.over()
        self.sign_in("boss", c.READS)
        names = lambda **query: [row["form"].name for row in self.get("results", **query).context["page"]]
        self.assertEqual(names(**{"from": "85"}), ["Esha Example"])
        self.assertEqual(names(to="85"), [])

    def test_excel_has_the_same_figures_and_no_empty_columns_of_seniors(self):
        self.over()
        self.sign_in("boss", c.READS)
        for response in (self.get("results_export"), self.get("result_export", self.form("esha").key)):
            book = openpyxl.load_workbook(io.BytesIO(response.content))
            self.assertFalse({"Summary", "Seniors", "Year to year", "360 by question", "Marks by question"} & set(book.sheetnames))
            words = " ".join(str(cell) for sheet in book for line in sheet.iter_rows(values_only=True) for cell in line)
            for text in ("Senior", "Supervisor", "Colleague", "Deepak", "Hema", "360"):
                self.assertNotIn(text, words)
            lines = list(book["Self and others"].iter_rows(values_only=True))
            row = next(dict(zip(lines[0], line)) for line in lines[1:] if line[2] == "Esha Example")
            self.assertEqual((row["Self"], row["Others"], row["Difference"], row["Evaluators who sent"]), (81.2, 87.5, 6.3, 3))
            lines = list(book["Self and others by question"].iter_rows(values_only=True))
            row = next(dict(zip(lines[0], line)) for line in lines[1:] if line[2] == "Esha Example" and line[3] == "1")
            self.assertEqual((row["Self"], row["Others"], row["Answers of the others"]), (3, 3.3, "Rarely: 0\nSometimes: 1\nUsually: 0\nAlways: 2"))
            self.assertIn("खूप मदत करते", words)
