"""The result of an agreement's check is written into AVNI, where the Tracking form waits for it."""

import copy
import datetime
import json
from unittest import mock

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from avni import paths
from sanitation_desk.services import old_date
from sanitation_desk.tests import support as desk
from verification.models import AGREEMENT, CHALLAN, CHANGED, REJECTED, VERIFIED, AgreementCheck
from verification.services import agreement_check as check
from verification.services import decide, form_history, steps
from verification.tests.support import DAY, NOW, Case, moment

PHOTO = "https://s3.ap-south-1.amazonaws.com/media/hh-42-{}.jpg"
ENTRY = paths.program_encounter("toilet-hh-42")


class AvniApi(desk.FakeApi):
    """A fake AVNI that replaces the entry on PUT, as the real one does."""

    answer = None

    def reserve(self, count):
        self.reserved = count

    def put(self, path, body, timeout=None):
        self.writes.append(("PUT", path, copy.deepcopy(body)))
        if self.answer is not None:
            return self.answer
        self.routes[path]["observations"] = dict(body["observations"])
        self.routes[path]["audit"]["Last modified at"] = timezone.now().isoformat()
        return desk.FakeResponse(200, {})


@override_settings(AGREEMENT_CHECK_FROM="2026-12-01", SANITATION_DESK_WRITES_ENABLED=True)
class CheckCase(Case):
    def setUp(self):
        super().setUp()
        desk.make_tracking_form()
        self.household()
        self.entry = self.toilet(p1=DAY(2026, 12, 5))
        self.refresh()
        live = desk.tracking_entry("toilet-hh-42", "hh-42")
        live["observations"].update({"Date of agreement": "2026-12-01T18:30:00.000Z", "Photo of Agreement - Front": PHOTO.format("front"),
                                     "Photo of Agreement - Back": PHOTO.format("back")})
        self.api = AvniApi({ENTRY: live})

    @property
    def held(self):
        return self.api.routes[ENTRY]["observations"]

    def verify(self, days=0):
        item = self.item(AGREEMENT)
        for step in steps.chain(AGREEMENT, item.city_id):
            item = self.item(AGREEMENT)
            decide.verify(self.data, item.pk, item.fingerprint, step.order, days=days)
        return self.item(AGREEMENT)

    def reject(self, comment="The signature is missing"):
        item = self.item(AGREEMENT)
        decide.reject(self.data, item.pk, item.fingerprint, item.step_order, comment=comment)

    def row(self):
        return AgreementCheck.objects.get()

    def send(self):
        return check.send(self.row(), api=self.api)


