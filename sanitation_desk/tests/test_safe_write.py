"""The one path by which the desk changes AVNI: preview, confirm, re-check, write, read back, log."""

from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from avni import paths
from avni.client import AvniError
from avni.tests.support import located, make_city, make_slum
from sanitation_desk.models import ChangeSet, FieldChange, HouseholdNote, RecordChange
from sanitation_desk.services import live, register, safe_write
from sanitation_desk.tests import support

REASON = "Challan photo shows two more houses."
CHALLAN = paths.subject("ch-1")


class LiveApi(support.FakeApi):
    """A fake AVNI that applies a PATCH to the record it serves, as the real one does."""

    def patch(self, path, body, timeout=None):
        self.writes.append(("PATCH", path, body))
        record = self.routes[path]
        for concept, value in (body.get("observations") or {}).items():
            if value is None:
                record["observations"].pop(concept, None)
            else:
                record["observations"][concept] = self.stored(concept, value)
        if "First name" in body:
            record["observations"]["First name"] = body["First name"]
        if "Voided" in body:
            record["Voided"] = body["Voided"]
        record["audit"]["Last modified at"] = "2026-12-30T10:00:00.000Z"
        return support.FakeResponse(200, {})

    def stored(self, concept, value):
        return value


class IgnoringApi(LiveApi):
    def patch(self, path, body, timeout=None):
        self.writes.append(("PATCH", path, body))
        return support.FakeResponse(200, {})


class RejectingApi(LiveApi):
    def patch(self, path, body, timeout=None):
        self.writes.append(("PATCH", path, body))
        return support.FakeResponse(400, {"message": "Answer concept with name=Gold not found"})


class InstantApi(LiveApi):
    """Stores a day the way the phone app does, as the UTC instant of India midnight."""

    def stored(self, concept, value):
        return "2026-12-13T18:30:00.000Z" if value == "2026-12-14" else value


@override_settings(SANITATION_DESK_WRITES_ENABLED=True)
class SafeWriteTestCase(TestCase):
    api_class = LiveApi

    def setUp(self):
        support.make_register_form()
        self.slum = located(make_slum(make_city("Thane")))
        self.user = User.objects.create(username="data", is_superuser=True)
        routes = {CHALLAN: support.challan(households=("hh-1",))}
        routes[paths.subjects(register.SUBJECT_TYPE, live.EVERYTHING, support.LOCATION, size=live.PAGE_SIZE)] = \
            support.page([support.challan(households=("hh-1",))])
        for uuid, number in (("hh-1", "0578"), ("hh-3", "0583")):
            routes.update(support.household_routes(uuid, number))
        self.api = self.api_class(routes)
        patcher = mock.patch("sanitation_desk.services.safe_write.refresh_copy")
        self.refresh = patcher.start()
        self.addCleanup(patcher.stop)

    def preview(self, wanted=None, user=None):
        items = [{"uuid": "ch-1", "wanted": wanted or {"add": ["hh-3"]}}]
        return safe_write.preview(user or self.user, self.slum, "challan", items, api=self.api)

    def confirm(self, token, acknowledged=(), reason=REASON, category="missed_household", note="", user=None):
        return safe_write.confirm(user or self.user, token, acknowledged, category, reason, note=note, api=self.api)

    def patches(self):
        return [write for write in self.api.writes if write[0] == "PATCH"]


