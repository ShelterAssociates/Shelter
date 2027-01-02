"""Building the levels: papers keep their place, decisions stay with the level where they were made, and every change can
be made back by hand."""

from io import StringIO

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from survey.models import Record

from verification.management.commands.seed_verification import seed
from verification.models import (
    AGREEMENT, CHALLAN, CHALLAN_HOUSE, MONITORING, REJECTED, VERIFIED, WAITING, CitySetting, Event, Item, LevelChange, Responsible, Step,
)
from verification.services import decide, levels, refresh, steps
from verification.tests.support import DAY, NOW, make_city, make_slum
from verification.tests.test_decide import DecideCase


class LevelCase(DecideCase):
    def setUp(self):
        super().setUp()
        self.boss = self.user("boss", superuser=True)
        self.team = Group.objects.get(name="Account")
        self.second = self.user("second", "Account", "Thane")

    def values(self, name="Checker", group=None, **extra):
        return dict({"name": name, "group": group or self.team, "due_days": 3, "allow_exception": True}, **extra)

    def add(self, name, before=None, kind=CHALLAN, city=None, **extra):
        return levels.add(self.boss, kind, city and city.id, before and before.pk, self.values(name, **extra))

    def step(self, name, kind=CHALLAN, city=None):
        return Step.objects.get(kind=kind, name=name, city=city)

    def chain(self, kind=CHALLAN, city=None):
        return [step.name for step in steps.chain(kind, city.id if city else None)]

    def paper(self, uuid="ch-1", kind=CHALLAN):
        return self.item(kind, uuid)

    def waits(self, uuid="ch-1"):
        item = self.paper(uuid)
        return steps.due_step(item).name if item.is_open else item.status

    def four_challans(self):
        """new: nobody looked; half: passed the data team; done: verified; back: sent back by Accounts."""
        for number, uuid in enumerate(("half", "done", "back"), start=400):
            self.challan(uuid, number=str(number))
        self.refresh()
        seen = ["S14", "S5", "S4"]
        for uuid in ("half", "done", "back"):
            self.do("verify", self.paper(uuid), seen=seen)
        self.do("verify", self.paper("done"), self.accounts, seen=seen)
        self.do("reject", self.paper("back"), self.accounts, points=["CH2"])

    def passes(self, uuid):
        """{level name now at the number of the decision: who}."""
        names = {step.order: step.name for step in Step.objects.filter(kind=CHALLAN, city=None)}
        return {names.get(row.step_order): row.user.username for row in Event.objects.filter(
            item=self.paper(uuid), kind__in=("verified", "rejected")) if row.user_id}


