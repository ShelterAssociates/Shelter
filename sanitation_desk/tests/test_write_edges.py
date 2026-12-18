"""Edge cases of the save path found by the independent review of 18-12-2026. Each test names its finding."""

from datetime import timedelta
from unittest import mock

import requests
from django.db import connection
from django.test import override_settings
from django.utils import timezone

from avni import paths
from avni_console.services import values
from sanitation_desk.models import ChangeSet, FieldChange, HouseholdNote, RecordChange
from sanitation_desk.services import challan_io, safe_write
from sanitation_desk.tests import support
from sanitation_desk.tests.test_challan_plan import PlanTestCase
from sanitation_desk.tests.test_safe_write import CHALLAN, LiveApi, PutApi, SafeWriteTestCase, TrackingWriteTestCase


class LateApi(LiveApi):
    """The write times out, and AVNI applies it only after the first read-back."""

    def __init__(self, routes):
        super().__init__(routes)
        self.held = None

    def patch(self, path, body, timeout=None):
        self.writes.append(("PATCH", path, body))
        self.held = (path, body)
        raise requests.exceptions.ReadTimeout("no answer")

    def apply_now(self):
        path, body = self.held
        LiveApi.patch(self, path, body)


class UncertainWriteTests(SafeWriteTestCase):
    api_class = LateApi

    def test_a_write_avni_may_still_be_applying_stays_unknown_and_settles_later(self):        # finding 1
        record = self.confirm(self.preview({"number": "0400"})["token"], acknowledged=self.ticks({"number": "0400"})).records.get()
        self.assertEqual(record.status, "written")
        self.assertIn("may still", record.error)
        self.api.apply_now()
        RecordChange.objects.filter(pk=record.pk).update(started_on=timezone.now() - timedelta(minutes=20))
        record.refresh_from_db()
        self.assertEqual(safe_write.recheck(record, api=self.api), "verified")

    def ticks(self, wanted):
        return [w["key"] for r in self.preview(wanted)["records"] for w in r["warnings"]]


class VoidOnlyChallanTests(SafeWriteTestCase):
    def test_a_household_can_never_be_voided_through_the_challan_desk(self):           # finding 2
        self.api.routes[paths.subject("hh-1")] = support.household("hh-1", "0578")
        preview = safe_write.preview(self.user, self.slum, "challan", [{"uuid": "hh-1", "wanted": {"void": True}}], api=self.api)
        self.assertIsNone(preview["token"])
        self.assertEqual(preview["records"][0]["errors"], ["This record is a Household, not a challan."])

    def test_avni_answering_with_another_record_is_refused(self):
        self.api.routes[paths.subject("ch-9")] = self.api.routes[CHALLAN]
        preview = safe_write.preview(self.user, self.slum, "challan", [{"uuid": "ch-9", "wanted": {"number": "1"}}], api=self.api)
        self.assertEqual(preview["records"][0]["errors"], ["AVNI answered with another record. Nothing can be planned for it."])


class LockTests(SafeWriteTestCase):
    def test_a_record_another_save_holds_is_not_written_twice(self):                    # finding 4
        preview = self.preview({"number": "0400"})
        ticks = [w["key"] for r in preview["records"] for w in r["warnings"]]
        other = connection.copy()
        try:
            with other.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_lock(hashtext(%s))", [safe_write.lock_name("ch-1")])
            record = self.confirm(preview["token"], acknowledged=ticks).records.get()
        finally:
            other.close()
        self.assertEqual(record.status, "failed")
        self.assertIn("being saved by someone else", record.error)
        self.assertEqual(self.patches(), [])