class HappyPathTests(SafeWriteTestCase):
    def test_the_change_is_written_read_back_and_logged(self):
        preview = self.preview()
        self.assertEqual(self.patches(), [])
        change_set = self.confirm(preview["token"])
        self.assertEqual(self.patches(), [("PATCH", CHALLAN, {
            "Subject type": "Material Delivery Register", "observations": {"Households served": ["hh-1", "hh-3"]}})])
        record = change_set.records.get()
        self.assertEqual((change_set.status, record.status, change_set.dry_run), ("done", "verified", False))
        self.assertEqual((change_set.reason, change_set.reason_category), (REASON, "missed_household"))
        self.assertEqual(record.before["observations"]["Households served"], ["hh-1"])
        self.assertEqual(record.after["observations"]["Households served"], ["hh-1", "hh-3"])
        self.assertEqual(record.avni_modified_after, "2026-12-30T10:00:00.000Z")
        field = FieldChange.objects.get()
        self.assertEqual((field.action, field.new_value), ("add", {"uuid": "hh-3", "number": "0583"}))
        self.assertEqual((self.refresh.call_args[0][0], self.refresh.call_args[0][1].record_uuid), ("challan", "ch-1"))

    def test_the_number_goes_as_a_top_level_field(self):
        change_set = self.confirm(self.preview({"number": "0367"})["token"])
        self.assertEqual(self.patches()[0][2], {"Subject type": "Material Delivery Register", "First name": "0367"})
        self.assertEqual(change_set.records.get().status, "verified")

    def test_a_note_is_left_on_every_household_the_change_touches(self):
        change_set = self.confirm(self.preview()["token"], note="Added from the photo.")
        note = HouseholdNote.objects.get()
        self.assertEqual((note.household_uuid, note.household_number, note.text, note.change_set_id),
                         ("hh-3", "0583", "Added from the photo.", change_set.pk))

    def test_a_refresh_failure_is_reported_but_the_change_stands(self):
        self.refresh.side_effect = RuntimeError("sync down")
        change_set = self.confirm(self.preview()["token"])
        self.assertEqual(change_set.records.get().status, "verified")
        self.assertIn("copy was not refreshed", change_set.summary)


class DayFormTests(SafeWriteTestCase):
    api_class = InstantApi

    def test_a_day_read_back_as_an_instant_still_counts_as_saved(self):
        preview = self.preview({"date": "2026-12-14"})
        keys = [w["key"] for record in preview["records"] for w in record["warnings"]]
        change_set = self.confirm(preview["token"], acknowledged=keys, category="wrong_date")
        self.assertEqual(change_set.records.get().status, "verified")


class RefusalTests(SafeWriteTestCase):
    def test_the_same_preview_cannot_be_saved_twice(self):
        token = self.preview()["token"]
        self.confirm(token)
        with self.assertRaises(safe_write.Refused):
            self.confirm(token)
        self.assertEqual(len(self.patches()), 1)

    def test_a_short_reason_is_refused_and_the_preview_stays_usable(self):
        token = self.preview()["token"]
        with self.assertRaises(safe_write.Refused):
            self.confirm(token, reason="typo")
        self.assertEqual(self.patches(), [])
        self.assertEqual(self.confirm(token).status, "done")

    def test_an_unknown_reason_category_is_refused(self):
        with self.assertRaises(safe_write.Refused):
            self.confirm(self.preview()["token"], category="because")

    def test_every_warning_must_be_acknowledged(self):
        self.api.routes[paths.program_encounter("trk-hh-3")] = support.tracking("trk-hh-3", given=())
        preview = self.preview()
        warnings = preview["records"][0]["warnings"]
        self.assertEqual([w["code"] for w in warnings], ["W3"])
        with self.assertRaises(safe_write.Refused):
            self.confirm(preview["token"])
        self.assertEqual(self.patches(), [])
        change_set = self.confirm(preview["token"], acknowledged=[warnings[0]["key"]])
        record = change_set.records.get()
        self.assertEqual((record.status, record.acknowledged, record.warnings[0]["code"]), ("verified", True, "W3"))

    def test_a_preview_with_a_hard_error_gives_no_token_and_logs_nothing(self):
        preview = self.preview({"remove": ["hh-1"]})
        self.assertIsNone(preview["token"])
        self.assertEqual(preview["records"][0]["errors"], ["A challan must keep at least one household."])
        self.assertEqual(ChangeSet.objects.count(), 0)

    def test_nothing_to_change_gives_no_token(self):
        self.assertIsNone(self.preview({"add": ["hh-1"]})["token"])

    def test_someone_who_may_not_save_cannot_preview(self):
        with self.assertRaises(safe_write.Refused):
            self.preview(user=User.objects.create(username="reader"))

    def test_another_users_preview_cannot_be_confirmed(self):
        token = self.preview()["token"]
        with self.assertRaises(safe_write.Refused):
            self.confirm(token, user=User.objects.create(username="other", is_superuser=True))

    def test_an_old_preview_must_be_made_again(self):
        token = self.preview()["token"]
        ChangeSet.objects.filter(token=token).update(created_on=timezone.now() - timedelta(minutes=31))
        with self.assertRaises(safe_write.Refused):
            self.confirm(token)

    def test_a_challan_of_another_slum_is_a_hard_error(self):
        self.api.routes[CHALLAN]["Location ID"] = "loc-elsewhere"
        self.assertEqual(self.preview()["records"][0]["errors"], ["This challan does not belong to this slum."])