class WriteTests(CheckCase):
    def test_verified_with_days_is_written_and_nothing_else_changes(self):
        before = copy.deepcopy(self.held)
        self.assertEqual(self.verify(days=3).status, VERIFIED)
        self.assertEqual(self.api.writes, [])
        self.assertTrue(self.send(), self.row().error)
        until = old_date.until(3)
        self.assertEqual((self.held[check.STATUS], self.held[old_date.FLAG]), ("Verified", until.isoformat()))
        self.assertNotIn(check.REASON, self.held)
        groups = ("Phase 1 material quantities",)
        self.assertEqual({k: v for k, v in before.items() if k not in groups},
                         {k: v for k, v in self.held.items() if k not in groups + (check.STATUS, old_date.FLAG)})
        self.assertEqual(self.held["Phase 1 material quantities"], {"Number of bricks given": 180, "Number of cement bags given": 4})
        told = self.item(AGREEMENT).events.get(kind="told_avni")
        self.assertIn(until.strftime("%d-%m-%Y"), told.comment)
        self.assertTrue(self.send())
        self.assertEqual(len(self.api.writes), 1)

    def test_no_days_leaves_the_date_rule_alone_and_a_longer_lift_stays(self):
        self.verify()
        self.assertTrue(self.send())
        self.assertNotIn(old_date.FLAG, self.held)
        decide.reopen(self.data, self.item(AGREEMENT).pk, "Look at the photo again")
        later = old_date.until(20).isoformat()
        self.held[old_date.FLAG] = later
        self.verify(days=2)
        self.assertTrue(self.send())
        self.assertEqual(self.held[old_date.FLAG], later)

    def test_sent_back_gives_the_reason_and_verified_later_takes_it_away(self):
        self.reject()
        self.assertTrue(self.send())
        self.assertEqual((self.held[check.STATUS], self.held[check.REASON]), ("Sent back", "The signature is missing"))
        decide.reopen(self.data, self.item(AGREEMENT).pk, "The signature is there after all")
        self.assertTrue(self.send())
        self.assertEqual(self.held[check.STATUS], check.IS_WAITING)
        self.verify()
        self.assertTrue(self.send())
        self.assertEqual(self.held[check.STATUS], "Verified")
        self.assertNotIn(check.REASON, self.held)

    def test_our_own_write_is_not_shown_as_the_team_saving_again(self):
        self.reject()
        self.send()
        item = self.item(AGREEMENT)
        item.info = dict(item.info, saved=self.row().avni_modified.isoformat())
        self.assertIsNone(form_history.saved_again(item))
        item.info["saved"] = (self.row().avni_modified + datetime.timedelta(minutes=5)).isoformat()
        self.assertIsNotNone(form_history.saved_again(item))

    def test_an_agreement_changed_meanwhile_is_not_called_verified(self):
        self.verify()
        self.held["Photo of Agreement - Front"] = "https://s3.ap-south-1.amazonaws.com/media/other.jpg"
        self.assertFalse(self.send())
        self.assertEqual(self.api.writes, [])
        self.assertIn("changed in AVNI", self.row().error)

    def test_what_avni_refuses_or_does_not_answer_stays_due(self):
        self.verify()
        self.api.answer = desk.FakeResponse(400, {"message": "no"})
        self.assertFalse(self.send())
        self.assertIsNone(self.row().sent_on)
        self.api.answer = desk.FakeResponse(200, {})       # accepted, but not kept
        self.assertFalse(self.send())
        self.assertIn("does not hold", self.row().error)
        self.api.answer = None
        with mock.patch.object(self.api, "get_json", side_effect=OSError("no answer")):
            self.assertFalse(self.send())
        self.assertTrue(self.send())
        self.assertEqual(self.item(AGREEMENT).events.filter(kind="told_avni").count(), 1)

    def test_another_or_a_voided_entry_is_never_written(self):
        self.verify()
        for change in ({"Subject ID": "hh-9"}, {"Voided": True}, {"Encounter type": "Daily Reporting"}, {"ID": "x"}):
            kept = self.api.routes[ENTRY]
            self.api.routes[ENTRY] = dict(kept, **change)
            self.assertFalse(self.send(), change)
            self.api.routes[ENTRY] = kept
        self.assertEqual(self.api.writes, [])

    def test_switched_off_nothing_is_noted_or_sent(self):
        with override_settings(AGREEMENT_CHECK_FROM=None):
            self.verify(days=2)
            self.assertEqual(AgreementCheck.objects.count(), 0)
            self.assertEqual(check.nightly(self.api), 0)
        with override_settings(SANITATION_DESK_WRITES_ENABLED=False):
            check.nightly(self.api)
            self.assertFalse(self.send())
        self.assertEqual(self.row().error, check.OFF)
        self.assertEqual(self.api.writes, [])

    def test_days_are_zero_to_five(self):
        self.assertEqual([check.days_from(v) for v in (None, "", 0, "5", 3)], [0, 0, 0, 5, 3])
        self.assertEqual([check.days_from(v) for v in (6, -1, "1.5", True, "x", [1], {})], [None] * 7)
        item = self.item(AGREEMENT)
        with self.assertRaises(decide.Refused):
            decide.verify(self.data, item.pk, item.fingerprint, 1, days=6)
        self.assertNotEqual(self.item(AGREEMENT).status, VERIFIED)

    def test_the_oldest_day_the_form_takes_by_itself(self):
        days = {DAY(2027, 1, 4): DAY(2027, 1, 1), DAY(2027, 1, 3): DAY(2027, 1, 1), DAY(2027, 1, 2): DAY(2027, 1, 1), DAY(2027, 1, 6): DAY(2027, 1, 5)}
        self.assertEqual({day: check.oldest_day(day) for day in days}, days)


