"""Holding: while a challan is sent back, the houses written on it wait for it to come again."""

import datetime

from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from notification.models import EmailPurpose
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, REJECTED, SENT_AGAIN, VERIFIED, WAITING, Item
from verification.services import decide, mail, steps

from verification.tests.qa_support import Base
from verification.tests.support import NOW


class HoldingTests(Base):
    def setUp(self):
        super().setUp()
        self.household("hh-43", "43", "Asha Jadhav")
        self.toilet("hh-43", p1=datetime.date(2026, 12, 5))
        self.challan("ch-2", number="400", houses=("hh-43",))
        self.refresh()

    def house(self, challan="ch-1", house="hh-42"):
        return self.item(CHALLAN_HOUSE, challan, house)

    def reject_challan(self, uuid="ch-1"):
        response = self.decide(self.item(CHALLAN, uuid), "reject", points=["CH7"])
        self.assertEqual(response.status_code, 200)

    def due_houses(self):
        found = mail.due_items([(step, self.city.id) for step in mail.city_steps(self.city.id, None)], None)
        return sorted((item.record_uuid, item.household_uuid) for items in found.values() for item in items
                      if item.kind == CHALLAN_HOUSE)

    def test_houses_of_a_sent_back_challan_cannot_be_verified_or_rejected(self):
        self.reject_challan()
        for action, extra in (("verify", {}), ("reject", {"points": ["HS1"]}),
                              ("exception", {"category": "other", "comment": "Paper lost in the rain"})):
            response = self.decide(self.house(), action, **extra)
            self.assertEqual(response.status_code, 403, action)
            self.assertIn("challan was sent back", self.json_of(response)["error"])
        self.assertEqual(self.house().status, WAITING)

    def test_verify_together_refuses_the_held_house_and_passes_the_others(self):
        self.reject_challan()
        data = self.verify_many(self.house(), self.house("ch-2", "hh-43"), self.item(AGREEMENT, "hh-42"))
        self.assertIn("challan was sent back", data["results"][0]["error"])
        self.assertEqual([row["error"] for row in data["results"][1:]], ["", ""])
        self.assertEqual(self.house().status, WAITING)
        self.assertEqual(self.house("ch-2", "hh-43").status, VERIFIED)

    def test_held_houses_leave_counts_tasks_and_the_daily_email(self):
        self.assertEqual(self.tabs()["challan"], 2)
        self.reject_challan()
        self.assertEqual(self.tabs()["challan"], 1, "only challan 400 waits for me")
        rows = self.rows(status="all")
        mine = {row["label"]: row["todo"] for row in rows}
        self.assertEqual(mine, {"Challan 351": 0, "Challan 400": 2})
        html = self.page(tab="mine")
        self.assertNotIn("<strong>Challan 351</strong>", html)
        self.assertNotIn("House 42 on challan 351", self.page(tab="mine", one="1"))
        self.assertEqual(self.due_houses(), [("ch-2", "hh-43")])

    def test_item_json_shows_the_house_as_held(self):
        self.reject_challan()
        data = self.item_data(self.house())
        self.assertTrue(data["item"]["held"])
        self.assertFalse(data["item"]["can"]["decide"])
        self.assertEqual(data["item"]["can"]["why"], steps.HELD)
        self.assertFalse(self.item_data(self.house("ch-2", "hh-43"))["item"]["held"])

    def test_held_for_a_reader_with_no_level(self):
        self.reject_challan()
        self.as_user(self.user("reader", "Thane"))
        data = self.item_data(self.house())
        self.assertFalse(data["item"]["can"]["decide"])

    def test_houses_free_again_when_the_challan_comes_again(self):
        self.reject_challan()
        self.new_challan_photo("again")
        self.assertEqual(self.item(CHALLAN, "ch-1").status, SENT_AGAIN)
        self.assertFalse(self.item_data(self.house())["item"]["held"])
        self.assertEqual(self.tabs()["challan"], 2)
        self.assertIn(("ch-1", "hh-42"), self.due_houses())
        self.assertEqual(self.decide(self.house()).status_code, 200)
        self.assertEqual(self.house().status, VERIFIED)

    def test_houses_free_again_when_the_challan_is_reopened(self):
        self.reject_challan()
        self.assertEqual(self.post("reopen_json", {"reason": "Rejected by mistake, looking again"},
                                   self.item(CHALLAN, "ch-1").pk).status_code, 200)
        self.assertEqual(self.decide(self.house()).status_code, 200)

    def test_a_house_sent_back_as_not_on_it_does_not_hold_the_challan(self):
        self.assertEqual(self.decide(self.house(), "reject", points=["HS1"]).status_code, 200)
        self.assertEqual(self.house().status, REJECTED)
        self.assertEqual(self.decide(self.item(CHALLAN, "ch-1")).status_code, 200)
        self.assertEqual(self.item(CHALLAN, "ch-1").step_order, 2)
        self.assertEqual(self.tabs()["challan"], 1, "challan 351 left my list; 400 still waits")
        row = [row for row in self.rows(status="rejected")]
        self.assertEqual([entry["label"] for entry in row], ["Challan 351"])
        html = self.page(tab="sent_back")
        self.assertIn("<strong>Challan 351</strong>", html)
        self.assertIn("Sent back", html)
        self.as_user(self.accounts)
        self.assertEqual(self.tabs()["challan"], 1)
        self.assertEqual(self.decide(self.item(CHALLAN, "ch-1")).status_code, 200)
        self.assertEqual(self.item(CHALLAN, "ch-1").status, VERIFIED)

    def test_challan_sent_back_by_accounts_after_the_data_team_passed_it_and_its_houses(self):
        self.verify_many(self.item(CHALLAN, "ch-1"), self.house())
        self.as_user(self.accounts)
        self.assertEqual(self.decide(self.item(CHALLAN, "ch-1"), "reject", points=["CH1"]).status_code, 200)
        self.assertEqual(self.tabs()["challan"], 0)
        self.as_user(self.data)
        self.assertEqual(self.tabs()["challan"], 1, "only challan 400")
        self.assertEqual(self.house().status, VERIFIED)
        self.new_challan_photo("clear")
        challan, house = self.item(CHALLAN, "ch-1"), self.house()
        self.assertEqual((challan.status, challan.step_order, house.step_order), (SENT_AGAIN, 1, 1))
        self.assertTrue(house.is_open)
        rows = {row["label"]: row["todo"] for row in self.rows(status="all")}
        self.assertEqual(rows["Challan 351"], 2)
        self.assertEqual(self.decide(house).status_code, 200)


