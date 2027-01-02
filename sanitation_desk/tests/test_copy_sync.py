"""Bringing the web app's copy of one slum up to date from AVNI."""

from datetime import timedelta
from unittest import mock

from django.utils import timezone

from avni import paths, window
from avni.jobs import daily_sync
from notification.models import JobRun
from sanitation_desk.services import challan_io, copy_sync, register, slum_view
from sanitation_desk.tests import support
from sanitation_desk.tests.test_slum_view import WHEN, SlumCase
from survey.models import Record, SyncSwitch


class CopySyncTests(SlumCase):
    def setUp(self):
        super().setUp()
        self.nightly = timezone.now() - timedelta(hours=14)
        JobRun.objects.create(job_key="avni_daily_sync", status="success", started_on=self.nightly, finished_on=self.nightly)
        self.since = window.day_before(self.nightly)

    def test_challans_are_copied_for_the_whole_slum_though_the_subject_type_is_switched_off(self):
        api = support.FakeApi({paths.subjects(register.SUBJECT_TYPE, window.FIRST_SYNC_START, support.LOCATION, size=100):
                               support.page([support.challan("ch-1"), support.challan("ch-2", number="0367")])})
        result = copy_sync.run_step("challans", self.slum, [support.LOCATION], api)
        self.assertEqual((result["read"], result["failed"]), (2, 0))
        self.assertEqual(sorted(row["number"] for row in slum_view.challan_rows(self.slum)["rows"]), ["0366", "0367"])

    def test_a_challan_voided_in_avni_leaves_the_list(self):
        path = paths.subjects(register.SUBJECT_TYPE, window.FIRST_SYNC_START, support.LOCATION, size=100)
        copy_sync.run_step("challans", self.slum, [support.LOCATION], support.FakeApi({path: support.page([support.challan("ch-1")])}))
        gone = support.challan("ch-1", voided=True, modified="2026-12-17T10:00:00.000Z")
        copy_sync.run_step("challans", self.slum, [support.LOCATION], support.FakeApi({path: support.page([gone])}))
        self.assertEqual(slum_view.challan_rows(self.slum)["rows"], [])

    def test_only_entries_of_this_slums_households_are_followed_up(self):
        ours = dict(support.tracking("trk-1"), **{"Subject ID": "hh-1"})
        theirs = dict(support.tracking("trk-9"), **{"Subject ID": "hh-of-another-slum"})
        api = support.FakeApi({paths.program_encounters(register.TRACKING, self.since) + "&size=100": support.page([ours, theirs])})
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


class FailedRecordTests(SlumCase):
    def test_records_that_could_not_be_read_are_named(self):
        with mock.patch("sanitation_desk.services.copy_sync.connector.sync_record",
                        side_effect=lambda kind, raw, context: context.bump("failed") if raw["ID"] == "trk-2" else None):
            result = copy_sync.store("program_encounter", [dict(support.tracking("trk-1"), **{"Subject ID": "hh-1"}),
                                                           dict(support.tracking("trk-2"), **{"Subject ID": "hh-2"})], support.FakeApi({}))
        self.assertEqual((result["read"], result["failed"], result["failed_records"]),
                         (1, 1, ["Toilet Material & Construction Tracking entry of house 0579"]))


class ChallanNumberIsNotAHouseTests(SlumCase):
    """A challan's number is not a house number: challan 578 and house 578 live side by side in the copy."""

    def test_a_challan_numbered_like_a_house_is_stored_without_taking_the_number(self):
        self.subject("hh-9", "578")
        path = paths.subjects(register.SUBJECT_TYPE, window.FIRST_SYNC_START, support.LOCATION, size=100)
        result = copy_sync.run_step("challans", self.slum, [support.LOCATION],
                                    support.FakeApi({path: support.page([support.challan("ch-1", number="578")])}))
        self.assertEqual((result["read"], result["failed"]), (1, 0))
        stored = Record.objects.get(external_id="ch-1")
        self.assertEqual((stored.household_number, stored.household_id), ("", None))
        self.assertEqual([row["number"] for row in slum_view.challan_rows(self.slum)["rows"]], ["578"])
        from survey.models import SyncDuplicate
        self.assertFalse(SyncDuplicate.objects.exists())

    def test_the_nightly_step_repairs_challans_stored_with_a_number_and_false_duplicate_groups(self):
        from avni.sync import registers
        from survey.models import SyncDuplicate
        challan = Record.objects.create(provider="avni", kind="subject", external_id="ch-7", subject_external_id="ch-7",
                                        subject_type=register.SUBJECT_TYPE, slum=self.slum, city=self.city, household_number="7")
        group = SyncDuplicate.objects.create(provider="avni", kind=SyncDuplicate.HOUSEHOLD, key="{}:7".format(self.slum.id),
                                             slum=self.slum, household_number="7", external_ids=["ch-7", "hh-7"])
        released = registers.forget_challan_numbers()
        challan.refresh_from_db(); group.refresh_from_db()
        self.assertEqual((challan.household_number, group.status, released), ("", SyncDuplicate.RESOLVED, ["hh-7"]))


