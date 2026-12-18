"""Re-check: a paper sent back and uploaded again comes back to the first level, marked as a re-check."""

import datetime

from survey.models import Record
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, CHANGED, REJECTED, SENT_AGAIN, VERIFIED, WAITING
from verification.services import facts, mail
from verification.tests.support import NOW

from verification.tests.qa_support import Base


class ChallanRecheckTests(Base):
    def test_challan_sent_back_then_new_photo_is_a_recheck_at_the_first_level(self):
        self.decide(self.item(CHALLAN), "reject", points=["CH7"], comment="Nothing can be read")
        self.assertEqual(self.item(CHALLAN).status, REJECTED)
        self.new_challan_photo("new")
        challan = self.item(CHALLAN)
        self.assertEqual((challan.status, challan.step_order), (SENT_AGAIN, 1))
        rows = self.rows(status="recheck")
        self.assertEqual([row["label"] for row in rows], ["Challan 351"])
        self.assertTrue(rows[0]["recheck"])
        self.assertEqual(rows[0]["todo"], 2, "the challan and its house wait for the data team again")
        self.assertEqual(self.tabs()["challan"], 1)
        data = self.item_data(challan)
        self.assertEqual(data["item"]["status_name"], "Re-check")
        again = data["item"]["recheck"]
        self.assertEqual(set(again), {"sent_back_on", "by", "wrong", "comment", "again_on", "changes", "same_photo"})
        self.assertTrue(again["sent_back_on"])
        self.assertTrue(again["again_on"])
        self.assertEqual((again["by"], again["wrong"], again["comment"]), ("data", ["Blank photo"], "Nothing can be read"))
        self.assertEqual([change["field"] for change in again["changes"]], ["Photos"])
        self.assertIn("new.jpg", again["changes"][0]["after"])
        self.assertFalse(again["same_photo"])
        self.assertTrue(data["item"]["can"]["decide"])

    def test_recheck_shows_in_tasks_mine_and_the_daily_email_says_re_check(self):
        self.decide(self.item(CHALLAN), "reject", points=["CH7"])
        self.new_challan_photo("new")
        html = self.page(tab="mine")
        self.assertIn("<strong>Challan 351</strong>", html)
        self.assertIn("Re-check", html)
        found = mail.due_items([(step, self.city.id) for step in mail.city_steps(self.city.id, None)], None)
        challans = [item for (step, _), items in found.items() for item in items if item.kind == CHALLAN]
        self.assertEqual(len(challans), 1)
        self.assertIn("re-check", mail.why(challans[0], None))

    def test_challan_rejected_at_accounts_comes_again_to_the_data_team(self):
        self.verify_many(self.item(CHALLAN), self.item(CHALLAN_HOUSE))
        self.as_user(self.accounts)
        self.assertEqual(self.decide(self.item(CHALLAN), "reject", points=["CH2"]).status_code, 200)
        self.new_challan_photo("again")
        challan, house = self.item(CHALLAN), self.item(CHALLAN_HOUSE)
        self.assertEqual((challan.status, challan.step_order), (SENT_AGAIN, 1))
        self.assertEqual((house.status, house.step_order), (CHANGED, 1), "the photo on the house line changed too")
        self.assertEqual(self.rows(), [], "Accounts wait for the data team first")
        self.as_user(self.data)
        rows = self.rows(status="recheck")
        self.assertEqual((len(rows), rows[0]["todo"]), (1, 2))
        again = self.item_data(challan)["item"]["recheck"]
        self.assertEqual((again["by"], again["wrong"]), ("accounts", ["Number on the challan differs from the number entered"]))

    def test_same_photo_with_another_field_changed_is_flagged_as_the_same_photo(self):
        self.decide(self.item(CHALLAN), "reject", points=["CH2"], comment="Number is wrong on the form")
        paper = Record.objects.get(external_id="ch-1")
        self.replace(paper, facts.NUMBER, "352")
        self.refresh(NOW + datetime.timedelta(days=1))
        challan = self.item(CHALLAN)
        self.assertEqual(challan.status, SENT_AGAIN)
        again = self.item_data(challan)["item"]["recheck"]
        self.assertTrue(again["same_photo"])
        self.assertEqual([change["field"] for change in again["changes"]], ["Challan number"])

    def test_photo_put_back_unchanged_after_a_new_upload_returns_to_sent_back(self):
        original = self.item(CHALLAN).facts["photos"][0]["url"]
        self.decide(self.item(CHALLAN), "reject", points=["CH7"])
        self.new_challan_photo("new")
        self.assertEqual(self.item(CHALLAN).status, SENT_AGAIN)
        paper = Record.objects.get(external_id="ch-1")
        self.replace(paper, facts.CHALLAN_PHOTO, original)
        self.refresh(NOW + datetime.timedelta(days=2))
        challan = self.item(CHALLAN)
        self.assertEqual(challan.status, REJECTED, "the very photo that was sent back is not a re-check")
        self.assertIsNone(self.item_data(challan)["item"].get("recheck"))
        self.assertEqual(self.rows(status="recheck"), [])
        response = self.decide(self.item(CHALLAN_HOUSE))
        self.assertEqual(response.status_code, 403, "the challan is sent back again, so its houses are held")

    def test_refresh_with_no_change_leaves_a_sent_back_challan_sent_back(self):
        self.decide(self.item(CHALLAN), "reject", points=["CH7"])
        self.refresh(NOW + datetime.timedelta(days=1))
        self.assertEqual(self.item(CHALLAN).status, REJECTED)
        self.assertEqual(self.rows(status="recheck"), [])

    def test_sent_back_twice_the_recheck_shows_the_latest(self):
        self.decide(self.item(CHALLAN), "reject", points=["CH7"], comment="First time: blank")
        self.new_challan_photo("second", days=1)
        self.decide(self.item(CHALLAN), "reject", points=["CH1"], comment="Second time: too dark")
        self.new_challan_photo("third", days=2)
        challan = self.item(CHALLAN)
        self.assertEqual((challan.status, challan.step_order), (SENT_AGAIN, 1))
        again = self.item_data(challan)["item"]["recheck"]
        self.assertEqual((again["wrong"], again["comment"]), (["Photo is blurred, dark or cut off"], "Second time: too dark"))
        self.assertIn("second.jpg", again["changes"][0]["before"])
        self.assertIn("third.jpg", again["changes"][0]["after"])
        self.assertTrue(again["again_on"].startswith("20-12-2026"), again["again_on"])

    def test_recheck_verified_then_leaves_the_recheck_list(self):
        self.decide(self.item(CHALLAN), "reject", points=["CH7"])
        self.new_challan_photo("new")
        self.verify_many(self.item(CHALLAN), self.item(CHALLAN_HOUSE))
        self.assertEqual(self.item(CHALLAN).status, WAITING)
        self.assertEqual(self.item(CHALLAN).step_order, 2)
        self.assertEqual(self.rows(status="recheck"), [])
        self.assertIsNone(self.item_data(self.item(CHALLAN))["item"]["recheck"])
        self.assertEqual(self.item_data(self.item(CHALLAN))["item"]["status_name"], "Waiting")


