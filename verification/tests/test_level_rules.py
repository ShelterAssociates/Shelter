"""Chosen people, whose turn it is, what a level asks for first, notes and reopening."""

from io import StringIO

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.urls import reverse

from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, VERIFIED, WAITING, Item, LevelChange, Responsible, Step
from verification.permissions import can_view
from verification.services import decide, mail, queue, steps
from verification.tests.test_decide import DecideCase


class ThreeLevelCase(DecideCase):
    """Challan: Data team, Accounts 1, Accounts 2."""

    def setUp(self):
        super().setUp()
        Step.objects.filter(kind=CHALLAN, order=2).update(name="Accounts 1")
        self.last = Step.objects.create(kind=CHALLAN, order=3, name="Accounts 2", group=Group.objects.get(name="Account"))
        self.second = self.user("second", "Account", "Thane")

    def step(self, order, kind=CHALLAN):
        return Step.objects.get(kind=kind, order=order, city=None)

    def can(self, user, item=None):
        from verification.services import present
        return present.item(Item.objects.get(pk=(item or self.item(CHALLAN)).pk), User.objects.get(pk=user.pk), history=True)["can"]


class ChosenPeopleTests(ThreeLevelCase):
    def test_only_the_chosen_people_hold_a_level(self):
        self.last.people.add(self.second)
        self.assertEqual(steps.my_steps(self.second), {self.step(2).id, self.last.id})
        self.assertEqual(steps.my_steps(self.accounts), {self.step(2).id})
        for user in (self.data, self.accounts):
            self.do("verify", self.item(CHALLAN), user)
        third = self.user("third", "Account", "Thane")
        self.assertIn("Accounts 2", self.refused(403, "verify", self.item(CHALLAN), third))
        self.do("verify", self.item(CHALLAN), self.second)
        self.assertEqual(self.item(CHALLAN).status, VERIFIED)

    def test_being_chosen_is_enough_to_open_the_pages_but_not_for_another_city(self):
        plain = User.objects.create_user("plain", password="pw")
        self.assertFalse(can_view(plain))
        self.step(1).people.add(plain)
        self.assertTrue(can_view(plain))
        self.client.force_login(plain)
        self.assertEqual(self.client.get(reverse("verification:workbench")).status_code, 200)
        self.assertEqual(self.client.get(reverse("verification:item_json", args=[self.item(CHALLAN).pk])).status_code, 404)
        self.assertIn("outside your cities", self.refused(403, "verify", self.item(CHALLAN), plain))

    def test_chosen_people_get_the_mail_when_nobody_is_named(self):
        self.assertEqual(steps.responsible(self.last, self.city.id), [])
        away = self.user("away", "Account", "Pune")
        self.last.people.add(self.second, away)
        self.assertEqual(steps.responsible(self.last, self.city.id), [self.second])
        Responsible.objects.create(step=self.last, user=self.accounts)
        self.assertEqual(steps.responsible(self.last, self.city.id), [self.accounts])

    def test_the_chosen_people_of_the_first_level_accept_missing_papers(self):
        other = self.user("other", "Data", "Thane")
        for kind in ("challan_house", "factsheet", "monitoring"):
            self.step(1, kind).people.add(other)
        self.assertFalse(steps.accepts_gaps(self.data))
        self.assertTrue(steps.accepts_gaps(other))

    def test_the_levels_are_read_in_two_queries_however_many_people(self):
        for step in Step.objects.all():
            step.people.add(self.data, self.accounts, self.second)
        steps.group_ids(self.data)
        with self.assertNumQueries(2):
            steps.my_steps(self.data)


class TurnTests(ThreeLevelCase):
    def test_a_later_level_sees_the_paper_and_writes_a_note_but_cannot_decide(self):
        challan = self.item(CHALLAN)
        can = self.can(self.accounts)
        self.assertEqual((can["decide"], can["exception"], can["reopen"]), (False, False, False))
        self.assertIn("waiting for Data team", can["why"])
        for action, extra in (("verify", {}), ("reject", {"comment": "Number does not match"}),
                              ("verify_with_exception", {"category": "other", "reason": "Checked on the phone"})):
            self.refused(403, action, challan, self.accounts, **extra)
        with self.assertRaises(decide.Refused) as caught:
            decide.reopen(self.accounts, challan.pk, "I want it back first")
        self.assertEqual(caught.exception.status, 403)
        event = decide.note(self.accounts, challan.pk, "The vendor sent this bill already")
        self.assertEqual((event.step_name, self.item(CHALLAN).status), ("Accounts 1, Accounts 2", WAITING))

    def test_a_note_can_be_written_before_and_after_the_turn_and_everyone_reads_it(self):
        decide.note(self.second, self.item(CHALLAN).pk, "Before my turn")
        self.do("verify", self.item(CHALLAN))
        decide.note(self.data, self.item(CHALLAN).pk, "After my turn")
        self.client.force_login(self.user("reader", "Thane"))
        notes = self.client.get(reverse("verification:item_json", args=[self.item(CHALLAN).pk])).json()["item"]["notes"]
        self.assertEqual([(row["comment"], row["who"], row["level"]) for row in notes],
                         [("After my turn", "data", "Data team"), ("Before my turn", "second", "Accounts 1, Accounts 2")])
        self.assertTrue(all(row["when"] for row in notes))

    def test_nobody_passes_two_levels(self):
        for user in (self.data, self.accounts):
            self.do("verify", self.item(CHALLAN), user)
        self.assertIn("second person", self.refused(403, "verify", self.item(CHALLAN), self.accounts))
        self.do("verify", self.item(CHALLAN), self.second)

    def test_a_level_reopens_only_what_has_reached_it(self):
        self.do("verify", self.item(CHALLAN))
        self.assertTrue(self.can(self.data)["reopen"], "the data team takes back its own check")
        self.assertTrue(decide.may_reopen(self.accounts, self.item(CHALLAN)))
        self.step(3).people.add(self.second)
        self.step(2).people.add(self.accounts)
        self.assertFalse(decide.may_reopen(User.objects.get(username="second"), self.item(CHALLAN)), "not its turn yet")
        self.do("verify", self.item(CHALLAN), self.accounts)
        self.do("verify", self.item(CHALLAN), self.second)
        self.assertTrue(self.can(self.second)["reopen"])
        decide.reopen(self.second, self.item(CHALLAN).pk, "The amount is wrong after all")
        self.assertEqual((self.item(CHALLAN).status, self.item(CHALLAN).step_order), (WAITING, 1))

    def test_a_challan_sent_back_by_the_data_team_is_not_reopened_by_accounts(self):
        self.do("reject", self.item(CHALLAN), points=["CH2"])
        self.assertFalse(decide.may_reopen(self.accounts, self.item(CHALLAN)))
        self.assertTrue(decide.may_reopen(self.data, self.item(CHALLAN)))


