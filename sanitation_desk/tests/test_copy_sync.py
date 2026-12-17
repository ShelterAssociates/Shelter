"""Bringing the web app's copy of one slum up to date from AVNI."""

from datetime import timedelta
from unittest import mock

from django.utils import timezone

from avni import paths, window
from avni.jobs import daily_sync
from notification.models import JobRun
from sanitation_desk.services import challan_io, copy_sync, register, slum_view
from sanitation_desk.tests import support
from sanitation_desk.tests.test_slum_view import SlumCase
from survey.models import Record


class CopySyncTests(SlumCase):
    def setUp(self):
        super().setUp()
        self.nightly = timezone.now() - timedelta(hours=14)
        JobRun.objects.create(job_key="avni_daily_sync", status="success", started_on=self.nightly, finished_on=self.nightly)
        self.since = window.day_before(self.nightly)

    def test_challans_are_copied_for_the_whole_slum_though_the_subject_type_is_switched_off(self):
        api = support.FakeApi({paths.subjects(register.SUBJECT_TYPE, window.FIRST_SYNC_START, support.LOCATION):
                               support.page([support.challan("ch-1"), support.challan("ch-2", number="0367")])})
        result = copy_sync.run_step("challans", self.slum, [support.LOCATION], api)
        self.assertEqual((result["read"], result["failed"]), (2, 0))
        self.assertEqual(sorted(row["number"] for row in slum_view.challan_rows(self.slum)["rows"]), ["0366", "0367"])

    def test_a_challan_voided_in_avni_leaves_the_list(self):
        path = paths.subjects(register.SUBJECT_TYPE, window.FIRST_SYNC_START, support.LOCATION)
        copy_sync.run_step("challans", self.slum, [support.LOCATION], support.FakeApi({path: support.page([support.challan("ch-1")])}))
        gone = support.challan("ch-1", voided=True, modified="2026-12-17T10:00:00.000Z")
        copy_sync.run_step("challans", self.slum, [support.LOCATION], support.FakeApi({path: support.page([gone])}))
        self.assertEqual(slum_view.challan_rows(self.slum)["rows"], [])

    def test_only_entries_of_this_slums_households_are_followed_up(self):
        ours = dict(support.tracking("trk-1"), **{"Subject ID": "hh-1"})
        theirs = dict(support.tracking("trk-9"), **{"Subject ID": "hh-of-another-slum"})
        api = support.FakeApi({paths.program_encounters(register.TRACKING, self.since): support.page([ours, theirs])})
        with mock.patch("sanitation_desk.services.copy_sync.connector.sync_record", return_value=True) as sync_record:
            result = copy_sync.run_step("tracking", self.slum, [support.LOCATION], api)
        self.assertEqual([call[0][1]["ID"] for call in sync_record.call_args_list], ["trk-1"])
        self.assertEqual(result["read"], 1)
        self.assertEqual(len(api.calls), 1)

    def test_a_saved_challan_is_refreshed_in_the_copy_though_the_subject_type_is_switched_off(self):
        api = support.FakeApi({paths.subject("ch-1"): support.challan("ch-1", number="0400")})
        with mock.patch("sanitation_desk.services.challan_io.client", return_value=api):
            challan_io.refresh(mock.Mock(record_uuid="ch-1"))
        self.assertEqual([row["number"] for row in slum_view.challan_rows(self.slum)["rows"]], ["0400"])


class NightlyTests(SlumCase):
    def test_the_nightly_sync_brings_every_challan(self):
        steps = {name: (sync, kwargs) for name, sync, kwargs, _ in daily_sync.STEPS}
        self.assertIn("material_challans", steps)
        api = support.FakeApi({paths.subjects(register.SUBJECT_TYPE, window.FIRST_SYNC_START): support.page([support.challan("ch-1")])})
        with mock.patch("avni.provider.client", return_value=api):
            steps["material_challans"][0]()
        self.assertTrue(Record.objects.filter(external_id="ch-1", slum=self.slum).exists())
