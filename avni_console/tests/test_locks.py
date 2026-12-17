"""Lock fields follow the questions they lock when the console writes to AVNI."""

import json
from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase

from avni import paths
from avni.models import AvniForm, AvniFormQuestion
from avni_console.models import BulkUpdate
from avni.tests.support import FakeApi, program_encounter_record
from avni_console.services import bulk_update, locks, values

TODAY = date(2026, 12, 4)

AGREEMENT = ("Date of agreement", locks.AGREEMENT, "Date")
AGREEMENT_LOCK = ("Date of agreement (locked)", locks.AGREEMENT_LOCK, "Date")
CEMENT = ("Date on which cement is given", "c48f459a-c0b5-4928-a4d0-2f85251c9e16", "Date")
BRICKS = ("Date on which bricks are given", "79a468ad-87ef-4758-b551-b7f2150df654", "Date")
DOOR = ("Date on which door is given", "ee41ce0e-33a0-4913-a044-298114e82fd6", "Date")
STARTED = ("Date on which toilet construction has started", "7eac830d-5f10-4b20-98c3-ed181d14c2b5", "Date")
COMPLETED = ("Date on which toilet construction is complete", "f9551ca3-3fa9-4ac5-94cd-502c9bf9541f", "Date")
SAVED_DATES = ("Saved dates (locked)", locks.DAILY_SAVED_DATES, "Text")
DOOR_LOCK = ("Saved dates (locked) - Phase 3 door", locks.DOOR_LOCK, "Text")
CONSTRUCTION_LOCK = ("Saved dates (locked) - Construction", locks.CONSTRUCTION_LOCK, "Text")
SURVEY_DATE = ("Date of Survey", locks.SURVEY_DATE, "Date")
ACTIVITY_LOCK = ("Activity date lock (auto-filled, do not change)", locks.ACTIVITY_LOCK, "Text")
TOILET_AT_HOME = ("Do you have a toilet at home?", locks.TOILET_AT_HOME, "Coded")
TOILET_STATUS = ("Status of toilet under SBM ?", locks.TOILET_STATUS, "Coded")
TOILET_TYPE = ("Type of household toilet_1", locks.TOILET_TYPE, "Coded")
TOILET_LOCK = ("Saved toilet status (locked)", locks.TOILET_LOCK, "Text")


def lock_form(form_uuid, form_type, questions):
    form = AvniForm.objects.create(uuid=form_uuid, name=form_uuid, form_type=form_type)
    for number, (name, concept_uuid, data_type) in enumerate(questions):
        AvniFormQuestion.objects.create(form=form, uuid="q{}".format(number), question_name=name, concept_name=name,
                                        concept_uuid=concept_uuid, data_type=data_type)
    return form


def daily_form():
    return lock_form(locks.DAILY, "ProgramEncounter", [AGREEMENT, AGREEMENT_LOCK, CEMENT, BRICKS, DOOR, SAVED_DATES])


def tracking_form():
    return lock_form(locks.TRACKING, "ProgramEncounter",
                     [AGREEMENT, AGREEMENT_LOCK, DOOR, DOOR_LOCK, STARTED, COMPLETED, CONSTRUCTION_LOCK])


def sync(form, observations, changes):
    return locks.sync_lock_fields(form, {"observations": observations}, changes, "enc-1", today=TODAY)


class AgreementLockTests(TestCase):
    def test_daily_agreement_lock_takes_the_new_value(self):
        result = sync(daily_form(), {"Date of agreement": "2026-11-01T18:30:00.000Z",
                                     "Date of agreement (locked)": "2026-11-01T18:30:00.000Z"},
                      {"Date of agreement": "2026-11-05"})
        self.assertEqual(result["Date of agreement (locked)"], "2026-11-05")

    def test_tracking_agreement_lock_takes_the_new_value(self):
        result = sync(tracking_form(), {"Date of agreement": "2026-11-01"}, {"Date of agreement": "2026-11-05"})
        self.assertEqual(result["Date of agreement (locked)"], "2026-11-05")

    def test_lock_not_on_the_form_is_not_written(self):
        form = lock_form(locks.DAILY, "ProgramEncounter", [AGREEMENT, CEMENT])
        result = sync(form, {}, {"Date of agreement": "2026-11-05", "Date on which cement is given": "2026-11-07"})
        self.assertEqual(result, {"Date of agreement": "2026-11-05", "Date on which cement is given": "2026-11-07"})


