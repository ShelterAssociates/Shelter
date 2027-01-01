"""The free checking path, and everything the office can change while a round runs."""

from django.urls import reverse

from appraisal import constants as c
from appraisal.models import Event, Form, Level, PathStep, Person, Question, Review, Round, StaffGroup, Team
from appraisal.services import answers, people, paths, rounds
from appraisal.tests.support import Case


class PathTests(Case):
    def checkers(self, name):
        row = next(row for row in rounds.plan(self.round) if row["person"].pk == self.people[name].pk)
        return [person.name.split()[0].lower() for person in row["checkers"]], row["source"], row["hints"]

    def path(self, kind, owner, *steps):
        paths.save(kind, owner, paths.read(["{}:{}".format(*step) for step in steps]))

    def test_the_usual_way_up(self):
        self.assertEqual(self.checkers("esha")[:2], (["deepak", "bharat"], "usual way"))
        self.round.levels = 3
        self.assertEqual(self.checkers("esha")[0], ["deepak", "bharat", "asha"])
        self.assertEqual(self.checkers("asha")[0], [])
        self.assertIn("nobody checks, so no marks", self.checkers("asha")[2])

    def test_one_step_can_be_final_and_levels_can_be_left_out(self):
        self.assertEqual(self.checkers("farhan")[:2], (["deepak"], "own path"))
        self.path("person", self.people["esha"], ("above", 2))
        self.assertEqual(self.checkers("esha")[0], ["bharat"])
        self.path("person", self.people["esha"], ("above", 1), ("above", 3), ("person", self.people["chitra"].pk))
        self.assertEqual(self.checkers("esha")[0], ["deepak", "asha", "chitra"])
        self.path("person", self.people["esha"], ("level", Level.objects.get(rank=2).pk))
        self.assertEqual(self.checkers("esha")[0], ["bharat"])

    def test_the_nearest_path_counts(self):
        esha, group = self.people["esha"], StaffGroup.objects.create(name="Drivers")
        self.path("level", Level.objects.get(rank=4), ("above", 1))
        self.assertEqual(self.checkers("esha")[0], ["deepak"])
        self.path("team", Team.objects.get(name="Field"), ("above", 2))
        self.assertEqual(self.checkers("esha")[0], ["bharat"])
        people.save("office", self.person("esha"), [group], [])
        self.path("group", group, ("person", self.people["gauri"].pk))
        self.assertEqual(self.checkers("esha")[:2], (["gauri"], "path of group Drivers"))
        self.path("person", esha, ("person", self.people["asha"].pk))
        self.assertEqual(self.checkers("esha")[0], ["asha"])
        self.path("person", esha)
        self.assertEqual(self.checkers("esha")[0], ["gauri"])

    def test_steps_without_anybody_and_people_who_left(self):
        self.path("team", Team.objects.get(name="Field"), ("above", 1), ("above", 5), ("person", self.people["esha"].pk), ("person", self.people["deepak"].pk))
        checkers, _, hints = self.checkers("esha")
        self.assertEqual(checkers, ["deepak"])
        self.assertEqual(len(hints), 3)
        Person.objects.filter(pk=self.people["deepak"].pk).update(is_active=False)
        self.path("team", Team.objects.get(name="Field"))
        self.assertEqual(self.checkers("esha")[0], ["bharat", "asha"], "somebody who left is passed over")

    def test_nonsense_is_refused(self):
        for values in (["above:0"], ["boss"], ["level:99999"], ["person:x"], ["above:1", "above:1"], ["person:{}".format(one.pk) for one in self.people.values()] + ["above:1", "above:2"]):
            with self.assertRaises(ValueError, msg=values):
                paths.read(values)

    def test_no_circles(self):
        from django.core.exceptions import ValidationError
        asha = self.person("asha")
        asha.boss = self.person("esha")
        with self.assertRaises(ValidationError):
            people.save("office", asha, [], [])


