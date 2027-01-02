"""Check now on a bill: an ordinary verification at the level the challan waits at, for those who hold that level."""

from unittest import mock

from django.urls import reverse

from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, VERIFIED, WAITING, Event, Item, Step
from verification.services import decide
from verification.tests.support import Case

UNMONITORED = "verification.services.monitoring.unmonitored_on_challan"


class DirectCase(Case):
    """Challan ch-1 has passed the data team; house hh-1 is verified, hh-2 is stopped by the system."""

    def setUp(self):
        super().setUp()
        self.challan = self.item(CHALLAN, "ch-1", step_order=2)
        self.house = self.item(CHALLAN_HOUSE, "ch-1", "hh-1")
        self.other = self.item(CHALLAN_HOUSE, "ch-1", "hh-2", findings=[{"code": "S10", "text": "Not in the synced copy",
                                                                         "stop": True}])
        self.agreement = self.item(AGREEMENT, "hh-1", "hh-1")
        patcher = mock.patch(UNMONITORED, return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def item(self, kind, record, house="", findings=(), step_order=1):
        return Item.objects.create(kind=kind, slum=self.slum, city=self.city, record_uuid=record, household_uuid=house,
                                   status=WAITING, step_order=step_order, fingerprint="f", findings=list(findings))

    def refused(self, status, user, item=None, fingerprint="f", **extra):
        with self.assertRaises(decide.Refused) as caught:
            decide.verify_direct(user, (item or self.challan).id, fingerprint, **extra)
        self.assertEqual(caught.exception.status, status, str(caught.exception))
        return str(caught.exception)

    def status(self, item):
        item.refresh_from_db()
        return item.status, item.step_order


class DirectCheckTests(DirectCase):
    def test_accounts_verify_the_challan_at_their_level(self):
        result = decide.verify_direct(self.accounts, self.challan.id, "f")
        self.assertEqual(self.status(self.challan), (VERIFIED, 2))
        event = Event.objects.get(item=self.challan)
        self.assertEqual((event.kind, event.user, event.step_name, event.step_order), ("verified", self.accounts, "Accounts", 2))
        self.assertEqual((result["done"], result["waiting_for"]), (True, ""))

    def test_house_lines_of_another_level_are_left_alone_and_named(self):
        result = decide.verify_direct(self.accounts, self.challan.id, "f")
        self.assertEqual(sorted(line.household_uuid for line in result["left"]), ["hh-1", "hh-2"])
        self.assertEqual(self.status(self.house), (WAITING, 1))
        self.assertFalse(Event.objects.filter(item=self.house).exists())

    def test_before_their_turn_accounts_are_refused_and_told_who_it_waits_for(self):
        Item.objects.filter(pk=self.challan.pk).update(step_order=1)
        self.assertEqual(self.refused(403, self.accounts), "Waiting for the data team.")
        self.assertEqual(self.status(self.challan), (WAITING, 1))

    def test_the_data_team_checks_at_its_own_level_with_the_houses_and_moves_it_one_level(self):
        Item.objects.filter(pk=self.challan.pk).update(step_order=1)
        result = decide.verify_direct(self.data, self.challan.id, "f")
        self.assertEqual((self.status(self.challan), self.status(self.house)), ((WAITING, 2), (VERIFIED, 1)))
        self.assertEqual([line.household_uuid for line in result["left"]], ["hh-2"], "the system stops this one")
        self.assertEqual((result["done"], result["waiting_for"]), (False, "Accounts"))

    def test_a_second_accounts_level_still_has_to_look(self):
        Step.objects.create(kind=CHALLAN, order=3, name="Accounts 2", group=Step.objects.get(kind=CHALLAN, order=2).group)
        result = decide.verify_direct(self.accounts, self.challan.id, "f")
        self.assertEqual((self.status(self.challan), result["done"], result["waiting_for"]), ((WAITING, 3), False, "Accounts 2"))
        self.assertIn("second person", self.refused(403, self.accounts))

    def test_agreements_are_never_touched(self):
        decide.verify_direct(self.accounts, self.challan.id, "f")
        self.assertEqual(self.status(self.agreement), (WAITING, 1))

    def test_only_a_challan_can_be_checked_from_a_bill(self):
        self.refused(400, self.accounts, self.agreement)

    def test_a_changed_paper_is_refused(self):
        self.refused(409, self.accounts, fingerprint="old")

    def test_findings_must_be_seen(self):
        Item.objects.filter(pk=self.challan.pk).update(findings=[{"code": "S4", "text": "Same number twice", "stop": False}])
        self.refused(400, self.accounts)
        decide.verify_direct(self.accounts, self.challan.id, "f", seen=["S4"])

    def test_house_findings_must_be_seen_too(self):
        Item.objects.filter(pk=self.challan.pk).update(step_order=1)
        Item.objects.filter(pk=self.house.pk).update(findings=[{"code": "S13", "text": "Dates differ", "stop": False}])
        self.refused(400, self.data)
        decide.verify_direct(self.data, self.challan.id, "f", seen=["S13"])

    def test_a_challan_verifies_without_monitoring_by_default(self):
        with mock.patch(UNMONITORED, return_value=["415"]):
            decide.verify_direct(self.accounts, self.challan.id, "f")
        self.assertEqual(self.status(self.challan)[0], VERIFIED)

    def test_a_level_set_to_need_monitoring_still_refuses(self):
        Step.objects.filter(kind=CHALLAN, order=2).update(needs_monitoring=True)
        with mock.patch(UNMONITORED, return_value=["415"]):
            self.assertIn("415", self.refused(400, self.accounts))

    def test_user_of_another_city_is_refused(self):
        self.refused(403, self.user("pune-acc", "Account", "Pune"))

    def test_already_decided_challan_is_refused(self):
        decide.verify_direct(self.accounts, self.challan.id, "f")
        self.refused(409, self.accounts)


class DirectBlockerTests(DirectCase):
    def test_nothing_blocks_a_challan_at_the_users_level(self):
        self.assertEqual(decide.direct_blockers(self.accounts, self.challan), [])

    def test_everyone_else_is_told_who_it_waits_for(self):
        self.assertEqual(decide.direct_blockers(self.data, self.challan),
                         [{"text": "Waiting for Accounts.", "houses": [], "waiting_for": "Accounts"}])

    def test_missing_monitoring_names_the_houses(self):
        Step.objects.filter(kind=CHALLAN, order=2).update(needs_monitoring=True)
        with mock.patch(UNMONITORED, return_value=["1164", "209"]):
            found = decide.direct_blockers(self.accounts, self.challan)
        self.assertEqual(found[0]["houses"], ["1164", "209"])
        self.assertIn("monitoring visit", found[0]["text"])

    def test_a_decided_or_stopped_challan_says_so(self):
        Item.objects.filter(pk=self.challan.pk).update(findings=[{"code": "S1", "text": "No photo", "stop": True}])
        self.challan.refresh_from_db()
        self.assertIn("No photo", decide.direct_blockers(self.accounts, self.challan)[0]["text"])
        Item.objects.filter(pk=self.challan.pk).update(status=VERIFIED)
        self.challan.refresh_from_db()
        self.assertIn("already", decide.direct_blockers(self.accounts, self.challan)[0]["text"])

    def test_endpoint_answers_for_the_users_city_only(self):
        self.client.force_login(self.accounts)
        response = self.client.get(reverse("verification:direct_check_json", args=[self.challan.pk]))
        self.assertEqual(response.json(), {"blockers": [], "done": False, "waiting_for": "Accounts"})
        self.client.force_login(self.user("pune-acc", "Account", "Pune"))
        self.assertEqual(self.client.get(reverse("verification:direct_check_json", args=[self.challan.pk])).status_code, 404)
