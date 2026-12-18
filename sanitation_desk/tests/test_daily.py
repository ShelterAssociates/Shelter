"""The old Daily Reporting form on the desk: a date per material, filled a phase at a time, with its lock kept in step."""

import json
from datetime import date

from django.test import SimpleTestCase, TestCase

from avni import paths
from avni.tests.support import located, make_city, make_slum
from sanitation_desk.services import daily_rules, entries
from sanitation_desk.tests import support

TODAY = date(2026, 12, 17)
BRICKS = "Date on which bricks are given"
CEMENT = "Date on which cement is given"
GATE = "First Phase Material is Given ?"
BASE = {"Date of agreement": "2026-07-01", GATE: "Yes", BRICKS: "2026-07-10", "Number of bricks given": 180,
        "Chalan number for first phase material Bricks": "351", "vendor name for first phase material Bricks": True,
        "Vendor name for first phase material Cement": True}


def found(changes, base=BASE):
    return daily_rules.warnings(dict(base, **changes), list(changes), TODAY)


class DailyRuleTests(SimpleTestCase):
    def test_every_material_of_the_form_belongs_to_one_phase(self):
        labels = [(phase["label"], [item["label"] for item in phase["materials"]]) for phase in daily_rules.PHASES]
        self.assertEqual(labels[0], ("Phase 1", ["Bricks", "Pre-mix plaster", "Sanala", "Sand", "Crush sand", "Fine sand",
                                                 "River sand", "Cement"]))
        self.assertEqual(labels[1:], [("Phase 2", ["Pan", "Tiles", "Other hardware items"]), ("Phase 3", ["Door", "Septic tank"])])

    def test_a_sound_correction_has_no_warnings(self):
        self.assertEqual(found({BRICKS: "2026-07-12"}), [])

    def test_a_future_date_and_a_date_before_the_agreement(self):
        self.assertEqual(found({BRICKS: "2026-12-18"}), [("D1", BRICKS + " cannot be a future date.")])
        self.assertEqual(found({BRICKS: "2026-06-30"}), [("D2", BRICKS + " cannot be before the Date of agreement.")])

    def test_a_material_dated_while_its_phase_is_not_marked_given(self):
        text = found({BRICKS: "2026-07-12"}, base=dict(BASE, **{GATE: "No"}))[0]
        self.assertEqual(text, ("D3", "Bricks has a date, but “First Phase Material is Given ?” is not Yes, so the app does not show it."))

    def test_a_newly_dated_material_says_what_the_app_will_ask_for(self):
        self.assertEqual(found({CEMENT: "2026-07-12"}), [
            ("D4", "Number of cement bags given is empty. The app asks for it once cement has a date."),
            ("D4", "Chalan Number for first phase material Cement is empty. The app asks for it once cement has a date."),
            ("D4", "Brand of cement bags given is empty. The app asks for it once cement has a date."),
        ])
        complete = {CEMENT: "2026-07-12", "Brand of cement bags given": "ACC", "Number of cement bags given": 4, "Chalan Number for first phase material Cement": "352"}
        self.assertEqual(found(complete), [])

    def test_completion_before_the_start(self):
        codes = found({"Date on which toilet construction has started": "2026-08-10",
                       "Date on which toilet construction is complete": "2026-08-01"})
        self.assertEqual([code for code, text in codes], ["D5"])

    def test_an_older_fault_the_change_does_not_touch_is_left_alone(self):
        self.assertEqual(found({"Number of bricks given": 200}, base=dict(BASE, **{CEMENT: "2026-07-12"})), [])


