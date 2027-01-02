"""The office's side of a round where everybody is counted together: the settings, who evaluates whom, Excel, and that
nobody of the office learns or sets who evaluates themselves."""

import io

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from appraisal import constants as c
from appraisal.models import Evaluator, Event, Feedback, Person, Question, Round
from appraisal.services import evaluators, feedback, mail, rounds
from appraisal.services.answers import Refused
from appraisal.tests.test_feedback import Circle

HEADS = ("", "Name ", "Self rating", "Supervisior rating", "Collegue 1 at same level ", "Collegue 2", "Collegue 2")


class Together(Circle):
    def setUp(self):
        super().setUp()
        Round.objects.update(together=True, feedback_least=2)
        self.round.refresh_from_db()

    def row(self, name, supervisor, *colleagues, own=None):
        evaluators.put("office", self.round.pk, self.people[name], self.people[supervisor] if supervisor else None, [self.people[one] for one in colleagues], own)

    def named(self, name):
        """What is stored: the supervisor first, then the colleagues."""
        rows = Evaluator.objects.filter(round=self.round, person=self.people[name]).order_by("order")
        return [(row.giver.name.split()[0].lower(), row.role) for row in rows]

    def post(self, view, *args, **body):
        return self.client.post(reverse("appraisal:" + view, args=args), body, follow=True)

    def texts(self, response):
        return " ".join(str(message) for message in response.context["messages"])

    def office(self, person=None):
        return self.sign_in("office-{}".format(person), c.FULL, person=person)

    def begin(self):
        rounds.start("office", self.round.pk, set())
        self.round.refresh_from_db()


class FormTests(Together):
    def setUp(self):
        super().setUp()
        self.office()

    def save(self, view="round_edit", **more):
        body = {"together": "True", "name": "All together", "year": str(self.round.year), "answers_due": "2026-06-20", "papers_from": "2026-04-01", "papers_until": "2027-03-31",
                "feedback_least": "2", "notice_en": c.NOTICE_EN, "notice_mr": c.NOTICE_MR}
        body.update(more)
        response = self.client.post(reverse("appraisal:" + view, args=[self.round.pk] if view == "round_edit" else []), body)
        self.round.refresh_from_db()
        return response

    def test_what_does_nothing_here_is_not_asked(self):
        self.assertEqual(self.save().status_code, 302)
        self.assertEqual((self.round.feedback_least, self.round.weight_seniors, self.round.levels, self.round.feedback_on, str(self.round.checks_due)), (2, 50, 2, True, "2026-06-20"))
        self.assertNotIn("seniors", self.round.notice_en)
        self.assertEqual(self.save(weight_seniors="7", weight_same="x", levels="99", checks_due="2020-01-01").status_code, 302)
        self.assertEqual((self.round.weight_seniors, self.round.levels), (50, 2))

    def test_a_new_round_of_either_kind(self):
        self.assertEqual(self.save("round_add", name="New one").status_code, 302)
        self.assertTrue(Round.objects.get(name="New one").together)
        page = self.save("round_add", name="Old way", together="False")
        self.assertContains(page, "This field is required")
        self.assertContains(page, "From 3 to 10.")

    def test_limits_differ_and_the_page_says_why(self):
        self.assertContains(self.save(feedback_least="1"), "From 2 to 10.")
        page = self.get("round_edit", self.round.pk)
        self.assertContains(page, "each evaluator can work out the marks the other gave")
        self.assertContains(page, 'value="True" id="id_together_1" checked')
        self.assertContains(page, 'id="id_feedback_least"')
        self.assertContains(page, 'min="2"')

    def test_the_way_back_brings_the_usual_rules_and_text_back(self):
        self.save()
        full = dict(together="False", checks_due="2026-07-01", levels="2", feedback_same="5", feedback_choose="on", feedback_on="on", weight_seniors="50", weight_same="25", weight_below="25",
                    notice_en=self.round.notice_en, notice_mr=self.round.notice_mr)
        self.assertContains(self.save(**full), "From 3 to 10.")
        self.assertEqual(self.save(feedback_least="3", **full).status_code, 302)
        self.assertEqual((self.round.together, self.round.notice_en, self.round.notice_mr), (False, c.NOTICE_EN, c.NOTICE_MR))

    def test_the_way_is_fixed_once_started(self):
        self.row("esha", "deepak", "farhan")
        self.begin()
        self.assertEqual(self.save(together="False", feedback_least="5", answers_due="2026-06-25").status_code, 302)
        self.assertEqual((self.round.together, self.round.feedback_least, str(self.round.answers_due)), (True, 2, "2026-06-25"))