class ChallanOddInputTests(PlanTestCase):
    def test_a_very_long_number_is_refused(self):                                        # finding 6
        self.assertEqual(self.plan({"number": "9" * 60}).errors, ["A challan number has at most 50 characters."])

    def test_materials_typed_twice_are_written_once(self):                                 # finding 10
        self.assertEqual(self.plan({"materials": ["Bricks", "Bricks", "Cement"]}).changes["Phase 1 items given"], ["Bricks", "Cement"])

    def test_a_phase_change_clears_every_other_phase_list(self):                          # finding 11
        fetched = support.challan(phase="Phase 3 (door)", materials=(), households=("hh-1",))
        fetched["observations"]["Phase 2 items given"] = ["Pan"]
        plan = self.plan({"phase": "Phase 1", "materials": ["Bricks"]}, fetched=fetched)
        self.assertIsNone(plan.changes["Phase 2 items given"])

    def test_a_household_both_added_and_removed_is_refused(self):                          # finding 12
        self.assertIn("0583 is both added and taken off. Choose one.", self.plan({"add": ["hh-3"], "remove": ["hh-3"]}).errors)

    def test_a_void_says_when_the_challan_was_changed_lately(self):                         # finding 8
        fetched = support.challan(households=("hh-1",), modified="2026-12-30T05:00:00.000Z")
        self.assertEqual(self.codes(self.plan({"void": True}, fetched=fetched)), ["P1", "V1"])

    def test_bringing_back_a_voided_challan_checks_its_number_and_households(self):       # finding 8
        twin = support.challan("ch-2", households=("hh-1",))
        self.challans.append(twin)
        fetched = support.challan(households=("hh-1",), voided=True)
        codes = self.codes(self.plan({"unvoid": True}, fetched=fetched))
        self.assertIn("W8", codes)
        self.assertIn("W7", codes)


class SameRecordTwiceTests(SafeWriteTestCase):
    def test_one_record_twice_in_one_review_is_refused(self):                               # finding 12
        items = [{"uuid": "ch-1", "wanted": {"number": "1"}}, {"uuid": "ch-1", "wanted": {"number": "2"}}]
        with self.assertRaises(safe_write.Refused):
            safe_write.preview(self.user, self.slum, "challan", items, api=self.api)


class UndoLimitTests(SafeWriteTestCase):
    def test_a_change_that_gave_a_challan_its_first_phase_cannot_be_undone_and_says_why(self):  # finding 5, 20
        self.api.routes[CHALLAN]["observations"].pop("Material phase")
        preview = self.preview({"phase": "Phase 1", "materials": ["Bricks"]})
        record = self.confirm(preview["token"], acknowledged=[w["key"] for r in preview["records"] for w in r["warnings"]]).records.get()
        with self.assertRaises(safe_write.Refused) as caught:
            safe_write.revert_item(record)
        self.assertIn("had no phase", str(caught.exception))


class LogTruthTests(SafeWriteTestCase):
    def test_a_record_not_written_has_no_field_rows(self):                                 # finding 14
        preview = self.preview({"number": "0400"})
        self.api.routes[CHALLAN]["audit"]["Last modified at"] = "2026-12-31T00:00:00.000Z"
        record = self.confirm(preview["token"], acknowledged=[w["key"] for r in preview["records"] for w in r["warnings"]]).records.get()
        self.assertEqual(record.status, "conflict")
        self.assertFalse(FieldChange.objects.filter(record_change=record).exists())

    def test_a_dry_run_leaves_no_note(self):                                               # finding 19
        with override_settings(SANITATION_DESK_WRITES_ENABLED=False):
            self.confirm(self.preview()["token"], note="Added from the photo.")
        self.assertFalse(HouseholdNote.objects.exists())

    def test_never_sent_is_not_reported_as_a_wrong_write(self):                           # finding 15
        preview = self.preview({"number": "0400"})
        change_set = ChangeSet.objects.get(token=preview["token"])
        ChangeSet.objects.filter(pk=change_set.pk).update(token_spent=True, status="running", confirmed_on=timezone.now() - timedelta(hours=1),
                                                          summary="1 failed; The note was not saved (x).")
        record = RecordChange.objects.select_related("change_set").get(change_set_id=change_set.pk)
        self.api.routes[CHALLAN]["audit"]["Last modified at"] = "2026-12-31T00:00:00.000Z"
        self.assertEqual(safe_write.recheck(record, api=self.api), "failed")
        record.refresh_from_db()
        self.assertIn("never sent", record.error)
        self.assertIn("The note was not saved (x).", ChangeSet.objects.get(pk=change_set.pk).summary)

    def test_a_save_whose_records_were_written_but_not_checked_is_not_called_failed(self):  # finding 7
        change_set = ChangeSet.objects.create(user=self.user, slum=self.slum, source="challan", status="running", token="z")
        record = RecordChange.objects.create(change_set=change_set, kind="subject", record_uuid="ch-1", form_uuid="f", status="unverified")
        safe_write.close(change_set, [record], [])
        self.assertEqual(change_set.status, "unchecked")


