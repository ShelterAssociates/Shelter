"""Writes: the switch, exactly-once, failures halfway, stale saves, undo, request validation."""

import json
from unittest import mock

import psycopg2
from django.contrib.auth.models import User
from django.db import connection
from django.test import override_settings

from avni import paths
from avni.client import AvniError
from avni.tests.support import located, make_city, make_slum
from sanitation_desk.models import CallMinute, ChangeSet, RecordChange
from sanitation_desk.services import live, register, safe_write
from sanitation_desk.tests import support
from sanitation_desk.tests.test_safe_write import (CHALLAN, REASON, LiveApi, PutApi, SafeWriteTestCase,
                                                    TrackingWriteTestCase)
from sanitation_desk.tests.test_views import ViewCase

LISTING = paths.subjects(register.SUBJECT_TYPE, live.EVERYTHING, support.LOCATION, size=live.PAGE_SIZE)


def keys_of(preview):
    return [warning["key"] for record in preview["records"] for warning in record["warnings"]]


# -- the switch and exactly-once, through the web pages ---------------------------------------

class SwitchThroughViewsTests(ViewCase):
    def save(self, wanted, writes=True):
        self.login(self.writer)
        with override_settings(SANITATION_DESK_WRITES_ENABLED=writes):
            preview = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": wanted}]}, self.slum.id).json()
            body = {"token": preview["token"], "acknowledged": keys_of(preview), "category": "missed_household", "reason": REASON}
            return preview, self.post("confirm", body), body

    def test_with_writes_off_nothing_is_sent_to_avni(self):
        preview, response, body = self.save({"add": ["hh-3"]}, writes=False)
        self.assertTrue(preview["dry_run"])
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual((data["dry_run"], data["records"][0]["status"]), (True, "dry_run"))
        self.assertEqual(self.api.writes, [], "no PATCH / PUT / POST may reach AVNI with the switch off")

    def test_with_writes_on_exactly_the_planned_patch_is_sent_once(self):
        preview, response, body = self.save({"add": ["hh-3"]})
        self.assertEqual(response.json()["records"][0]["status"], "verified")
        self.assertEqual(self.api.writes, [("PATCH", CHALLAN, {
            "Subject type": "Material Delivery Register", "observations": {"Households served": ["hh-1", "hh-3"]}})])
        again = self.post("confirm", body)
        self.assertEqual(again.status_code, 400)
        self.assertTrue(again.json()["redo"])
        self.assertEqual(len(self.api.writes), 1, "a second click writes nothing")

    def test_every_avni_call_is_counted_in_the_desks_budget(self):
        self.save({"add": ["hh-3"]})
        counted = sum(CallMinute.objects.values_list("count", flat=True))
        self.assertEqual(counted, len(self.api.calls) + len(self.api.writes))

    def test_saving_the_same_change_again_does_nothing(self):
        self.save({"add": ["hh-3"]})
        sets = ChangeSet.objects.count()
        preview = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id).json()
        self.assertIsNone(preview["token"])
        self.assertTrue(preview["records"][0]["empty"])
        self.assertEqual(ChangeSet.objects.count(), sets)
        self.assertEqual(len(self.api.writes), 1)

    def test_a_review_based_on_an_older_version_is_refused(self):
        admin = User.objects.create_superuser("admin", "a@example.test", "pw")
        self.login(admin)
        stale = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"number": "0999"}}]}, self.slum.id).json()
        self.save({"add": ["hh-3"]})          # the writer saves first
        self.login(admin)
        data = self.post("confirm", {"token": stale["token"], "acknowledged": keys_of(stale), "category": "wrong_number",
                                     "reason": REASON}).json()
        self.assertEqual((data["status"], data["records"][0]["status"]), ("failed", "conflict"))
        self.assertEqual(len(self.api.writes), 1)
        self.assertEqual(self.api.routes[CHALLAN]["observations"]["First name"], "0366")

    def test_seen_older_than_avni_refuses_the_review(self):
        self.login(self.writer)
        data = self.post("preview", {"items": [{"uuid": "ch-1", "seen": "2026-11-01T00:00:00.000Z",
                                                "wanted": {"add": ["hh-3"]}}]}, self.slum.id).json()
        self.assertIsNone(data["token"])
        self.assertIn("since you opened it", data["records"][0]["errors"][0])

    def test_undo_through_the_change_log_restores_the_earlier_values(self):
        self.save({"number": "0367", "date": "2026-12-10"})
        record = RecordChange.objects.get(status="verified")
        self.assertEqual(self.api.routes[CHALLAN]["observations"]["First name"], "0367")
        undo = self.post("revert", {}, record.pk).json()
        self.assertTrue(undo["token"], undo)
        data = self.post("confirm", {"token": undo["token"], "acknowledged": keys_of(undo), "category": "undo",
                                     "reason": "Undo of the change above."}).json()
        self.assertEqual(data["records"][0]["status"], "verified")
        held = self.api.routes[CHALLAN]["observations"]
        self.assertEqual(held["First name"], "0366")
        self.assertEqual((held["Delivery date"], held["Delivery date (locked)"]), ("2026-12-16", "2026-12-16"))

    def test_a_dry_run_cannot_be_undone(self):
        self.save({"number": "0367"}, writes=False)
        record = RecordChange.objects.get()
        response = self.post("revert", {}, record.pk)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.api.writes, [])