class AsksFirstTests(ThreeLevelCase):
    def setUp(self):
        super().setUp()
        Step.objects.filter(kind=CHALLAN, order=2).update(needs_agreement=True)
        self.do("verify", self.item(CHALLAN))

    def test_the_agreements_on_the_challan_come_first(self):
        text = self.refused(400, "verify", self.item(CHALLAN), self.accounts)
        self.assertIn("the agreement of house 42 is not verified", text)
        self.refused(400, "verify_with_exception", self.item(CHALLAN), self.accounts, category="other", reason="Seen on paper")
        can = self.can(self.accounts)
        self.assertEqual((can["decide"], can["exception"], can["blocked"]), (True, False, text))
        self.assertEqual(decide.direct_blockers(self.accounts, self.item(CHALLAN))[0]["houses"], ["42"])
        self.do("verify", self.item(AGREEMENT))
        self.assertEqual(self.can(self.accounts)["blocked"], "")
        self.do("verify", self.item(CHALLAN), self.accounts)
        self.assertEqual(self.item(CHALLAN).step_order, 3)

    def test_a_wrong_challan_can_be_sent_back_all_the_same(self):
        self.do("reject", self.item(CHALLAN), self.accounts, points=["CH2"])
        self.assertEqual(self.item(CHALLAN).status, "rejected")

    def test_a_written_off_house_does_not_hold_it(self):
        self.toilet_row("42", status="7")
        self.do("verify", self.item(CHALLAN), self.accounts)

    def test_a_cancelled_agreement_does_not_hold_it(self):
        paper = self.item(AGREEMENT)
        paper.facts["is_cancelled"] = True
        paper.save()
        self.do("verify", self.item(CHALLAN), self.accounts)

    def test_a_house_whose_material_moved_does_not_hold_it(self):
        from mastersheet.extra_material import WITHIN
        from survey.models import Record
        from verification.services import facts
        entry = Record.objects.get(external_id="toilet-hh-42")
        self.answer(entry, facts.SHIFTED, WITHIN)
        self.answer(entry, facts.SHIFTED_TO["p1"], "hh-50")
        line = self.item(CHALLAN_HOUSE)
        line.facts["shifted"] = True
        line.save()
        self.do("verify", self.item(CHALLAN), self.accounts)

    def test_other_kinds_ask_for_nothing(self):
        Step.objects.filter(kind=AGREEMENT).update(needs_agreement=True, needs_monitoring=True)
        self.do("verify", self.item(AGREEMENT))


class ListTests(ThreeLevelCase):
    def test_the_list_of_each_level_and_who_it_waits_for(self):
        def tabs(user, **filters):
            return queue.build(User.objects.get(pk=user.pk), CHALLAN, filters)

        self.last.people.add(self.second)
        self.step(2).people.add(self.accounts)
        self.assertEqual([tabs(user)["tabs"][CHALLAN] for user in (self.data, self.accounts, self.second)], [1, 0, 0])
        self.do("verify", self.item(CHALLAN))
        self.assertEqual([tabs(user)["tabs"][CHALLAN] for user in (self.data, self.accounts, self.second)], [0 + 1, 1, 0],
                         "the data team still has the house line")
        row = tabs(self.second, status="next_level")["rows"][0]
        self.assertEqual(row["waiting_for"], "Accounts 1")
        counts = {name: tabs(self.second, status=value)["total"] for value, name in queue.level_choices(steps.chains())}
        self.assertEqual(counts, {"Accounts 1": 1, "Accounts 2": 0})

    def test_the_mail_names_every_level(self):
        self.do("verify", self.item(CHALLAN))
        rows = {row["name"]: row["count"] for row in mail.challan_summary(self.city.id, steps.chains())}
        self.assertEqual(rows, {"Not checked yet": 0, "Checked by the data team, waiting for Accounts 1": 1,
                                "Checked by Accounts 1, waiting for Accounts 2": 0, "Sent back to the field team": 0, "Verified": 0})


class OldDeployStepTests(ThreeLevelCase):
    def test_it_never_undoes_what_the_levels_page_set(self):
        LevelChange.objects.create(kind=CHALLAN, what="Two Accounts levels")
        Step.objects.filter(kind=CHALLAN, order=2).update(needs_monitoring=True)
        out = StringIO()
        call_command("seed_verification", "--no-monitoring-gate", stdout=out)
        self.assertIn("Nothing changed", out.getvalue())
        self.assertTrue(self.step(2).needs_monitoring)