class AddTests(LevelCase):
    def setUp(self):
        super().setUp()
        self.four_challans()

    def test_between(self):
        self.add("Checker", self.step("Accounts"))
        self.assertEqual(self.chain(), ["Data team", "Checker", "Accounts"])
        self.assertEqual([self.waits(uuid) for uuid in ("ch-1", "half", "done", "back")], ["Data team", "Accounts", VERIFIED, REJECTED])
        self.assertEqual(self.passes("done"), {"Data team": "data", "Accounts": "accounts"})
        self.assertEqual(self.passes("back"), {"Data team": "data", "Accounts": "accounts"})
        self.do("verify", self.paper())
        self.assertEqual(self.waits(), "Checker", "a paper that had not reached the place passes the new level")

    def test_before_the_first(self):
        self.add("Checker", self.step("Data team"))
        self.assertEqual(self.chain(), ["Checker", "Data team", "Accounts"])
        self.assertEqual([self.waits(uuid) for uuid in ("ch-1", "half", "done")], ["Data team", "Accounts", VERIFIED])
        self.assertEqual(self.passes("half"), {"Data team": "data"})
        self.challan("fresh", number="500")
        self.refresh()
        self.assertEqual(self.waits("fresh"), "Checker")

    def test_after_the_last(self):
        self.add("Accounts 2")
        self.assertEqual(self.chain(), ["Data team", "Accounts", "Accounts 2"])
        self.assertEqual([self.waits(uuid) for uuid in ("ch-1", "half", "done", "back")], ["Data team", "Accounts", VERIFIED, REJECTED])
        self.do("verify", self.paper("half"), self.accounts, seen=["S14", "S5", "S4"])
        self.assertEqual(self.waits("half"), "Accounts 2")

    def test_one_person_still_cannot_pass_two_levels_after_the_numbers_moved(self):
        both = self.user("both", "Data", "Account", "Thane")
        self.do("verify", self.paper(), both)
        self.add("Checker", self.step("Data team"))
        self.assertIn("second person", self.refused(403, "verify", self.paper(), both))
        self.do("verify", self.paper(), self.accounts)

    def test_a_change_undone_in_avni_returns_to_the_right_level(self):
        from survey.models import Record
        from verification.services import facts
        record = Record.objects.get(external_id="half")
        self.replace(record, facts.NUMBER, "401-B")
        self.refresh()
        self.assertEqual((self.paper("half").status, self.waits("half")), ("changed", "Data team"))
        self.add("Checker", self.step("Accounts"))
        self.replace(record, facts.NUMBER, "400")
        self.refresh()
        self.assertEqual((self.paper("half").status, self.waits("half")), (WAITING, "Accounts"))

    def test_a_challan_taken_away_and_brought_back_keeps_its_place(self):
        from survey.models import Record
        Record.objects.filter(external_id="half").update(is_voided=True)
        self.refresh()
        self.add("Checker", self.step("Accounts"))
        Record.objects.filter(external_id="half").update(is_voided=False)
        self.refresh()
        self.assertEqual(self.waits("half"), "Accounts")

    def test_only_the_level_number_of_the_history_moves(self):
        fields = ("id", "kind", "step_name", "user_id", "created_on", "comment", "fingerprint")
        before = list(Event.objects.order_by("id").values_list(*fields))
        self.add("Checker", self.step("Data team"))
        self.assertEqual(list(Event.objects.order_by("id").values_list(*fields)), before)

    def test_papers_of_other_kinds_are_left_alone(self):
        before = list(Item.objects.exclude(kind=CHALLAN).order_by("id").values_list("id", "step_order", "status"))
        self.add("Checker", self.step("Data team"))
        self.assertEqual(list(Item.objects.exclude(kind=CHALLAN).order_by("id").values_list("id", "step_order", "status")), before)

    def test_several_levels_anywhere_for_every_kind(self):
        for kind in (CHALLAN_HOUSE, AGREEMENT, MONITORING):
            first = self.step("Data team", kind)
            self.add("Before", first, kind)
            self.add("After", None, kind)
            self.add("Between", self.step("After", kind), kind)
            self.assertEqual(self.chain(kind), ["Before", "Data team", "Between", "After"])

    def test_a_name_is_used_once_and_there_is_a_limit(self):
        with self.assertRaises(levels.Refused):
            self.add("accounts")
        for number in range(8):
            self.add("Level {}".format(number))
        with self.assertRaises(levels.Refused):
            self.add("One too many")

    def test_what_fails_half_way_changes_nothing(self):
        from unittest import mock
        orders = list(Item.objects.order_by("id").values_list("step_order", flat=True))
        with mock.patch("verification.services.levels.log", side_effect=IntegrityError), self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.add("Checker", self.step("Data team"))
        self.assertEqual((self.chain(), list(Item.objects.order_by("id").values_list("step_order", flat=True))),
                         (["Data team", "Accounts"], orders))


