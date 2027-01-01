"""Excel in both directions: templates, checking before saving, and the reports."""

import io

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from appraisal import constants as c
from appraisal.models import Event, Part, Person, Question, StaffGroup, Team
from appraisal.services import answers, people_excel, question_excel, rounds
from appraisal.tests.support import Case


def file_of(columns, rows, name="list.xlsx"):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append([heading for _, heading in columns])
    for row in rows:
        sheet.append([row.get(key) for key, _ in columns])
    stream = io.BytesIO()
    book.save(stream)
    return SimpleUploadedFile(name, stream.getvalue())


class UploadCase(Case):
    def setUp(self):
        super().setUp()
        self.sign_in("office", c.FULL)

    def check(self, view, columns, rows):
        return self.client.post(reverse("appraisal:" + view), {"act": "check", "file": file_of(columns, rows)})

    def save(self, view):
        return self.client.post(reverse("appraisal:" + view), {"act": "save"})

    def problems(self, response):
        return [entry["problem"] for entry in response.context["plan"]]


class QuestionUploadTests(UploadCase):
    def upload(self, *rows):
        return self.check("questions_excel", question_excel.COLUMNS, rows)

    def test_the_template_goes_out_and_comes_back_unchanged(self):
        before = list(Question.objects.order_by("code").values())
        rules = list(Question.objects.order_by("code").values_list("code", "rules__source__code", "rules__test", "rules__value"))
        content = self.get("questions_template").content
        response = self.client.post(reverse("appraisal:questions_excel"), {"act": "check", "file": SimpleUploadedFile("q.xlsx", content)})
        self.assertEqual(self.problems(response), [""] * 10)
        self.assertEqual(self.save("questions_excel").url, reverse("appraisal:parts"))
        self.assertEqual(list(Question.objects.order_by("code").values_list("code", "rules__source__code", "rules__test", "rules__value")), rules)
        for old, new in zip(before, Question.objects.order_by("code").values()):
            for name in set(old) - {"created_on", "updated_on", "created_at", "updated_at", "last_modified"}:
                self.assertEqual(old[name], new[name], (old["code"], name))

    def test_a_column_that_is_not_in_the_file_changes_nothing(self):
        columns = [column for column in question_excel.COLUMNS if column[0] in question_excel.NEEDED]
        before = Question.objects.filter(code="4").values("title_mr", "max_chars", "order", "scored").get()
        response = self.check("questions_excel", columns, [{"code": "4", "part": "For everybody", "title_en": "Why is it late?", "kind": "text"}])
        self.assertEqual(response.context["plan"][0]["changes"], ["Question (English): What makes it late?, now Why is it late?"])
        self.save("questions_excel")
        question = Question.objects.get(code="4")
        self.assertEqual(question.title_en, "Why is it late?")
        self.assertEqual({name: getattr(question, name) for name in before}, before)
        self.assertEqual(question.rules.count(), 1)

    def test_answers_with_a_stroke_and_with_numbers_come_back_the_same(self):
        options = [{"code": "1", "en": "4", "mr": "", "points": 1}, {"code": "3", "en": "N/A", "mr": "दिवस/रात्र", "points": 2}, {"code": "4", "en": "3", "mr": "", "points": 3}]
        Question.objects.filter(code="3").update(kind=c.CHOICE, options=options)
        Question.objects.get(code="4").rules.update(value="3")
        content = self.get("questions_template").content
        response = self.client.post(reverse("appraisal:questions_excel"), {"act": "check", "file": SimpleUploadedFile("q.xlsx", content)})
        self.assertEqual({entry["action"] for entry in response.context["plan"]}, {"same"})
        self.save("questions_excel")
        self.assertEqual(Question.objects.get(code="3").options, options)
        self.assertEqual(Question.objects.get(code="4").rules.get().value, "3")

    def test_a_day_in_a_condition(self):
        rows = [{"code": "40", "part": "P", "title_en": "Since", "kind": "date"}, {"code": "41", "part": "P", "title_en": "New?", "kind": "scale", "show": "40 > 31/03/2026"}]
        self.assertEqual(self.problems(self.upload(*rows)), ["", ""])
        self.save("questions_excel")
        self.assertEqual(Question.objects.get(code="41").rules.get().value, "2026-03-31")
        rows[1]["show"] = "40 > soon"
        self.assertIn("is a date", self.problems(self.upload(*rows))[1])

    def test_who_answers_in_every_word_and_an_old_file_keeps_its_meaning(self):
        words = {"everybody": c.EVERYBODY, "both": c.BOTH, "person": c.PERSON_ONLY, "seniors": c.CHECKERS_ONLY, "colleagues": c.COLLEAGUES, "": c.BOTH}
        rows = [{"code": "5{}".format(place), "part": "P", "title_en": "x", "kind": "scale", "asked": word} for place, word in enumerate(words)]
        self.assertEqual(self.problems(self.upload(*rows)), [""] * 6)
        self.save("questions_excel")
        for row in rows:
            self.assertEqual(Question.objects.get(code=row["code"]).asked, words[row["asked"]], row["asked"])
        self.assertIn("everybody, both, person, seniors, colleagues", self.problems(self.upload(dict(rows[0], asked="boss")))[0])
        book = openpyxl.load_workbook(io.BytesIO(self.get("questions_template").content))
        self.assertIn('"everybody,both,person,seniors,colleagues"', [rule.formula1 for rule in book["Questions"].data_validations.dataValidation])

    def test_a_question_for_colleagues_cannot_depend_on_one_they_do_not_answer(self):
        rows = [{"code": "50", "part": "P", "title_en": "x", "kind": "scale", "asked": "both"}, {"code": "51", "part": "P", "title_en": "y", "kind": "scale", "asked": "everybody", "show": "50 = 1"}]
        self.assertIn("Colleagues do not answer question 50", self.problems(self.upload(*rows))[1])
        rows[0]["asked"] = "everybody"
        self.assertEqual(self.problems(self.upload(*rows)), ["", ""])

    def test_nothing_is_saved_by_the_check(self):
        self.upload({"code": "20", "part": "New part", "title_en": "Is kind", "kind": "scale"})
        self.assertFalse(Question.objects.filter(code="20").exists())
        self.assertFalse(Part.objects.filter(name="New part").exists())

    def test_every_type_with_answers_marks_and_conditions(self):
        response = self.upload(
            {"code": "20", "part": "New part", "title_en": "Is kind", "title_mr": "दयाळू आहे", "kind": "4 point scale", "required": "yes", "allow_na": "yes"},
            {"code": "21", "part": "New part", "title_en": "Comes late", "kind": "Yes/No", "options": "yes = Yes / हो = 1; no = No / नाही = 4"},
            {"code": "22", "part": "New part", "title_en": "How often", "kind": "choice", "options": "a = Weekly / दर आठवड्याला = 1\nb = Daily / रोज = 0", "show": "21 = Yes"},
            {"code": "23", "part": "New part", "title_en": "Why", "kind": "text", "max_chars": 200, "show": "21 = yes; 20 < 3", "scored": "yes", "max_mark": 5},
            {"code": "24", "part": "New part", "title_en": "Days", "kind": "number", "min_value": 0, "max_value": 31, "show": "20 >= 2 | 21 = no"},
            {"code": "25", "part": "For everybody", "title_en": "Since", "kind": "date", "asked": "person"})
        self.assertEqual(self.problems(response), [""] * 6)
        self.save("questions_excel")
        found = {question.code: question for question in Question.objects.filter(code__startswith="2").exclude(code="2")}
        self.assertEqual(found["21"].options[0], {"code": "yes", "en": "Yes", "mr": "हो", "points": 1})
        self.assertEqual([(rule.source.code, rule.test, rule.value) for rule in found["23"].rules.all()], [("21", "eq", "yes"), ("20", "lt", "3")])
        self.assertEqual((found["24"].show_match, float(found["24"].max_value), found["23"].max_chars, float(found["23"].max_mark)), ("any", 31.0, 200, 5.0))
        self.assertEqual(found["22"].rules.get().value, "yes")
        self.assertEqual(found["25"].asked, c.PERSON_ONLY)

    def test_every_wrong_row_says_why_and_stops_the_whole_file(self):
        response = self.upload(
            {"code": "20", "part": "P", "title_en": "Good", "kind": "scale"}, {"code": "2 0", "part": "P", "title_en": "x", "kind": "scale"},
            {"code": "26", "part": "P", "title_en": "x", "kind": "stars"}, {"code": "27", "title_en": "x", "kind": "scale"},
            {"code": "28", "part": "P", "title_en": "x", "kind": "choice"}, {"code": "29", "part": "P", "title_en": "x", "kind": "choice", "options": "Yes, No"},
            {"code": "30", "part": "P", "title_en": "x", "kind": "text", "max_chars": 0.5}, {"code": "20", "part": "P", "title_en": "x", "kind": "scale"},
            {"code": "31", "part": "P", "title_en": "x", "kind": "scale", "required": "maybe"}, {"code": "32", "part": "P", "title_en": "x", "kind": "scale", "show": "when late"},
            {"code": "33", "part": "P", "title_en": "x", "kind": "scale", "options": "1 = A / B = many; 2 = C / D = 2"})
        problems = self.problems(response)
        self.assertEqual(problems[0], "")
        self.assertTrue(all(problems[1:]), problems)
        self.save("questions_excel")
        self.assertFalse(Question.objects.filter(code="20").exists())

    def test_conditions_that_cannot_work(self):
        for show, words in (("99 = yes", "no question 99"), ("34 = 1", "itself"), ("35 = 1", "comes later"), ("3 = perhaps", "no answer perhaps"), ("9 = 1", "only by seniors")):
            response = self.upload({"code": "34", "part": "Z", "title_en": "x", "kind": "scale", "show": show}, {"code": "35", "part": "Z", "title_en": "y", "kind": "scale"})
            self.assertIn(words, self.problems(response)[0], show)
        response = self.upload({"code": "3", "part": "For everybody", "title_en": "Now a number", "kind": "number"})
        self.assertIn("depends on this one", self.problems(response)[0])

    def test_files_that_are_not_right(self):
        for upload in (SimpleUploadedFile("q.xlsx", b"not a sheet"), SimpleUploadedFile("q.pdf", b"%PDF"), file_of([("x", "Something")], [{"x": 1}]), file_of(question_excel.COLUMNS, [])):
            response = self.client.post(reverse("appraisal:questions_excel"), {"act": "check", "file": upload})
            self.assertTrue(response.context["problem"])
        self.assertTrue(self.client.post(reverse("appraisal:questions_excel"), {"act": "check"}).context["problem"])