class ConflictTests(SafeWriteTestCase):
    def test_a_record_changed_in_avni_after_the_preview_is_not_written(self):
        token = self.preview()["token"]
        self.api.routes[CHALLAN]["audit"]["Last modified at"] = "2026-12-02T09:00:00.000Z"
        change_set = self.confirm(token)
        record = change_set.records.get()
        self.assertEqual((change_set.status, record.status), ("failed", "conflict"))
        self.assertIn("after you reviewed it", record.error)
        self.assertEqual(self.patches(), [])

    def test_a_new_warning_after_the_preview_stops_the_write(self):
        token = self.preview()["token"]
        self.api.routes[paths.program_encounter("trk-hh-3")] = support.tracking("trk-hh-3", status="Agreement cancelled")
        record = self.confirm(token).records.get()
        self.assertEqual(record.status, "conflict")
        self.assertIn("agreement cancelled", record.error)
        self.assertEqual(self.patches(), [])

    def test_a_record_someone_is_saving_right_now_is_refused(self):
        other = User.objects.create(username="other", is_superuser=True)
        earlier = ChangeSet.objects.create(user=other, source="challan", token="t-other", status="running")
        RecordChange.objects.create(change_set=earlier, kind="subject", record_uuid="ch-1", label="Challan 0366",
                                    status="written", started_on=timezone.now())
        self.assertEqual(safe_write.busy("ch-1"), other)
        record = self.confirm(self.preview()["token"]).records.get()
        self.assertEqual(record.status, "failed")
        self.assertIn("other is saving this record", record.error)
        self.assertEqual(self.patches(), [])


class UnverifiedTests(SafeWriteTestCase):
    api_class = IgnoringApi

    def test_a_write_avni_accepted_but_did_not_keep_is_never_called_saved(self):
        change_set = self.confirm(self.preview()["token"])
        record = change_set.records.get()
        self.assertEqual((change_set.status, record.status), ("unchecked", "unverified"))
        self.assertIn("Households served", record.error)


class RejectedTests(SafeWriteTestCase):
    api_class = RejectingApi

    def test_avnis_refusal_is_kept_word_for_word(self):
        record = self.confirm(self.preview()["token"]).records.get()
        self.assertEqual(record.status, "failed")
        self.assertIn("AVNI PATCH 400", record.error)
        self.assertIn("Answer concept with name=Gold not found", record.error)
        self.refresh.assert_not_called()


class DryRunTests(SafeWriteTestCase):
    @override_settings(SANITATION_DESK_WRITES_ENABLED=False)
    def test_with_writes_off_everything_happens_except_the_write(self):
        change_set = self.confirm(self.preview()["token"])
        record = change_set.records.get()
        self.assertEqual(self.patches(), [])
        self.assertEqual((change_set.dry_run, change_set.status, record.status), (True, "done", "dry_run"))
        self.assertEqual(FieldChange.objects.count(), 1)


