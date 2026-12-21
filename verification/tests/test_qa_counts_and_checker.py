"""The counts on the list's tabs, and maker-checker: one person never passes two levels of one version of a paper."""

import datetime

from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, VERIFIED, WAITING
from verification.services import steps

from verification.tests.qa_support import Base


class CountTests(Base):
    def setUp(self):
        super().setUp()
        self.household("hh-43", "43", "Asha Jadhav")
        self.toilet("hh-43", p1=datetime.date(2026, 12, 5))
        self.challan("ch-2", number="400", houses=("hh-43",))
        self.refresh()

    def test_challan_count_is_challans_not_papers(self):
        tabs = self.tabs()
        self.assertEqual((tabs["challan"], tabs["agreement"]), (2, 2))

    def test_count_drops_only_when_the_challan_and_its_houses_are_done(self):
        self.decide(self.item(CHALLAN, "ch-1"))
        self.assertEqual(self.tabs()["challan"], 2, "its house still waits for me")
        self.decide(self.item(CHALLAN_HOUSE, "ch-1"))
        self.assertEqual(self.tabs()["challan"], 1)
        self.assertEqual(self.tabs()["agreement"], 2, "agreements are not touched by challan checks")
        self.verify_many(self.item(CHALLAN_HOUSE, "ch-2"), self.item(CHALLAN, "ch-2"))
        self.assertEqual((self.tabs()["challan"], self.tabs()["agreement"]), (0, 2))

    def test_verifying_an_agreement_does_not_change_the_challan_count(self):
        self.decide(self.item(AGREEMENT, "hh-42"))
        tabs = self.tabs()
        self.assertEqual((tabs["challan"], tabs["agreement"]), (2, 1))

    def test_the_counts_are_the_same_on_every_tab_and_status(self):
        self.decide(self.item(CHALLAN, "ch-1"))
        expected = self.tabs()
        for tab in (CHALLAN, AGREEMENT, "monitoring", "factsheet"):
            for status in ("todo", "all", "verified", "recheck", "rejected"):
                self.assertEqual(self.tabs(tab=tab, status=status), expected, (tab, status))

    def test_the_count_matches_the_todo_rows(self):
        self.decide(self.item(CHALLAN, "ch-1"), "reject", points=["CH7"])
        self.assertEqual(self.tabs()["challan"], len(self.rows()))
        self.assertEqual(self.tabs(tab=AGREEMENT)["agreement"], len(self.rows(tab=AGREEMENT)))

    def test_accounts_count_after_the_data_team(self):
        self.as_user(self.accounts)
        self.assertEqual(self.tabs(), {"challan": 0, "agreement": 0, "monitoring": 0, "factsheet": 0})
        self.as_user(self.data)
        self.decide(self.item(CHALLAN, "ch-1"))
        self.as_user(self.accounts)
        self.assertEqual(self.tabs()["challan"], 1)
        self.assertEqual([row["label"] for row in self.rows()], ["Challan 351"])


