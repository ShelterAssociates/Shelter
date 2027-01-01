"""The office's pages for 360 feedback, and that nobody of the office writes on their own form in somebody else's name."""

import io

import openpyxl
from django.core import mail as outbox
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext, override_settings
from django.urls import reverse
from django.utils import timezone

from appraisal import access
from appraisal import constants as c
from appraisal.models import Feedback, Level, Link, Password, Person, Question, Round, Rule
from appraisal.services import feedback, links, mail, passwords, paths, people_excel, rounds
from appraisal.services.answers import Refused
from appraisal.tests.test_feedback import Circle

FILLED = {"language": "en", "is_active": "on"}


class Office(Circle):
    def post(self, view, *args, **body):
        return self.client.post(reverse("appraisal:" + view, args=args), body, follow=True)

    def texts(self, response):
        return " ".join(str(message) for message in response.context["messages"])

    def fields(self, name, **more):
        person = self.person(name)
        found = dict(FILLED, name=person.name, personal_email=person.personal_email, mobile=person.mobile, boss=person.boss_id or "", level=person.level_id or "",
                     team=person.team_id or "", username=person.user.username if person.user else "")
        return dict(found, **more)


class RoundFormTests(Office):
    def setUp(self):
        super().setUp()
        self.sign_in("office", c.FULL)

    def body(self):
        form = self.get("round_edit", self.round.pk).context["form"]
        body = {name: form[name].value() for name in form.fields if form[name].value() not in (None, False)}
        return dict(body, answers_due=str(self.round.answers_due), checks_due=str(self.round.checks_due), papers_from=str(self.round.papers_from),
                    papers_until=str(self.round.papers_until))

    def save(self, body=None, **more):
        response = self.client.post(reverse("appraisal:round_edit", args=[self.round.pk]), dict(body or self.body(), **more))
        self.round.refresh_from_db()
        return response

    def test_everything_can_be_set_before_the_start(self):
        self.assertContains(self.get("round_edit", self.round.pk), "360 feedback")
        self.assertEqual(self.save(feedback_same=3, feedback_least=4, weight_seniors=60, weight_same=10, weight_below=30).status_code, 302)
        self.assertEqual((self.round.feedback_same, self.round.feedback_least, self.round.weight_seniors, self.round.weight_below), (3, 4, 60, 30))

    def test_weights_are_100_together_and_a_group_is_never_under_three(self):
        for wrong, words in (({"weight_seniors": 60}, "must be 100 together. Now they are 110"), ({"feedback_least": 2}, "From 3 to 10"),
                             ({"feedback_least": 11}, "From 3 to 10"), ({"weight_seniors": 101, "weight_same": 0, "weight_below": 0}, "From 0 to 100")):
            self.assertContains(self.save(**wrong), words)
        self.assertEqual((self.round.weight_seniors, self.round.feedback_least), (50, 3))

    def test_after_the_start_neither_the_weights_nor_who_is_asked_change(self):
        self.start()
        self.assertEqual(self.save(feedback_same=1, feedback_least=9, feedback_on="", weight_seniors=40, weight_same=30, weight_below=30).status_code, 302)
        self.assertEqual((self.round.feedback_same, self.round.feedback_least, self.round.feedback_on), (5, 3, True))
        self.assertEqual(self.round.weight_seniors, 50)