@override_settings(DEBUG=False, BASE_APP_URL="https://app.test")
class HoldingMailTests(Base):
    def setUp(self):
        super().setUp()
        call_command("seed_notification_config", stdout=open("/dev/null", "w"))
        EmailPurpose.objects.filter(key=mail.DAILY).update(is_active=True)

    def waiting(self):
        since = timezone.now() - datetime.timedelta(days=30)
        return sum(context["waiting"] for _, _, context in mail.daily_mails(since))

    def test_the_daily_email_does_not_count_held_houses(self):
        before = self.waiting()
        decide.reject(self.data, self.item(CHALLAN).pk, self.item(CHALLAN).fingerprint, 1, points=["CH7"])
        self.assertEqual(self.waiting(), before - 2, "the challan and its held house are no longer waiting")


class HeldOverdueTests(Base):
    def test_a_sent_back_challan_is_not_overdue_because_of_its_held_houses(self):
        self.decide(self.item(CHALLAN), "reject", points=["CH7"])
        Item.objects.filter(kind=CHALLAN_HOUSE).update(due_since=timezone.now() - datetime.timedelta(days=30))
        rows = self.rows(status="overdue")
        self.assertEqual(rows, [], "nothing on challan 351 can be checked until it comes again")
        row, = self.rows(status="rejected")
        self.assertFalse(row["overdue"])

    def test_houses_of_a_challan_that_comes_again_are_not_overdue_at_once(self):
        self.decide(self.item(CHALLAN), "reject", points=["CH7"])
        Item.objects.filter(kind=CHALLAN_HOUSE).update(due_since=timezone.now() - datetime.timedelta(days=30))
        self.new_challan_photo("again", days=(timezone.now() - NOW).days)
        house = self.item(CHALLAN_HOUSE)
        self.assertTrue(house.is_open)
        self.assertFalse(self.item_data(house)["item"]["overdue"],
                         "the house waited only because the challan was sent back; it is due from the new upload")
        row, = self.rows(status="recheck")
        self.assertFalse(row["overdue"])