class PeopleUploadTests(UploadCase):
    def upload(self, *rows):
        return self.check("people_excel", people_excel.COLUMNS, rows)

    def test_new_and_changed_people_with_bosses_further_down(self):
        response = self.upload(
            {"name": "Ila Example", "personal_email": "Ila@Example.org", "mobile": "98000 00001", "level": "Field staff", "team": "New team", "groups": "Drivers, Night",
             "boss": "jay@example.org", "path": "boss > Asha Example", "field_names": "ila@sync, ila.two", "language": "Marathi"},
            {"name": "Jay Example", "personal_email": "jay@example.org", "level": "Team leader", "boss": "Bharat Example"},
            {"name": "Esha Example", "personal_email": "esha@example.org", "mobile": "9100000005", "level": "Field staff", "team": "Field", "boss": "Jay Example"})
        self.assertEqual(self.problems(response), [""] * 3)
        self.assertEqual([entry["action"] for entry in response.context["plan"]], ["add", "add", "change"])
        self.assertFalse(Team.objects.filter(name="New team").exists())
        self.save("people_excel")
        ila = Person.objects.get(name="Ila Example")
        self.assertEqual((ila.personal_email, ila.mobile, ila.boss.name, ila.language), ("ila@example.org", "919800000001", "Jay Example", "mr"))
        self.assertEqual(ila.group_names(), ["Drivers", "Night"])
        self.assertEqual([step.kind for step in ila.path.steps.all()], [c.ABOVE, c.NAMED])
        self.assertEqual(Person.objects.get(name="Esha Example").boss.name, "Jay Example")
        self.assertEqual(StaffGroup.objects.count(), 2)
        self.assertNotIn("people_rows", "".join(self.client.session.keys()), "the rows are gone from the session")
        self.assertNotIn("ila@example.org", str(list(Event.objects.values_list("detail", flat=True))))

    def test_a_column_that_is_not_in_the_file_changes_nothing(self):
        columns = [column for column in people_excel.COLUMNS if column[0] in ("name", "team")]
        response = self.check("people_excel", columns, [{"name": "Farhan Example", "team": "Office"}])
        self.assertEqual(response.context["plan"][0]["changes"], ["Team: Field, now Office"])
        self.save("people_excel")
        farhan = self.person("farhan")
        self.assertEqual((farhan.team.name, farhan.personal_email, farhan.boss, farhan.path.steps.count()), ("Office", "farhan@example.org", self.people["deepak"], 1))

    def test_what_is_emptied_is_said_without_showing_contact_details(self):
        columns = [column for column in people_excel.COLUMNS if column[0] in ("name", "personal_email", "mobile", "boss")]
        response = self.check("people_excel", columns, [{"name": "Farhan Example", "mobile": "9800000009"}])
        self.assertEqual(response.context["plan"][0]["changes"], ["Personal email: emptied", "Personal mobile: changed", "Reports to: emptied"])

    def test_people_of_the_same_name_are_never_guessed(self):
        Person.objects.create(name="Sunil Example", personal_email="s1@example.org")
        self.assertIn("another personal email", self.problems(self.upload({"name": "Sunil Example", "personal_email": "s2@example.org"}))[0])
        Person.objects.create(name="Sunil Example", personal_email="s2@example.org")
        problems = self.problems(self.upload({"name": "Ila Example", "boss": "Sunil Example"}, {"name": "Sunil Example", "personal_email": "s1@example.org"}))
        self.assertIn("More than one", problems[0])
        self.assertEqual(self.problems(self.upload({"name": "Ila Example", "boss": "s2@example.org"})), [""])

    def test_rows_that_were_checked_and_not_saved_are_dropped(self):
        self.upload({"name": "Ila Example", "personal_email": "ila@example.org"})
        self.get("people")
        self.assertNotIn("ila@example.org", str(dict(self.client.session)))

    def test_wrong_rows(self):
        problems = self.problems(self.upload(
            {"name": "Ila Example", "personal_email": "not an address"}, {"name": "Jay Example", "mobile": "12"}, {"name": "Kim Example", "boss": "Nobody Known"},
            {"name": "Lata Example", "user": "no-such-login"}, {"name": "", "personal_email": "x@example.org"}, {"name": "Mina Example", "path": "level: Kings"},
            {"name": "Om Example", "boss": "Om Example"}, {"name": "Pia Example"}, {"name": "Pia Example"}))
        self.assertTrue(all(problems[:7]), problems)
        self.assertTrue(problems[8], "the same person twice")

    def test_a_circle_is_found(self):
        response = self.upload({"name": "Asha Example", "personal_email": "asha@example.org", "boss": "Esha Example"})
        self.assertIn("circle", self.problems(response)[0])
        self.assertEqual(self.save("people_excel").status_code, 200)
        self.assertIsNone(Person.objects.get(name="Asha Example").boss)

    def test_the_template_never_holds_people(self):
        book = openpyxl.load_workbook(io.BytesIO(self.get("people_template").content))
        words = " ".join(str(cell) for sheet in book for row in sheet.iter_rows(values_only=True) for cell in row if cell)
        for person in self.people.values():
            self.assertNotIn(person.personal_email, words)


