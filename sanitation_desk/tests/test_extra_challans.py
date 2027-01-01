"""A house with shifted material and an extra delivery: its original challan and the challan of the extra are both right."""

import json

from avni import paths
from sanitation_desk.models import ChangeSet, RecordChange
from sanitation_desk.services import challan_io, live, register, shifted_challans, slum_view
from sanitation_desk.tests.test_shifted_challans import GIVER, NEIGHBOUR, ORIGINAL, RECEIVER, SHIFTED_ON, ShiftCase
from django.test import TestCase

EXTRA_DAY = "2026-12-28"


class ExtraCase(ShiftCase):
    def with_extra(self, house=RECEIVER, giver=GIVER, number="0043", days=(EXTRA_DAY,), items=("Bricks",), **extra):
        """House 161 has 43's Phase 1 and also got extra bricks."""
        shift = {"d": ORIGINAL, "sole": True, "items": ["Bricks", "Cement"], "src": [{"u": giver, "n": number, "sd": SHIFTED_ON}]}
        rows = [{"on": day, "d": day, "items": list(items), "qty": {"Number of bricks given": 40}, "vendors": []} for day in days]
        held = {register.SHIFTED: json.dumps({"v": 1, "ph": {"Phase 1": shift}}), "Phase 1 extra deliveries": json.dumps({"v": 1, "list": rows})}
        self.receives(house, giver=giver, number=number, extra=dict(held, **extra))

    def extra_challan(self, uuid="ch-2", number="367", day=EXTRA_DAY, houses=(RECEIVER,), **kwargs):
        return self.challan(uuid, number, day=day, houses=houses, materials=("Bricks",), **kwargs)

    def attention(self):
        self.sync()
        return {row["number"]: {one["number"]: one["reason"] for one in row["attention"]} for row in slum_view.challan_rows(self.slum)["rows"]}


class SlumPageTests(ExtraCase):
    def test_the_original_and_the_extra_challan_are_both_right(self):
        self.with_extra()
        self.challan(houses=(RECEIVER, NEIGHBOUR))
        self.extra_challan()
        self.assertEqual(self.attention(), {"366": {}, "367": {}})

    def test_a_second_challan_for_one_extra_delivery_needs_attention(self):
        self.with_extra()
        self.extra_challan()
        self.extra_challan("ch-3", "368")
        found = self.attention()
        self.assertIn("already in challan 368 for Bricks", found["367"]["161"])
        self.assertIn("already in challan 367 for Bricks", found["368"]["161"])

    def test_two_extra_deliveries_take_two_challans(self):
        self.with_extra(days=(EXTRA_DAY, "2026-12-29"))
        self.challan(houses=(RECEIVER, NEIGHBOUR))
        self.extra_challan()
        self.extra_challan("ch-3", "368", day="2026-12-29")
        self.assertEqual(self.attention(), {"366": {}, "367": {}, "368": {}})

    def test_the_editor_offers_the_house_for_the_challan_of_the_extra(self):
        self.with_extra()
        self.challan(houses=(RECEIVER, NEIGHBOUR))
        own = self.extra_challan(houses=())
        self.sync()
        found = slum_view.candidates(self.slum, own, slum_view.copy_challans(self.slum))
        self.assertIn("161", [row["number"] for row in found["fits"]])

    def test_the_desks_own_save_gives_no_warning_for_it(self):
        self.with_extra()
        self.challan(houses=(RECEIVER, NEIGHBOUR))
        self.extra_challan(houses=())
        self.sync()
        fetched, plan = challan_io.plan_for(self.slum, {"uuid": "ch-2", "wanted": {"add": [RECEIVER]}}, self.api, {})
        self.assertEqual((plan.errors, plan.warnings), ([], []))


class ShiftedListTests(ExtraCase):
    def test_a_receiver_already_on_the_challan_of_its_extra_still_gets_the_original(self):
        self.with_extra()
        self.extra_challan()
        line = self.one()
        self.assertEqual((line["challan_number"], line["reason"], line["without_doubt"]), ("366", "", True))
        self.assertEqual(self.press(line)["state"], "verified")
        self.assertEqual((self.on(), self.on("ch-2")), ([NEIGHBOUR, RECEIVER], [RECEIVER]))
        self.assertEqual(self.lines(), [])

    def test_the_challan_of_the_extra_is_not_the_original_one(self):
        """The original is not in the register: the extra's challan must not make the line disappear."""
        self.challans = []
        self.api.routes.pop(paths.subject("ch-1"))
        self.with_extra(days=("2026-12-20",))
        self.extra_challan(day="2026-12-20")
        self.refused("No challan of Phase 1 in the Material Delivery Register lists house 43")

    def test_more_challans_than_extra_deliveries_is_a_doubt(self):
        self.with_extra()
        self.extra_challan(day="2026-11-27")
        self.refused("House 161 is already in challan 367 for Bricks.")

    def test_a_challan_that_may_be_the_extra_is_a_doubt(self):
        self.with_extra(days=("2026-11-27",))
        self.challan(day="2026-11-27")
        self.refused("House 161 also has extra deliveries", "which challan is which")

    def test_an_extra_that_avni_knows_and_the_copy_does_not(self):
        line = self.one()
        self.with_extra(days=("2026-11-26",))
        result = self.press(line)
        self.assertEqual(result["state"], "not_applied")
        self.assertIn("extra deliveries", result["message"])
        self.assertEqual(self.patches(), [])

    def test_a_giver_whose_extra_only_avni_knows(self):
        line = self.one()
        self.gives(extra={"Phase 1 extra deliveries": json.dumps({"v": 1, "list": [{"on": EXTRA_DAY, "d": EXTRA_DAY, "items": ["Bricks"]}]})})
        result = self.press(line)
        self.assertEqual(result["state"], "not_applied")
        self.assertIn("giving house in AVNI has extra deliveries", result["message"])
        self.assertEqual(self.patches(), [])

    def test_a_house_that_shifts_on_material_with_extra_deliveries_is_for_a_person(self):
        self.challan(houses=(RECEIVER, NEIGHBOUR))
        self.extra_challan(day="2026-12-20")
        self.house("hh-200", "200")
        self.with_extra(days=("2026-12-20",), **{register.IS_SHIFTED: register.WITHIN_SLUM, register.SHIFTED_ON: "2026-12-30", register.SHIFTED_TO["Phase 1"]: ["hh-200"]})
        self.receives("hh-200", giver=RECEIVER, number="161", on="2026-12-30")
        lines = [line for line in self.lines() if line["giver_number"] == "161"]
        self.assertEqual({line["challan_number"] for line in lines}, {"366", "367"})
        for line in lines:
            self.assertIn("House 161 also has extra deliveries of Phase 1. Whether they were shifted too", line["reason"])
            self.assertNotIn("more than one challan", line["reason"])


class LastChangeTests(TestCase):
    def test_a_log_row_without_a_stamp_before_does_not_silence_the_warning(self):
        fetched = {"ID": "ch-1", "audit": {"Last modified at": "2026-12-31T05:00:00.000Z", "Last modified by": "desk@shelter"}}
        change_set = ChangeSet.objects.create(source="challan", token="t")
        for before in ({}, None, {"audit": {}}):
            RecordChange.objects.create(change_set=change_set, kind="subject", record_uuid="ch-1", status="verified", before=before,
                                        avni_modified_after=live.modified(fetched))
            self.assertEqual(challan_io.last_change_by_others(fetched), ("2026-12-31T05:00:00.000Z", "desk@shelter"))