class AgreementRecheckTests(Base):
    def test_agreement_sent_back_then_new_photo_is_a_recheck(self):
        response = self.decide(self.item(AGREEMENT), "reject", points=["AG6"], comment="Front side is blank")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.tabs(tab=AGREEMENT)["agreement"], 0)
        self.new_agreement_photo("front-new")
        agreement = self.item(AGREEMENT)
        self.assertEqual((agreement.status, agreement.step_order), (SENT_AGAIN, 1))
        rows = self.rows(tab=AGREEMENT, status="recheck")
        self.assertEqual([row["label"] for row in rows], ["Agreement, house 42"])
        self.assertTrue(rows[0]["recheck"])
        self.assertEqual(self.tabs(tab=AGREEMENT)["agreement"], 1)
        data = self.item_data(agreement)
        again = data["item"]["recheck"]
        self.assertEqual(data["item"]["status_name"], "Re-check")
        self.assertEqual((again["by"], again["wrong"], again["comment"], again["same_photo"]),
                         ("data", ["Blank photo"], "Front side is blank", False))
        self.assertEqual([change["field"] for change in again["changes"]], ["Photos"])
        self.assertIn("Agreement, house 42", self.page(tab="mine"))

    def test_agreement_rejection_does_not_touch_the_challan(self):
        self.decide(self.item(AGREEMENT), "reject", points=["AG6"])
        self.assertEqual(self.decide(self.item(CHALLAN_HOUSE)).status_code, 200)
        self.assertEqual(self.decide(self.item(CHALLAN)).status_code, 200)
        self.assertEqual(self.item(CHALLAN).step_order, 2)
        self.assertEqual(self.item(CHALLAN_HOUSE).status, VERIFIED)
        self.assertEqual(self.tabs()["challan"], 0)
        self.assertEqual(self.rows(status="rejected"), [], "an agreement sent back is not a challan sent back")

    def test_rejecting_a_challan_does_not_reject_its_agreements(self):
        self.decide(self.item(CHALLAN), "reject", points=["CH7"])
        self.assertEqual(self.item(AGREEMENT).status, WAITING)
        self.assertEqual(self.tabs(tab=AGREEMENT)["agreement"], 1)
        self.assertEqual(self.decide(self.item(AGREEMENT)).status_code, 200)
