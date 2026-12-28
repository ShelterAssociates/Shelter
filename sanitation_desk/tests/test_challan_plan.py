"""Turning what the user asked for on a challan into exact field changes, errors and warnings."""

from datetime import date, datetime, timezone

from django.test import TestCase

from sanitation_desk.services import challan_plan
from sanitation_desk.tests import support

TODAY = date(2026, 12, 30)
NOW = datetime(2026, 12, 30, 6, 0, tzinfo=timezone.utc)


class PlanTestCase(TestCase):
    def setUp(self):
        self.form = support.make_register_form()
        self.fetched = support.challan(households=("hh-1", "hh-2"))
        self.households = {
            "hh-1": support.household("hh-1", "0578"), "hh-2": support.household("hh-2", "0579"),
            "hh-3": support.household("hh-3", "0583"), "hh-4": support.household("hh-4", "0584"),
        }
        self.tracking = {uuid: support.tracking("trk-" + uuid) for uuid in self.households}
        self.challans = [self.fetched]

    def plan(self, wanted, fetched=None, today=TODAY):
        context = {"form": self.form, "households": self.households, "tracking": self.tracking,
                   "challans": self.challans, "today": today, "now": NOW}
        return challan_plan.build(fetched or self.fetched, wanted, context)

    def codes(self, plan):
        return sorted(warning["code"] for warning in plan.warnings)


class HouseholdTests(PlanTestCase):
    def test_adding_households_keeps_the_existing_ones_in_order(self):
        plan = self.plan({"add": ["hh-3", "hh-4"]})
        self.assertEqual(plan.changes, {"Households served": ["hh-1", "hh-2", "hh-3", "hh-4"]})
        self.assertEqual(plan.errors, [])
        added = [(f["action"], f["new"]["number"]) for f in plan.fields]
        self.assertEqual(added, [("add", "0583"), ("add", "0584")])

    def test_removing_a_household(self):
        plan = self.plan({"remove": ["hh-2"]})
        self.assertEqual(plan.changes, {"Households served": ["hh-1"]})
        self.assertEqual([(f["action"], f["old"]["number"]) for f in plan.fields], [("remove", "0579")])

    def test_adding_one_that_is_already_there_changes_nothing(self):
        self.assertTrue(self.plan({"add": ["hh-1"]}).is_empty)

    def test_the_last_household_cannot_be_removed(self):
        plan = self.plan({"remove": ["hh-1", "hh-2"]})
        self.assertIn("A challan must keep at least one household.", plan.errors)

    def test_a_household_avni_does_not_know_is_refused(self):
        self.assertIn("hh-x: not found in AVNI.", self.plan({"add": ["hh-x"]}).errors)

    def test_a_voided_household_is_refused(self):
        self.households["hh-3"] = support.household("hh-3", "0583", voided=True)
        self.assertIn("0583: this household is voided in AVNI.", self.plan({"add": ["hh-3"]}).errors)

    def test_a_subject_that_is_not_a_household_is_refused(self):
        self.households["hh-3"] = support.household("hh-3", "0583", subject_type="Structure")
        self.assertIn("0583: this is a Structure, not a Household.", self.plan({"add": ["hh-3"]}).errors)

    def test_a_household_of_another_avni_location_is_refused(self):
        self.households["hh-3"] = support.household("hh-3", "0583", location="loc-other")
        self.assertIn("0583: not a household of this slum.", self.plan({"add": ["hh-3"]}).errors)

    def test_only_added_households_are_judged(self):
        self.tracking["hh-1"] = None
        self.tracking["hh-3"] = support.tracking("trk-hh-3", given=())
        plan = self.plan({"add": ["hh-3"]})
        self.assertEqual([w["text"] for w in plan.warnings], ["0583: Phase 1 is not ticked in its tracking entry"])
        self.assertEqual(plan.warnings[0]["household"], "hh-3")

    def test_a_household_on_another_challan_for_the_same_material(self):
        self.challans.append(support.challan("ch-2", number="0364", materials=("Cement",), households=("hh-3",)))
        plan = self.plan({"add": ["hh-3"]})
        self.assertEqual([(w["code"], w["text"]) for w in plan.warnings], [("W7", "0583: already in challan 0364 for Cement")])


