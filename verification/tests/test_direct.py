from unittest import mock

from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, VERIFIED, WAITING, Event, Item
from verification.services import decide
from verification.tests.support import Case


class DirectCheckTests(Case):
    def setUp(self):
        super().setUp()
        self.challan = self.item(CHALLAN, "ch-1")
        self.house = self.item(CHALLAN_HOUSE, "ch-1", "hh-1")
        self.other = self.item(CHALLAN_HOUSE, "ch-1", "hh-2", findings=[{"code": "S10", "text": "Not in the synced copy",
                                                                         "stop": True}])
        self.agreement = self.item(AGREEMENT, "hh-1", "hh-1")
        patcher = mock.patch("verification.services.monitoring.unmonitored_on_challan", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def item(self, kind, record, house="", findings=()):
        return Item.objects.create(kind=kind, slum=self.slum, city=self.city, record_uuid=record, household_uuid=house,
                                   status=WAITING, step_order=1, fingerprint="f", findings=list(findings))

    def test_accounts_pass_the_challan_and_its_houses_at_every_level(self):
        result = decide.verify_direct(self.accounts, self.challan.id, "f")
        for item in (self.challan, self.house):
            item.refresh_from_db()
            self.assertEqual(item.status, VERIFIED)
            self.assertEqual(Event.objects.get(item=item, kind="verified_direct").user, self.accounts)
        self.assertEqual([entry.household_uuid for entry in result["left"]], ["hh-2"])

    def test_agreements_are_never_touched(self):
        decide.verify_direct(self.accounts, self.challan.id, "f")
        self.agreement.refresh_from_db()
        self.assertEqual(self.agreement.status, WAITING)

    def test_a_house_with_a_stop_stays_open(self):
        decide.verify_direct(self.accounts, self.challan.id, "f")
        self.other.refresh_from_db()
        self.assertEqual(self.other.status, WAITING)

    def test_only_the_accounts_level_group_may_do_it(self):
        with self.assertRaises(decide.Refused) as refused:
            decide.verify_direct(self.data, self.challan.id, "f")
        self.assertEqual(refused.exception.status, 403)

    def test_only_a_challan_can_be_verified_directly(self):
        with self.assertRaises(decide.Refused):
            decide.verify_direct(self.accounts, self.agreement.id, "f")

    def test_a_changed_paper_is_refused(self):
        with self.assertRaises(decide.Refused) as refused:
            decide.verify_direct(self.accounts, self.challan.id, "old")
        self.assertEqual(refused.exception.status, 409)

    def test_findings_must_be_seen(self):
        Item.objects.filter(pk=self.challan.pk).update(findings=[{"code": "S4", "text": "Same number twice", "stop": False}])
        with self.assertRaises(decide.Refused):
            decide.verify_direct(self.accounts, self.challan.id, "f")
        decide.verify_direct(self.accounts, self.challan.id, "f", seen=["S4"])

    def test_a_challan_verifies_without_monitoring_by_default(self):
        with mock.patch("verification.services.monitoring.unmonitored_on_challan", return_value=["415"]):
            decide.verify_direct(self.accounts, self.challan.id, "f")
        self.challan.refresh_from_db()
        self.assertEqual(self.challan.status, VERIFIED)

    def test_a_level_set_to_need_monitoring_still_refuses(self):
        from verification.models import Step
        Step.objects.filter(kind=CHALLAN, order=2).update(needs_monitoring=True)
        with mock.patch("verification.services.monitoring.unmonitored_on_challan", return_value=["415"]):
            with self.assertRaises(decide.Refused):
                decide.verify_direct(self.accounts, self.challan.id, "f")

    def test_user_of_another_city_is_refused(self):
        stranger = self.user("pune-acc", "Account", "Pune")
        with self.assertRaises(decide.Refused) as refused:
            decide.verify_direct(stranger, self.challan.id, "f")
        self.assertEqual(refused.exception.status, 403)

    def test_already_decided_challan_is_refused(self):
        decide.verify_direct(self.accounts, self.challan.id, "f")
        with self.assertRaises(decide.Refused) as refused:
            decide.verify_direct(self.accounts, self.challan.id, "f")
        self.assertEqual(refused.exception.status, 409)


class DirectHouseFindingTests(DirectCheckTests):
    def test_house_findings_must_be_seen_too(self):
        Item.objects.filter(pk=self.house.pk).update(findings=[{"code": "S13", "text": "Dates differ", "stop": False}])
        with self.assertRaises(decide.Refused):
            decide.verify_direct(self.accounts, self.challan.id, "f")
        decide.verify_direct(self.accounts, self.challan.id, "f", seen=["S13"])


class DirectBlockerTests(DirectCheckTests):
    def test_nothing_blocks_an_open_challan_for_accounts(self):
        self.assertEqual(decide.direct_blockers(self.accounts, self.challan), [])

    def test_the_data_team_is_told_who_may_do_it(self):
        found = decide.direct_blockers(self.data, self.challan)
        self.assertEqual(len(found), 1)
        self.assertIn("verify a challan directly", found[0]["text"])

    def test_missing_monitoring_names_the_houses(self):
        from verification.models import Step
        Step.objects.filter(kind=CHALLAN, order=2).update(needs_monitoring=True)
        with mock.patch("verification.services.monitoring.unmonitored_on_challan", return_value=["1164", "209"]):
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
        from django.urls import reverse
        self.client.force_login(self.accounts)
        response = self.client.get(reverse("verification:direct_check_json", args=[self.challan.pk]))
        self.assertEqual(response.json(), {"blockers": []})