class RecheckTests(SafeWriteTestCase):
    def test_a_write_whose_read_back_failed_stays_written_until_rechecked(self):
        token = self.preview()["token"]
        original = self.api.get_json
        calls = {"after_write": 0}

        def flaky(path, timeout=None):
            if self.patches() and path == CHALLAN:
                calls["after_write"] += 1
                if calls["after_write"] == 1:
                    raise AvniError(502, path, "bad gateway")
            return original(path, timeout)

        self.api.get_json = flaky
        record = self.confirm(token).records.get()
        self.assertEqual(record.status, "written")
        self.assertEqual(safe_write.recheck(record, api=self.api), "verified")
        self.assertEqual(RecordChange.objects.get(pk=record.pk).after["observations"]["Households served"], ["hh-1", "hh-3"])


# -- findings of the whole-branch review ------------------------------------------

class AppliedButUnansweredApi(LiveApi):
    """AVNI applies the write and the answer is lost on the way back."""

    def patch(self, path, body, timeout=None):
        super().patch(path, body, timeout)
        raise ConnectionError("Read timed out")


class NeverArrivedApi(LiveApi):
    def patch(self, path, body, timeout=None):
        self.writes.append(("PATCH", path, body))
        raise ConnectionError("Connection reset")


class BadGatewayApi(LiveApi):
    def patch(self, path, body, timeout=None):
        super().patch(path, body, timeout)
        return support.FakeResponse(502, {"message": "bad gateway"})


class UnansweredWriteTests(SafeWriteTestCase):
    api_class = AppliedButUnansweredApi

    def test_a_write_avni_applied_without_answering_is_found_by_the_read_back(self):
        record = self.confirm(self.preview()["token"]).records.get()
        self.assertEqual(record.status, "verified")
        self.assertEqual(record.after["observations"]["Households served"], ["hh-1", "hh-3"])


class BadGatewayTests(SafeWriteTestCase):
    api_class = BadGatewayApi

    def test_a_gateway_error_after_avni_applied_the_write_is_not_logged_as_failed(self):
        self.assertEqual(self.confirm(self.preview()["token"]).records.get().status, "verified")


class NeverArrivedTests(SafeWriteTestCase):
    api_class = NeverArrivedApi

    def test_a_write_that_never_reached_avni_is_failed_with_the_reason(self):
        # AVNI did not answer and still shows the earlier version: it may still be applying it (review of 18-12-2026)
        record = self.confirm(self.preview()["token"]).records.get()
        self.assertEqual(record.status, "written")
        self.assertIn("Connection reset", record.error)
        self.assertIn("may still be applying it", record.error)


class LateChangeTests(SafeWriteTestCase):
    def test_a_change_landing_while_the_households_are_read_stops_the_write(self):
        token = self.preview()["token"]
        original = self.api.get_json
        reads = {"challan": 0}

        def changing(path, timeout=None):
            if path == CHALLAN:
                reads["challan"] += 1
                if reads["challan"] == 2:      # the read just before the write
                    self.api.routes[CHALLAN]["audit"]["Last modified at"] = "2026-12-02T09:00:00.000Z"
            return original(path, timeout)

        self.api.get_json = changing
        record = self.confirm(token).records.get()
        self.assertEqual(record.status, "conflict")
        self.assertEqual(self.patches(), [])

    def test_a_challan_changed_since_the_editor_opened_it_is_refused_at_review(self):
        items = [{"uuid": "ch-1", "seen": "2026-11-30T00:00:00.000Z", "wanted": {"add": ["hh-3"]}}]
        preview = safe_write.preview(self.user, self.slum, "challan", items, api=self.api)
        self.assertIsNone(preview["token"])
        self.assertIn("was changed in AVNI since you opened it", preview["records"][0]["errors"][0])