class PhaseAndMaterialTests(PlanTestCase):
    def test_changing_materials_judges_every_household(self):
        self.tracking["hh-2"] = support.tracking("trk-hh-2", items=("Bricks", "River sand", "Cement"))
        plan = self.plan({"materials": ["Bricks", "Sanala"]})
        self.assertEqual(plan.changes, {"Phase 1 items given": ["Bricks", "Sanala"]})
        self.assertEqual(self.codes(plan), ["W5", "W5"])

    def test_a_phase_change_needs_the_materials_chosen_again(self):
        plan = self.plan({"phase": "Phase 2"})
        self.assertIn("Phase 2 has its own list of materials: choose them again.", plan.errors)

    def test_a_phase_change_moves_the_materials_to_the_other_question(self):
        plan = self.plan({"phase": "Phase 2", "materials": ["Pan", "Tiles"]})
        self.assertEqual(plan.changes, {"Material phase": "Phase 2", "Phase 2 items given": ["Pan", "Tiles"],
                                        "Phase 1 items given": None})
        self.assertEqual(plan.errors, [])

    def test_the_door_has_no_materials(self):
        plan = self.plan({"phase": "Phase 3 (door)"})
        self.assertEqual(plan.changes, {"Material phase": "Phase 3 (door)", "Phase 1 items given": None})
        self.assertEqual(plan.errors, [])

    def test_an_answer_the_form_does_not_offer_is_refused(self):
        self.assertIn("'Gold' is not a material of Phase 1.", self.plan({"materials": ["Bricks", "Gold"]}).errors)
        self.assertIn("'Phase 9' is not a phase of the form.", self.plan({"phase": "Phase 9"}).errors)

    def test_the_last_material_cannot_be_removed(self):
        self.assertIn("Phase 1 needs at least one material.", self.plan({"materials": []}).errors)

    def test_a_challan_saved_without_materials_can_still_get_a_household(self):
        fetched = support.challan(materials=(), households=("hh-1",))
        plan = self.plan({"add": ["hh-3"]}, fetched=fetched)
        self.assertEqual(plan.errors, [])
        self.assertIn("N1", self.codes(plan))


class NumberAndDateTests(PlanTestCase):
    def test_the_number_is_a_top_level_field(self):
        plan = self.plan({"number": " 0367 "})
        self.assertEqual((plan.changes, plan.top_level), ({}, {"First name": "0367"}))

    def test_the_number_cannot_be_removed(self):
        self.assertIn("The challan number cannot be removed.", self.plan({"number": "  "}).errors)

    def test_a_number_already_used_in_the_slum_is_a_warning(self):
        self.challans.append(support.challan("ch-2", number="0367"))
        self.assertEqual(self.codes(self.plan({"number": "0367"})), ["W8"])

    def test_a_number_used_in_the_slum_for_another_phase_is_fine(self):
        self.challans.append(support.challan("ch-2", number="0367", phase="Phase 2", materials=("Tiles",)))
        self.assertEqual(self.codes(self.plan({"number": "0367"})), [])

    def test_moving_a_challan_onto_a_phase_its_number_already_has_is_a_warning(self):
        self.challans.append(support.challan("ch-2", number="0366", phase="Phase 3 (door)", materials=()))
        plan = self.plan({"phase": "Phase 3 (door)"})
        self.assertEqual([w["text"] for w in plan.warnings if w["code"] == "W8"],
                         ["Challan number 0366 is already entered for Phase 3 (door) in this slum. Please check!!!"])

    def test_a_comma_in_the_number_is_refused(self):
        self.assertIn("A challan number cannot contain a comma. Enter one challan number per entry.",
                      self.plan({"number": "0367,0368"}).errors)

    def test_a_date_change_moves_the_lock_with_it_and_warns(self):
        plan = self.plan({"date": "2026-12-14"})
        self.assertEqual(plan.changes, {"Delivery date": "2026-12-14", "Delivery date (locked)": "2026-12-14"})
        lock = [f for f in plan.fields if f["concept"] == "Delivery date (locked)"][0]
        self.assertTrue(lock["automatic"])
        self.assertIn("W9", self.codes(plan))

    def test_the_same_day_in_the_other_stored_form_is_no_change(self):
        self.assertTrue(self.plan({"date": "2026-12-16"}).is_empty)

    def test_a_future_date_is_a_warning_not_an_error(self):
        plan = self.plan({"date": "2027-01-05"})
        self.assertEqual(plan.errors, [])
        self.assertIn("W10", self.codes(plan))

    def test_a_date_that_is_not_a_date_is_refused(self):
        self.assertIn("'soon' is not a date.", self.plan({"date": "soon"}).errors)

    def test_a_date_change_judges_every_household_against_the_new_day(self):
        plan = self.plan({"date": "2026-10-01"})
        self.assertEqual(self.codes(plan), ["W6", "W6", "W9"])