class NightlyWindowTests(SlumCase):
    def test_entry_steps_start_from_the_newest_entry_held_not_2018(self):
        """The nightly steps ask without a programme; the entries are stored under theirs (Sanitation program)."""
        from survey import window
        start = window.window_start("", None, "program_encounter", "", register.TRACKING)
        self.assertEqual(start, window.day_before(WHEN))

    def test_the_challan_step_reads_what_changed_since_its_own_last_success(self):
        from datetime import timedelta
        from django.utils import timezone as dj_timezone
        from avni.jobs import daily_sync
        from notification.models import JobRun, JobStep
        self.assertEqual(daily_sync.challan_window(), window.FIRST_SYNC_START)        # never run: everything
        run = JobRun.objects.create(job_key="avni_daily_sync", status="partial", started_on=dj_timezone.now() - timedelta(days=3))
        JobStep.objects.create(run=run, name="material_challans", status="success")
        later = JobRun.objects.create(job_key="avni_daily_sync", status="success", started_on=dj_timezone.now() - timedelta(days=1))
        JobStep.objects.create(run=later, name="material_challans", status="failed")
        self.assertEqual(daily_sync.challan_window(), window.day_before(run.started_on))


class HousesOfAChallanTests(SlumCase):
    """A house a challan names and the copy does not hold is read with the challan, one call each."""

    def store(self, challan, **routes):
        api = support.FakeApi({paths.subject(uuid): body for uuid, body in routes.items()})
        return copy_sync.store("subject", [challan], api), api.calls

    def test_a_missing_house_is_read_and_a_held_one_is_not(self):
        result, calls = self.store(support.challan("ch-1", households=("hh-1", "hh9")), hh9=support.household("hh9", "1829"))
        self.assertEqual((result["read"], result["failed"]), (1, 0))
        self.assertEqual(Record.objects.get(external_id="hh9").household_number, "1829")
        self.assertIn(paths.subject("hh9"), calls)
        self.assertNotIn(paths.subject("hh-1"), calls)

    def test_a_challan_naming_one_house_as_text_reads_that_house(self):
        challan = support.challan("ch-1")
        challan["observations"]["Households served"] = "hh9"
        self.store(challan, hh9=support.household("hh9", "1829"))
        self.assertTrue(Record.objects.filter(external_id="hh9").exists())

    def test_a_house_that_cannot_be_read_does_not_stop_the_challan_and_is_tried_again(self):
        challan = support.challan("ch-1", households=("hh9",))
        result, _ = self.store(challan)
        self.assertEqual((result["read"], result["failed"]), (1, 0))
        self.assertTrue(Record.objects.filter(external_id="ch-1").exists())
        self.store(challan, hh9=support.household("hh9", "1829"))       # the challan itself is unchanged
        self.assertTrue(Record.objects.filter(external_id="hh9").exists())

    def test_a_voided_house_is_remembered_as_voided_and_not_read_again(self):
        challan = support.challan("ch-1", households=("hh9",))
        gone = support.household("hh9", "1829", voided=True)
        self.store(challan, hh9=gone)
        self.assertTrue(Record.objects.get(external_id="hh9").is_voided)
        self.assertEqual(self.store(challan, hh9=gone)[1], [])

    def test_a_house_whose_number_is_taken_leaves_the_challan_counted_as_read(self):
        taken = support.household("hh9", "0578")
        result, _ = self.store(support.challan("ch-1", households=("hh9",)), hh9=taken, **{"hh-1": support.household("hh-1", "0578")})
        self.assertEqual((result["read"], result["failed_records"]), (1, []))

    def test_nothing_is_read_for_a_voided_challan_or_with_households_switched_off(self):
        self.assertEqual(self.store(support.challan("ch-1", households=("hh9",), voided=True))[1], [])
        SyncSwitch.objects.create(provider="avni", subject_type="Household", kind="subject", is_enabled=False)
        self.assertEqual(self.store(support.challan("ch-2", households=("hh9",)))[1], [])