class SwitchAndMoveTests(LevelCase):
    def setUp(self):
        super().setUp()
        self.four_challans()

    def test_a_level_added_and_switched_off_again_leaves_everything_as_it_was(self):
        for before in (self.step("Data team"), self.step("Accounts"), None):
            places = {uuid: self.waits(uuid) for uuid in ("ch-1", "half", "done", "back")}
            new = self.add("Checker {}".format(before), before)
            levels.switch_off(self.boss, new.pk)
            self.assertEqual(self.chain(), ["Data team", "Accounts"])
            self.assertEqual({uuid: self.waits(uuid) for uuid in places}, places)
        self.do("verify", self.paper("half"), self.accounts, seen=["S14", "S5", "S4"])
        self.assertEqual(self.waits("half"), VERIFIED)

    def test_papers_at_a_level_switched_off_move_on_and_it_can_come_back(self):
        middle = self.add("Checker", self.step("Accounts"))
        self.do("verify", self.paper())
        self.assertEqual(self.waits(), "Checker")
        self.assertEqual(levels.switch_off(self.boss, middle.pk), 1)
        self.assertEqual(self.waits(), "Accounts")
        levels.switch_on(self.boss, middle.pk)
        self.assertEqual((self.chain(), self.waits()), (["Data team", "Checker", "Accounts"], "Accounts"))

    def test_the_last_level_switched_off_verifies_what_waited_there(self):
        levels.switch_off(self.boss, self.step("Accounts").pk)
        self.assertEqual((self.waits("half"), self.waits()), (VERIFIED, "Data team"))
        self.assertIn("switched off", self.paper("half").events.last().comment)

    def test_nothing_is_verified_that_nobody_checked(self):
        self.add("Checker", self.step("Data team"))
        levels.switch_off(self.boss, self.step("Accounts").pk)
        levels.switch_off(self.boss, self.step("Data team").pk)
        self.assertEqual((self.waits(), self.waits("half")), ("Checker", VERIFIED))

    def test_the_only_level_stays(self):
        with self.assertRaises(levels.Refused):
            levels.switch_off(self.boss, self.step("Data team", AGREEMENT).pk)

    def test_levels_change_places_only_when_nothing_waits_between_them(self):
        last = self.add("Accounts 2")
        levels.move(self.boss, last.pk, True)
        self.assertEqual(self.chain(), ["Data team", "Accounts 2", "Accounts"])
        self.assertEqual(self.passes("done"), {"Data team": "data", "Accounts": "accounts"})
        levels.move(self.boss, last.pk, False)
        self.assertEqual((self.chain(), self.passes("done")), (["Data team", "Accounts", "Accounts 2"], {"Data team": "data", "Accounts": "accounts"}))
        with self.assertRaises(levels.Refused) as caught:
            levels.move(self.boss, self.step("Data team").pk, False)
        self.assertIn("1 paper waits at Accounts", str(caught.exception))
        with self.assertRaises(levels.Refused):
            levels.move(self.boss, last.pk, False)

    def test_a_paper_that_returns_after_a_move_is_seen_by_both_levels(self):
        from survey.models import Record
        Record.objects.filter(external_id="half").update(is_voided=True)
        self.refresh()
        levels.move(self.boss, self.step("Accounts").pk, True)
        Record.objects.filter(external_id="half").update(is_voided=False)
        self.refresh()
        self.assertEqual(self.waits("half"), "Accounts")
        self.do("verify", self.paper("half"), self.accounts, seen=["S14", "S5", "S4"])
        self.assertEqual(self.waits("half"), "Data team")
        self.do("verify", self.paper("half"), self.data, seen=["S14", "S5", "S4"])
        self.assertEqual(self.waits("half"), VERIFIED)

    def test_the_nightly_settling_verifies_only_what_was_checked(self):
        Item.objects.filter(pk=self.paper().pk).update(step_order=9)
        refresh.settle(Item.objects.filter(pk=self.paper().pk), steps.chains(), NOW)
        self.assertEqual(self.waits(), "Data team")


