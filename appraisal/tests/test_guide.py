"""The steps of a round as the office reads them, and the page How to use."""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from appraisal import constants as c
from appraisal.models import Link, Person, Question
from appraisal.office_rounds import way_of
from appraisal.tests.support import Case
from appraisal.words import guide_of


class WayTests(Case):
    def setUp(self):
        super().setUp()
        self.start()

    def now(self):
        self.round.refresh_from_db()
        way = way_of(self.round)
        return next((name for name, state in way["steps"] if state == "now"), ""), way["next"]

    def test_each_step_follows_from_the_round_itself(self):
        now = timezone.now()
        type(self.round).objects.filter(pk=self.round.pk).update(started_at=None, closed_at=None, results_at=None)
        self.assertEqual(self.now()[0], "Prepare and start")
        later = timezone.localdate() + timedelta(days=5)
        type(self.round).objects.filter(pk=self.round.pk).update(started_at=now, answers_due=later, checks_due=later)
        self.assertEqual(self.now()[0], "Mail the links")
        link = Link.objects.create(round=self.round, person=self.people["esha"], opened_at=now)
        self.assertEqual(self.now()[0], "People answer")
        before = timezone.localdate() - timedelta(days=1)
        type(self.round).objects.filter(pk=self.round.pk).update(answers_due=before, checks_due=before)
        self.assertEqual(self.now()[0], "Close the evaluation")
        type(self.round).objects.filter(pk=self.round.pk).update(closed_at=now)
        self.assertEqual(self.now()[0], "Show the results")
        type(self.round).objects.filter(pk=self.round.pk).update(results_at=now)
        self.assertIn("Mail them", self.now()[1])
        link.result_mailed_at = now
        link.save()
        self.assertEqual(self.now(), ("", "This evaluation is finished."))

    def test_the_guide_shows_the_newest_round_and_the_steps_for_staff(self):
        self.sign_in("office", c.FULL)
        page = self.get("guide")
        self.assertContains(page, guide_of(c.MARATHI)[0])
        self.assertContains(page, str(self.round.name))

    def test_staff_read_how_it_works_in_their_language(self):
        self.enter("esha")
        page = self.get("home")
        self.assertContains(page, guide_of(page.context["language"])[2])

    def test_save_and_open_the_next_question(self):
        self.sign_in("office", c.FULL)
        first, second = Question.objects.order_by("part__order", "part_id", "order", "id")[:2]
        page = self.get("question", first.pk)
        self.assertEqual(page.context["next"], second)
        self.assertContains(page, "Save and open {}".format(second.code))
        body = {name: "" if value is None else value for name, value in page.context["form"].initial.items() if value is not False}
        body.update(title_mr="बदललेला प्रश्न", then=second.pk, **{"option_" + name: [str(option.get(name, "")) for option in first.options] for name in ("code", "en", "mr", "hi", "points")})
        response = self.client.post(reverse("appraisal:question", args=[first.pk]), body)
        self.assertRedirects(response, reverse("appraisal:question", args=[second.pk]))
        first.refresh_from_db()
        self.assertEqual(first.title_mr, "बदललेला प्रश्न")

    def test_the_people_list_says_what_is_missing(self):
        Person.objects.filter(pk=self.people["esha"].pk).update(personal_email="", level=None)
        self.sign_in("office", c.FULL)
        rows = {row["person"].name: row for row in self.get("people").context["rows"]}
        self.assertEqual(rows["Esha Example"]["missing"], ["email", "level"])
        self.assertEqual(rows["Esha Example"]["boss"].name, "Deepak Example")
        self.assertContains(self.get("person", self.people["esha"].pk), 'aria-current="page">Esha Example')