class TableTests(Together):
    def setUp(self):
        super().setUp()
        self.office()

    def add(self, name, supervisor="", *colleagues, view="evaluators_add", args=()):
        ids = {key: person.pk for key, person in self.people.items()}
        body = {"act": "save", "supervisor": ids.get(supervisor, ""), "colleague": [ids.get(one, "") for one in colleagues]}
        return self.post(view, self.round.pk, *args, **(dict(body, person=ids[name]) if view == "evaluators_add" else body))

    def test_add_change_and_take_out(self):
        self.assertContains(self.add("esha", "deepak", "farhan", "", "hema"), "Who evaluates Esha Example is saved")
        self.assertEqual(self.named("esha"), [("deepak", c.HIGHER), ("farhan", c.SAME), ("hema", c.SAME)])
        page = self.get("round", self.round.pk)
        row = page.context["plan"][0]
        self.assertEqual(([one.name for one in row["supervisors"]], [one.name for one in row["colleagues"]]), (["Deepak Example"], ["Farhan Example", "Hema Example"]))
        self.assertContains(page, reverse("appraisal:evaluators_edit", args=[self.round.pk, self.people["esha"].pk]))
        pk = self.people["esha"].pk
        self.assertContains(self.get("evaluators_edit", self.round.pk, pk), " selected>", 3)
        self.add("esha", "", "gauri", view="evaluators_edit", args=[pk])
        self.assertEqual(self.named("esha"), [("gauri", c.SAME)])
        self.assertContains(self.add("esha", "deepak"), "already in the table")
        self.assertContains(self.post("evaluators_edit", self.round.pk, pk, act="remove"), "taken out")
        self.assertEqual(self.named("esha"), [])
        self.assertIn("not in this table", self.post("evaluators_edit", self.round.pk, pk, act="remove").context["problem"])

    def test_refusals_in_plain_words(self):
        for body, words in ((("esha", "esha"), "cannot be supervisor or colleague too"), (("esha", "deepak", "esha"), "cannot be supervisor"), (("esha", "deepak", "deepak"), "is there twice"),
                            (("esha", "", "farhan", "farhan"), "is there twice"), (("esha",), "Name at least one person")):
            self.assertContains(self.add(*body), words)
        Person.objects.filter(pk=self.people["farhan"].pk).update(is_active=False)
        self.assertContains(self.add("esha", "deepak", "farhan"), "does not work here now")
        self.assertContains(self.post("evaluators_add", self.round.pk, act="save"), "Pick who is evaluated")
        self.assertFalse(Evaluator.objects.exists())

    def test_at_most_so_many(self):
        more = [Person.objects.create(name="More {}".format(number)) for number in range(c.MOST_EVALUATORS + 1)]
        with self.assertRaises(Refused):
            evaluators.put("office", self.round.pk, self.people["esha"], None, more)
        evaluators.put("office", self.round.pk, self.people["esha"], None, more[1:])

    def test_only_while_the_round_is_prepared(self):
        self.row("esha", "deepak", "farhan")
        self.begin()
        pk = self.people["esha"].pk
        for response in (self.get("evaluators_template", self.round.pk), self.get("evaluators_excel", self.round.pk), self.get("evaluators_edit", self.round.pk, pk)):
            self.assertEqual(response.url, reverse("appraisal:round", args=[self.round.pk]))
        self.add("esha", "", "gauri", view="evaluators_edit", args=[pk])
        self.assertEqual(self.named("esha"), [("deepak", c.HIGHER), ("farhan", c.SAME)])

    def test_a_round_checked_step_by_step_has_no_table(self):
        Round.objects.update(together=False)
        self.assertIn("step by step", self.texts(self.post("evaluators_add", self.round.pk)))
        self.assertNotContains(self.get("round", self.round.pk), reverse("appraisal:evaluators_add", args=[self.round.pk]))

    def test_the_history_names_no_evaluator_and_the_round_can_be_removed(self):
        self.add("esha", "deepak", "farhan")
        self.get("evaluators_template", self.round.pk)
        for event in Event.objects.all():
            self.assertNotIn("Deepak", str(event.detail) + event.what)
            self.assertNotIn("Farhan", str(event.detail) + event.what)
        self.post("round_act", self.round.pk, act="delete")
        self.assertFalse(Round.objects.exists())