class ChangeTests(LevelCase):
    def test_every_change_is_kept_with_before_and_after(self):
        step = self.step("Accounts")
        levels.change(self.boss, step.pk, self.values("Accounts 1", due_days=5, needs_monitoring=True, people=[self.accounts],
                                                      mailed=[self.second]))
        step = self.step("Accounts 1")
        self.assertEqual((step.due_days, step.needs_monitoring, list(step.people.all())), (5, True, [self.accounts]))
        self.assertEqual([row.user for row in step.responsible.all()], [self.second])
        row = LevelChange.objects.first()
        self.assertEqual((row.user, row.step, row.detail["changes"]["Name"]), (self.boss, step, ["Accounts", "Accounts 1"]))
        self.assertEqual(row.detail["changes"]["People"], ["everyone in the team", "accounts"])
        levels.change(self.boss, step.pk, self.values("Accounts"))
        self.assertEqual((list(self.step("Accounts").people.all()), self.step("Accounts").needs_monitoring), ([], False))
        levels.change(self.boss, step.pk, self.values("Accounts"))
        self.assertEqual(LevelChange.objects.count(), 2, "saving the same again is no change")

    def test_someone_named_for_one_city_is_kept(self):
        step = self.step("Accounts")
        Responsible.objects.create(step=step, user=self.second, city=self.city)
        levels.change(self.boss, step.pk, self.values("Accounts", mailed=[self.accounts]))
        self.assertEqual({(row.user.username, row.city_id) for row in step.responsible.all()}, {("second", self.city.id), ("accounts", None)})

    def test_a_page_left_open_does_not_overwrite(self):
        mark = levels.mark(CHALLAN, None)
        self.add("Checker")
        with self.assertRaises(levels.Refused):
            levels.change(self.boss, self.step("Accounts").pk, self.values("Accounts X"), mark)

    def test_the_sentence(self):
        levels.change(self.boss, self.step("Accounts").pk, self.values("Accounts 1", needs_monitoring=True, needs_agreement=True))
        self.assertEqual(levels.sentence(CHALLAN, steps.chain(CHALLAN, None)),
                         "Challan: Data team, then Accounts 1 (monitoring and agreements first)")


class CityTests(LevelCase):
    def setUp(self):
        super().setUp()
        self.four_challans()
        self.pune = make_city("Pune")
        slum = make_slum(self.pune, name="Far Nagar", code="FN1")
        self.far = Item.objects.create(kind=CHALLAN, slum=slum, city=self.pune, record_uuid="far", fingerprint="f", step_order=2)

    def test_a_city_gets_a_copy_and_its_papers_stay_where_they_are(self):
        before = {uuid: self.waits(uuid) for uuid in ("ch-1", "half", "done", "back")}
        levels.own_chain(self.boss, CHALLAN, self.city.id)
        self.assertEqual(self.chain(city=self.city), ["Data team", "Accounts"])
        self.assertEqual({uuid: self.waits(uuid) for uuid in before}, before)
        self.add("Thane head", city=self.city)
        self.assertEqual((self.chain(city=self.city)[-1], self.chain(city=self.pune)[-1]), ("Thane head", "Accounts"))

    def test_a_common_change_leaves_a_city_with_its_own_levels_alone(self):
        levels.own_chain(self.boss, CHALLAN, self.city.id)
        self.add("Checker", self.step("Data team"))
        self.assertEqual((self.waits("half"), self.paper("half").step_order), ("Accounts", 2))
        self.far.refresh_from_db()
        self.assertEqual(self.far.step_order, 3)

    def test_going_back_keeps_the_checks_and_asks_for_the_missing_ones(self):
        levels.own_chain(self.boss, CHALLAN, self.city.id)
        head = self.add("Thane head", self.step("Data team", city=self.city), city=self.city)
        self.challan("fresh", number="500")
        self.refresh()
        self.do("verify", self.paper("fresh"), self.accounts)
        self.add("Accounts 2")
        levels.common_chain(self.boss, CHALLAN, self.city.id)
        self.assertEqual(self.chain(city=self.city), ["Data team", "Accounts", "Accounts 2"])
        self.assertEqual([self.waits(uuid) for uuid in ("ch-1", "half", "done", "fresh")], ["Data team", "Accounts", VERIFIED, "Data team"])
        self.assertEqual(self.passes("half"), {"Data team": "data"})
        self.do("verify", self.paper("fresh"))
        self.assertIn("second person", self.refused(403, "verify", self.paper("fresh"), self.accounts), "checked it as Thane head")
        head.refresh_from_db()
        self.assertFalse(head.is_active)

    def test_there_and_back_leaves_every_number_as_it_was(self):
        self.add("Accounts 2")
        before = list(Item.objects.order_by("id").values_list("id", "step_order", "status"))
        levels.own_chain(self.boss, CHALLAN, self.city.id)
        levels.common_chain(self.boss, CHALLAN, self.city.id)
        self.assertEqual(list(Item.objects.order_by("id").values_list("id", "step_order", "status")), before)

    def test_there_and_back_and_there_again(self):
        for _ in range(2):
            levels.own_chain(self.boss, CHALLAN, self.city.id)
            self.add("Thane head", city=self.city)
            levels.common_chain(self.boss, CHALLAN, self.city.id)
        self.assertEqual(self.chain(city=self.city), ["Data team", "Accounts"])
        self.assertEqual([self.waits(uuid) for uuid in ("ch-1", "half", "done")], ["Data team", "Accounts", VERIFIED])

    def test_a_city_on_the_common_levels_counts_its_own_papers_and_shows_the_common_changes(self):
        self.add("Checker")
        self.assertEqual([card["waiting"] for card in levels.picture(CHALLAN, self.pune.id)["cards"]], [0, 1, 0])
        self.assertEqual([row["what"] for row in levels.changes(CHALLAN, self.pune.id)], ['Added "Checker" as level 3'])

    def test_donors_cannot_be_chosen(self):
        from verification.forms import LevelForm, teams
        donor = self.user("donor")
        donor.groups.add(Group.objects.get_or_create(name="sponsor")[0])
        self.assertNotIn(donor, LevelForm(kind=CHALLAN).fields["people"].queryset)
        self.assertNotIn("sponsor", [group.name for group in teams()])

    def test_rules_of_a_city(self):
        rows = {self.city.id: ("visit", False)}
        self.assertEqual((levels.set_rules(self.boss, rows), levels.set_rules(self.boss, rows)), (1, 0))
        setting = CitySetting.objects.get(city=self.city)
        self.assertEqual((setting.monitoring_rule, setting.bill_needs_agreement, setting.updated_by), ("visit", False, self.boss))
        self.assertEqual(LevelChange.objects.first().detail["changes"]["Agreement verified before a bill"], ["yes", "no"])