class JsonLockTests(TestCase):
    def setUp(self):
        self.form = daily_form()

    def test_only_the_changed_key_moves(self):
        saved = '{"bricks":"2026-11-02","cement":"2026-11-05","door":"2026-11-20"}'
        result = sync(self.form, {"Saved dates (locked)": saved}, {"Date on which cement is given": "2026-11-07"})
        lock = result["Saved dates (locked)"]
        self.assertEqual(lock, '{"bricks":"2026-11-02","cement":"2026-11-07","door":"2026-11-20"}')
        self.assertEqual(json.loads(lock), {"bricks": "2026-11-02", "cement": "2026-11-07", "door": "2026-11-20"})

    def test_cleared_date_drops_its_key(self):
        saved = '{"bricks":"2026-11-02","cement":"2026-11-05"}'
        result = sync(self.form, {"Saved dates (locked)": saved, "Date on which cement is given": "2026-11-05"},
                      {"Date on which cement is given": values.CLEAR})
        self.assertEqual(json.loads(result["Saved dates (locked)"]), {"bricks": "2026-11-02"})

    def test_missing_or_empty_lock_stays_missing(self):
        for observations in ({}, {"Saved dates (locked)": ""}):
            result = sync(self.form, observations, {"Date on which cement is given": "2026-11-07"})
            self.assertNotIn("Saved dates (locked)", result)

    def test_lock_that_does_not_parse_is_rebuilt_and_logged(self):
        observations = {"Saved dates (locked)": "{not json", "Date on which bricks are given": "2026-11-01T18:30:00.000Z",
                        "Date on which cement is given": "2026-11-05"}
        with self.assertLogs(locks.logger, "WARNING") as logged:
            result = sync(self.form, observations, {"Date on which cement is given": "2026-11-07"})
        self.assertEqual(json.loads(result["Saved dates (locked)"]), {"bricks": "2026-11-02", "cement": "2026-11-07"})
        self.assertIn("enc-1", logged.output[0])

    def test_utc_value_is_stored_as_the_india_day(self):
        self.assertEqual(locks.ist_day("2026-11-19T18:30:00.000Z"), "2026-11-20")
        self.assertEqual(locks.ist_day("2026-11-19T18:29:59.000Z"), "2026-11-19")
        self.assertEqual(locks.ist_day("2026-11-20"), "2026-11-20")
        result = sync(self.form, {"Saved dates (locked)": "{}"}, {"Date on which cement is given": "2026-11-19T18:30:00.000Z"})
        self.assertEqual(json.loads(result["Saved dates (locked)"]), {"cement": "2026-11-20"})

    def test_old_date_is_still_written(self):
        result = sync(self.form, {"Saved dates (locked)": '{"cement":"2026-11-05"}'},
                      {"Date on which cement is given": "2025-01-10"})
        self.assertEqual(json.loads(result["Saved dates (locked)"]), {"cement": "2025-01-10"})

    def test_lock_already_matching_is_not_rewritten(self):
        result = sync(self.form, {"Saved dates (locked)": '{"cement":"2026-11-07"}'},
                      {"Date on which cement is given": "2026-11-07"})
        self.assertNotIn("Saved dates (locked)", result)

    def test_unchanged_question_writes_no_lock(self):
        observations = {"Saved dates (locked)": '{"cement":"2026-11-05"}', "Date of agreement (locked)": "2026-11-01"}
        result = sync(self.form, observations, {})
        self.assertEqual(result, {})

    def test_lock_as_the_app_saves_it_keeps_its_text_and_order(self):
        saved = ('{"bricks":"2026-10-16","cement":"2026-10-16","door":"2026-10-19",'
                 '"completed":"2026-10-31","drainage":"2026-11-01"}')
        observations = {"Saved dates (locked)": saved, "Date on which cement is given": "2026-10-15T18:30:00.000Z"}
        result = sync(self.form, observations, {"Date on which cement is given": "2026-10-18"})
        self.assertEqual(result["Saved dates (locked)"], saved.replace('"cement":"2026-10-16"', '"cement":"2026-10-18"'))

    def test_new_visit_lock_gets_the_key(self):
        result = sync(self.form, {"Saved dates (locked)": "{}"}, {"Date on which bricks are given": "2026-12-01"})
        self.assertEqual(result["Saved dates (locked)"], '{"bricks":"2026-12-01"}')

    def test_lock_sent_in_the_request_is_kept(self):
        result = sync(self.form, {"Saved dates (locked)": '{"cement":"2026-11-05"}'},
                      {"Date on which cement is given": "2026-11-07", "Saved dates (locked)": '{"cement":"2026-11-09"}'})
        self.assertEqual(result["Saved dates (locked)"], '{"cement":"2026-11-09"}')