class BatchTests(SafeWriteTestCase):
    def test_challans_saved_together_are_judged_against_each_other(self):
        second = support.challan("ch-2", number="0364", households=("hh-1",))
        self.api.routes[paths.subject("ch-2")] = second
        listing = paths.subjects(register.SUBJECT_TYPE, live.EVERYTHING, support.LOCATION, size=live.PAGE_SIZE)
        self.api.routes[listing] = support.page([support.challan(households=("hh-1",)), second])
        items = [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}, {"uuid": "ch-2", "wanted": {"add": ["hh-3"]}}]
        preview = safe_write.preview(self.user, self.slum, "challan", items, api=self.api)
        codes = [[w["code"] for w in record["warnings"]] for record in preview["records"]]
        self.assertEqual(codes[0], [])
        self.assertEqual(codes[1], ["W7"])


class NoteRobustnessTests(SafeWriteTestCase):
    def test_a_note_on_a_household_the_copy_does_not_know_cannot_break_the_save(self):
        stranger = "0f0f0f0f-1111-2222-3333-444444444444"
        self.api.routes[CHALLAN]["observations"]["Households served"] = ["hh-1", stranger]
        change_set = self.confirm(self.preview({"remove": [stranger]})["token"], note="Removed: wrong slum.")
        self.assertEqual((change_set.status, change_set.records.get().status), ("done", "verified"))
        self.assertEqual(HouseholdNote.objects.get().household_number, "")


class RecheckSetTests(SafeWriteTestCase):
    def test_settling_a_record_also_settles_its_change_set(self):
        token = self.preview()["token"]
        original = self.api.get_json
        seen = {"after": 0}

        def flaky(path, timeout=None):
            if self.patches() and path == CHALLAN:
                seen["after"] += 1
                if seen["after"] == 1:
                    raise AvniError(502, path, "bad gateway")
            return original(path, timeout)

        self.api.get_json = flaky
        change_set = self.confirm(token)
        self.assertEqual(change_set.status, "unchecked")       # written, but the read-back failed
        safe_write.recheck(change_set.records.get(), api=self.api)
        change_set.refresh_from_db()
        self.assertEqual((change_set.status, change_set.summary), ("done", "1 saved and checked"))

    def test_a_preview_that_was_never_confirmed_cannot_be_rechecked(self):
        self.preview()
        with self.assertRaises(safe_write.Refused):
            safe_write.recheck(RecordChange.objects.get(), api=self.api)
        self.assertEqual(RecordChange.objects.get().status, "pending")


# -- tracking entries: written with PUT, the whole record goes back ------------------------

class PutApi(support.FakeApi):
    """A fake AVNI that replaces a program encounter's observations on PUT, as the real one does."""

    def put(self, path, body, timeout=None):
        self.writes.append(("PUT", path, body))
        record = self.routes[path]
        record["observations"] = self.kept(dict(body["observations"]))
        record["audit"]["Last modified at"] = "2026-12-30T10:00:00.000Z"
        return support.FakeResponse(200, {})

    def kept(self, observations):
        return observations


class DroppingApi(PutApi):
    def kept(self, observations):
        observations.pop("Phase 1 vendors", None)      # the server loses an answer nobody touched
        return observations


@override_settings(SANITATION_DESK_WRITES_ENABLED=True)
class TrackingWriteTestCase(TestCase):
    api_class = PutApi

    def setUp(self):
        support.make_tracking_form()
        self.slum = located(make_slum(make_city("Thane")))
        self.user = User.objects.create(username="data", is_superuser=True)
        self.path = paths.program_encounter("trk-1")
        self.api = self.api_class({self.path: support.tracking_entry(), paths.subject("hh-1"): support.household("hh-1", "0578")})
        patcher = mock.patch("sanitation_desk.services.safe_write.refresh_copy")
        self.refresh = patcher.start()
        self.addCleanup(patcher.stop)

    def save(self, wanted):
        preview = safe_write.preview(self.user, self.slum, "tracking", [{"uuid": "trk-1", "wanted": wanted}], api=self.api)
        keys = [warning["key"] for record in preview["records"] for warning in record["warnings"]]
        return safe_write.confirm(self.user, preview["token"], keys, "wrong_date", "Vendor bill shows the 8th.", api=self.api)