class SeedTests(LevelCase):
    def run_step(self):
        out = StringIO()
        call_command("seed_verification", "--accounts-levels", stdout=out)
        return out.getvalue()

    def test_two_accounts_levels_once(self):
        self.four_challans()
        self.assertIn("Accounts 2", self.run_step())
        self.assertEqual(self.chain(), ["Data team", "Accounts 1", "Accounts 2"])
        self.assertEqual([step.needs_monitoring for step in steps.chain(CHALLAN, None)], [False, True, False])
        self.assertEqual([self.waits(uuid) for uuid in ("ch-1", "half", "done")], ["Data team", "Accounts 1", VERIFIED])
        self.assertIn("Nothing changed", self.run_step())
        seed()
        self.assertEqual(self.chain(), ["Data team", "Accounts 1", "Accounts 2"])

    def test_levels_changed_by_hand_are_left_alone(self):
        self.add("Checker", self.step("Accounts"))
        self.assertIn("Nothing changed", self.run_step())
        levels.switch_off(self.boss, self.step("Accounts").pk)
        made = seed()
        self.assertEqual((made["levels"], self.chain()), (0, ["Data team", "Checker"]))

    def test_a_second_level_of_the_team_gets_nobody_by_itself(self):
        User.objects.create_user("Sunita", email="sunita@shelter-associates.org")
        seed()
        self.assertEqual(self.step("Accounts").responsible.count(), 1)
        self.run_step()
        seed()
        self.assertEqual((self.step("Accounts 1").responsible.count(), self.step("Accounts 2").responsible.count()), (1, 0))


