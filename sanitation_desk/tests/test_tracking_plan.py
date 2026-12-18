"""A correction to a tracking entry: exact changes, the form's lock fields moved along, errors and warnings."""

import json
from datetime import date, datetime, timezone

from django.test import TestCase

from avni import paths
from avni.tests.support import located, make_city, make_slum
from sanitation_desk.services import entries, tracking_plan
from sanitation_desk.tests import support

TODAY = date(2026, 12, 17)
NOW = datetime(2026, 12, 17, 6, 0, tzinfo=timezone.utc)
P1 = "Phase 1 delivery date (latest)"
LOCK = "Saved dates (locked) - Phase 1"
COMMENT = "Comments - Page 5 (Construction)"


class TrackingPlanCase(TestCase):
    def setUp(self):
        self.form = support.make_tracking_form()
        self.fetched = support.tracking_entry()

    def plan(self, wanted, fetched=None):
        context = {"form": self.form, "household_number": "0578", "today": TODAY, "now": NOW,
                   "profile": entries.PROFILES["tracking"]}
        return tracking_plan.build(fetched or self.fetched, wanted, context)

    def codes(self, plan):
        return sorted(warning["code"] for warning in plan.warnings)


class FieldTests(TrackingPlanCase):
    def test_a_plain_answer_is_set(self):
        plan = self.plan({"set": {COMMENT: " Checked with the vendor bill. "}})
        self.assertEqual(plan.changes, {COMMENT: "Checked with the vendor bill."})
        self.assertEqual(plan.fields, [{"concept": COMMENT, "old": None, "new": "Checked with the vendor bill.",
                                        "action": "set", "automatic": False}])
        self.assertEqual((plan.label, plan.household_uuids, plan.household_numbers), ("Tracking, house 0578", ["hh-1"], ["0578"]))

    def test_the_same_day_in_the_other_stored_form_is_no_change(self):
        self.assertTrue(self.plan({"set": {P1: "2026-11-10"}}).is_empty)

    def test_a_corrected_date_moves_the_forms_lock_and_history_with_it(self):
        plan = self.plan({"set": {P1: "08-11-2026"}})
        self.assertEqual(plan.changes[P1], "2026-11-08")
        lock = json.loads(plan.changes[LOCK])
        self.assertEqual((lock["p1"], lock["_on"], lock["_v"]["p1"][0]["d"], lock["_v"]["p1"][0]["on"]),
                         ("2026-11-08", {"p1": "2026-11-10"}, "2026-11-08", "2026-11-10"))
        self.assertIn("delivery date 08-11-2026", plan.changes["Phase 1 delivery history"])
        automatic = sorted(field["concept"] for field in plan.fields if field["automatic"])
        self.assertEqual(automatic, ["Phase 1 delivery history", LOCK])
        self.assertTrue(any("lock" in note for note in plan.notes))

    def test_a_quantity_inside_its_group_is_set_and_checked_against_the_standard(self):
        plan = self.plan({"set": {"Number of bricks given": "130"}})
        self.assertEqual(plan.changes["Number of bricks given"], 130)
        self.assertEqual(json.loads(plan.changes[LOCK])["_v"]["p1"][0]["qty"]["Number of bricks given"], 130)
        self.assertEqual(self.codes(plan), ["T10"])
        self.assertTrue(plan.warnings[0]["blocks_phone"])

    def test_several_answers_of_a_multi_select(self):
        plan = self.plan({"set": {"Phase 1 vendors": ["V1", "V2"]}})
        self.assertEqual(plan.changes, {"Phase 1 vendors": ["V1", "V2"]})

    def test_an_answer_the_form_does_not_offer_is_refused(self):
        plan = self.plan({"set": {"Construction status": "Finished"}})
        self.assertIn("Construction status: 'Finished' is not one of the allowed answers", plan.errors[0])

    def test_a_value_of_the_wrong_kind_is_refused(self):
        self.assertIn("Number of bricks given", self.plan({"set": {"Number of bricks given": "many"}}).errors[0])
        self.assertIn("is not a date", self.plan({"set": {P1: "soon"}}).errors[0])

    def test_an_optional_answer_can_be_removed_and_a_mandatory_one_cannot(self):
        with_comment = support.tracking_entry(**{COMMENT: "old"})
        plan = self.plan({"clear": [COMMENT]}, fetched=with_comment)
        self.assertEqual((plan.changes, plan.fields[0]["action"]), ({COMMENT: None}, "clear"))
        refused = self.plan({"clear": [P1]})
        self.assertEqual(refused.errors, ["Phase 1 delivery date (latest) is mandatory while the app shows it: it can be changed, not removed."])

    def test_locks_history_photos_and_unknown_questions_cannot_be_edited(self):
        for concept in (LOCK, "Phase 1 delivery history", "Photo of Agreement - Front", "Date of agreement (locked)", "No such question"):
            plan = self.plan({"set": {concept: "x"}})
            self.assertEqual(plan.errors, ["{} cannot be changed on the desk.".format(concept)], concept)

    def test_only_checks_the_change_touches_are_raised(self):
        odd = support.tracking_entry(**{"Phase 1 material quantities": {"c-p5": 200, "c-p6": 4}})
        self.assertEqual(self.codes(self.plan({"set": {COMMENT: "x"}}, fetched=odd)), [])

    def test_a_voided_or_cancelled_entry_cannot_be_changed(self):
        self.assertEqual(self.plan({"set": {COMMENT: "x"}}, fetched=dict(self.fetched, Voided=True)).errors,
                         ["This tracking entry is voided in AVNI."])
        cancelled = dict(self.fetched, **{"Cancel date time": "2026-11-20T06:00:00.000Z"})
        self.assertEqual(self.plan({"set": {COMMENT: "x"}}, fetched=cancelled).errors, ["This tracking entry was cancelled in AVNI."])

    def test_the_plan_can_be_stored_as_json(self):
        stored = json.loads(json.dumps(self.plan({"set": {P1: "2026-11-08"}}).as_dict()))
        self.assertEqual(stored["label"], "Tracking, house 0578")


