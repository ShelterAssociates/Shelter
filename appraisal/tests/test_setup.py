"""The command that fills the empty lists on a new server."""

import io

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from appraisal import constants as c
from appraisal.models import Access, Level, Part, Person, Question, Round, StaffGroup, Team
from appraisal.services import questions


class SetupTests(TestCase):
    def run_it(self):
        out = io.StringIO()
        call_command("seed_appraisal_setup", stdout=out)
        return out.getvalue()

    def test_levels_teams_and_questions_and_nobody(self):
        self.run_it()
        self.assertEqual((Level.objects.count(), Team.objects.count(), Question.objects.count()), (4, 2, 25))
        self.assertEqual([model.objects.count() for model in (Person, Round, Access)], [0, 0, 0])
        for question in Question.objects.all():
            self.assertEqual(questions.problems_of(question), [], question.code)
            self.assertTrue(question.title_mr and question.topic_mr, question.code)
        part = Part.objects.get(name="For those who lead a team")
        self.assertEqual([(one.kind, one.group.name) for one in part.audiences.all()], [(c.GROUP, "Leads a team")])

    def test_a_second_time_changes_nothing(self):
        self.run_it()
        Team.objects.filter(name="Field").update(name="Site work")
        Question.objects.get(code="17").delete()
        self.assertIn("nothing is added", self.run_it())
        self.assertEqual((Team.objects.count(), Question.objects.count(), StaffGroup.objects.count()), (2, 24, 1))

    def test_a_list_that_is_filled_stays_and_the_others_are_filled(self):
        Level.objects.create(name="Trustee", rank=1)
        self.run_it()
        self.assertEqual((Level.objects.count(), Team.objects.count(), Question.objects.count()), (1, 2, 25))

    def test_names_changed_on_the_page_stay_when_it_runs_again(self):
        self.run_it()
        user = User.objects.create_user("office")
        Access.objects.create(user=user, level=c.FULL)
        self.client.force_login(user)
        for kind, row, name, rank in (("level", Level.objects.get(name="Field staff"), "Community worker", 4), ("team", Team.objects.get(name="Office"), "Accounts", "")):
            self.client.post(reverse("appraisal:lists"), {"act": "save", "kind": kind, "pk": row.pk, "name": name, "rank": rank})
        self.run_it()
        self.assertEqual([level.name for level in Level.objects.all()], ["Director", "Manager", "Team leader", "Community worker"])
        self.assertEqual([team.name for team in Team.objects.all()], ["Accounts", "Field"])