class TrackingPageLockTests(TestCase):
    def setUp(self):
        self.form = tracking_form()
        self.observations = {
            "Saved dates (locked) - Phase 3 door": '{"door":"2026-11-10"}',
            "Saved dates (locked) - Construction": '{"started":"2026-11-12","completed":"2026-11-20","drainage":"2026-11-22"}',
        }

    def test_door_moves_only_its_page_lock(self):
        result = sync(self.form, self.observations, {"Date on which door is given": "2026-11-11"})
        self.assertEqual(result, {"Date on which door is given": "2026-11-11",
                                  "Saved dates (locked) - Phase 3 door": '{"door":"2026-11-11"}'})
        self.assertNotIn("Saved dates (locked)", result)

    def test_completion_moves_only_its_key(self):
        result = sync(self.form, self.observations, {"Date on which toilet construction is complete": "2026-11-21"})
        self.assertEqual(json.loads(result["Saved dates (locked) - Construction"]),
                         {"started": "2026-11-12", "completed": "2026-11-21", "drainage": "2026-11-22"})
        self.assertNotIn("Saved dates (locked) - Phase 3 door", result)


class ActivityLockTests(TestCase):
    def setUp(self):
        self.form = lock_form(locks.MOBILIZATION, "IndividualProfile", [SURVEY_DATE, ACTIVITY_LOCK])

    def test_changed_date_is_frozen(self):
        result = sync(self.form, {"Date of Survey": "2026-11-20", ACTIVITY_LOCK[0]: "2026-11-20|2026-11-20"},
                      {"Date of Survey": "2026-11-19T18:30:00.000Z"})
        self.assertEqual(result[ACTIVITY_LOCK[0]], "2026-11-20|saved-earlier")

    def test_cleared_date_opens_the_lock_today(self):
        result = sync(self.form, {"Date of Survey": "2026-11-20"}, {"Date of Survey": values.CLEAR})
        self.assertEqual(result[ACTIVITY_LOCK[0]], "|2026-12-04")


class ToiletLockTests(TestCase):
    def setUp(self):
        self.form = lock_form(locks.SANITATION, "Encounter", [TOILET_AT_HOME, TOILET_STATUS, TOILET_LOCK])
        self.own = {"Do you have a toilet at home?": "Yes", "Status of toilet under SBM ?": locks.COMPLETED,
                    "Saved toilet status (locked)": "own|2026-10-01"}

    def test_own_to_not_own_opens_the_lock_today(self):
        result = sync(self.form, self.own, {"Do you have a toilet at home?": "No"})
        self.assertEqual(result["Saved toilet status (locked)"], "|2026-12-04")

    def test_not_own_to_own_is_saved_earlier(self):
        observations = {"Do you have a toilet at home?": "Yes", "Status of toilet under SBM ?": "Under construction"}
        result = sync(self.form, observations, {"Status of toilet under SBM ?": locks.COMPLETED})
        self.assertEqual(result["Saved toilet status (locked)"], "own|saved-earlier")

    def test_change_that_keeps_own_leaves_the_lock(self):
        form = lock_form(locks.SANITATION_INP, "Encounter", [TOILET_AT_HOME, TOILET_STATUS, TOILET_TYPE, TOILET_LOCK])
        observations = {"Do you have a toilet at home?": "Yes", "Type of household toilet_1": "Own toilet"}
        result = sync(form, observations, {"Status of toilet under SBM ?": "Under construction"})
        self.assertNotIn("Saved toilet status (locked)", result)

    def test_inp_sbm_toilet_counts_only_when_completed(self):
        form = lock_form(locks.SANITATION_INP, "Encounter", [TOILET_AT_HOME, TOILET_STATUS, TOILET_TYPE, TOILET_LOCK])
        observations = {"Do you have a toilet at home?": "Yes", "Type of household toilet_1": "Own toilet"}
        result = sync(form, observations, {"Type of household toilet_1": "Toilet under SBM"})
        self.assertEqual(result["Saved toilet status (locked)"], "|2026-12-04")