class TrackingIoTests(TestCase):
    def setUp(self):
        support.make_tracking_form()
        self.slum = located(make_slum(make_city("Thane")))
        self.api = support.FakeApi({paths.program_encounter("trk-1"): support.tracking_entry(),
                                    paths.subject("hh-1"): support.household("hh-1", "0578")})

    def plan(self, item):
        return entries.HANDLERS["tracking"].plan_for(self.slum, item, self.api, {})[1]

    def test_the_entry_is_read_live_and_named_by_its_household(self):
        plan = self.plan({"uuid": "trk-1", "wanted": {"set": {COMMENT: "x"}}})
        self.assertEqual((plan.errors, plan.label), ([], "Tracking, house 0578"))

    def test_an_entry_of_a_household_in_another_slum_is_refused(self):
        self.api.routes[paths.subject("hh-1")] = support.household("hh-1", "0578", location="loc-elsewhere")
        self.assertEqual(self.plan({"uuid": "trk-1", "wanted": {"set": {COMMENT: "x"}}}).errors,
                         ["This tracking entry does not belong to this slum."])

    def test_another_kind_of_visit_is_refused(self):
        self.api.routes[paths.program_encounter("trk-1")]["Encounter type"] = "Daily Reporting"
        self.assertEqual(self.plan({"uuid": "trk-1", "wanted": {"set": {COMMENT: "x"}}}).errors,
                         ["This record is a Daily Reporting visit, not a tracking entry."])

    def test_an_entry_changed_since_it_was_opened_is_refused(self):
        plan = self.plan({"uuid": "trk-1", "seen": "2026-11-30T00:00:00.000Z", "wanted": {"set": {COMMENT: "x"}}})
        self.assertIn("was changed in AVNI since you opened it", plan.errors[0])


# -- findings of the review of the tracking desk and grid ---------------------------------

class ReviewFindingTests(TrackingPlanCase):
    def test_a_date_must_be_written_as_a_date(self):
        for text in ("5", "180", "45000", "4.5", "2026", "Dec", "tomorrow", "12-2026", "2026-13-45"):
            plan = self.plan({"set": {P1: text}})
            self.assertEqual(plan.errors, ["Phase 1 delivery date (latest): '{}' is not a date. Write it as DD-MM-YYYY.".format(text)], text)
        for text in ("2026-11-08", "08-11-2026", "08/11/2026", "8-11-2026"):
            self.assertEqual(self.plan({"set": {P1: text}}).changes[P1], "2026-11-08", text)

    def test_an_empty_list_changes_nothing_and_cannot_empty_a_mandatory_answer(self):
        self.assertTrue(self.plan({"set": {"Phase 1 items given": []}}).is_empty)

    def test_a_list_is_refused_for_a_question_with_one_answer_and_repeats_are_dropped(self):
        self.assertEqual(self.plan({"set": {COMMENT: ["a", "b"]}}).errors, ["Comments - Page 5 (Construction) takes one answer, not a list."])
        self.assertEqual(self.plan({"set": {"Phase 1 vendors": ["v1", "V1", "V2"]}}).changes, {"Phase 1 vendors": ["V1", "V2"]})

    def test_an_answer_the_form_cache_cannot_name_stops_the_change(self):
        odd = support.tracking_entry(**{"Phase 1 material quantities": {"c-p5": 180, "c-unknown": 9}})
        plan = self.plan({"set": {COMMENT: "x"}}, fetched=odd)
        self.assertIn("the form cache cannot name", plan.errors[0])

    def test_a_visit_that_is_only_scheduled_cannot_be_changed(self):
        scheduled = dict(self.fetched, **{"Encounter date time": None})
        self.assertEqual(self.plan({"set": {COMMENT: "x"}}, fetched=scheduled).errors,
                         ["This tracking entry is only scheduled in AVNI; it has not been filled yet."])
