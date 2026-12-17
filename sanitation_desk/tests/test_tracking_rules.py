"""The Tracking form's data checks as warnings, and only for what a change touches."""

from datetime import date

from django.test import SimpleTestCase

from sanitation_desk.services import tracking as t
from sanitation_desk.services import tracking_rules

TODAY = date(2026, 12, 17)
BASE = {
    t.CITY: "Thane", t.AGREEMENT: "2026-11-01", t.GIVEN: ["Phase 1"], t.P1_DATE: "2026-11-09T18:30:00.000Z",
    "Phase 1 vendors": ["V1"], t.SUPPORT_TYPE: "Type B - 2 walls and 1 door wall", "Number of bricks given": 180,
}


def found(changes, changed=None, base=BASE):
    values = dict(base, **changes)
    return tracking_rules.warnings(values, changed if changed is not None else list(changes), TODAY)


class DateTests(SimpleTestCase):
    def test_a_sound_entry_has_no_warnings(self):
        self.assertEqual(found({}, changed=list(BASE)), [])

    def test_a_future_date(self):
        self.assertEqual(found({t.P1_DATE: "2026-12-18"}), [("T1", "Phase 1 delivery date cannot be a future date.")])

    def test_a_material_date_before_the_agreement(self):
        self.assertEqual(found({t.P1_DATE: "2026-10-31"}), [("T2", "Phase 1 delivery date cannot be before the Date of agreement.")])

    def test_moving_the_agreement_after_a_delivery_is_caught_from_that_side_too(self):
        self.assertEqual(found({t.AGREEMENT: "2026-11-11"})[0][0], "T2")

    def test_completion_before_the_start(self):
        codes = found({t.STARTED: "2026-11-20", t.COMPLETED: "2026-11-19"})
        self.assertIn(("T2", "Date on which toilet construction is complete cannot be before the construction start date."), codes)

    def test_shifting_before_the_phase_1_delivery(self):
        self.assertEqual(found({t.SHIFTED_ON: "2026-11-05"}), [("T2", "Date material shifted cannot be before the Phase 1 delivery date.")])

    def test_first_material_sixty_days_after_the_agreement(self):
        self.assertEqual(found({t.P1_DATE: "2026-12-09"}, base=dict(BASE, **{t.AGREEMENT: "2026-10-10"})), [])
        late = found({t.P1_DATE: "2026-12-15"}, base=dict(BASE, **{t.AGREEMENT: "2026-10-01"}))
        self.assertEqual(late, [("T3", "Phase 1 delivery date is the first material given, so it cannot be more than 60 days "
                                       "after the Date of agreement.")])

    def test_later_material_forty_five_days_after_the_first(self):
        self.assertEqual(found({t.GIVEN: ["Phase 1", "Phase 2"], t.P2_DATE: "2026-12-25", "Phase 2 vendors": ["V"]},
                               changed=[t.P2_DATE]),
                         [("T1", "Phase 2 delivery date cannot be a future date.")])
        edge = dict(BASE, **{t.P1_DATE: "2026-11-01", t.GIVEN: ["Phase 1", "Phase 2"], "Phase 2 vendors": ["V"]})
        self.assertEqual(found({t.P2_DATE: "2026-12-16"}, base=edge), [])
        late = found({t.GIVEN: ["Phase 1", "Phase 2"], t.P2_DATE: "2026-12-17", "Phase 2 vendors": ["V"]},
                     changed=[t.P2_DATE], base=dict(BASE, **{t.P1_DATE: "2026-11-01"}))
        self.assertEqual(late, [("T4", "Phase 2 delivery date cannot be more than 45 days after the first material given (01-11-2026).")])

    def test_cancellation_forty_five_days_after_the_agreement(self):
        self.assertEqual(found({t.CANCELLED_ON: "2026-12-17"}),
                         [("T5", "Date on which agreement is cancelled cannot be more than 45 days after the Date of agreement.")])

    def test_completion_before_the_latest_delivery(self):
        values = {t.GIVEN: ["Phase 1", "Phase 3 (door)"], t.DOOR: "2026-11-25", "Phase 3 vendors": ["V"],
                  t.STARTED: "2026-11-12", t.COMPLETED: "2026-11-20"}
        self.assertIn("T6", [code for code, text in found(values, changed=[t.COMPLETED])])

    def test_completion_without_a_start_date(self):
        self.assertIn(("T7", "Please enter the Date construction started. The completion date shows after it."),
                      found({t.COMPLETED: "2026-11-20"}))


class OtherTests(SimpleTestCase):
    def test_a_delivery_without_a_vendor_where_the_city_has_a_list(self):
        self.assertEqual(found({"Phase 1 vendors": []}), [("T8", "Phase 1 has a delivery date but no vendor is selected. Please check!!!")])
        self.assertEqual(found({"Phase 1 vendors": [], t.CITY: "Ichalkaranji"}), [])

    def test_a_quantity_outside_the_forms_range(self):
        self.assertEqual(found({"Number of cement bags given": 9}), [("T9", "Cement bags must be between 1 and 8")])

    def test_a_quantity_that_differs_from_the_support_types_standard(self):
        self.assertEqual(found({"Number of bricks given": 200}),
                         [("T10", "Number of bricks is set by the selected material support type (180) and must not be changed")])

    def test_a_phase_ticked_without_its_date_and_a_date_without_its_tick(self):
        self.assertEqual(found({t.GIVEN: ["Phase 1", "Phase 2"]}), [("T11", "Phase 2 is ticked in Material given so far but has no date.")])
        self.assertEqual(found({t.GIVEN: []}), [("T11", "Phase 1 has a date but is not ticked in Material given so far.")])

    def test_only_what_the_change_touches_is_reported(self):
        old_fault = dict(BASE, **{"Number of cement bags given": 9})
        self.assertEqual(found({"Number of bricks given": 180}, base=old_fault), [])