class BulkUpdateLockTests(TestCase):
    """A spreadsheet row that moves the agreement date writes its lock in the same PUT."""

    def test_put_body_carries_the_lock(self):
        form = daily_form()
        record = program_encounter_record("penc-1", observations={
            "Date of agreement": "2026-11-01", "Date of agreement (locked)": "2026-11-01",
            "Saved dates (locked)": '{"cement":"2026-11-05"}', "Date on which cement is given": "2026-11-05"})
        api = FakeApi({paths.program_encounter("penc-1"): record})
        bulk = BulkUpdate(requested_by=User.objects.create(username="data"), form=form, subject_type="Household",
                          level="encounter")
        plan = bulk_update.Plan.__new__(bulk_update.Plan)
        plan.id_header = "uuid"
        plan.questions = {"agreement": form.questions.get(concept_name="Date of agreement"),
                          "cement": form.questions.get(concept_name="Date on which cement is given")}
        plan.reserved = {}
        result = bulk_update.process_row(bulk, plan, {"uuid": "penc-1", "agreement": "05/11/2026", "cement": "07/11/2026"},
                                         api, dry_run=False)
        self.assertFalse(result.failed, result.error)
        method, path, body = api.writes[0]
        self.assertEqual(body["observations"]["Date of agreement (locked)"], "2026-11-05")
        self.assertEqual(body["observations"]["Saved dates (locked)"], '{"cement":"2026-11-07"}')
        self.assertIn("Date of agreement (locked)", [line.field for line in result.lines])


# -- Phase 1 / Phase 2: the lock also keeps a version list (`_v`) and the day each was entered (`_on`) --------

P1_DATE = "Phase 1 delivery date (latest)"
P1_LOCK = "Saved dates (locked) - Phase 1"
P1_HISTORY = "Phase 1 delivery history"
BRICKS_QTY, CEMENT_QTY = "Number of bricks given", "Number of cement bags given"


def versioned_form():
    form = AvniForm.objects.create(uuid=locks.TRACKING, name="Tracking", form_type="ProgramEncounter")
    specs = [
        ("q1", P1_DATE, "53075a94-153f-4bc4-b467-d75379549cdb", "Date", ""),
        ("q2", "Phase 1 items given", "c-items", "Coded", ""),
        ("q3", "Phase 1 material quantities", "c-group", "QuestionGroup", ""),
        ("q4", BRICKS_QTY, "c-bricks", "Numeric", "q3"),
        ("q5", CEMENT_QTY, "c-cement", "Numeric", "q3"),
        ("q6", P1_LOCK, locks.PHASE1_LOCK, "Text", ""),
        ("q7", P1_HISTORY, "c-history", "Text", ""),
        ("q8", DOOR[0], DOOR[1], "Date", ""),
        ("q9", DOOR_LOCK[0], DOOR_LOCK[1], "Text", ""),
    ]
    for uuid, name, concept_uuid, data_type, parent in specs:
        AvniFormQuestion.objects.create(form=form, uuid=uuid, question_name=name, concept_name=name, concept_uuid=concept_uuid,
                                        data_type=data_type, parent_uuid=parent, is_multi_select=name == "Phase 1 items given",
                                        answers=["Bricks", "Cement", "Sanala"] if data_type == "Coded" else None)
    return form


def version(day, items, bricks, cement, on):
    return {"d": day, "items": items, "qty": {BRICKS_QTY: bricks, CEMENT_QTY: cement}, "on": on}


def phase_one(versions, day="2026-12-15T18:30:00.000Z", items=("Bricks", "Cement"), bricks=180, cement=4, lock=True):
    observations = {P1_DATE: day, "Phase 1 items given": list(items),
                    "Phase 1 material quantities": {"c-bricks": bricks, "c-cement": cement}}
    if lock:
        last = versions[-1]
        observations[P1_LOCK] = json.dumps({"p1": last["d"], "_on": {"p1": last["on"]}, "_v": {"p1": versions}},
                                           separators=(",", ":"))
    return observations