class PageTests(LevelCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.url = reverse("verification:levels")

    def post(self, route, **data):
        found = {"kind": CHALLAN, "city": "", "seen": levels.mark(data.get("kind", CHALLAN), data.get("city") or None)}
        return self.client.post(reverse("verification:" + route), dict(found, **data), follow=True)

    def fields(self, name, **extra):
        return dict({"name": name, "group": self.team.id, "due_days": 4, "allow_exception": "on"}, **extra)

    def test_superusers_only(self):
        for user, code in ((self.data, 403), (self.accounts, 403)):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url).status_code, code)
            self.assertNotContains(self.client.get(reverse("verification:workbench")), self.url)
            for name in ("level_save", "level_do", "level_rules"):
                self.assertEqual(self.client.post(reverse("verification:" + name), {"what": "off"}).status_code, code)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertEqual(self.client.post(reverse("verification:level_do")).status_code, 302)

    def test_get_changes_nothing(self):
        for name in ("level_save", "level_do", "level_rules"):
            self.assertEqual(self.client.get(reverse("verification:" + name)).status_code, 405)

    def test_every_kind_and_city_opens(self):
        self.assertContains(self.client.get(reverse("verification:workbench")), self.url)
        for kind in ("challan", "challan_house", "agreement", "factsheet", "monitoring", "nonsense"):
            for city in ("", self.city.id, "99999", "x"):
                response = self.client.get(self.url, {"kind": kind, "city": city})
                self.assertEqual(response.status_code, 200)
        self.assertContains(self.client.get(self.url), "Challan: Data team, then Accounts")

    def test_a_level_is_added_between_changed_moved_and_switched_off_on_the_page(self):
        accounts = self.step("Accounts")
        self.assertContains(self.client.get(self.url, {"add": "before-{}".format(accounts.pk)}), "Add the level")
        response = self.post("level_save", at="before-{}".format(accounts.pk), **self.fields("Checker", people=[self.second.id], needs_agreement="on"))
        self.assertContains(response, "Challan: Data team, then Checker (agreements first), then Accounts")
        checker = self.step("Checker")
        self.assertContains(self.client.get(self.url, {"edit": checker.pk}), 'value="Checker"')
        self.post("level_save", at=checker.pk, **self.fields("Check 2"))
        self.assertEqual((self.chain(), self.step("Check 2").needs_agreement), (["Data team", "Check 2", "Accounts"], False))
        self.post("level_do", what="down", level=checker.pk)
        self.assertEqual(self.chain(), ["Data team", "Accounts", "Check 2"])
        self.post("level_do", what="off", level=checker.pk)
        self.assertEqual(self.chain(), ["Data team", "Accounts"])
        response = self.post("level_do", what="on", level=checker.pk)
        self.assertContains(response, "Switched on &quot;Check 2&quot; again")

    def test_mistakes_are_shown_and_change_nothing(self):
        response = self.client.post(reverse("verification:level_save"), dict(self.fields("<b>"), kind=CHALLAN, at="end", seen="x"))
        self.assertContains(response, "cannot contain", status_code=400)
        response = self.post("level_save", at="end", **self.fields("Accounts"))
        self.assertContains(response, "already a level", status_code=400)
        response = self.post("level_save", at="end", **dict(self.fields("Late"), seen="old"))
        self.assertContains(response, "changed meanwhile", status_code=400)
        agreement = self.step("Data team", AGREEMENT)
        self.post("level_do", what="off", level=agreement.pk)
        self.post("level_do", what="off", level="99999")
        self.post("level_do", what="explode", level=self.step("Accounts").pk)
        self.assertEqual((self.chain(), LevelChange.objects.count()), (["Data team", "Accounts"], 0))

    def test_a_city_gets_its_own_levels_and_goes_back(self):
        page = self.client.get(self.url, {"city": self.city.id})
        self.assertContains(page, "Thane uses the levels of every city")
        self.assertNotContains(page, "Add a level here")
        self.assertContains(self.post("level_do", what="own", city=self.city.id), "Thane has levels of its own")
        self.post("level_save", at="end", city=self.city.id, **self.fields("Thane head"))
        self.assertEqual((self.chain(city=self.city)[-1], self.chain()[-1]), ("Thane head", "Accounts"))
        self.assertContains(self.client.get(self.url), "except")
        self.assertContains(self.post("level_do", what="common", city=self.city.id), "Thane uses the levels of every city")

    def test_warnings(self):
        levels.change(self.boss, self.step("Data team").pk, self.values("Data team", people=[self.accounts]))
        levels.change(self.boss, self.step("Accounts").pk, self.values("Accounts", people=[self.accounts], mailed=[self.data]))
        page = self.client.get(self.url)
        self.assertContains(page, "one person cannot pass two levels")
        self.assertContains(page, "data gets the emails but cannot decide here")
        lost = User.objects.create_user("lost")
        levels.change(self.boss, self.step("Accounts").pk, self.values("Accounts", people=[lost]))
        self.assertContains(self.client.get(self.url), "lost covers no city")
        User.objects.filter(pk=lost.pk).update(is_active=False)
        self.assertContains(self.client.get(self.url), "Nobody who can sign in decides here")

    def test_rules_are_saved_from_the_page(self):
        self.post("level_rules", **{"rule-{}".format(self.city.id): "visit"})
        setting = CitySetting.objects.get(city=self.city)
        self.assertEqual((setting.monitoring_rule, setting.bill_needs_agreement), ("visit", False))
        self.post("level_rules", **{"rule-{}".format(self.city.id): "nonsense"})
        self.assertEqual(CitySetting.objects.get(city=self.city).monitoring_rule, "visit")

    def test_admin_reads_levels_and_leads_to_the_page(self):
        User.objects.filter(pk=self.boss.pk).update(is_staff=True)
        step = self.step("Accounts")
        page = self.client.get(reverse("admin:verification_step_changelist"))
        self.assertContains(page, "Change on the Levels page")
        self.client.post(reverse("admin:verification_step_change", args=[step.pk]), {
            "order": 7, "is_active": "", "responsible-TOTAL_FORMS": 0, "responsible-INITIAL_FORMS": 0,
            "responsible-MIN_NUM_FORMS": 0, "responsible-MAX_NUM_FORMS": 1000})
        step.refresh_from_db()
        self.assertEqual((step.order, step.is_active), (2, True))
        self.assertEqual(self.client.get(reverse("admin:verification_step_add")).status_code, 403)

    def test_the_script_carries_the_nonce(self):
        html = self.client.get(self.url).content.decode()
        self.assertNotIn("<script>", html)