class RunningTests(Case):
    def setUp(self):
        super().setUp()
        self.start()

    def refused(self, words, work, *args, **more):
        with self.assertRaises(answers.Refused) as caught:
            work(*args, **more)
        self.assertIn(words, str(caught.exception))

    def steps(self, name):
        return [(review.name.split()[0].lower(), review.state) for review in self.form(name).reviews.filter(step__gt=0)]

    def set_path(self, name, *to):
        return rounds.set_path("office", self.form(name).pk, [self.person(one) for one in to], "Changed")

    def test_a_changed_set_up_does_not_touch_a_running_form_until_applied(self):
        self.fill("esha")
        self.fill("esha", "deepak")
        paths.save("person", self.people["esha"], [PathStep(order=1, kind=c.ABOVE, number=1), PathStep(order=2, kind=c.ABOVE, number=3)])
        self.assertEqual(self.steps("esha"), [("deepak", c.SENT), ("bharat", c.OPEN)])
        found = rounds.changed_paths(self.round)
        self.assertEqual([(form.name, [one.name for one in wanted]) for form, _, wanted in found], [("Esha Example", ["Deepak Example", "Asha Example"])])
        rounds.set_path("office", found[0][0].pk, found[0][2], "New path", by_hand=False)
        self.assertEqual(self.steps("esha"), [("deepak", c.SENT), ("asha", c.OPEN)])
        self.assertEqual(rounds.changed_paths(self.round), [])
        self.fill("esha", "asha")
        self.assertEqual(self.form("esha").state, c.DONE)

    def test_a_sent_step_that_left_the_set_up_stays_first_when_applied(self):
        self.fill("esha")
        self.fill("esha", "deepak")
        paths.save("person", self.people["esha"], paths.read(["person:{}".format(self.people["chitra"].pk), "person:{}".format(self.people["asha"].pk)]))
        Person.objects.filter(pk=self.people["deepak"].pk).update(is_active=False)
        self.sign_in("office", c.OFFICE_GROUP)
        self.client.post(reverse("appraisal:round_act", args=[self.round.pk]), {"act": "apply_paths", "form": self.form("esha").key})
        self.assertEqual(self.steps("esha"), [("deepak", c.SENT), ("chitra", c.OPEN), ("asha", c.WAITING)])
        self.assertNotIn("Esha Example", [form.name for form, _, _ in rounds.changed_paths(self.round)])

    def test_a_path_changed_by_hand_is_not_offered_to_be_undone(self):
        self.set_path("esha", "chitra")
        self.assertEqual(rounds.changed_paths(self.round), [])

    def test_taking_a_senior_off_removes_only_unsent_marks(self):
        self.fill("esha")
        self.fill("esha", "deepak")
        self.fill("esha", "bharat", send=False)
        self.set_path("esha", "deepak", "chitra", "asha")
        self.assertEqual(self.steps("esha"), [("deepak", c.SENT), ("chitra", c.OPEN), ("asha", c.WAITING)])
        self.assertEqual(self.review("esha", "deepak").answers.count(), 5)
        event = Event.objects.get(what="checking path changed")
        self.assertEqual(event.detail["marks_removed"], 5)
        self.assertEqual(event.detail["after"], ["Deepak Example", "Chitra Example", "Asha Example"])

    def test_a_senior_who_stays_keeps_the_marks_begun(self):
        self.fill("esha")
        self.fill("esha", "deepak", send=False)
        self.set_path("esha", "chitra", "deepak")
        self.assertEqual(self.steps("esha"), [("chitra", c.OPEN), ("deepak", c.WAITING)])
        self.assertEqual(self.review("esha", "deepak").answers.count(), 5)

    def test_no_step_left_makes_the_last_sent_one_final(self):
        self.fill("esha")
        self.fill("esha", "deepak")
        self.set_path("esha", "deepak")
        form = self.form("esha")
        self.assertEqual((form.state, form.percent), (c.DONE, 100))
        self.set_path("esha", "deepak", "asha")
        self.assertEqual(self.form("esha").state, c.CHECKING, "and it can go further up again")

    def test_before_the_person_has_sent(self):
        self.set_path("esha", "bharat")
        self.assertEqual((self.form("esha").state, self.steps("esha")), (c.ANSWERING, [("bharat", c.WAITING)]))
        self.fill("esha")
        self.assertEqual(self.steps("esha"), [("bharat", c.OPEN)])

    def test_what_is_refused(self):
        self.fill("esha")
        self.fill("esha", "deepak")
        self.refused("stay first", self.set_path, "esha", "bharat")
        self.refused("stay first", self.set_path, "esha", "bharat", "deepak")
        self.refused("their own form", self.set_path, "esha", "deepak", "esha")
        self.refused("twice", self.set_path, "esha", "deepak", "asha", "asha")
        self.refused("already the path", self.set_path, "esha", "deepak", "bharat")
        self.refused("reason", rounds.set_path, "office", self.form("esha").pk, [self.person("deepak")], " ")
        Person.objects.filter(pk=self.people["gauri"].pk).update(is_active=False)
        self.refused("switched off", self.set_path, "esha", "deepak", "gauri")

    def test_opening_again_keeps_a_copy_and_goes_through_every_later_step_again(self):
        self.finish("esha")
        rounds.reopen("office", self.form("esha").pk, 0, "Forgot a question")
        self.assertEqual((self.form("esha").state, self.steps("esha")), (c.ANSWERING, [("deepak", c.WAITING), ("bharat", c.WAITING)]))
        self.assertIsNone(self.form("esha").percent)
        self.assertEqual(len(Event.objects.get(what="opened again").detail["sent"]["answers"]), 5)
        answers.save(self.review("esha").pk, "1", "2")
        self.fill("esha")
        answers.send(self.review("esha", "deepak").pk)
        answers.send(self.review("esha", "bharat").pk)
        self.assertEqual(self.form("esha").state, c.DONE)
        rounds.reopen("office", self.form("esha").pk, 1, "Wrong mark")
        self.assertEqual(self.steps("esha"), [("deepak", c.OPEN), ("bharat", c.WAITING)])

    def test_long_leave_left_and_back(self):
        rounds.skip_answers("office", self.form("esha").pk, "Long leave")
        self.fill("esha", "deepak")
        self.fill("esha", "bharat")
        self.assertEqual(self.form("esha").state, c.DONE)
        rounds.take_out("office", self.form("farhan").pk, "Left")
        self.refused("taken out", self.set_path, "farhan", "asha")
        self.enter("farhan")
        self.assertEqual(self.get("form", self.review("farhan").key).status_code, 404)
        rounds.put_back("office", self.form("farhan").pk)
        self.assertEqual(self.form("farhan").state, c.ANSWERING)

    def test_a_level_or_group_in_use_is_not_removed(self):
        self.sign_in("office", c.OFFICE_GROUP)
        group = StaffGroup.objects.create(name="Pilot")
        part = Question.objects.get(code="1").part
        part.audiences.create(kind=c.GROUP, group=group)
        for body in ({"kind": "group", "pk": group.pk}, {"kind": "level", "pk": Level.objects.get(rank=3).pk}):
            self.client.post(reverse("appraisal:lists"), dict(body, act="delete"))
        self.assertTrue(StaffGroup.objects.exists())
        self.assertTrue(Level.objects.filter(rank=3).exists())

    def test_start_close_show(self):
        self.refused("already started", rounds.start, "office", self.round.pk, set())
        self.refused("Close the round", rounds.show_results, "office", self.round.pk)
        self.finish("farhan")
        rounds.close("office", self.round.pk)
        self.refused("closed", answers.save, self.review("esha").pk, "1", "1")
        rounds.show_results("office", self.round.pk)
        rounds.open_again("office", self.round.pk)
        self.round.refresh_from_db()
        self.assertIsNone(self.round.results_at)
        answers.save(self.review("esha").pk, "1", "1")

    def test_a_person_who_joins_later(self):
        new = Person.objects.create(name="Hari Example", boss=self.people["deepak"], level=Level.objects.get(rank=4), personal_email="hari@example.org")
        self.assertEqual(list(rounds.not_in(self.round)), [new])
        rounds.add_late("office", self.round, new)
        self.assertEqual(Form.objects.get(person=new).reviews.count(), 3)
        self.refused("already in", rounds.add_late, "office", self.round, new)


class StartTests(Case):
    def refused(self, words, **more):
        with self.assertRaises(answers.Refused) as caught:
            rounds.start("office", self.round.pk, set(), **more)
        self.assertIn(words, str(caught.exception))

    def test_an_open_point_is_asked_about_and_a_broken_question_stops(self):
        Question.objects.filter(code="1").update(to_settle="Which words?")
        self.refused("open point")
        Question.objects.filter(code="2").update(options=[])
        self.refused("not ready", settled=True)
        Question.objects.filter(code="2").update(options=c.DEFAULT_OPTIONS[c.SCALE])
        rounds.start("office", self.round.pk, set(), settled=True)

    def test_somebody_left_out_gets_no_form(self):
        rounds.start("office", self.round.pk, {self.people["asha"].pk})
        self.assertEqual(Form.objects.count(), 6)
        self.assertFalse(Review.objects.filter(person=self.people["asha"], step=0).exists())
        self.assertTrue(Review.objects.filter(person=self.people["asha"]).exists(), "and still checks the others")
        self.assertEqual(Round.objects.get().state, "Open")