class NightTests(CheckCase):
    def test_a_changed_agreement_waits_again(self):
        self.verify()
        self.send()
        self.replace(self.entry, "Photo of Agreement - Front", "https://s3.ap-south-1.amazonaws.com/media/new.jpg")
        self.refresh(NOW + datetime.timedelta(days=1))
        self.assertEqual(self.item(AGREEMENT).status, CHANGED)
        self.assertEqual(check.nightly(self.api), 1)
        self.assertEqual(self.held[check.STATUS], check.IS_WAITING)

    def test_a_phone_that_undid_the_write_gets_it_again_with_the_same_last_day(self):
        self.verify(days=4)
        self.send()
        until = self.held[old_date.FLAG]
        self.assertEqual(check.nightly(self.api), 0)
        for name in (check.STATUS, old_date.FLAG):
            self.held.pop(name)
        self.entry.last_modified_at = self.row().avni_modified + datetime.timedelta(hours=1)
        self.entry.save()
        self.assertEqual(check.nightly(self.api), 1)
        self.assertEqual((self.held[check.STATUS], self.held[old_date.FLAG]), ("Verified", until))

    def test_decisions_from_before_the_switch(self):
        with override_settings(AGREEMENT_CHECK_FROM=None):
            self.reject()
        with override_settings(AGREEMENT_CHECK_FROM="2026-12-20"):      # an older agreement: only what blocks is told
            self.assertEqual(check.nightly(self.api), 1)
        self.assertEqual(self.held[check.STATUS], "Sent back")

    def test_an_older_agreement_that_waits_is_held_until_it_is_verified(self):
        with override_settings(AGREEMENT_CHECK_FROM="2026-12-20"):
            self.assertEqual(check.nightly(self.api), 1)
            self.assertEqual(self.held[check.STATUS], check.IS_WAITING)
            self.assertEqual(check.nightly(self.api), 0)
            self.verify()
            self.assertTrue(self.send())
            self.assertEqual(self.held[check.STATUS], "Verified")

    def test_a_recent_agreement_that_waits_is_not_written(self):
        self.assertEqual(check.nightly(self.api), 0)

    def test_an_older_cancelled_agreement_is_not_held(self):
        item = self.item(AGREEMENT)
        item.facts["is_cancelled"] = True
        item.save()
        with override_settings(AGREEMENT_CHECK_FROM="2026-12-20"):
            self.assertEqual(check.nightly(self.api), 0)

    def test_an_older_verified_agreement_is_left_alone(self):
        with override_settings(AGREEMENT_CHECK_FROM="2026-12-20"):
            self.verify()
            self.assertEqual(AgreementCheck.objects.count(), 0)
            self.assertEqual(check.nightly(self.api), 0)

    def test_the_old_form_is_told_too_but_needs_no_days(self):
        desk.make_daily_form()
        self.daily_house("7")
        self.refresh()
        live = desk.daily_entry("toilet-hh-7", "hh-7")
        live["observations"].update({name: url for name, url in zip(
            ("Photo of Agreement - Front", "Photo of Agreement - Back"),
            ("https://s3.ap-south-1.amazonaws.com/media/hh-7-front.jpg", "https://s3.ap-south-1.amazonaws.com/media/hh-7-back.jpg"))})
        live["observations"]["Date of agreement"] = "2026-12-01T18:30:00.000Z"
        path = paths.program_encounter("toilet-hh-7")
        self.api.routes[path] = live
        before = copy.deepcopy(live["observations"])
        item = self.item(AGREEMENT, household_uuid="hh-7")
        self.assertEqual(check.most_days(item), 0)
        decide.reject(self.data, item.pk, item.fingerprint, 1, comment="The signature is missing")
        row = AgreementCheck.objects.get(item=item)
        self.assertTrue(check.send(row, api=self.api), row.error)
        after = self.api.routes[path]["observations"]
        self.assertEqual(after[check.STATUS], "Sent back")
        self.assertIn("The signature is missing", after[check.REASON])
        group = "vendor name for first phase material Bricks"      # written under its question's name, read under its id
        self.assertEqual(list(after.pop(group).values()), list(before.pop(group).values()))
        self.assertEqual({name: value for name, value in after.items() if name not in (check.STATUS, check.REASON)}, before)
        row.days = 3
        self.assertEqual(check.mark(item, days=3).days, 0)

    def test_one_failure_does_not_stop_the_others(self):
        self.household("hh-8", "8")
        self.toilet("hh-8")
        self.refresh()
        other = self.item(AGREEMENT, household_uuid="hh-8")
        decide.reject(self.data, other.pk, other.fingerprint, 1, comment="The signature is missing")
        item = self.item(AGREEMENT, household_uuid="hh-42")
        decide.reject(self.data, item.pk, item.fingerprint, 1, comment="The signature is missing")
        self.assertEqual(check.nightly(self.api), 1)
        self.assertEqual(AgreementCheck.objects.filter(sent_on__isnull=True).count(), 1)


class ScreenTests(CheckCase):
    def post(self, name, pk=None, **data):
        url = reverse("verification:" + name, args=[pk] if pk else [])
        return self.client.post(url, json.dumps(data), content_type="application/json")

    def test_verify_then_tell(self):
        self.client.force_login(self.data)
        item = self.item(AGREEMENT)
        shown = self.client.get(reverse("verification:item_json", args=[item.pk])).json()["item"]
        self.assertEqual(shown["can"]["days"], 5)
        self.assertIsNone(shown["in_avni"])
        row = {"id": item.pk, "fingerprint": item.fingerprint, "step_order": 1, "seen": []}
        bad = self.post("verify_json", items=[row], days=9).json()["results"][0]
        self.assertIn("0 to 5 days", bad["error"])
        done = self.post("verify_json", items=[row], days=2).json()["results"][0]
        self.assertEqual((done["error"], done["item"]["in_avni"]["sent"]), ("", False))
        with mock.patch("sanitation_desk.services.safe_write.default_api", return_value=self.api):
            told = self.post("tell_avni_json", item.pk).json()["item"]["in_avni"]
        self.assertEqual((told["state"], told["sent"], told["until"]), ("Verified", True, old_date.until(2).strftime("%d-%m-%Y")))

    def test_only_people_of_the_city_can_send_and_only_by_post(self):
        self.verify()
        url = reverse("verification:tell_avni_json", args=[self.item(AGREEMENT).pk])
        self.client.force_login(self.data)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.force_login(self.user("nobody"))
        self.assertIn(self.client.post(url).status_code, (403, 404))
        self.assertIsNone(self.row().sent_on)

    def test_a_challan_is_not_asked_about_days(self):
        self.challan()
        self.refresh()
        self.client.force_login(self.data)
        shown = self.client.get(reverse("verification:item_json", args=[self.item(CHALLAN).pk])).json()
        self.assertEqual(shown["item"]["can"]["days"], 0)
        self.assertEqual(shown["houses"][0]["agreement"]["can"]["days"], 5)