class OtherCityTests(LevelCase):
    """A paper filed in AVNI under a city with other levels starts at that city's first level."""

    def move(self, levels_in_front, passes):
        pune = make_city("Pune")
        there = make_slum(pune, "There", "LN2")
        CitySetting.objects.update_or_create(city=pune, defaults={"is_on": True, "verify_from": DAY(2026, 12, 1)})
        levels.own_chain(self.boss, CHALLAN, self.city.id)
        for name in levels_in_front:
            levels.add(self.boss, CHALLAN, self.city.id, steps.chain(CHALLAN, self.city.id)[0].pk, self.values(name))
        self.challan("fresh", number="777")
        self.refresh()
        for user in passes:
            paper = self.paper("fresh")
            decide.verify(user, paper.pk, paper.fingerprint, paper.step_order, ["S{}".format(number) for number in range(60)])
        Record.objects.filter(external_id="fresh").update(slum=there, city=pune)
        self.refresh()
        return self.paper("fresh")

    def test_it_never_skips_the_data_team(self):
        paper = self.move(["Front"], [self.second])
        self.assertEqual((paper.status, self.waits("fresh")), ("waiting", "Data team"))

    def test_it_is_never_verified_by_the_move(self):
        paper = self.move(["Front", "Front2"], [self.second, self.accounts])
        self.assertEqual((paper.status, self.waits("fresh")), ("waiting", "Data team"))
        self.assertIn("checked again from the first", paper.events.latest("id").comment)
        self.refresh()
        self.assertEqual(self.paper("fresh").status, "waiting")


class LockOrderTests(LevelCase):
    """The levels are read only once the papers are locked, since the Levels page moves both together."""

    def order(self, work):
        """(place of the last lock on papers, places where the levels are read)."""
        with CaptureQueriesContext(connection) as asked:
            work()
        texts = [query["sql"] for query in asked]
        locks = [place for place, text in enumerate(texts) if "FOR UPDATE" in text and '"verification_item"' in text]
        return locks, [place for place, text in enumerate(texts) if 'FROM "verification_step"' in text]

    def test_refresh(self):
        slum = self.paper().slum
        locks, read = self.order(lambda: refresh.run(slum_ids=[slum.pk]))
        self.assertLess(locks[0], min(read))

    def test_check_now(self):
        paper = self.paper()
        locks, read = self.order(lambda: decide.verify_direct(
            self.data, paper.pk, paper.fingerprint, ["S{}".format(number) for number in range(60)]))
        self.assertLess(locks[1], min(read))        # the challan, then its house lines