class ExcelTests(Together):
    def setUp(self):
        super().setUp()
        self.office()

    def file(self, *lines, name="t.xlsx"):
        book = openpyxl.Workbook()
        for line in lines:
            book.active.append(list(line))
        for line in book.active.iter_rows():
            for cell in line:
                if cell.data_type == "f" and str(cell.value).startswith("=cmd"):
                    cell.data_type = "s"
        stream = io.BytesIO()
        book.save(stream)
        return SimpleUploadedFile(name, stream.getvalue())

    def check(self, *lines, heads=HEADS):
        return self.client.post(reverse("appraisal:evaluators_excel", args=[self.round.pk]), {"act": "check", "file": self.file(heads, *lines)})

    def save(self, **picks):
        return self.post("evaluators_excel", self.round.pk, act="save", **{"pick:" + key.replace("_", " "): value for key, value in picks.items()})

    def problems(self, page):
        return [entry["problem"] for entry in page.context["plan"]]

    def test_the_owners_headings_odd_spaces_and_any_number_of_colleagues(self):
        page = self.check((1, " esha  EXAMPLE", "Esha Example ", "Deepak Example", "Farhan Example ", "Hema Example", "Irfan Example"),
                          (2, "Farhan Example", None, "Deepak Example", "Esha Example", "-", None), (None,) * 7)
        self.assertEqual(self.problems(page), ["", ""])
        self.assertFalse(Evaluator.objects.exists(), "the check saves nothing")
        self.assertContains(self.save(), "2 rows are set")
        self.assertEqual(self.named("esha"), [("deepak", c.HIGHER), ("farhan", c.SAME), ("hema", c.SAME), ("irfan", c.SAME)])
        self.assertEqual(self.named("farhan"), [("deepak", c.HIGHER), ("esha", c.SAME)])

    def test_more_columns_an_empty_line_first_and_a_name_without_a_heading(self):
        heads = ("Name", "Supervisor rating", "Colleague 1", "Colleague 2", "Colleague 3", "Colleague 4", None, "Remarks")
        file = self.file((None,), heads, ("Esha Example", "", "Farhan Example", "Hema Example", "Irfan Example", "Jaya Example", "Gauri Example", "on leave"))
        page = self.client.post(reverse("appraisal:evaluators_excel", args=[self.round.pk]), {"act": "check", "file": file})
        self.assertEqual(page.context["unread"], ["Remarks"])
        self.save()
        self.assertEqual([name for name, _ in self.named("esha")], ["farhan", "hema", "irfan", "jaya", "gauri"])

    def test_only_the_people_in_the_file_change(self):
        self.row("esha", "deepak", "farhan")
        self.row("gauri", "chitra", "farhan")
        page = self.check((1, "Gauri Example", "", "Chitra Example", "Hema Example"))
        self.assertContains(page, "Is changed. Before: Chitra Example, Farhan Example")
        self.save()
        self.assertEqual(self.named("gauri"), [("chitra", c.HIGHER), ("hema", c.SAME)])
        self.assertEqual(self.named("esha"), [("deepak", c.HIGHER), ("farhan", c.SAME)])
        self.assertContains(self.check((1, "Gauri Example", "", "Chitra Example", "Hema Example")), "Stays as it is")

    def test_rows_that_cannot_be_used(self):
        Person.objects.filter(pk=self.people["jaya"].pk).update(is_active=False)
        page = self.check((1, "Esha Example", "Farhan Example", "Deepak Example"), (2, "Farhan Example", "", "Farhan Example"), (3, "Gauri Example", "", "Chitra Example", "Hema Example", "Hema Example"),
                          (4, "Hema Example", "", "", "Jaya Example"), (5, "Gauri Example", "", "Chitra Example"), (6, "", "", "Chitra Example"), (7, "Irfan Example"),
                          (8, "Chitra Example", "", "Asha Example, Bharat Example"), (9, "Bharat Example", "", "#REF!"), (10, "Asha Example", "", "=cmd'C calc'!A0"))
        for problem, words in zip(self.problems(page), ("Self rating must be", "cannot be supervisor", "there twice", "does not work here", "same person as row", "name is missing",
                                                        "Name at least one", "one name in each cell", "is not a name", "is not a name")):
            self.assertIn(words, problem)
        self.assertContains(self.save(), "have something to put right")
        self.assertFalse(Evaluator.objects.exists())
        self.assertFalse(Person.objects.filter(name__startswith="=").exists())

    def test_an_unknown_name_is_added_only_with_a_tick_and_a_typo_is_offered_the_right_person(self):
        page = self.check((1, "Esha Example", "", "Depak Example", "Farhan", "Zubin Newman"))
        names = {name["typed"]: name for name in page.context["names"]}
        self.assertEqual(set(names), {"Depak Example", "Farhan", "Zubin Newman"})
        self.assertEqual(names["Depak Example"]["offers"][0], self.people["deepak"])
        self.assertEqual(names["Farhan"]["offers"][0], self.people["farhan"])
        self.assertEqual(names["Zubin Newman"]["offers"], [])
        before = Person.objects.count()
        picks = {"depak_example": str(self.people["deepak"].pk), "farhan": str(self.people["farhan"].pk)}
        self.assertContains(self.save(**picks), "Say who is meant by each name")
        self.assertEqual((Person.objects.count(), Evaluator.objects.count()), (before, 0))
        self.assertContains(self.save(zubin_newman="new", **picks), "1 row is set, 1 name added")
        self.assertEqual(self.named("esha"), [("deepak", c.HIGHER), ("farhan", c.SAME), ("zubin", c.SAME)])
        self.assertEqual(Person.objects.count(), before + 1)
        self.assertEqual(Person.objects.get(name="Zubin Newman").personal_email, "")

    def test_the_same_new_name_twice_is_one_person(self):
        self.check((1, "Zubin  Newman", "zubin newman", "Deepak Example", "Farhan Example"), (2, "Esha Example", "", "Deepak Example", "ZUBIN NEWMAN"))
        self.save(zubin_newman="new")
        self.assertEqual(Evaluator.objects.filter(giver__name__iexact="Zubin Newman").count(), 1)
        self.assertEqual(Person.objects.filter(name__iexact="Zubin Newman").count(), 1)

    def test_a_pick_that_was_not_offered_counts_as_none(self):
        self.check((1, "Esha Example", "", "", "Zubin Newman"))
        for value in (str(self.people["gauri"].pk), "x", "9" * 40):
            self.assertContains(self.save(zubin_newman=value), "Say who is meant")
        self.assertFalse(Evaluator.objects.exists())

    def test_a_name_picked_twice_is_still_refused(self):
        self.check((1, "Esha Example", "", "Deepak Example", "Depak Example"))
        self.assertContains(self.save(depak_example=str(self.people["deepak"].pk)), "is there twice")
        self.assertFalse(Evaluator.objects.exists())

    def test_two_people_of_one_name_are_told_apart_on_the_page(self):
        other = Person.objects.create(name="farhan example", team=self.people["gauri"].team)
        page = self.check((1, "Esha Example", "", "Deepak Example", "Farhan Example"))
        self.assertEqual({one.pk for one in page.context["names"][0]["offers"]}, {other.pk, self.people["farhan"].pk})
        self.assertNotContains(page, 'value="new"')
        self.save(farhan_example=str(other.pk))
        self.assertTrue(Evaluator.objects.filter(giver=other).exists())

    def test_files_that_are_no_table(self):
        page = reverse("appraisal:evaluators_excel", args=[self.round.pk])
        many = [[number, "Unknown {:03d} Qwertz{}".format(number, number)] + ["", "Xyz{} Abc{}".format(number * 7, number)] for number in range(70)]
        for file, words in ((SimpleUploadedFile("t.xlsx", b"nonsense"), "not a real .xlsx"), (SimpleUploadedFile("t.csv", b"a,b"), "Only .xls and .xlsx"), (self.file(("Name", "Team"), ("Esha", "x")), "needs the headings"),
                            (self.file(HEADS), "no rows"), (self.file(), "needs the headings"), (self.file(HEADS, *([number, "Esha Example", "", "Deepak Example"] for number in range(1001))), "At most 1000"),
                            (self.file(HEADS, *many), "More than 60 names"), (self.file(HEADS, (1, "x" * 30000, "", "Deepak Example")), "at most 120 letters")):
            self.assertContains(self.client.post(page, {"act": "check", "file": file}), words)
        self.get("rounds")
        self.assertContains(self.client.post(page, {"act": "save"}), "Pick the file first")
        self.assertContains(self.client.post(page, {"act": "check"}), "Pick the file first")

    def test_the_rows_of_a_check_go_with_another_page_or_round(self):
        self.check((1, "Esha Example", "", "Deepak Example"))
        self.get("rounds")
        self.assertNotIn("appraisal_evaluator_rows", self.client.session)
        self.check((1, "Esha Example", "", "Deepak Example"))
        other = Round.objects.create(name="Other", year=self.round.year, answers_due=self.round.answers_due, checks_due=self.round.checks_due, papers_from=self.round.papers_from,
                                     papers_until=self.round.papers_until, together=True)
        self.post("evaluators_excel", other.pk, act="save")
        self.assertFalse(Evaluator.objects.exists())

    def test_the_template_holds_the_table_and_comes_back_as_it_is(self):
        self.row("esha", "deepak", "farhan", "hema", "irfan", "jaya")
        self.row("farhan", "", "esha")
        Person.objects.filter(pk=self.people["jaya"].pk).update(name="=1+1")
        content = self.get("evaluators_template", self.round.pk).content
        sheet = openpyxl.load_workbook(io.BytesIO(content))[evaluators.SHEET]
        lines = [[cell.value for cell in line] for line in sheet.iter_rows()]
        self.assertEqual(lines[0], ["Name", "Self rating", "Supervisor rating", "Colleague 1", "Colleague 2", "Colleague 3", "Colleague 4"])
        self.assertEqual(lines[2][:4], ["Farhan Example", "Farhan Example", None, "Esha Example"])
        self.assertEqual(sheet["G2"].data_type, "s")
        Person.objects.filter(pk=self.people["jaya"].pk).update(name="Jaya Example")
        content = self.get("evaluators_template", self.round.pk).content
        page = self.client.post(reverse("appraisal:evaluators_excel", args=[self.round.pk]), {"act": "check", "file": SimpleUploadedFile("t.xlsx", content)})
        self.assertEqual([entry["action"] for entry in page.context["plan"]], ["same", "same"])