class TrackingWriteTests(TrackingWriteTestCase):
    def test_a_corrected_date_is_put_with_its_lock_and_checked(self):
        change_set = self.save({"set": {"Phase 1 delivery date (latest)": "2026-11-08"}})
        record = change_set.records.get()
        self.assertEqual((change_set.status, record.status, record.kind), ("done", "verified", "program_encounter"))
        method, path, body = self.api.writes[0]
        self.assertEqual((method, path), ("PUT", self.path))
        self.assertEqual(body["observations"]["Phase 1 delivery date (latest)"], "2026-11-08")
        self.assertEqual(body["observations"]["Phase 1 vendors"], ["V1"])
        self.assertEqual(body["observations"]["Phase 1 material quantities"], {"Number of bricks given": 180, "Number of cement bags given": 4})
        self.assertIn('"d":"2026-11-08"', body["observations"]["Saved dates (locked) - Phase 1"])
        self.assertEqual(body["Encounter type"], "Toilet Material & Construction Tracking")
        automatic = sorted(FieldChange.objects.filter(automatic=True).values_list("concept_name", flat=True))
        self.assertEqual(automatic, ["Phase 1 delivery history", "Saved dates (locked) - Phase 1"])
        self.assertEqual((record.household_uuids, record.household_numbers, record.label), ("hh-1", "0578", "Tracking, house 0578"))
        self.assertEqual(self.refresh.call_args[0][0], "tracking")

    def test_a_quantity_inside_a_group_is_verified(self):
        change_set = self.save({"set": {"Number of bricks given": 130}})
        self.assertEqual(change_set.records.get().status, "verified")
        self.assertEqual(self.api.writes[0][2]["observations"]["Phase 1 material quantities"]["Number of bricks given"], 130)


class TrackingLostAnswerTests(TrackingWriteTestCase):
    api_class = DroppingApi

    def test_an_untouched_answer_that_avni_dropped_is_never_called_saved(self):
        record = self.save({"set": {"Comments - Page 5 (Construction)": "Checked."}}).records.get()
        self.assertEqual(record.status, "unverified")
        self.assertIn("Phase 1 vendors", record.error)


class WholeRecordCheckTests(TrackingWriteTestCase):
    def test_a_read_back_whose_visit_fields_changed_is_never_called_saved(self):
        original = self.api.put

        def cancelling(path, body, timeout=None):
            response = original(path, body, timeout)
            self.api.routes[path]["Cancel date time"] = "2026-12-30T10:00:00.000Z"
            return response

        self.api.put = cancelling
        record = self.save({"set": {"Comments - Page 5 (Construction)": "Checked."}}).records.get()
        self.assertEqual(record.status, "unverified")
        self.assertIn("Cancel date time", record.error)

    def test_one_sync_is_queued_for_the_whole_save_not_one_per_record(self):
        from notification.models import JobRequest
        from sanitation_desk.services import entries

        self.refresh.side_effect = lambda source, record: entries.HANDLERS[source].refresh(record)
        self.api.routes[paths.program_encounter("trk-2")] = support.tracking_entry("trk-2", "hh-2")
        self.api.routes[paths.subject("hh-2")] = support.household("hh-2", "0579")
        items = [{"uuid": uuid, "wanted": {"set": {"Comments - Page 5 (Construction)": "Checked."}}} for uuid in ("trk-1", "trk-2")]
        preview = safe_write.preview(self.user, self.slum, "tracking", items, api=self.api)
        safe_write.confirm(self.user, preview["token"], [], "other", "Checked both against the bills.", api=self.api)
        queued = JobRequest.objects.filter(job_key="subject_sync", status="queued")
        self.assertEqual(queued.count(), 1)
        self.assertEqual(sorted(queued.get().params["subject_ids"]), ["hh-1", "hh-2"])


