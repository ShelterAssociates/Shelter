"""Rules and edge cases of a planned change: challans, tracking entries, daily reporting."""

import unittest
from django.test import override_settings

from avni import paths
from sanitation_desk.services import safe_write
from sanitation_desk.tests import support
from sanitation_desk.tests.test_safe_write import SafeWriteTestCase, TrackingWriteTestCase
from sanitation_desk.tests.test_qa_writes import LISTING


def codes(preview, index=0):
    return [warning["code"] for warning in preview["records"][index]["warnings"]]


def errors(preview, index=0):
    return preview["records"][index]["errors"]


class ChallanRuleTests(SafeWriteTestCase):
    def with_second(self, **kwargs):
        second = support.challan("ch-2", **kwargs)
        self.api.routes[paths.subject("ch-2")] = second
        self.api.routes[LISTING] = support.page([support.challan(households=("hh-1",)), second])

    def test_a_number_already_used_in_the_slum_warns(self):
        self.with_second(number="0367", households=("hh-1",))
        self.assertIn("W8", codes(self.preview({"number": "0367"})))
        self.assertIn("W8", codes(self.preview({"number": "03 67"})))       # spaces do not make another number

    @unittest.skip("Owner to decide: AVNI's own rule treats 367 and 0367 as different numbers")
    def test_a_number_differing_only_by_leading_zeros_warns(self):
        # docs/sanitation-desk.md: "House and challan numbers are compared whole everywhere ... leading zeros do not count"
        self.with_second(number="0367", households=("hh-1",))
        self.assertIn("W8", codes(self.preview({"number": "367"})))

    def test_a_voided_challan_with_the_same_number_does_not_warn(self):
        self.with_second(number="0367", households=("hh-1",), voided=True)
        self.assertNotIn("W8", codes(self.preview({"number": "0367"})))

    def test_a_future_date_warns(self):
        preview = self.preview({"date": "2027-01-05"})
        self.assertIn("W10", codes(preview))
        self.assertIsNotNone(preview["token"])

    def test_text_that_is_not_a_date_is_refused(self):
        for text in ("2026-02-30", "tomorrow", "2026/12/01", "12-2026", "45000", "2026-12-1x"):
            preview = self.preview({"date": text})
            self.assertIsNone(preview["token"], text)
            self.assertIn("is not a date", errors(preview)[0], text)

    def test_a_day_first_date_is_read_as_day_month_year(self):
        preview = self.preview({"date": "05-12-2026"})
        self.assertEqual(preview["records"][0]["changes"]["Delivery date"], "2026-12-05")

    def test_removing_the_date_or_the_number_is_refused(self):
        self.assertEqual(errors(self.preview({"date": ""})), ["The delivery date cannot be removed."])
        self.assertEqual(errors(self.preview({"number": "  "})), ["The challan number cannot be removed."])

    def test_removing_the_last_household_is_refused(self):
        self.assertEqual(errors(self.preview({"remove": ["hh-1"]})), ["A challan must keep at least one household."])

    def test_removing_the_last_and_adding_another_is_allowed(self):
        preview = self.preview({"remove": ["hh-1"], "add": ["hh-3"]})
        self.assertEqual(errors(preview), [])
        self.assertEqual(preview["records"][0]["changes"]["Households served"], ["hh-3"])

    def test_adding_a_household_of_another_slum_is_refused(self):
        self.api.routes.update(support.household_routes("hh-9", "0900", location="loc-OTHER"))
        self.assertEqual(errors(self.preview({"add": ["hh-9"]})), ["0900: not a household of this slum."])

    def test_adding_a_voided_household_is_refused(self):
        self.api.routes.update(support.household_routes("hh-8", "0800", voided=True))
        self.assertEqual(errors(self.preview({"add": ["hh-8"]})), ["0800: this household is voided in AVNI."])

    def test_adding_an_unknown_uuid_is_refused(self):
        self.assertEqual(errors(self.preview({"add": ["hh-404"]})), ["hh-404: not found in AVNI."])

    def test_adding_a_challan_as_a_household_is_refused(self):
        self.with_second(number="0367", households=("hh-1",))
        self.assertIn("not a Household", errors(self.preview({"add": ["ch-2"]}))[0])

    def test_avni_answering_with_another_subject_is_refused(self):
        self.api.routes[paths.subject("hh-7")] = support.household("hh-1", "0578", enrolments=())
        self.assertEqual(errors(self.preview({"add": ["hh-7"]})), ["hh-7: not found in AVNI."])

    def test_a_household_on_another_challan_for_the_same_material_warns(self):
        self.with_second(number="0367", households=("hh-3",), materials=("Bricks",))
        preview = self.preview({"add": ["hh-3"]})
        self.assertIn("W7", codes(preview))
        self.assertIn("already in challan 0367 for Bricks", preview["records"][0]["warnings"][0]["text"])

    def test_another_material_or_another_phase_does_not_warn(self):
        self.with_second(number="0367", households=("hh-3",), materials=("Sanala",))
        self.assertNotIn("W7", codes(self.preview({"add": ["hh-3"]})))
        self.with_second(number="0367", households=("hh-3",), phase="Phase 2", materials=("Pan",))
        self.assertNotIn("W7", codes(self.preview({"add": ["hh-3"]})))

    def test_a_material_not_of_the_phase_is_refused(self):
        self.assertEqual(errors(self.preview({"materials": ["Tiles"]})), ["'Tiles' is not a material of Phase 1."])

    def test_changing_phase_without_materials_is_refused(self):
        self.assertEqual(errors(self.preview({"phase": "Phase 2"})), ["Phase 2 has its own list of materials: choose them again."])

    def test_moving_to_the_door_clears_the_phase_1_materials(self):
        preview = self.preview({"phase": "Phase 3 (door)"})
        self.assertEqual(errors(preview), [])
        self.assertEqual(preview["records"][0]["changes"], {"Material phase": "Phase 3 (door)", "Phase 1 items given": None})

    def test_a_household_both_added_and_removed_is_refused(self):
        self.assertIn("both added and taken off", errors(self.preview({"add": ["hh-3"], "remove": ["hh-3"]}))[0])

    def test_a_voided_challan_cannot_be_edited(self):
        self.api.routes[paths.subject("ch-1")]["Voided"] = True
        self.assertEqual(errors(self.preview({"number": "1"})), ["This challan is voided in AVNI."])