class PlanTests(Office):
    def test_the_list_before_the_start_says_what_the_start_does(self):
        self.sign_in("office", c.FULL)
        page = self.get("round", self.round.pk)
        shown = {row["person"].pk: {person.pk for _, people in row["sides"] for person in people} for row in page.context["plan"]}
        given = [forms for _, forms in page.context["given"]]
        self.assertEqual(given, sorted(given, reverse=True))
        self.assertEqual(sum(given), sum(len(people) for people in shown.values()))
        self.start()
        self.assertEqual(sum(given), Feedback.objects.count())
        for row in Feedback.objects.select_related("form"):
            self.assertIn(row.person_id, shown[row.form.person_id])

    def test_few_givers_are_said(self):
        self.sign_in("office", c.FULL)
        page = self.get("round", self.round.pk)
        few = {row["person"].pk: row["few"] for row in page.context["plan"]}
        self.assertIn("stays empty", few[self.people["bharat"].pk])
        self.assertEqual(few[self.people["esha"].pk], "")
        self.assertContains(page, "Fewer than 3 colleagues")

    def test_the_viewer_sees_only_a_number_about_themselves(self):
        self.sign_in("office", c.FULL, person="esha")
        page = self.get("round", self.round.pk)
        mine = next(row for row in page.context["plan"] if row["person"].pk == self.people["esha"].pk)
        self.assertEqual((mine["sides"], len(mine["givers"])), ([], 5))
        others = sum(len(row["givers"]) for row in page.context["plan"]) - 5
        self.assertEqual(sum(forms for _, forms in page.context["given"]), others, "the forms would else tell who is missing in the list")
        self.assertContains(page, "This is you, so no names")

    def test_more_people_need_no_more_queries(self):
        self.sign_in("office", c.FULL)

        def queries():
            with CaptureQueriesContext(connection) as found:
                self.assertEqual(self.get("round", self.round.pk).status_code, 200)
            return len(found)
        queries()
        before = queries()
        esha = self.people["esha"]
        for number in range(30):
            Person.objects.create(name="More {} Example".format(number), boss=esha.boss, level=esha.level, team=esha.team)
        self.assertEqual(queries(), before)

    def test_a_round_without_360_shows_none_of_it(self):
        Round.objects.update(feedback_on=False)
        self.sign_in("office", c.FULL)
        self.assertNotContains(self.get("round", self.round.pk), "360 feedback")
        self.start(feedback_on=False)
        for page in (self.get("round", self.round.pk), self.get("office_form", self.form("esha").key)):
            self.assertNotContains(page, "360 feedback")


class RunningTests(Office):
    def setUp(self):
        super().setUp()
        self.start(feedback_same=2)

    def test_progress_and_the_warning_before_closing(self):
        giver = next(iter(self.asked("esha")))
        self.give(giver, "esha")
        self.sign_in("office", c.FULL)
        page = self.get("round", self.round.pk)
        row = next(row for row in page.context["rows"] if row["form"].person_id == self.people["esha"].pk)
        self.assertEqual((row["feedback"]["sent"], row["feedback"]["asked"]), (1, 2))
        total = Feedback.objects.count()
        self.assertContains(page, "1 of {}".format(total))
        self.assertContains(page, "{} feedbacks of colleagues are not sent yet".format(total - 1))
        self.assertEqual(len(self.get("round", self.round.pk).context["rows"]), 10)

    def test_who_stepped_back_or_checks_by_now_is_not_waited_for(self):
        esha, (first, second) = self.form("esha"), list(self.asked("esha"))
        feedback.decline(esha.feedback.get(person=self.people[first]).pk)
        rounds.set_path("office", esha.pk, [self.person(second)], "Changed")
        self.sign_in("office", c.FULL)
        row = next(row for row in self.get("round", self.round.pk).context["rows"] if row["form"].pk == esha.pk)
        self.assertIsNone(row["feedback"])

    def test_the_office_asks_more_and_takes_off(self):
        self.sign_in("office", c.FULL)
        key = self.form("esha").key
        page = self.get("office_form", key)
        can = {person.pk for person in page.context["can_be_asked"]}
        self.assertNotIn(self.people["deepak"].pk, can, "checks the form")
        self.assertNotIn(self.people["esha"].pk, can)
        self.assertIn(self.people["chitra"].pk, can)
        self.post("form_act", key, act="ask", person=[self.people["chitra"].pk, self.people["asha"].pk])
        self.assertEqual({self.asked("esha")[name] for name in ("chitra", "asha")}, {c.HIGHER})
        page = self.get("office_form", key)
        self.assertContains(page, "asked by: the office")
        row = self.form("esha").feedback.get(person=self.people["chitra"])
        self.post("form_act", key, act="unask", number=row.pk)
        self.assertNotIn("chitra", self.asked("esha"))
        self.assertIn("no longer asked", self.texts(self.post("form_act", key, act="unask", number=row.pk)))
        self.assertIn("already writes", self.texts(self.post("form_act", key, act="ask", person=self.people["deepak"].pk)))
        self.assertIn("Pick somebody", self.texts(self.post("form_act", key, act="ask")))
        self.assertEqual(self.client.post(reverse("appraisal:form_act", args=[key]), {"act": "unask", "number": "x"}).status_code, 404)

    def test_feedback_of_another_form_is_not_taken_off_here(self):
        self.sign_in("office", c.FULL)
        row = self.form("farhan").feedback.first()
        self.post("form_act", self.form("esha").key, act="unask", number=row.pk)
        self.assertTrue(Feedback.objects.filter(pk=row.pk).exists())

    def test_sent_feedback_stays_and_no_time_is_shown(self):
        giver = next(iter(self.asked("esha")))
        row = self.give(giver, "esha", good="Only I know this")
        Feedback.objects.filter(pk=row.pk).update(sent_at=row.sent_at.replace(year=2019), opened_at=row.sent_at.replace(year=2018))
        self.sign_in("office", c.FULL)
        page = self.get("office_form", self.form("esha").key)
        self.assertContains(page, ": sent</div>")
        for text in ("2019", "2018", "Only I know this", row.key):
            self.assertNotContains(page, text)
        self.post("form_act", self.form("esha").key, act="unask", number=row.pk)
        self.assertTrue(Feedback.objects.filter(pk=row.pk).exists())

    def test_the_own_form_names_nobody_and_nothing_can_be_changed(self):
        for superuser in (False, True):
            self.sign_in("office-{}".format(superuser), c.FULL, person="esha", superuser=superuser)
            form = self.form("esha")
            page = self.get("office_form", form.key)
            self.assertEqual((list(page.context["colleagues"]), list(page.context["can_be_asked"])), ([], []))
            self.assertNotContains(page, "360 feedback")
            before = self.asked("esha")
            row = form.feedback.first()
            for body in ({"act": "ask", "person": self.people["chitra"].pk}, {"act": "unask", "number": row.pk}):
                self.assertIn("your own form", self.texts(self.post("form_act", form.key, **body)))
            self.assertEqual(self.asked("esha"), before)
            page = self.get("round", self.round.pk)
            self.assertContains(page, "Not shown for your own form")
            self.assertEqual(page.context["total"]["asked"], Feedback.objects.exclude(form=form).count())
            self.assertContains(page, "(without your own form)")

    def test_an_own_entry_that_is_switched_off_lifts_nothing(self):
        self.sign_in("office", c.FULL, person="esha")
        Person.objects.filter(pk=self.people["esha"].pk).update(is_active=False)
        self.assertEqual(list(self.get("office_form", self.form("esha").key).context["colleagues"]), [])
        before = self.asked("esha")
        self.post("form_act", self.form("esha").key, act="ask", person=self.people["chitra"].pk)
        self.post("person", self.people["deepak"].pk, **self.fields("deepak", personal_email="mine@example.org"))
        self.assertEqual(self.asked("esha"), before)
        self.assertEqual(self.person("deepak").personal_email, "deepak@example.org")