class RequestShapeTests(ViewCase):
    """What the browser sends is checked; anything else is a plain 400, never a 500 and never sent."""

    def setUp(self):
        super().setUp()
        self.login(self.writer)

    def preview_status(self, body):
        return self.post("preview", body, self.slum.id).status_code

    def test_wrong_shapes_are_400(self):
        for item in ({"uuid": "ch-1", "wanted": {"number": 367}},
                     {"uuid": "ch-1/../x", "wanted": {"add": ["hh-3"]}},
                     {"uuid": "ch-1", "wanted": {"add": "hh-3"}},
                     {"uuid": "ch-1", "wanted": {"unvoid": True}},       # only an undo may bring a challan back
                     {"uuid": "ch-1", "wanted": {"void": "yes"}},
                     {"uuid": "ch-1", "wanted": {"surprise": 1}}):
            self.assertEqual(self.preview_status({"items": [item]}), 400, item)
        self.assertEqual(self.api.writes, [])

    def test_two_of_the_same_record_and_too_many_records_are_refused(self):
        one = {"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}
        self.assertEqual(self.preview_status({"items": [one, one]}), 400)
        many = [{"uuid": "ch-{}".format(index), "wanted": {"number": "1"}} for index in range(safe_write.inline_limit() + 1)]
        self.assertEqual(self.preview_status({"items": many}), 400)
        self.assertEqual(self.api.calls, [])

    def test_items_that_are_not_a_list_are_a_400_not_a_500(self):
        self.assertEqual(self.preview_status({"items": 5}), 400)

    def test_a_source_that_is_not_text_is_a_400_not_a_500(self):
        self.assertEqual(self.preview_status({"source": ["challan"], "items": [{"uuid": "ch-1", "wanted": {}}]}), 400)

    def test_acknowledged_that_is_not_a_list_is_a_400_not_a_500(self):
        preview = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id).json()
        response = self.post("confirm", {"token": preview["token"], "acknowledged": 5, "category": "missed_household",
                                         "reason": REASON})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.api.writes, [])


# -- failures halfway ----------------------------------------------------------------------------

class HalfwayApi(LiveApi):
    """The second challan's write is refused by AVNI."""

    def patch(self, path, body, timeout=None):
        if path == paths.subject("ch-2"):
            self.writes.append(("PATCH", path, body))
            return support.FakeResponse(400, {"message": "refused"})
        return super().patch(path, body, timeout)