class PlanAndRunTests(Together):
    def setUp(self):
        super().setUp()
        self.row("esha", "deepak", "farhan", "hema")
        self.row("farhan", "deepak")
        self.office()

    def test_the_plan_speaks_of_evaluators_only(self):
        page = self.get("round", self.round.pk)
        self.assertEqual(len(page.context["plan"]), 2)
        self.assertEqual(page.context["few"], 1)
        self.assertContains(page, "Fewer than 2 evaluators")
        for words in ("Checked by", "eniors", "360 ", "same level", "Weight of"):
            self.assertNotContains(page, words)

    def test_evaluators_without_an_email_are_said(self):
        self.assertEqual(self.get("round", self.round.pk).context["no_mail"], [self.people["hema"]])

    def test_an_empty_table_cannot_start(self):
        Evaluator.objects.all().delete()
        self.assertContains(self.get("round", self.round.pk), "Nobody is in the table yet")
        self.assertIn("Nobody is in this evaluation", self.texts(self.post("round_act", self.round.pk, act="start")))

    def test_start_progress_and_close(self):
        self.assertIn("Started for 2 people", self.texts(self.post("round_act", self.round.pk, act="start")))
        self.round.refresh_from_db()
        self.give("farhan", "esha")
        self.fill("esha")
        page = self.get("round", self.round.pk)
        self.assertContains(page, "1 of 3 sent")
        self.assertContains(page, "<dd>1 of 2</dd>")
        self.assertContains(page, "3 answers about others are not sent yet and will not count. 2 people have answers from fewer than 2 people")
        for words in ("Checking path", "Being checked", "eniors", "360 "):
            self.assertNotContains(page, words)
        self.assertIn("closed", self.texts(self.post("round_act", self.round.pk, act="close")))
        self.assertContains(self.get("round", self.round.pk), "Show everybody their report?")

    def test_everybody_who_evaluates_gets_a_link(self):
        self.begin()
        names = {row["person"].name.split()[0] for row in self.get("round", self.round.pk).context["links"]}
        self.assertEqual(names, {"Esha", "Farhan", "Deepak", "Hema"})

    def test_one_form_has_no_path_and_asks_with_a_role(self):
        self.begin()
        key = self.form("esha").key
        page = self.get("office_form", key)
        for words in ("Change who checks", "asked by", "360 ", "senior"):
            self.assertNotContains(page, words)
        self.assertContains(page, '<span class="ao-soft">supervisor</span>')
        self.post("form_act", key, act="ask", person=self.people["asha"].pk, role=c.HIGHER)
        self.post("form_act", key, act="ask", person=self.people["gauri"].pk, role=c.SAME)
        self.assertEqual({name: self.asked("esha")[name] for name in ("asha", "gauri")}, {"asha": c.HIGHER, "gauri": c.SAME})
        self.assertIn("Say whether", self.texts(self.post("form_act", key, act="ask", person=self.people["jaya"].pk)))
        self.assertIn("step by step", self.texts(self.post("form_act", key, act="path", step="person:{}".format(self.people["asha"].pk), reason="x")))

    def test_old_rounds_ask_without_a_role(self):
        Round.objects.update(together=False, feedback_least=3, feedback_same=0)
        self.begin()
        self.post("form_act", self.form("esha").key, act="ask", person=self.people["gauri"].pk, role=c.HIGHER)
        self.assertEqual(self.asked("esha")["gauri"], c.SAME)