class BreakInTests(Office):
    """Esha is of the office. Deepak and Bharat check her form, the field workers are on her level."""

    def setUp(self):
        super().setUp()
        for name in ("hema", "irfan", "jaya"):
            Person.objects.filter(pk=self.people[name].pk).update(personal_email=name + "@example.org", mobile="919100000099")
        outbox.outbox[:] = []

    def sign(self, **more):
        return self.sign_in("office", c.FULL, person="esha", **more)

    def refused(self, name):
        """Every way to become this person, one after the other, as real requests."""
        person = self.person(name)
        passwords.save(person, "the-word-of-before-5", "other")
        kept, link = Password.objects.get(person=person).hash, links.for_person(self.round, person)
        serial = link.serial
        self.user("second-" + name)
        self.post("person", person.pk, **self.fields(name, personal_email="mine@example.org", mobile="919999999999", username="second-" + name))
        now = self.person(name)
        self.assertEqual((now.personal_email, now.mobile, now.user), (person.personal_email, person.mobile, person.user), name)
        for body in ({"act": "mail_password"}, {"act": "mail_password", "password": "typed-by-me-44"}, {"act": "password", "password": "typed-by-me-44"},
                     {"act": "replace"}, {"act": "mail", "password": "typed-by-me-44"}):
            self.assertIn("could be asked about you", self.texts(self.post("person_act", person.pk, round=self.round.pk, **body)), (name, body))
        self.assertEqual(Password.objects.get(person=person).hash, kept)
        link.refresh_from_db()
        self.assertEqual(link.serial, serial)
        self.assertEqual(outbox.outbox, [])
        page = self.get("person", person.pk)
        self.assertNotContains(page, links.secret_of(link))
        self.assertNotContains(page, reverse("appraisal:whatsapp", args=[person.pk, self.round.pk]))
        self.assertContains(page, "could be asked about you")
        self.assertNotContains(page, "Mail link and new password")
        response = self.get("whatsapp", person.pk, self.round.pk)
        self.assertEqual(response.url, reverse("appraisal:person", args=[person.pk]))

    def test_the_break_in_itself(self):
        """Change the boss's email, have a new password mailed there, mark the own form as the boss."""
        self.start()
        self.sign()
        boss = self.people["deepak"].pk
        self.post("person", boss, **self.fields("deepak", personal_email="mine@example.org"))
        self.post("person_act", boss, act="mail_password", round=self.round.pk)
        self.assertEqual(outbox.outbox, [])
        self.assertIsNone(passwords.kept(self.person("deepak")))
        self.assertEqual(self.person("deepak").personal_email, "deepak@example.org")

    def test_everybody_who_checks_or_could_be_asked(self):
        self.start(feedback_same=1)
        self.sign()
        for name in ("deepak", "bharat", "asha", "farhan", "hema", "irfan", "jaya", "gauri"):
            self.refused(name)

    def test_the_refusal_is_the_same_asked_or_not(self):
        self.start(feedback_same=1)
        self.sign()
        asked = set(self.asked("esha"))
        words = {name: self.texts(self.post("person_act", self.people[name].pk, act="replace", round=self.round.pk)).replace(self.people[name].name, "")
                 for name in ("farhan", "hema", "irfan", "jaya", "gauri")}
        self.assertEqual(len(asked), 1)
        self.assertEqual(len(set(words.values())), 1)
        other = next(name for name in words if name not in asked)
        Feedback.objects.filter(form=self.form("esha")).delete()
        self.assertIn(self.people[other].pk, access.could_write_on(access.Viewer(self.person("esha"))))

    def test_before_a_round_the_path_of_today_and_superusers(self):
        paths.save("person", self.people["esha"], paths.read(["person:{}".format(self.people["chitra"].pk)]))
        self.sign(superuser=True)
        self.post("person", self.people["chitra"].pk, **self.fields("chitra", personal_email="mine@example.org"))
        self.assertEqual(self.person("chitra").personal_email, "chitra@example.org")

    def test_direct_reports_also_when_they_move_while_the_round_runs(self):
        self.start()
        self.sign_in("office", c.FULL, person="deepak")
        self.refused("hema")
        self.post("person", self.people["hema"].pk, **self.fields("hema", boss=self.people["chitra"].pk, level=""))
        self.assertEqual(self.person("hema").boss, self.people["deepak"])
        Person.objects.filter(pk=self.people["hema"].pk).update(boss=self.people["chitra"], level=None)
        self.post("person", self.people["hema"].pk, **self.fields("hema", personal_email="mine@example.org"))
        self.assertEqual(self.person("hema").personal_email, "hema@example.org")

    def test_somebody_of_the_level_who_moves_while_the_round_runs(self):
        self.start()
        self.sign()
        Person.objects.filter(pk=self.people["gauri"].pk).update(level=Level.objects.get(rank=2))
        self.post("person", self.people["gauri"].pk, **self.fields("gauri", personal_email="mine@example.org"))
        self.assertEqual(self.person("gauri").personal_email, "gauri@example.org")

    def test_other_fields_can_be_saved_and_the_link_alone_can_be_mailed(self):
        self.start()
        self.sign()
        self.post("person", self.people["deepak"].pk, **self.fields("deepak", designation="Lead of the field team"))
        self.assertEqual(self.person("deepak").designation, "Lead of the field team")

    def test_nobody_puts_people_near_themselves_or_switches_a_near_one_off(self):
        self.sign_in("office", c.FULL, person="chitra")
        self.post("person", self.people["hema"].pk, **self.fields("hema", boss=self.people["chitra"].pk))
        self.assertEqual(self.person("hema").boss, self.people["deepak"])
        self.post("person", self.people["hema"].pk, **self.fields("hema", level=Level.objects.get(rank=2).pk))
        self.assertEqual(self.person("hema").level.rank, 4)
        self.post("person", self.people["gauri"].pk, **self.fields("gauri", is_active=""))
        self.assertTrue(self.person("gauri").is_active)
        self.post("person_add", name="Made Up", boss=self.people["chitra"].pk, language="en", is_active="on", personal_email="mine@example.org")
        self.assertIn("somebody else of the office has to do that", self.sheet({"name": "Made Up", "boss": "Chitra Example"})[0])
        self.assertFalse(Person.objects.filter(name="Made Up").exists())

    def test_nobody_picks_somebody_of_the_office(self):
        self.start(feedback_same=0)
        self.sign_in("office", c.FULL, person="chitra")
        with self.assertRaises(Refused):
            feedback.pick(self.form("chitra").pk, self.people["hema"])

    def test_a_reminder_does_not_show_who_still_has_something_to_do(self):
        self.start()
        then = timezone.now() - timezone.timedelta(days=2)
        link = self.link("farhan")
        Link.objects.filter(pk=link.pk).update(mailed_at=then)
        with override_settings(DEBUG=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            self.assertEqual(mail.send_to(mail.REMINDER, self.round, self.person("farhan"), "office"), "")
        link.refresh_from_db()
        self.assertEqual(link.mailed_at, then)

    def test_the_own_place_is_changed_by_somebody_else(self):
        """Else the boss could be changed for a moment, and the real boss would no longer be near."""
        self.sign()
        self.post("person", self.people["esha"].pk, **self.fields("esha", boss=self.people["chitra"].pk, level="", team="", designation="Clerk",
                                                                 step="person:{}".format(self.people["gauri"].pk)))
        esha = self.person("esha")
        self.assertEqual((esha.boss, esha.level, esha.team, esha.designation), (self.people["deepak"], self.people["esha"].level, self.people["esha"].team, "Clerk"))
        self.assertFalse(hasattr(esha, "path"))

    def test_somebody_further_away_and_an_office_without_an_entry_work_as_before(self):
        self.start()
        self.sign_in("office", c.FULL)
        self.post("person", self.people["deepak"].pk, **self.fields("deepak", personal_email="new@example.org"))
        self.assertEqual(self.person("deepak").personal_email, "new@example.org")
        self.post("person_act", self.people["deepak"].pk, act="password", password="typed-by-hand-4")
        self.assertIsNotNone(passwords.kept(self.person("deepak")))
        self.assertContains(self.get("person", self.people["deepak"].pk), links.secret_of(self.link("deepak")))
        self.sign()
        self.post("person", self.people["chitra"].pk, **self.fields("chitra", mobile="9800000011"))
        self.assertEqual(self.person("chitra").mobile, "919800000011")

    def test_no_whatsapp_button_on_the_rounds_page(self):
        self.start()
        self.sign()
        page = self.get("round", self.round.pk)
        self.assertNotContains(page, reverse("appraisal:whatsapp", args=[self.people["deepak"].pk, self.round.pk]))
        self.assertContains(page, reverse("appraisal:whatsapp", args=[self.people["chitra"].pk, self.round.pk]))

    def sheet(self, *rows):
        book = openpyxl.Workbook()
        keys = [key for key, _ in people_excel.COLUMNS if any(key in row for row in rows)]
        book.active.append([dict(people_excel.COLUMNS)[key] for key in keys])
        for row in rows:
            book.active.append([row.get(key) for key in keys])
        stream = io.BytesIO()
        book.save(stream)
        response = self.client.post(reverse("appraisal:people_excel"), {"act": "check", "file": SimpleUploadedFile("p.xlsx", stream.getvalue())})
        problems = [entry["problem"] for entry in response.context["plan"]]
        self.client.post(reverse("appraisal:people_excel"), {"act": "save"})
        return problems

    def test_the_upload_refuses_the_same(self):
        self.start()
        self.sign()
        self.user("second")
        for row in ({"name": "Deepak Example", "personal_email": ""}, {"name": "Deepak Example", "mobile": "9800000011"}, {"name": "Farhan Example", "user": "second"}):
            self.assertIn("somebody else of the office", self.sheet(row)[0], row)
        for row in ({"name": "Esha Example", "boss": "Chitra Example"}, {"name": "Esha Example", "path": "Gauri Example"}, {"name": "Esha Example", "user": ""}):
            self.assertIn("on your own entry", self.sheet(row)[0], row)
        deepak, esha = self.person("deepak"), self.person("esha")
        self.assertEqual((deepak.personal_email, self.person("farhan").user, esha.boss, esha.user.username), ("deepak@example.org", None, deepak, "office"))
        self.assertEqual(self.sheet({"name": "Deepak Example", "designation": "Lead", "mobile": deepak.mobile, "personal_email": "Deepak@Example.org", "boss": "Bharat Example"},
                                    {"name": "Esha Example", "designation": "Clerk", "boss": "Deepak Example"}), ["", ""])
        self.assertEqual((self.person("deepak").designation, self.person("esha").designation), ("Lead", "Clerk"))
        self.sign_in("other", c.FULL)
        self.assertEqual(self.sheet({"name": "Deepak Example", "mobile": "9800000011"}), [""])
        self.assertEqual(self.person("deepak").mobile, "919800000011")


class QuestionPageTests(Office):
    def setUp(self):
        super().setUp()
        self.sign_in("office", c.FULL)
        self.questions = {question.code: question for question in Question.objects.all()}

    def tick(self, *codes):
        listed = [question.pk for question in Question.objects.filter(asked__in=(c.BOTH, c.EVERYBODY))]
        return self.post("parts", listed=listed, colleagues=[self.questions[code].pk for code in codes])

    def asked_of_all(self):
        return set(Question.objects.filter(asked=c.EVERYBODY).values_list("code", flat=True))

    def test_many_questions_at_once(self):
        self.assertContains(self.get("parts"), "Which questions are colleagues asked too")
        self.tick("1", "3", "4")
        self.assertEqual(self.asked_of_all(), {"1", "3", "4"})
        self.assertEqual({self.questions[code].asked for code in ("6", "9", "10")}, set(Question.objects.filter(code__in=("6", "9", "10")).values_list("asked", flat=True)))

    def test_a_question_and_its_source_go_together(self):
        before = self.asked_of_all()
        page = self.tick("1", "4")
        self.assertContains(page, "Question 4 shows only after an answer to question 3")
        self.assertEqual(self.asked_of_all(), before)
        ticked = {question.code for _, rows in page.context["circles"] for question, is_on in rows if is_on}
        self.assertEqual(ticked, {"1", "4"}, "what was ticked is still there")

    def test_a_question_that_was_not_on_the_page_stays(self):
        self.post("parts", listed=[self.questions["1"].pk], colleagues=[])
        self.assertEqual(self.asked_of_all(), {"2", "3", "5", "7"})

    def page_of(self, code):
        return self.get("question", self.questions[code].pk)

    def send_back(self, code, **more):
        """Saves the page as it came."""
        page = self.page_of(code)
        form, question = page.context["form"], page.context["question"]
        body = {name: form[name].value() for name in form.fields if form[name].value() not in (None, False)}
        for name, key in (("code", "code"), ("en", "en"), ("mr", "mr"), ("points", "points")):
            body["option_" + name] = [option[key] for option in question.options]
        for name in ("source", "test", "value"):
            body["rule_" + name] = [condition[name] for condition in page.context["conditions"]]
        offered = {one.pk for one in page.context["sources"]}
        self.assertTrue({condition["source"] for condition in page.context["conditions"]} <= offered, "a stored condition is on the page")
        return self.post("question", question.pk, **dict(body, **more))

    def test_a_stored_condition_is_never_lost(self):
        """A question for seniors on another one for seniors, and one on a question that is no longer in use."""
        late = Question.objects.create(part=self.questions["9"].part, code="11", order=9, title_en="Why not?", kind=c.TEXT, asked=c.CHECKERS_ONLY, scored=False)
        self.questions["11"] = late
        Rule.objects.create(question=late, source=self.questions["9"], test="lt", value="3")
        self.send_back("11")
        self.assertEqual([(rule.source.code, rule.test, rule.value) for rule in late.rules.all()], [("9", "lt", "3")])
        Question.objects.filter(code="3").update(is_active=False)
        self.send_back("4")
        self.assertEqual(self.questions["4"].rules.get().source.code, "3")

    def test_a_condition_that_does_not_fit_any_more_is_said_and_kept(self):
        page = self.send_back("4", asked=c.COLLEAGUES)
        self.assertEqual(self.questions["4"].rules.count(), 1)
        self.assertEqual(page.status_code, 200)
        Question.objects.filter(code="3").update(asked=c.BOTH)
        self.assertContains(self.send_back("4", asked=c.EVERYBODY), "Colleagues do not answer question 3")
        self.assertEqual(self.questions["4"].rules.get().source.code, "3")

    def test_the_page_knows_which_questions_fit(self):
        circles = self.page_of("4").context["circles"]
        self.assertEqual(set(circles[c.EVERYBODY]), {c.EVERYBODY})
        self.assertEqual(set(circles[c.COLLEAGUES]), {c.EVERYBODY, c.COLLEAGUES})
        self.assertEqual(set(circles[c.BOTH]), {c.EVERYBODY, c.BOTH, c.PERSON_ONLY})
        self.assertEqual(set(circles[c.CHECKERS_ONLY]), {c.EVERYBODY, c.BOTH, c.PERSON_ONLY, c.CHECKERS_ONLY})