@override_settings(SANITATION_DESK_WRITES_ENABLED=True)
class HalfwayTests(SafeWriteTestCase):
    api_class = HalfwayApi

    def setUp(self):
        super().setUp()
        second = support.challan("ch-2", number="0364", households=("hh-1",), materials=("Cement",))
        self.api.routes[paths.subject("ch-2")] = second
        self.api.routes[LISTING] = support.page([support.challan(households=("hh-1",)), second])

    def save_two(self):
        items = [{"uuid": "ch-1", "wanted": {"number": "0401"}}, {"uuid": "ch-2", "wanted": {"number": "0402"}}]
        preview = safe_write.preview(self.user, self.slum, "challan", items, api=self.api)
        return safe_write.confirm(self.user, preview["token"], keys_of(preview), "wrong_number", REASON, api=self.api)

    def test_the_first_stays_saved_the_second_says_why_and_only_the_first_refreshes_the_copy(self):
        change_set = self.save_two()
        statuses = dict(change_set.records.values_list("record_uuid", "status"))
        self.assertEqual(statuses, {"ch-1": "verified", "ch-2": "failed"})
        self.assertEqual(change_set.status, "partly_failed")
        self.assertIn("1 failed", change_set.summary)
        self.assertIn("AVNI PATCH 400", change_set.records.get(record_uuid="ch-2").error)
        self.assertEqual([call[0][1].record_uuid for call in self.refresh.call_args_list], ["ch-1"])

    def test_avni_unreachable_for_the_second_record_fails_it_alone(self):
        original = self.api.get_json
        state = {"writes": 0}

        def failing(path, timeout=None):
            if path == paths.subject("ch-2") and self.patches():
                raise AvniError(503, path, "down")
            return original(path, timeout)

        self.api.get_json = failing
        change_set = self.save_two()
        statuses = dict(change_set.records.values_list("record_uuid", "status"))
        self.assertEqual(statuses, {"ch-1": "verified", "ch-2": "failed"})
        self.assertIn("AvniError", change_set.records.get(record_uuid="ch-2").error)

    def test_running_out_of_budget_halfway_fails_the_rest_and_says_so(self):
        from sanitation_desk.services import budget

        items = [{"uuid": "ch-1", "wanted": {"number": "0401"}}, {"uuid": "ch-2", "wanted": {"number": "0402"}}]
        preview = safe_write.preview(self.user, self.slum, "challan", items, api=budget.Api(self.api))
        api = budget.Api(self.api)
        real = budget.spend
        state = {"left": 6}       # enough for the first record's reads, the write and the read-back only

        def spend(count=1, now=None):
            if state["left"] < count:
                return False
            state["left"] -= count
            return real(count, now)

        with mock.patch.object(budget, "spend", side_effect=spend), mock.patch.object(budget, "sleep"):
            change_set = safe_write.confirm(self.user, preview["token"], keys_of(preview), "wrong_number", REASON, api=api)
        statuses = dict(change_set.records.values_list("record_uuid", "status"))
        self.assertEqual(statuses["ch-2"], "failed")
        self.assertIn("AVNI is busy", change_set.records.get(record_uuid="ch-2").error)
        self.assertEqual([path for method, path, body in self.api.writes], [CHALLAN])


class LockedRecordTests(SafeWriteTestCase):
    def test_a_record_locked_by_another_save_is_not_written(self):
        token = self.preview()["token"]
        params = dict(connection.get_connection_params())
        other = psycopg2.connect(**params)
        try:
            with other.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_lock(hashtext(%s))", [safe_write.lock_name("ch-1")])
            record = self.confirm(token).records.get()
        finally:
            other.close()
        self.assertEqual(record.status, "failed")
        self.assertIn("being saved by someone else", record.error)
        self.assertEqual(self.patches(), [])


# -- the toilet table mirror must follow AVNI, not the request ---------------------------------------

def add_mirrored_question(form, concept="Comment if any ?"):
    from avni.models import AvniFormQuestion

    definition = form.definition
    definition["formElementGroups"][-1]["formElements"].append(
        {"uuid": "c9", "name": concept, "concept": {"name": concept, "uuid": "c-c9"}, "keyValues": []})
    form.definition = definition
    form.save()
    AvniFormQuestion.objects.create(form=form, uuid="c9", question_name=concept, concept_name=concept, concept_uuid="c-c9",
                                    data_type="Notes", answers=None, is_multi_select=False, is_mandatory=False,
                                    parent_uuid="", group_name="Construction and completion", display_order=99)