class MarathiTests(Together):
    def setUp(self):
        super().setUp()
        self.row("esha", "deepak", "farhan")
        self.office()

    def test_questions_without_marathi_stop_the_start_of_these_rounds_only(self):
        self.assertFalse(evaluators.untranslated())
        Question.objects.filter(code="1").update(title_mr=" ")
        two = Question.objects.get(code="2")
        two.options[1]["mr"] = ""
        two.text_en = "More words"
        two.save()
        found = {point["question"].code: point["text"] for point in evaluators.untranslated()}
        self.assertEqual(found, {"1": "has no Marathi text", "2": "has no Marathi explanation and no Marathi words for the answers Sometimes"})
        page = self.get("round", self.round.pk)
        self.assertTrue(page.context["stops"])
        self.assertContains(page, reverse("appraisal:question", args=[two.pk]))
        self.assertIn("no Marathi words", self.texts(self.post("round_act", self.round.pk, act="start", settled="1")))
        Question.objects.update(is_active=False)
        self.assertEqual(evaluators.untranslated(), [])
        Question.objects.update(is_active=True)
        Round.objects.update(together=False, feedback_least=3)
        self.assertFalse(self.get("round", self.round.pk).context["stops"])
        self.begin()

    def test_a_topic_without_marathi_is_said_and_stops_nothing(self):
        page = self.get("round", self.round.pk)
        self.assertEqual(page.context["topics"], ["Ahead", "Leading", "Learning", "Team", "Together", "Work"])
        self.assertContains(page, "have no Marathi words and show in English")
        self.assertNotContains(page, 'name="settled"')
        self.assertFalse(page.context["stops"])