# -- void (the owner's own action), trial users, undo, forgotten previews --------------------

class VoidTests(SafeWriteTestCase):
    def test_a_challan_is_voided_only_through_the_same_reviewed_logged_save(self):
        preview = self.preview({"void": True})
        record = preview["records"][0]
        self.assertEqual([w["code"] for w in record["warnings"]], ["V1"])
        change_set = self.confirm(preview["token"], acknowledged=[record["warnings"][0]["key"]], category="duplicate_cleanup",
                                  reason="Same challan entered twice (0366 and 366).")
        self.assertEqual(self.patches()[0][2], {"Subject type": "Material Delivery Register", "Voided": True})
        self.assertEqual(change_set.records.get().status, "verified")
        self.assertTrue(self.api.routes[CHALLAN]["Voided"])

    def test_voiding_cannot_be_mixed_with_other_changes(self):
        self.assertEqual(self.preview({"void": True, "add": ["hh-3"]})["records"][0]["errors"],
                         ["Void a challan on its own, not together with other changes."])


class TrialUserTests(SafeWriteTestCase):
    @override_settings(SANITATION_DESK_WRITES_ENABLED=False, SANITATION_DESK_TRIAL_USERS=["data"])
    def test_a_trial_user_saves_for_real_while_everyone_else_stays_in_dry_run(self):
        self.assertEqual(self.confirm(self.preview()["token"]).records.get().status, "verified")
        self.assertEqual(len(self.patches()), 1)
        other = User.objects.create(username="other", is_superuser=True)
        second = self.preview({"number": "0367"}, user=other)
        ticks = [w["key"] for record in second["records"] for w in record["warnings"]]
        change_set = self.confirm(second["token"], acknowledged=ticks, user=other)
        self.assertEqual((change_set.dry_run, change_set.records.get().status, len(self.patches())), (True, "dry_run", 1))


class RevertTests(SafeWriteTestCase):
    def test_undoing_a_challan_change_asks_for_the_opposite(self):
        record = self.confirm(self.preview({"add": ["hh-3"], "number": "0367"})["token"]).records.get()
        source, item = safe_write.revert_item(record)
        self.assertEqual((source, item["uuid"]), ("challan", "ch-1"))
        self.assertEqual(item["wanted"], {"number": "0366", "remove": ["hh-3"]})
        again = safe_write.preview(self.user, self.slum, source, [item], api=self.api)
        ticks = [w["key"] for record in again["records"] for w in record["warnings"]]
        undone = self.confirm(again["token"], acknowledged=ticks, category="undo", reason="Undo of the change above.")
        self.assertEqual(undone.records.get().status, "verified")
        self.assertEqual(self.api.routes[CHALLAN]["observations"]["Households served"], ["hh-1"])
        self.assertEqual(self.api.routes[CHALLAN]["observations"]["First name"], "0366")

    def test_undoing_a_void_brings_the_challan_back(self):
        preview = self.preview({"void": True})
        record = self.confirm(preview["token"], acknowledged=[preview["records"][0]["warnings"][0]["key"]]).records.get()
        source, item = safe_write.revert_item(record)
        self.assertEqual(item["wanted"], {"unvoid": True})
        again = safe_write.preview(self.user, self.slum, source, [item], api=self.api)
        self.confirm(again["token"], acknowledged=[w["key"] for w in again["records"][0]["warnings"]], category="undo",
                     reason="Voided by mistake.")
        self.assertFalse(self.api.routes[CHALLAN]["Voided"])

    def test_only_a_change_that_was_saved_and_checked_can_be_undone(self):
        self.preview()
        with self.assertRaises(safe_write.Refused):
            safe_write.revert_item(RecordChange.objects.get())


