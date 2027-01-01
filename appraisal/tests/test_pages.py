"""Every page opens for who it is meant for."""

from django.urls import reverse

from appraisal import constants as c
from appraisal.models import Question
from appraisal.tests.support import Case


class PagesTests(Case):
    def opens(self, view, *args, **query):
        response = self.get(view, *args, **query)
        self.assertEqual(response.status_code, 200, view)
        self.assertEqual(response["Cache-Control"], "no-store, private")
        return response

    def test_office_pages_before_a_round_starts(self):
        self.sign_in("office", c.OFFICE_GROUP)
        question = Question.objects.get(code="4")
        for view, args in (("rounds", ()), ("round", (self.round.pk,)), ("round_add", ()), ("round_edit", (self.round.pk,)), ("people", ()), ("person_add", ()),
                           ("person", (self.people["esha"].pk,)), ("people_excel", ()), ("people_template", ()), ("lists", ()), ("parts", ()), ("part_add", ()),
                           ("part", (question.part_id,)), ("question", (question.pk,)), ("question_add", (question.part_id,)), ("questions_excel", ()),
                           ("questions_template", ()), ("results", ())):
            self.opens(view, *args)

    def test_pages_of_a_running_and_a_finished_round(self):
        self.start()
        self.finish("esha")
        self.sign_in("office", c.OFFICE_GROUP)
        key = self.form("esha").key
        for view, args in (("round", (self.round.pk,)), ("office_form", (key,)), ("results", ()), ("results_export", ()), ("result", (key,)),
                           ("result_export", (key,)), ("person", (self.people["esha"].pk,))):
            self.opens(view, *args)
        for act in ("close", "show"):
            self.client.post(reverse("appraisal:round_act", args=[self.round.pk]), {"act": act})
        self.opens("round", self.round.pk)
        self.enter("esha")
        self.assertContains(self.opens("home"), "Example round")
        self.assertContains(self.opens("my_result", key), "100%")
        self.enter("deepak")
        self.assertContains(self.opens("home"), "Deepak Example")

    def test_staff_pages(self):
        self.start()
        self.enter("esha")
        self.opens("home")
        self.opens("form", self.review("esha").key)
        self.fill("esha")
        self.enter("deepak")
        page = self.opens("form", self.review("esha", "deepak").key)
        self.assertContains(page, "Esha Example")