class OwnRowTests(Together):
    """Esha is of the office and is evaluated too. Gauri and Chitra evaluate nobody else, so their names would give them away."""

    def setUp(self):
        super().setUp()
        self.row("esha", "chitra", "gauri", "farhan", "hema")
        self.row("farhan", "deepak", "hema")
        self.office("esha")
        self.before = self.named("esha")

    def hides(self, page, *names):
        for name in names or ("Gauri", "Chitra"):
            self.assertNotContains(page, name + " Example")

    def test_pages_and_template_before_the_start(self):
        page = self.get("round", self.round.pk)
        self.hides(page)
        self.assertContains(page, "This is you")
        self.assertNotContains(page, reverse("appraisal:evaluators_edit", args=[self.round.pk, self.people["esha"].pk]))
        mine = next(row for row in page.context["plan"] if row["is_mine"])
        self.assertEqual((mine["givers"], mine["sides"], mine["few"]), ([], [], ""))
        self.assertEqual({person.name.split()[0]: forms for person, forms in page.context["given"]}, {"Deepak": 1, "Hema": 1})
        sheet = openpyxl.load_workbook(io.BytesIO(self.get("evaluators_template", self.round.pk).content))[evaluators.SHEET]
        text = str([[cell.value for cell in line] for line in sheet.iter_rows()])
        self.assertNotIn("Esha", text)
        self.assertNotIn("Gauri", text)
        self.assertNotIn("Colleague 4", text)

    def test_few_evaluators_of_the_own_row_are_not_said(self):
        Evaluator.objects.filter(person=self.people["esha"]).exclude(giver=self.people["gauri"]).delete()
        self.assertEqual(self.get("round", self.round.pk).context["few"], 0)

    def test_no_way_to_change_it(self):
        pk = self.people["esha"].pk
        hema = self.people["hema"].pk
        for superuser in (False, True):
            self.sign_in("super-{}".format(superuser), c.FULL, superuser=superuser)
            self.client.logout()
            self.office("esha")
            self.assertEqual(self.get("evaluators_edit", self.round.pk, pk).status_code, 302)
            for view, args, body in (("evaluators_edit", (pk,), {"act": "save", "colleague": hema}), ("evaluators_edit", (pk,), {"act": "remove"}),
                                     ("evaluators_add", (), {"act": "save", "person": pk, "colleague": hema}), ("evaluators_add", (), {"act": "remove", "person": pk})):
                page = self.post(view, self.round.pk, *args, **body)
                self.assertContains(page, "Somebody else of the office")
                self.hides(page) if view == "evaluators_edit" else None
            self.assertEqual(self.named("esha"), self.before)
        self.assertNotIn(self.people["esha"], self.get("evaluators_add", self.round.pk).context["can_be_added"])
        Person.objects.filter(pk=pk).update(is_active=False)
        self.post("evaluators_edit", self.round.pk, pk, act="remove")
        self.assertEqual(self.named("esha"), self.before, "also when the own entry is switched off")

    def test_an_upload_leaves_the_own_row_out_and_says_nothing_of_it(self):
        book = openpyxl.Workbook()
        for line in (("Name", "Supervisor rating", "Colleague 1"), ("Eshaa Example", "Deepak Example", "Hema Example"), ("Hema Example", "Deepak Example", "Farhan Example")):
            book.active.append(line)
        stream = io.BytesIO()
        book.save(stream)
        address = reverse("appraisal:evaluators_excel", args=[self.round.pk])
        self.client.post(address, {"act": "check", "file": SimpleUploadedFile("t.xlsx", stream.getvalue())})
        self.assertContains(self.client.post(address, {"act": "save", "pick:eshaa example": str(self.people["esha"].pk)}, follow=True), "1 row is set")
        self.assertEqual(self.named("esha"), self.before)
        self.assertEqual(self.named("hema"), [("deepak", c.HIGHER), ("farhan", c.SAME)])
        book.active["A2"] = "Esha Example"
        book.active.delete_rows(3)
        stream = io.BytesIO()
        book.save(stream)
        page = self.client.post(address, {"act": "check", "file": SimpleUploadedFile("t.xlsx", stream.getvalue())})
        self.assertContains(page, "Your own row is left out")
        self.hides(page)
        self.assertNotContains(page, 'value="save"')

    def test_whoever_is_evaluated_cannot_run_the_round(self):
        page = self.get("round", self.round.pk)
        self.assertTrue(page.context["mine"])
        self.assertIn("somebody else of the office", self.texts(self.post("round_act", self.round.pk, act="start")))
        self.round.refresh_from_db()
        self.assertIsNone(self.round.started_at)
        self.begin()
        for view, arg in (("round", self.round.pk), ("round_edit", self.round.pk), ("office_form", self.form("farhan").key)):
            self.assertRedirects(self.get(view, arg), reverse("appraisal:rounds"))
        for body in ({"act": "mail", "kind": mail.LINK}, {"act": "mail", "kind": mail.REMINDER}, {"act": "close"}, {"act": "add", "person": self.people["jaya"].pk}):
            page = self.post("round_act", self.round.pk, **body)
            self.assertIn("somebody else of the office", self.texts(page))
            self.hides(page)
        self.post("form_act", self.form("farhan").key, act="out", reason="No")
        self.post("form_act", self.form("esha").key, act="ask", person=self.people["jaya"].pk, role=c.SAME)
        self.assertNotIn("jaya", self.asked("esha"))
        self.assertNotEqual(self.form("farhan").state, c.OUT)
        self.round.refresh_from_db()
        self.assertIsNone(self.round.closed_at)
        rounds.close("office", self.round.pk)
        self.assertRedirects(self.get("round", self.round.pk), reverse("appraisal:rounds"))

    def test_a_colleague_of_the_office_sees_and_sets_it(self):
        self.office()
        self.assertContains(self.get("round", self.round.pk), "Gauri Example")
        self.post("evaluators_edit", self.round.pk, self.people["esha"].pk, act="save", supervisor=self.people["deepak"].pk, colleague=[self.people["hema"].pk])
        self.assertEqual(self.named("esha"), [("deepak", c.HIGHER), ("hema", c.SAME)])
        self.begin()
        self.assertEqual(Feedback.objects.filter(form=self.form("esha")).count(), 2)
        self.assertEqual(feedback.in_round(self.round).count(), 10)