class RecordTests(PlanTestCase):
    def test_a_voided_challan_cannot_be_changed(self):
        plan = self.plan({"add": ["hh-3"]}, fetched=support.challan(voided=True))
        self.assertEqual(plan.errors, ["This challan is voided in AVNI."])

    def test_nothing_asked_is_an_empty_plan(self):
        plan = self.plan({})
        self.assertTrue(plan.is_empty)
        self.assertEqual((plan.errors, plan.warnings), ([], []))

    def test_a_warning_says_when_the_field_team_can_still_open_the_challan(self):
        self.tracking["hh-3"] = None
        recent = self.plan({"add": ["hh-3"]}, today=date(2026, 12, 17))
        old = self.plan({"add": ["hh-3"]})
        self.assertTrue(recent.warnings[0]["blocks_phone"])
        self.assertFalse(old.warnings[0]["blocks_phone"])

    def test_a_challan_changed_in_avni_in_the_last_day_carries_a_phone_warning(self):
        fetched = support.challan(households=("hh-1", "hh-2"), modified="2026-12-30T01:00:00.000Z")
        self.assertIn("P1", self.codes(self.plan({"add": ["hh-3"]}, fetched=fetched)))

    def test_the_plan_can_be_stored_as_json(self):
        import json
        stored = json.loads(json.dumps(self.plan({"add": ["hh-3"], "number": "0367"}).as_dict()))
        self.assertEqual(stored["label"], "Challan 0366")
        self.assertEqual(stored["household_uuids"], ["hh-3"])


class ReviewFindingTests(PlanTestCase):
    def test_avni_must_answer_with_the_very_household_that_was_asked_for(self):
        self.households["hh-3?x=1"] = support.household("hh-3", "0583")
        self.assertIn("hh-3?x=1: not found in AVNI.", self.plan({"add": ["hh-3?x=1"]}).errors)

    def test_a_challan_saved_without_a_phase_can_still_get_a_household(self):
        fetched = support.challan(households=("hh-1",))
        del fetched["observations"]["Material phase"]
        plan = self.plan({"add": ["hh-3"]}, fetched=fetched)
        self.assertEqual(plan.errors, [])
        self.assertEqual(plan.changes, {"Households served": ["hh-1", "hh-3"]})
        self.assertIn("N2", self.codes(plan))

    def test_a_stored_material_the_form_no_longer_offers_does_not_block_other_edits(self):
        fetched = support.challan(materials=("Bricks", "Old sand"), households=("hh-1",))
        self.assertEqual(self.plan({"add": ["hh-3"]}, fetched=fetched).errors, [])
        kept = self.plan({"materials": ["Bricks", "Old sand", "Cement"]}, fetched=fetched)
        self.assertEqual(kept.errors, [])
        self.assertIn("'Gold' is not a material of Phase 1.",
                      self.plan({"materials": ["Old sand", "Gold"]}, fetched=fetched).errors)

    def test_a_warning_whose_wording_changes_needs_a_new_tick(self):
        self.challans.append(support.challan("ch-2", number="0364", materials=("Cement",), households=("hh-3",)))
        first = self.plan({"add": ["hh-3"]}).warnings[0]["key"]
        self.challans[-1]["observations"]["First name"] = "0399"
        self.assertNotEqual(first, self.plan({"add": ["hh-3"]}).warnings[0]["key"])