class EmptyGroupTests(TrackingWriteTestCase):
    def test_removing_every_answer_of_a_group_removes_the_group(self):                    # finding 13
        self.save({"clear": ["Number of bricks given", "Number of cement bags given"]})
        self.assertNotIn("Phase 1 material quantities", self.api.writes[0][2]["observations"])


class NumberTests(TrackingWriteTestCase):
    def test_numbers_that_are_not_numbers_are_refused_and_the_same_number_is_no_change(self):  # finding 9
        for raw in ("nan", "inf", "-inf"):
            with self.assertRaises(values.CellError):
                values.number(raw)
        self.assertEqual(values.number("180.0"), 180)
        self.assertEqual(values.number("1e2"), 100)
        preview = safe_write.preview(self.user, self.slum, "tracking", [{"uuid": "trk-1", "wanted": {"set": {"Number of bricks given": "180.0"}}}], api=self.api)
        self.assertTrue(preview["records"][0]["empty"])

    def test_the_reserved_clear_word_cannot_be_typed_as_an_answer(self):                   # finding 22
        preview = safe_write.preview(self.user, self.slum, "tracking", [{"uuid": "trk-1", "wanted": {"set": {"Comments - Page 5 (Construction)": "__CLEAR__"}}}], api=self.api)
        self.assertTrue(preview["records"][0]["errors"])


class MirrorTests(TrackingWriteTestCase):
    def test_a_removed_tracking_date_also_leaves_the_mastersheet_table(self):             # finding 3
        from mastersheet.models import ToiletConstruction
        from sanitation_desk.services import entries
        row = ToiletConstruction.objects.create(household_number="0578", slum=self.slum, source_uuid="trk-1",
                                                phase_two_material_date=timezone.now().date(), phase_one_material_date=timezone.now().date())
        record = RecordChange(record_uuid="trk-1", household_uuids="", plan={"planned": {"changes": {"Phase 2 delivery date (latest)": None}}},
                              status="verified")
        with mock.patch("sanitation_desk.services.entries.queue.enqueue"):
            entries.HANDLERS["tracking"].mirror_removals(record)
        row.refresh_from_db()
        self.assertIsNone(row.phase_two_material_date)
        self.assertIsNotNone(row.phase_one_material_date)


class RecheckWhileRunningTests(SafeWriteTestCase):
    def test_a_save_still_working_through_its_records_cannot_be_rechecked(self):          # finding 22
        preview = self.preview({"number": "0400"})
        change_set = ChangeSet.objects.get(token=preview["token"])
        ChangeSet.objects.filter(pk=change_set.pk).update(token_spent=True, status="running", confirmed_on=timezone.now() - timedelta(hours=1))
        first = change_set.records.get()
        other = RecordChange.objects.create(change_set=change_set, kind="subject", record_uuid="ch-2", form_uuid="f",
                                            started_on=timezone.now() - timedelta(minutes=1))
        with self.assertRaises(safe_write.Refused):
            safe_write.recheck(RecordChange.objects.select_related("change_set").get(pk=first.pk), api=self.api)


class LatestEntryTieTests(PlanTestCase):
    def test_two_entries_of_one_visit_time_are_chosen_as_the_copy_chooses(self):             # data finding 24
        from sanitation_desk.services import live
        a = dict(support.tracking("trk-a"), **{"Encounter date time": "2026-12-01T06:00:00.000Z"})
        b = dict(support.tracking("trk-b"), **{"Encounter date time": "2026-12-01T06:00:00.000Z"})
        a["audit"] = {"Last modified at": "2026-12-02T00:00:00.000Z"}
        b["audit"] = {"Last modified at": "2026-12-01T00:00:00.000Z"}
        household = support.household("hh-1", "0578", enrolments=("enr-1",))
        for order in (("trk-a", "trk-b"), ("trk-b", "trk-a")):
            api = support.FakeApi({paths.program_enrolment("enr-1"): support.enrolment(encounters=order),
                                   paths.program_encounter("trk-a"): a, paths.program_encounter("trk-b"): b})
            self.assertEqual(live.latest_tracking(household, api)["ID"], "trk-a")