class RevertEntryTests(TrackingWriteTestCase):
    def test_undoing_a_tracking_correction_restores_the_old_answers_and_removes_added_ones(self):
        record = self.save({"set": {"Comments - Page 5 (Construction)": "Checked.", "Phase 1 delivery date (latest)": "2026-11-08"}}).records.get()
        source, item = safe_write.revert_item(record)
        self.assertEqual(source, "tracking")
        self.assertEqual(item["wanted"], {"set": {"Phase 1 delivery date (latest)": "2026-11-10"},
                                          "clear": ["Comments - Page 5 (Construction)"]})


    def test_undoing_puts_the_delivery_history_and_locks_back_as_they_were(self):
        before = dict(self.api.routes[self.path]["observations"])
        record = self.save({"set": {"Phase 1 delivery date (latest)": "2026-11-08"}}).records.get()
        self.assertNotEqual(self.api.routes[self.path]["observations"]["Saved dates (locked) - Phase 1"], before["Saved dates (locked) - Phase 1"])
        self.undo(record)
        held = self.api.routes[self.path]["observations"]
        for concept in ("Saved dates (locked) - Phase 1", "Phase 1 delivery history"):
            self.assertEqual(held.get(concept), before.get(concept), concept)

    def test_undoing_says_when_the_answer_was_changed_again_since(self):
        record = self.save({"set": {"Comments - Page 5 (Construction)": "Checked."}}).records.get()
        self.api.routes[self.path]["observations"]["Comments - Page 5 (Construction)"] = "Checked twice."
        warnings = self.undo(record, save=False)["records"][0]["warnings"]
        self.assertEqual([w["text"] for w in warnings if w["code"] == "U1"], [
            "Comments - Page 5 (Construction) was changed again after the change being undone: it is now “Checked twice.”, "
            "that change had left it as “Checked.”. Undoing replaces the newer answer too."])

    def undo(self, record, save=True):
        source, item = safe_write.revert_item(record)
        again = safe_write.preview(self.user, self.slum, source, [item], api=self.api)
        if save:
            ticks = [w["key"] for row in again["records"] for w in row["warnings"]]
            done = safe_write.confirm(self.user, again["token"], ticks, "undo", "Undo of the change above.", api=self.api)
            self.assertEqual(done.records.get().status, "verified")
        return again


class RevertChangedSinceTests(SafeWriteTestCase):
    def test_undoing_a_challan_number_someone_changed_again_says_so(self):
        record = self.confirm(self.preview({"number": "0367"})["token"]).records.get()
        self.api.routes[CHALLAN]["observations"]["First name"] = "0399"
        source, item = safe_write.revert_item(record)
        again = safe_write.preview(self.user, self.slum, source, [item], api=self.api)
        self.assertIn("U1", [w["code"] for w in again["records"][0]["warnings"]])


class TrialUserSettingTests(SafeWriteTestCase):
    @override_settings(SANITATION_DESK_WRITES_ENABLED=False, SANITATION_DESK_TRIAL_USERS="database")
    def test_a_name_written_without_the_list_brackets_does_not_switch_on_others(self):
        self.assertFalse(safe_write.writes_enabled(self.user))       # "data" is inside "database"


class DraftPurgeTests(SafeWriteTestCase):
    def test_previews_never_confirmed_are_dropped_after_a_day_and_saved_changes_never(self):
        kept = self.confirm(self.preview()["token"])
        self.preview({"number": "0400"})
        old = self.preview({"number": "0401"})
        ChangeSet.objects.filter(token=old["token"]).update(created_on=timezone.now() - timedelta(days=2))
        self.assertEqual(safe_write.purge_drafts(), 1)
        self.assertEqual(ChangeSet.objects.filter(status="draft").count(), 1)
        self.assertTrue(ChangeSet.objects.filter(pk=kept.pk).exists())