class DailyEntryTests(TestCase):
    def setUp(self):
        support.make_daily_form()
        self.slum = located(make_slum(make_city("Thane")))
        self.api = support.FakeApi({paths.program_encounter("day-1"): support.daily_entry(),
                                    paths.subject("hh-1"): support.household("hh-1", "0578")})

    def plan(self, wanted, uuid="day-1"):
        return entries.HANDLERS["daily"].plan_for(self.slum, {"uuid": uuid, "wanted": wanted}, self.api, {})[1]

    def test_a_phase_filled_in_one_go_sets_each_material_and_moves_the_lock(self):
        plan = self.plan({"set": {GATE: "Yes", BRICKS: "2026-07-12", CEMENT: "2026-07-12", "Number of cement bags given": 4,
                                  "Chalan Number for first phase material Cement": "352"}})
        self.assertEqual(plan.errors, [])
        self.assertEqual((plan.changes[BRICKS], plan.changes[CEMENT]), ("2026-07-12", "2026-07-12"))
        self.assertNotIn(GATE, plan.changes)       # already Yes: not a change
        self.assertEqual(json.loads(plan.changes["Saved dates (locked)"]), {"bricks": "2026-07-12", "cement": "2026-07-12"})
        self.assertEqual((plan.label, [w["text"] for w in plan.warnings]), ("Daily reporting, house 0578", [
            "Brand of cement bags given is empty. The app asks for it once cement has a date.",
            "Date of Cement is Defined But Vendor Not defined !!!"]))

    def test_warnings_come_from_the_daily_checks(self):
        plan = self.plan({"set": {CEMENT: "2026-07-12"}})
        self.assertEqual(sorted(w["code"] for w in plan.warnings), ["D10", "D4", "D4", "D4"])

    # -- two questions under one concept name (review finding C1)

    def test_a_question_asked_in_several_places_under_one_name_is_not_editable(self):
        plan = self.plan({"set": {"Vendor Name PMC": "Vendor B"}})
        self.assertEqual(plan.errors, ["Vendor Name PMC cannot be changed on the desk."])
        self.assertEqual(plan.changes, {})

    # -- hidden means hidden in the app for what the entry would hold (findings I1, I2)

    def test_a_quantity_stays_mandatory_while_its_material_keeps_a_date(self):
        plan = self.plan({"set": {GATE: "No"}, "clear": ["Number of bricks given"]})
        self.assertEqual(plan.errors, ["Number of bricks given is mandatory while the app shows it: it can be changed, not removed."])

    def test_a_material_is_taken_off_with_its_date_quantity_and_challan_in_one_save(self):
        plan = self.plan({"clear": [BRICKS, "Number of bricks given", "Chalan number for first phase material Bricks",
                                    "Vendor name for PMC for Bricks"]})
        self.assertEqual(plan.errors, [])
        self.assertIsNone(plan.changes["Number of bricks given"])

    def test_the_challan_number_stays_mandatory_while_the_vendor_is_recorded(self):
        entry = self.api.routes[paths.program_encounter("day-1")]
        entry["observations"]["vendor name for first phase material Bricks"] = {"c-y14": "Vendor A"}
        wanted = [BRICKS, "Number of bricks given", "Chalan number for first phase material Bricks"]
        self.assertEqual(len(self.plan({"clear": wanted}).errors), 1)
        self.assertEqual(self.plan({"clear": wanted + ["Vendor name for PMC for Bricks"]}).errors, [])

    def test_the_septic_tank_date_follows_the_agreement_not_the_third_phase(self):
        plan = self.plan({"set": {"Date on which septic tank is given": "2026-07-20"}})
        self.assertEqual([w["code"] for w in plan.warnings], [])

    def test_a_tracking_entry_is_not_accepted_as_a_daily_one(self):
        self.api.routes[paths.program_encounter("day-1")]["Encounter type"] = "Toilet Material & Construction Tracking"
        self.assertEqual(self.plan({"set": {BRICKS: "2026-07-12"}}).errors,
                         ["This record is a Toilet Material & Construction Tracking visit, not a daily reporting entry."])


