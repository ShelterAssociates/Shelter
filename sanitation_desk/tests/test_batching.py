"""Batches sized by the AVNI calls each save will make, worked out from the synced copy."""

import json

from django.test import override_settings

from sanitation_desk.services import batching, register
from sanitation_desk.tests.test_slum_view import WHEN, SlumCase
from sanitation_desk.tests.test_views import AJAX, ViewCase
from survey.models import Record


class CostTests(SlumCase):
    def setUp(self):
        super().setUp()
        for number in range(10, 40):
            self.subject("hh-{}".format(number), str(number))
        for uuid in ("hh-1", "hh-2"):
            Record.objects.create(provider="avni", kind="enrolment", external_id="enr-" + uuid, subject_external_id=uuid,
                                  subject_type="Household", program=register.PROGRAM, slum=self.slum, city=self.city,
                                  record_datetime=WHEN)

    def challans(self, count, households_each):
        uuids = []
        for index in range(count):
            houses = ["hh-{}".format(10 + (index * households_each + offset) % 30) for offset in range(households_each)]
            self.copy_challan("ch-{}".format(index), str(100 + index), households=houses)
            uuids.append("ch-{}".format(index))
        return uuids

    def test_a_household_costs_itself_its_enrolments_and_its_sanitation_visits(self):
        costs = batching.household_costs(["hh-1", "hh-4", "hh-unknown"])
        self.assertEqual(costs, {"hh-1": 3, "hh-4": 1, "hh-unknown": batching.UNKNOWN_HOUSEHOLD})

    def test_a_date_change_judges_every_household_and_is_split_into_minute_sized_batches(self):
        uuids = self.challans(15, 10)
        items = [{"uuid": uuid, "wanted": {"date": "2026-12-20"}} for uuid in uuids]
        found = batching.batches("challan", self.slum, items, most=15, limit=80)
        self.assertGreater(len(found["batches"]), 1)
        self.assertTrue(all(calls <= 80 for calls in found["calls"]), found["calls"])
        self.assertEqual([index for batch in found["batches"] for index in batch], list(range(15)), "order kept, none lost")
        self.assertGreaterEqual(found["minutes"], 2)

    def test_adding_one_household_is_cheap_and_stays_one_batch(self):
        uuids = self.challans(15, 10)
        items = [{"uuid": uuid, "wanted": {"add": ["hh-{}".format(10 + index)]}} for index, uuid in enumerate(uuids)]
        found = batching.batches("challan", self.slum, items, most=15, limit=80)
        self.assertEqual(found["batches"], [list(range(15))])

    def test_a_challan_too_big_for_one_minute_gets_a_batch_of_its_own(self):
        uuids = self.challans(3, 30)
        items = [{"uuid": uuid, "wanted": {"phase": "Phase 2"}} for uuid in uuids]
        found = batching.batches("challan", self.slum, items, most=15, limit=20)
        self.assertEqual(found["batches"], [[0], [1], [2]])

    def test_never_more_records_than_one_save_takes(self):
        uuids = self.challans(20, 1)
        items = [{"uuid": uuid, "wanted": {"add": ["hh-12"]}} for uuid in uuids]
        found = batching.batches("challan", self.slum, items, most=15, limit=1000)
        self.assertEqual([len(batch) for batch in found["batches"]], [15, 5])

    def test_a_household_shared_by_two_challans_is_counted_once_in_a_batch(self):
        self.copy_challan("ch-a", "1", households=["hh-1"])
        self.copy_challan("ch-b", "2", households=["hh-1"])
        items = [{"uuid": "ch-a", "wanted": {"date": "2026-12-20"}}, {"uuid": "ch-b", "wanted": {"date": "2026-12-20"}}]
        found = batching.batches("challan", self.slum, items, most=15, limit=1000)
        listing = batching.listing_calls(self.slum, [None, None])
        self.assertEqual(found["calls"], [listing + (1 + 3 + 3) + (1 + 3)])

    def test_entries_cost_themselves_and_their_household(self):
        items = [{"uuid": "trk-hh-1"}, {"uuid": "trk-hh-2"}]
        found = batching.batches("tracking", self.slum, items, most=15, limit=1000)
        self.assertEqual(found["calls"], [(1 + 1 + 3) * 2])


class EndpointTests(ViewCase):
    def post(self, body):
        return self.client.post("/sanitation-desk/slum/{}/batches.json".format(self.slum.id), json.dumps(body),
                                content_type="application/json", **AJAX)

    def test_an_editor_gets_the_batches_without_any_avni_call(self):
        self.login(self.writer)
        before = len(self.api.calls)
        response = self.post({"source": "challan", "items": [{"uuid": "ch-1", "wanted": {"date": "2026-12-20"}}]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["batches"], [[0]])
        self.assertEqual(len(self.api.calls), before, "the split is worked out from the copy, not from AVNI")

    def test_a_reader_cannot_and_a_bad_request_is_a_400(self):
        self.login(self.reader)
        self.assertEqual(self.post({"source": "challan", "items": []}).status_code, 403)
        self.login(self.writer)
        self.assertEqual(self.post({"source": "challan", "items": 5}).status_code, 400)
        self.assertEqual(self.post({"source": ["challan"], "items": []}).status_code, 400)

    @override_settings(SANITATION_DESK_MAX_RECORDS=1)
    def test_too_many_records_are_refused(self):
        self.login(self.writer)
        items = [{"uuid": "ch-1", "wanted": {}}, {"uuid": "ch-2", "wanted": {}}]
        self.assertEqual(self.post({"source": "challan", "items": items}).status_code, 400)