class MakerCheckerTests(Base):
    def pass_data_level(self):
        data = self.verify_many(self.item(CHALLAN), self.item(CHALLAN_HOUSE))
        self.assertEqual([row["error"] for row in data["results"]], ["", ""])
        self.assertEqual(self.item(CHALLAN).step_order, 2)

    def pass_data_level_by(self, user):
        self.as_user(user)
        self.pass_data_level()

    def refused_at_accounts(self, user):
        challan = self.item(CHALLAN)
        self.as_user(user)
        response = self.decide(challan)
        self.assertEqual(response.status_code, 403)
        self.assertIn("second person", self.json_of(response)["error"])
        response = self.decide(challan, "exception", category="management", comment="Approved by the director")
        self.assertEqual(response.status_code, 403)
        data = self.verify_many(challan)
        self.assertIn("second person", data["results"][0]["error"])
        self.assertEqual((self.item(CHALLAN).status, self.item(CHALLAN).step_order), (WAITING, 2))
        self.assertFalse(self.item_data(challan)["item"]["can"]["decide"])

    def refused_not_their_level(self, user):
        self.as_user(user)
        response = self.decide(self.item(CHALLAN))
        self.assertEqual(response.status_code, 403)
        self.assertIn("waiting for", self.json_of(response)["error"])
        self.assertEqual((self.item(CHALLAN).status, self.item(CHALLAN).step_order), (WAITING, 2))

    def test_superuser_in_the_data_group_does_the_data_level_only(self):
        anita = self.user("anita", "Data", "Thane", superuser=True)
        self.as_user(anita)
        self.pass_data_level()
        self.assertEqual(self.tabs()["challan"], 0)
        self.refused_not_their_level(anita)
        self.as_user(self.accounts)
        self.assertEqual(self.decide(self.item(CHALLAN)).status_code, 200)
        self.assertEqual(self.item(CHALLAN).status, VERIFIED)

    def test_superuser_in_no_group_decides_no_level(self):
        boss = self.user("boss", superuser=True)
        self.as_user(boss)
        self.assertEqual(self.tabs()["challan"], 0)
        response = self.decide(self.item(CHALLAN))
        self.assertEqual(response.status_code, 403)
        self.pass_data_level_by(self.data)
        self.refused_not_their_level(boss)

    def test_superuser_in_the_account_group_does_the_accounts_level_only(self):
        boss = self.user("boss", "Account", "Thane", superuser=True)
        self.as_user(boss)
        self.assertEqual(self.decide(self.item(CHALLAN)).status_code, 403)
        self.pass_data_level_by(self.data)
        self.as_user(boss)
        self.assertEqual(self.decide(self.item(CHALLAN)).status_code, 200)

    def test_one_person_in_both_groups_cannot_pass_both_levels(self):
        both = self.user("both", "Data", "Account", "Thane")
        self.as_user(both)
        self.pass_data_level()
        self.assertEqual(self.tabs()["challan"], 0)
        self.refused_at_accounts(both)

    def test_both_levels_in_one_verify_together_call(self):
        both = self.user("both", "Data", "Account", "Thane")
        self.as_user(both)
        challan, house = self.item(CHALLAN), self.item(CHALLAN_HOUSE)
        body = {"items": [
            dict(id=house.pk, fingerprint=house.fingerprint, step_order=1, seen=[]),
            dict(id=challan.pk, fingerprint=challan.fingerprint, step_order=1, seen=[]),
            dict(id=challan.pk, fingerprint=challan.fingerprint, step_order=2, seen=[]),
        ]}
        data = self.json_of(self.post("verify_json", body))
        self.assertEqual(data["results"][1]["error"], "")
        self.assertIn("second person", data["results"][2]["error"])
        self.assertEqual((self.item(CHALLAN).status, self.item(CHALLAN).step_order), (WAITING, 2))

    def test_reopened_after_passing_still_needs_a_second_person(self):
        boss = self.user("boss", "Data", "Account", "Thane")
        self.as_user(boss)
        self.pass_data_level()
        self.as_user(self.accounts)
        self.decide(self.item(CHALLAN), "reject", points=["CH4"])
        self.as_user(boss)
        self.assertEqual(self.post("reopen_json", {"reason": "Stamp is there, look again"}, self.item(CHALLAN).pk).status_code, 200)
        self.assertEqual(self.decide(self.item(CHALLAN)).status_code, 200, "same level again is fine")
        self.refused_at_accounts(boss)

    def test_the_data_team_user_cannot_decide_at_accounts(self):
        self.pass_data_level()
        other = self.user("other", "Data", "Thane")
        self.as_user(other)
        self.assertEqual(self.decide(self.item(CHALLAN)).status_code, 403)
        self.assertEqual(self.tabs()["challan"], 0)

    def test_my_steps(self):
        anita = self.user("anita", "Data", "Thane", superuser=True)
        cache = steps.chains()
        data_ids = {step.id for chain in cache.values() for step in chain if step.group.name == "Data"}
        self.assertEqual(steps.my_steps(anita, cache), data_ids)
        self.assertEqual(steps.my_steps(self.user("reader", "Thane"), cache), set())