class ReportTests(Case):
    def setUp(self):
        super().setUp()
        self.start()
        self.finish("esha")
        self.fill("farhan", q1="2")
        review = self.review("farhan", "deepak")
        answers.save_end(review.pk, False, "", "Keep going", "=HYPERLINK(\"http://x\")")
        self.fill("farhan", "deepak", q1="1", q2="1")
        self.sign_in("boss", c.READS)

    def book(self, view="results_export", *args, **query):
        response = self.get(view, *args, **query)
        self.assertEqual(response.status_code, 200)
        return openpyxl.load_workbook(io.BytesIO(response.content))

    def rows(self, book, name):
        lines = list(book[name].iter_rows(values_only=True))
        return [dict(zip(lines[0], line)) for line in lines[1:]]

    def test_the_summary_says_the_same_as_the_page(self):
        book = self.book()
        self.assertEqual(book.sheetnames, ["About", "Summary", "Marks by question", "Teams", "Seniors", "Year to year", "Still open"])
        rows = {row["Name"]: row for row in self.rows(book, "Summary")}
        self.assertEqual(len(rows), 7)
        # Farhan: 1 + 1 + 4 + 4 + 4 of 20.
        self.assertEqual((rows["Farhan Example"]["Final %"], rows["Esha Example"]["Final %"], rows["Gauri Example"]["Final %"]), (70, 100, None))
        self.assertEqual(rows["Farhan Example"]["Senior 1"], "Deepak Example")
        page = self.get("results")
        self.assertContains(page, "70%")
        team = next(row for row in self.rows(book, "Teams") if row["Team"] == "Field")
        self.assertEqual((team["People"], team["Finished"], team["Middle final %"]), (4, 2, 85))

    def test_every_mark_is_in_the_file(self):
        rows = [row for row in self.rows(self.book(), "Marks by question") if row["Name"] == "Farhan Example" and row["Role"] == "Senior 1"]
        self.assertEqual({row["Question"]: (row["Marks"], row["Out of"]) for row in rows}, {"1": (1, 4), "2": (1, 4), "3": (4, 4), "5": (4, 4), "9": (4, 4)})

    def test_text_that_looks_like_a_formula_stays_text(self):
        book = self.book()
        cells = [cell for sheet in book for row in sheet.iter_rows() for cell in row if isinstance(cell.value, str) and "HYPERLINK" in cell.value]
        self.assertTrue(cells)
        self.assertEqual({cell.data_type for cell in cells}, {"s"})

    def test_no_contact_details_in_any_file(self):
        for book in (self.book(), self.book("result_export", self.form("esha").key)):
            words = " ".join(str(cell) for sheet in book for row in sheet.iter_rows(values_only=True) for cell in row if cell is not None)
            for person in self.people.values():
                self.assertNotIn(person.personal_email, words)
                self.assertNotIn(person.mobile, words)

    def test_filters_on_the_page_and_in_the_file(self):
        everybody = {person.name for person in self.people.values()}
        field = {"Bharat Example", "Deepak Example", "Esha Example", "Farhan Example"}
        for query, wanted in (({}, everybody), ({"team": "Field"}, field), ({"state": c.DONE}, {"Esha Example", "Farhan Example"}), ({"to": "80"}, {"Farhan Example"}),
                              ({"from": "80"}, {"Esha Example"}), ({"q": "esh"}, {"Esha Example"}), ({"level": "Director"}, {"Asha Example"}),
                              ({"checker": self.people["chitra"].pk}, {"Gauri Example"}), ({"year": "1999"}, set()), ({"papers": "back"}, set()),
                              ({"round": "abc", "from": "x", "checker": "1;drop"}, everybody), ({"year": "²"}, everybody)):
            page = self.get("results", **query)
            self.assertEqual({row["form"].name for row in page.context["page"]}, wanted, query)
            self.assertEqual({row["Name"] for row in self.rows(self.book(**query), "Summary")}, wanted, query)

    def test_two_years_side_by_side(self):
        rounds.close("office", self.round.pk)
        from appraisal.models import Form, Review, Round
        old = Round.objects.create(name="Before", year=self.round.year - 1, answers_due=self.round.answers_due, checks_due=self.round.checks_due,
                                   papers_from=self.round.papers_from, papers_until=self.round.papers_until)
        rounds.start("office", old.pk, set())
        now, self.round = self.round, old
        self.finish("farhan")
        self.assertEqual(Form.objects.filter(round=old, state=c.DONE).count(), 1)
        self.assertTrue(Review.objects.filter(form__round=old).exists())
        rows = self.rows(self.book(year=""), "Year to year")
        row = next(row for row in rows if row["Name"] == "Farhan Example")
        self.assertEqual((row["Final %"], row["Final % after"], row["Same questions"]), (100, 70, "Yes"))
        self.assertEqual(len(self.get("results").context["page"].paginator.object_list), 7, "the newest year shows first")
        self.assertEqual(now.year, self.get("results").context["found"]["year"])

    def test_an_export_is_noted(self):
        self.book(team="Field")
        event = Event.objects.get(what="results exported")
        self.assertEqual((event.who, event.detail["people"]), ("boss", 4))
