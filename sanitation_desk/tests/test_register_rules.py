"""The delivery register's own checks, word for word as the AVNI form gives them."""

from datetime import date

from django.test import SimpleTestCase

from sanitation_desk.services import register_rules as rules
from sanitation_desk.tests.support import challan, tracking

DAY = date(2026, 12, 16)
P1 = ["Bricks", "Cement"]


def reason(track, phase="Phase 1", materials=P1, day=DAY):
    found = rules.household_reason(track, phase, materials, day)
    return (found.code, found.text) if found else None


class HouseholdReasonTests(SimpleTestCase):
    def test_a_household_that_matches_the_challan_has_no_reason(self):
        self.assertIsNone(reason(tracking()))

    def test_no_tracking_entry(self):
        self.assertEqual(reason(None), ("W1", "no Toilet Material & Construction Tracking entry yet"))

    def test_agreement_cancelled(self):
        self.assertEqual(reason(tracking(status="Agreement cancelled")), ("W2", "agreement cancelled"))

    def test_phase_not_ticked(self):
        self.assertEqual(reason(tracking(given=())), ("W3", "Phase 1 is not ticked in its tracking entry"))

    def test_phase_2_and_the_door_need_phase_1(self):
        track = tracking(given=("Phase 2",), extra={"Phase 2 items given": ["Pan"],
                                                    "Phase 2 delivery date (latest)": "2026-12-15T18:30:00.000Z"})
        self.assertEqual(reason(track, "Phase 2", ["Pan"]), ("W4", "Phase 1 not given yet"))
        door = tracking(given=("Phase 3 (door)",), extra={"Date on which door is given": "2026-12-16"})
        self.assertEqual(reason(door, "Phase 3 (door)", []), ("W4", "Phase 1 not given yet"))

    def test_the_septic_tank_does_not_need_phase_1(self):
        tank = tracking(given=("Septic tank",), extra={"Date on which septic tank is given": "2026-12-16"})
        self.assertIsNone(reason(tank, "Septic tank", []))

    def test_a_material_of_the_challan_is_not_ticked(self):
        self.assertEqual(reason(tracking(items=("Bricks",))),
                         ("W5", "Cement not ticked in Phase 1 items given in its tracking entry"))

    def test_the_phase_date_is_missing(self):
        self.assertEqual(reason(tracking(day=None)), ("W6", "Phase 1 date is missing in its tracking entry"))

    def test_thirty_days_away_passes_and_thirty_one_does_not(self):
        self.assertIsNone(reason(tracking(day="2026-11-16")))
        self.assertEqual(reason(tracking(day="2026-11-15")), (
            "W6", "Phase 1 date in its tracking entry (15-11-2026) is more than 30 days from this delivery date"))
        self.assertIsNotNone(reason(tracking(day="2027-01-16")))

    def test_the_stored_instant_and_the_bare_day_count_alike(self):
        self.assertIsNone(reason(tracking(day="2026-11-15T18:30:00.000Z")))


class AlreadyServedTests(SimpleTestCase):
    def test_another_challan_with_a_shared_material(self):
        others = [challan("ch-2", number="0364", materials=("Cement", "Sanala"), households=("hh-9",))]
        self.assertEqual(rules.already_served(others, "ch-1", "Phase 1", P1),
                         {"hh-9": "already in challan 0364 for Cement"})

    def test_a_challan_for_other_materials_blocks_nothing(self):
        others = [challan("ch-2", materials=("Sanala",), households=("hh-9",))]
        self.assertEqual(rules.already_served(others, "ch-1", "Phase 1", P1), {})

    def test_the_challan_itself_other_phases_and_voided_ones_are_ignored(self):
        others = [challan("ch-1", households=("hh-1",)), challan("ch-3", phase="Phase 2", materials=("Pan",), households=("hh-3",)),
                  challan("ch-4", households=("hh-4",), voided=True)]
        self.assertEqual(rules.already_served(others, "ch-1", "Phase 1", P1), {})

    def test_the_door_and_the_septic_tank_are_per_phase(self):
        others = [challan("ch-2", number="623", phase="Phase 3 (door)", materials=(), households=("hh-9",))]
        self.assertEqual(rules.already_served(others, "ch-1", "Phase 3 (door)", []),
                         {"hh-9": "already in challan 623 for Phase 3 (door)"})


class SameNumberTests(SimpleTestCase):
    def test_the_same_number_and_phase_in_the_slum_ignoring_case_and_outer_spaces(self):
        others = [challan("ch-2", number=" ab12 ")]
        self.assertEqual(rules.same_number(others, "ch-1", "AB12", "Phase 1"),
                         "Challan number AB12 is already entered for Phase 1 in this slum. Please check!!!")
        self.assertIsNotNone(rules.same_number([challan("ch-2", number="AB12")], "ch-1", "ab12", "Phase 1"))

    def test_the_same_number_for_another_phase_is_fine(self):
        # 2026-12-24: one paper challan can carry two phases; it is entered once per phase
        others = [challan("ch-2", number="0366", phase="Phase 2", materials=("Tiles",))]
        self.assertIsNone(rules.same_number(others, "ch-1", "0366", "Phase 1"))
        self.assertIsNotNone(rules.same_number(others, "ch-1", "0366", "Phase 2"))

    def test_without_a_phase_nothing_is_compared(self):
        self.assertIsNone(rules.same_number([challan("ch-2", number="0366")], "ch-1", "0366", None))

    def test_its_own_number_a_different_number_and_a_voided_challan_are_fine(self):
        others = [challan("ch-1", number="0366"), challan("ch-2", number="366"), challan("ch-3", number="0366", voided=True)]
        self.assertIsNone(rules.same_number(others, "ch-1", "0366", "Phase 1"))