class KeepingPutApi(PutApi):
    """AVNI answers 200 to the PUT but keeps the earlier answers (a rule or a server fault)."""

    def put(self, path, body, timeout=None):
        self.writes.append(("PUT", path, body))
        self.routes[path]["audit"]["Last modified at"] = "2026-12-30T10:00:00.000Z"
        return support.FakeResponse(200, {})


class SilentPutApi(PutApi):
    """No answer, and AVNI still shows the earlier version."""

    def put(self, path, body, timeout=None):
        self.writes.append(("PUT", path, body))
        raise ConnectionError("Read timed out")


@override_settings(SANITATION_DESK_WRITES_ENABLED=True)
class MirrorTests(TrackingWriteTestCase):
    api_class = KeepingPutApi

    def setUp(self):
        super().setUp()
        from avni.models import AvniForm
        from mastersheet.models import ToiletConstruction
        from sanitation_desk.services import tracking

        add_mirrored_question(AvniForm.objects.get(uuid=tracking.FORM_UUID))
        self.api.routes[self.path]["observations"]["Comment if any ?"] = "Old comment"
        self.row = ToiletConstruction.objects.create(slum=self.slum, household_number="0578", source_uuid="trk-1",
                                                     comment="Old comment")
        self.refresh.side_effect = lambda source, record: safe_write.HANDLERS[source].refresh(record)

    def test_an_answer_avni_did_not_remove_is_not_blanked_in_the_toilet_table(self):
        record = self.save({"clear": ["Comment if any ?"]}).records.get()
        self.assertEqual(record.status, "unverified")
        self.assertEqual(self.api.routes[self.path]["observations"]["Comment if any ?"], "Old comment")
        self.row.refresh_from_db()
        self.assertEqual(self.row.comment, "Old comment",
                         "AVNI still holds the comment, but the mastersheet toilet table was blanked")


@override_settings(SANITATION_DESK_WRITES_ENABLED=True)
class MirrorUncertainTests(MirrorTests):
    api_class = SilentPutApi

    def test_an_answer_avni_did_not_remove_is_not_blanked_in_the_toilet_table(self):
        record = self.save({"clear": ["Comment if any ?"]}).records.get()
        self.assertEqual(record.status, "written")
        self.row.refresh_from_db()
        self.assertEqual(self.row.comment, "Old comment",
                         "the write's outcome is unknown, but the mastersheet toilet table was blanked")


@override_settings(SANITATION_DESK_WRITES_ENABLED=False)
class MirrorDryRunTests(MirrorTests):
    api_class = PutApi

    def test_an_answer_avni_did_not_remove_is_not_blanked_in_the_toilet_table(self):
        record = self.save({"clear": ["Comment if any ?"]}).records.get()
        self.assertEqual(record.status, "dry_run")
        self.assertEqual([w for w in self.api.writes], [])
        self.row.refresh_from_db()
        self.assertEqual(self.row.comment, "Old comment")


@override_settings(SANITATION_DESK_WRITES_ENABLED=True)
class TrackingUndoTests(TrackingWriteTestCase):
    def test_undo_of_a_cleared_optional_answer_puts_it_back(self):
        self.api.routes[self.path]["observations"]["Comments - Page 5 (Construction)"] = "Was here."
        record = self.save({"clear": ["Comments - Page 5 (Construction)"]}).records.get()
        self.assertEqual(record.status, "verified")
        self.assertNotIn("Comments - Page 5 (Construction)", self.api.routes[self.path]["observations"])
        source, item = safe_write.revert_item(record)
        again = safe_write.preview(self.user, self.slum, source, [item], api=self.api)
        done = safe_write.confirm(self.user, again["token"], keys_of(again), "undo", "Undo of the change above.", api=self.api)
        self.assertEqual(done.records.get().status, "verified")
        self.assertEqual(self.api.routes[self.path]["observations"]["Comments - Page 5 (Construction)"], "Was here.")