class MoreDailyRuleTests(SimpleTestCase):
    def test_a_quantity_outside_the_forms_range(self):
        self.assertEqual(found({"Number of bricks given": 700}), [("D9", "Bricks Count Should be 1 to 670 !!")])
        self.assertEqual(found({"Number of cement bags given": 9, CEMENT: "2026-07-12",
                                "Brand of cement bags given": "ACC", "Chalan Number for first phase material Cement": "1"}), [("D9", "Cement Bags Count Should be 1 to 8 !!")])
        self.assertEqual(found({"Number of sand bags given": 40}), [])

    def test_the_first_material_more_than_ninety_days_after_the_agreement(self):
        late = found({BRICKS: "2026-10-05"})
        self.assertEqual(late, [("D6", BRICKS + " is the first material given, so it cannot be more than 90 days after the Date of agreement.")])
        self.assertEqual(found({BRICKS: "2026-09-29"}), [])

    def test_a_phase_marked_given_without_any_date(self):
        base = {"Date of agreement": "2026-07-01", GATE: "No"}
        self.assertEqual(daily_rules.warnings(dict(base, **{GATE: "Yes"}), [GATE], TODAY),
                         [("D7", "You had selected First Phase Material is Given as Yes but not provided date for first phase. Please check!!!")])

    def test_completion_before_a_later_phases_delivery(self):
        values = dict(BASE, **{"Second Phase Material is Given ?": "Yes", "Date on which pan is given": "2026-08-20",
                               "Chalan Number for second phase Pan": "9", "Date on which toilet construction has started": "2026-08-01",
                               "Date on which toilet construction is complete": "2026-08-10"})
        codes = daily_rules.warnings(values, ["Date on which toilet construction is complete"], TODAY)
        self.assertEqual(codes, [("D8", "You have selected Toilet Completion Date before the Second Phase Material delivery date. Please check!!!")])


class FormSaveCheckTests(SimpleTestCase):
    """The checks the Daily Reporting form makes when the field team saves it, word for word."""

    def check(self, values, changed):
        return daily_rules.warnings(dict({"Date of agreement": "2026-07-01"}, **values), changed, TODAY)

    def test_phase_one_counts_only_the_materials_the_form_lists(self):
        values = {GATE: "Yes", "Date on which Sanala are given ?": "2026-07-10"}
        self.assertIn("D7", [code for code, text in self.check(values, [GATE])])       # Sanala alone does not count

    def test_phase_three_counts_the_door_only(self):
        values = {"Third Phase Material is Given ?": "Yes", "Date on which septic tank is given": "2026-07-10"}
        self.assertEqual(self.check(values, ["Third Phase Material is Given ?"]), [
            ("D7", "You had selected Third Phase Material is Given as Yes but not provided date for Third phase. Please check!!!")])

    def test_completion_is_compared_with_phases_marked_given_only_door_first(self):
        values = {"Third Phase Material is Given ?": "No", "Date on which door is given": "2026-08-20",
                  "Second Phase Material is Given ?": "Yes", "Date on which pan is given": "2026-08-05",
                  "vendor name for first phase material Bricks": True, "Vendor name for second phase material Pan": True,
                  "Date on which toilet construction is complete": "2026-08-10"}
        self.assertEqual(self.check(values, ["Date on which toilet construction is complete"]), [])
        values["Date on which pan is given"] = "2026-08-12"
        self.assertEqual([code for code, text in self.check(values, ["Date on which toilet construction is complete"])], ["D8"])

    def test_a_dated_material_without_its_vendor(self):
        self.assertEqual(self.check({BRICKS: "2026-07-10", "Number of bricks given": 100, "Chalan number for first phase material Bricks": "1",
                                     GATE: "Yes"}, [BRICKS]), [("D10", "Date of Bricks is Defined But Vendor Not defined !!!")])
        self.assertEqual(self.check({"Date on which fine sand is given": "2026-07-10", "Number of fine sand bags given": 10,
                                     "Chalan number for first phase material Sand": "1", GATE: "Yes"}, ["Date on which fine sand is given"]),
                         [("D10", "Date of Sand is Defined But Vendor Not defined !!!")])
        with_vendor = {BRICKS: "2026-07-10", "Number of bricks given": 100, "Chalan number for first phase material Bricks": "1", GATE: "Yes",
                       "vendor name for first phase material Bricks": True}
        self.assertEqual(self.check(with_vendor, [BRICKS]), [])

    def test_a_future_agreement_date(self):
        self.assertEqual(self.check({"Date of agreement": "2026-12-20"}, ["Date of agreement"]),
                         [("D1", "Date of agreement cannot be a future date.")])

    def test_sand_is_not_offered_for_filling_a_phase(self):
        labels = [item["label"] for item in daily_rules.open_phases(daily_rules.PHASES)[0]["materials"]]
        self.assertNotIn("Sand", labels)
        self.assertIn("River sand", labels)