@override_settings(SANITATION_DESK_WRITES_ENABLED=True)
class TrackingRuleTests(TrackingWriteTestCase):
    def preview(self, wanted):
        return safe_write.preview(self.user, self.slum, "tracking", [{"uuid": "trk-1", "wanted": wanted}], api=self.api)

    def test_a_delivery_before_the_agreement_warns(self):
        self.assertIn("T2", codes(self.preview({"set": {"Phase 1 delivery date (latest)": "2026-10-20"}})))

    def test_a_future_delivery_warns(self):
        self.assertIn("T1", codes(self.preview({"set": {"Phase 1 delivery date (latest)": "2027-01-02"}})))

    def test_first_material_more_than_60_days_after_the_agreement_warns(self):
        self.assertIn("T3", codes(self.preview({"set": {"Date of agreement": "2026-08-01"}})))

    def test_construction_started_before_the_agreement_warns(self):
        self.assertIn("T2", codes(self.preview({"set": {"Date on which toilet construction has started": "2026-10-01"}})))

    def test_a_date_that_is_not_a_date_is_refused(self):
        for text in ("31-02-2026", "2026-13-01", "soon"):
            preview = self.preview({"set": {"Phase 1 delivery date (latest)": text}})
            self.assertIsNone(preview["token"], text)
            self.assertIn("is not a date", errors(preview)[0])

    def test_a_list_for_a_one_answer_question_is_refused(self):
        self.assertIn("takes one answer", errors(self.preview({"set": {"Construction status": ["Under construction"]}}))[0])

    def test_lock_fields_cannot_be_set(self):
        self.assertIn("cannot be changed on the desk", errors(self.preview({"set": {"Saved dates (locked) - Phase 1": "{}"}}))[0])

    def test_a_mandatory_shown_answer_cannot_be_removed(self):
        self.assertIn("is mandatory while the app shows it", errors(self.preview({"clear": ["Date of agreement"]}))[0])

    def test_a_phase_ticked_without_its_date_warns(self):
        self.assertIn("T11", codes(self.preview({"set": {"Material given so far": ["Phase 1", "Phase 3 (door)"]}})))

    @unittest.skip("Owner to decide: should a phase given without an agreement date warn?")
    def test_a_phase_given_on_an_entry_without_an_agreement_warns(self):
        observations = self.api.routes[self.path]["observations"]
        for concept in ("Date of agreement", "Date of agreement (locked)"):
            observations.pop(concept)
        preview = self.preview({"set": {"Date on which door is given": "2026-12-01", "Material given so far": ["Phase 1", "Phase 3 (door)"]}})
        texts = [warning["text"] for warning in preview["records"][0]["warnings"]]
        self.assertTrue(any("agreement" in text.lower() for text in texts),
                        "a phase is given on an entry with no Date of agreement, and nothing says so: {}".format(texts))

    def test_a_voided_or_cancelled_entry_is_refused(self):
        self.api.routes[self.path]["Cancel date time"] = "2026-12-01T00:00:00.000Z"
        self.assertIn("was cancelled", errors(self.preview({"set": {"Comments - Page 5 (Construction)": "x"}}))[0])
        self.api.routes[self.path]["Cancel date time"] = None
        self.api.routes[self.path]["Voided"] = True
        self.assertIn("voided", errors(self.preview({"set": {"Comments - Page 5 (Construction)": "x"}}))[0])

    def test_an_entry_of_another_slum_is_refused(self):
        self.api.routes[paths.subject("hh-1")]["Location ID"] = "loc-OTHER"
        self.assertIn("does not belong to this slum", errors(self.preview({"set": {"Comments - Page 5 (Construction)": "x"}}))[0])

    def test_a_daily_entry_sent_as_tracking_is_refused(self):
        self.api.routes[self.path]["Encounter type"] = "Daily Reporting"
        self.assertIn("not a tracking entry", errors(self.preview({"set": {"Comments - Page 5 (Construction)": "x"}}))[0])


@override_settings(SANITATION_DESK_WRITES_ENABLED=True)
class DailyRuleTests(TrackingWriteTestCase):
    def setUp(self):
        super().setUp()
        support.make_daily_form()
        self.daily = paths.program_encounter("day-1")
        self.api.routes[self.daily] = support.daily_entry()

    def preview(self, wanted):
        return safe_write.preview(self.user, self.slum, "daily", [{"uuid": "day-1", "wanted": wanted}], api=self.api)

    def test_a_date_before_the_agreement_and_a_future_date_warn(self):
        self.assertIn("D2", codes(self.preview({"set": {"Date on which bricks are given": "2026-06-01"}})))
        self.assertIn("D1", codes(self.preview({"set": {"Date on which bricks are given": "2027-06-01"}})))

    def test_a_phase_marked_given_without_a_date_warns(self):
        self.assertIn("D7", codes(self.preview({"clear": ["Date on which bricks are given"]})))

    def test_completion_before_start_is_compared(self):
        self.assertIn("D4", codes(self.preview({"set": {"Date on which cement is given": "2026-07-12"}})))