class VersionLockTests(TestCase):
    def setUp(self):
        self.form = versioned_form()
        self.one = [version("2026-12-16", ["Bricks", "Cement"], 180, 4, "2026-12-16")]

    def test_a_corrected_date_replaces_the_latest_version_and_keeps_the_day_it_was_entered(self):
        merged = sync(self.form, phase_one(self.one), {P1_DATE: "2026-12-14"})
        self.assertEqual(merged[P1_LOCK], '{"p1":"2026-12-14","_on":{"p1":"2026-12-16"},"_v":{"p1":[{"d":"2026-12-14",'
                         '"items":["Bricks","Cement"],"qty":{"Number of bricks given":180,"Number of cement bags given":4},'
                         '"on":"2026-12-16"}]}}')
        self.assertEqual(merged[P1_HISTORY], "Version 1 (entered on 16-12-2026): delivery date 14-12-2026; "
                         "items: Bricks, Cement; bricks 180, cement bags 4")

    def test_a_corrected_quantity_or_item_alone_also_moves_the_version(self):
        merged = sync(self.form, phase_one(self.one), {BRICKS_QTY: 130})
        self.assertEqual(json.loads(merged[P1_LOCK])["_v"]["p1"], [version("2026-12-16", ["Bricks", "Cement"], 130, 4, "2026-12-16")])
        merged = sync(self.form, phase_one(self.one), {"Phase 1 items given": ["Sanala", "Bricks", "Cement"]})
        self.assertEqual(json.loads(merged[P1_LOCK])["_v"]["p1"][0]["items"], ["Bricks", "Cement", "Sanala"])

    def test_only_the_latest_of_several_versions_is_replaced(self):
        two = [version("2026-12-01", ["Bricks"], 100, 0, "earlier"), version("2026-12-16", ["Bricks", "Cement"], 180, 4, "2026-12-16")]
        merged = sync(self.form, phase_one(two), {P1_DATE: "2026-12-15"})
        versions = json.loads(merged[P1_LOCK])["_v"]["p1"]
        self.assertEqual(versions, [two[0], version("2026-12-15", ["Bricks", "Cement"], 180, 4, "2026-12-16")])
        self.assertEqual(merged[P1_HISTORY].split("\n")[0], "Version 1 (saved before versions were kept): delivery date "
                         "01-12-2026; items: Bricks; bricks 100, cement bags 0")

    def test_a_lock_from_before_versions_were_kept_gets_only_its_key(self):
        observations = phase_one(self.one, lock=False)
        observations[P1_LOCK] = '{"p1":"2026-12-16"}'
        merged = sync(self.form, observations, {P1_DATE: "2026-12-14"})
        self.assertEqual(merged[P1_LOCK], '{"p1":"2026-12-14"}')
        self.assertNotIn(P1_HISTORY, merged)

    def test_a_missing_lock_stays_missing(self):
        merged = sync(self.form, phase_one(self.one, lock=False), {P1_DATE: "2026-12-14"})
        self.assertNotIn(P1_LOCK, merged)

    def test_a_removed_quantity_leaves_the_version(self):
        merged = sync(self.form, phase_one(self.one), {CEMENT_QTY: values.CLEAR})
        self.assertEqual(json.loads(merged[P1_LOCK])["_v"]["p1"][0]["qty"], {BRICKS_QTY: 180})

    def test_a_page_lock_that_records_entry_days_marks_a_corrected_date_as_saved_earlier(self):
        observations = {DOOR[0]: "2026-12-10", DOOR_LOCK[0]: '{"door":"2026-12-10","_on":{"door":"2026-12-10"}}'}
        merged = sync(self.form, observations, {DOOR[0]: "2026-12-08"})
        self.assertEqual(merged[DOOR_LOCK[0]], '{"door":"2026-12-08","_on":{"door":"earlier"}}')

    def test_a_page_lock_without_entry_days_keeps_its_shape(self):
        observations = {DOOR[0]: "2026-12-10", DOOR_LOCK[0]: '{"door":"2026-12-10"}'}
        self.assertEqual(sync(self.form, observations, {DOOR[0]: "2026-12-08"})[DOOR_LOCK[0]], '{"door":"2026-12-08"}')


class PhaseRemovedTests(TestCase):
    def test_a_phase_with_nothing_left_has_no_delivery_versions_and_no_history(self):
        form = versioned_form()
        one = [version("2026-12-16", ["Bricks", "Cement"], 180, 4, "2026-12-16")]
        observations = phase_one(one)
        observations[P1_HISTORY] = "Version 1 (entered on 16-12-2026): delivery date 16-12-2026; items: Bricks, Cement"
        merged = sync(form, observations, {P1_DATE: values.CLEAR, "Phase 1 items given": values.CLEAR,
                                           BRICKS_QTY: values.CLEAR, CEMENT_QTY: values.CLEAR})
        self.assertEqual(merged[P1_LOCK], '{"_v":{"p1":[]}}')
        self.assertIs(merged[P1_HISTORY], values.CLEAR)
