"""A Tracking or Daily Reporting entry whose toilet row could not be written is tried again (survey/failed_saves.py)."""

from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import ProgrammingError, connection, transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from avni import paths
from avni.provider import sync_context
from avni.sync import household_resync, program_encounters as pe, voided_entries
from avni.tests.support import subject_record
from avni.tests.test_write_off import DAILY_RUNNING, RUNNING, SINCE, WriteOffCase
from graphs.models import HouseholdData
from mastersheet.models import ToiletConstruction
from notification.services import email
from survey import connector, failed_saves, slum_sync, store
from survey.models import FailedSave, Record

ENTRY = paths.program_encounter("e-1")


class FailedSaveCase(WriteOffCase):
    def failing(self, form=pe.TRACKING):
        return mock.patch.object(pe, "save_tracking" if form == pe.TRACKING else "save_daily_reporting",
                                 side_effect=RuntimeError("database busy"))

    def fail_first(self, answers=RUNNING, form=pe.TRACKING):
        entry = self.entry("e-1", answers, form)
        with self.failing(form):
            run = self.sync(entry)
        self.assertEqual((run.records_failed, FailedSave.objects.get().tries), (1, 1))
        self.assertTrue(Record.objects.filter(external_id="e-1").exists(), "the copy is stored although the save failed")
        self.api.routes[ENTRY] = entry
        self.api.calls = []
        return entry

    def with_visits(self, uuid, number, *entries):
        subject = subject_record(uuid, number=number)
        subject["enrolments"] = [{"ID": "enr-1", "Subject ID": uuid, "Program": "Sanitation program", "observations": {},
                                  "audit": {}, "encounters": list(entries)}]
        self.api.routes[paths.subject(uuid)] = subject


class RetryTests(FailedSaveCase):
    def test_the_next_run_saves_it_when_the_listing_still_holds_it(self):
        for form, answers in ((pe.TRACKING, RUNNING), (pe.DAILY_REPORTING, DAILY_RUNNING)):
            with self.subTest(form):
                self.sync(self.fail_first(answers, form))
                self.assertEqual(self.state()[0], "5")
                self.assertFalse(FailedSave.objects.exists())
                self.assertNotIn(ENTRY, self.api.calls)
                self.clear()

    def test_the_next_run_reads_only_that_entry_when_the_listing_has_moved_on(self):
        self.fail_first()
        run = self.sync(forms=[pe.TRACKING])
        self.assertEqual([call for call in self.api.calls if "programEnrolment" not in call],
                         [paths.program_encounters(pe.TRACKING, SINCE), ENTRY, paths.subject("sub-1")])
        self.assertEqual((self.state()[0], run.records_ok, run.status), ("5", 1, "success"))
        self.sync(forms=[pe.TRACKING])
        self.assertEqual(self.api.calls.count(ENTRY), 1, "saved once, it is off the list")

    def test_another_form_leaves_it_on_the_list(self):
        self.fail_first()
        self.sync(forms=[pe.DAILY_REPORTING])
        self.assertNotIn(ENTRY, self.api.calls)
        self.assertEqual(FailedSave.objects.get().tries, 1)

    def test_an_unchanged_entry_that_was_saved_is_not_saved_again(self):
        entry = self.entry("e-1", RUNNING)
        self.sync(entry)
        with self.failing() as save:
            self.sync(entry)
        save.assert_not_called()

    def test_syncing_the_house_by_hand_tries_it_too(self):
        self.with_visits("sub-1", "0042", self.fail_first())
        described = connector.describe_subject("sub-1", sync_context(self.api))
        self.assertEqual([form["synced"] for form in described["forms"] if form["external_id"] == "e-1"], [False])
        connector.sync_subject("sub-1", sync_context(self.api))
        self.assertEqual((self.state()[0], FailedSave.objects.count()), ("5", 0))

    def test_a_void_that_failed_is_tried_again(self):
        self.sync(self.entry("e-1", RUNNING))
        voided = self.entry("e-1", RUNNING, voided=True)
        with mock.patch.object(voided_entries, "undo", side_effect=RuntimeError("database busy")):
            self.sync(voided)
        self.assertEqual(self.state()[0], "5")
        self.api.routes[ENTRY] = voided
        self.sync(forms=[pe.TRACKING])
        self.assertEqual((self.state()[0], self.phases(), FailedSave.objects.count()), (None, (None, None), 0))


class GivingUpTests(FailedSaveCase):
    def test_after_five_tries_the_run_is_quiet_and_names_the_house(self):
        entry = self.fail_first()
        for _ in range(failed_saves.MAX_TRIES - 1):
            with self.failing():
                self.assertEqual(self.sync(forms=[pe.TRACKING]).records_failed, 1)
        self.api.calls = []
        for records in ([], [entry]):       # no longer listed, or listed again
            with self.failing():
                run = self.sync(*records, forms=[pe.TRACKING])
            self.assertEqual((run.records_failed, run.status), (0, "success"))
            self.assertEqual(self.extras[failed_saves.GIVEN_UP_EXTRA], "Lokmanya Nagar 42")
        self.assertNotIn(ENTRY, self.api.calls)
        self.sync(self.entry("e-1", RUNNING))       # corrected in AVNI
        self.assertEqual((self.state()[0], FailedSave.objects.count()), ("5", 0))

    def test_an_entry_that_cannot_be_read_any_more_is_given_up_too(self):
        self.fail_first()
        for missing in (ENTRY, paths.subject("sub-1")):
            with self.subTest(missing):
                FailedSave.objects.update(tries=1)
                route = self.api.routes.pop(missing)
                for _ in range(failed_saves.MAX_TRIES - 1):
                    self.assertEqual(self.sync(forms=[pe.TRACKING]).records_failed, 1)
                self.assertEqual(self.sync(forms=[pe.TRACKING]).records_failed, 0)
                self.api.routes[missing] = route

    def test_the_nightly_mail_names_the_houses(self):
        self.fail_first()
        FailedSave.objects.update(tries=failed_saves.MAX_TRIES)
        run = self.sync(forms=[pe.TRACKING])
        self.assertIn("tell the developer): Lokmanya Nagar 42", "\n".join(email.run_lines(run)))
        payload = email.digest_payload("31 Dec 2026", "OK", [run], [], [], timezone.now(), timezone.now())
        self.assertIn("tell the developer): Lokmanya Nagar 42", render_to_string("notification/nightly_digest_email.html", payload))


class ListTests(FailedSaveCase):
    def test_two_runs_failing_on_the_same_entry(self):
        """The other run puts the entry on the list between this run's look and its own write."""
        house_of = failed_saves.house_of

        def other_run_first(external_id, context):
            FailedSave.objects.create(provider="avni", kind="program_encounter", encounter_type=pe.TRACKING, external_id=external_id)
            return house_of(external_id, context)

        with self.failing(), mock.patch.object(failed_saves, "house_of", other_run_first):
            run = self.sync(self.entry("e-1", RUNNING), self.entry("e-2", RUNNING, subject="sub-2"))
        self.assertEqual((run.records_failed, FailedSave.objects.count()), (2, 2))
        self.assertEqual(FailedSave.objects.filter(external_id="e-1").count(), 1)

    def test_a_slum_whose_sync_is_off_is_not_read(self):
        self.fail_first()
        slum_sync.update(self.slum.pk, sync_enabled=False)
        self.sync(forms=[pe.TRACKING])
        self.assertNotIn(ENTRY, self.api.calls)
        self.assertEqual(FailedSave.objects.get().tries, 1)
        slum_sync.update(self.slum.pk, sync_enabled=True)
        self.sync(forms=[pe.TRACKING])
        self.assertEqual((self.state()[0], FailedSave.objects.count()), ("5", 0))

    def test_a_house_given_up_is_named_for_a_week(self):
        self.fail_first()
        for days, named in ((6, True), (8, False)):
            FailedSave.objects.update(tries=failed_saves.MAX_TRIES, last_failed=timezone.now() - timedelta(days=days))
            self.sync(forms=[pe.TRACKING])
            self.assertEqual(failed_saves.GIVEN_UP_EXTRA in self.extras, named)
        self.assertEqual(FailedSave.objects.count(), 1)

    def test_the_admin_shows_the_list_and_only_clears_it(self):
        self.fail_first()
        row, admin_page = FailedSave.objects.get(), reverse("admin:survey_failedsave_changelist")
        self.client.force_login(get_user_model().objects.create_superuser("root", "r@example.com", "x"))
        self.assertContains(self.client.get(admin_page), "Lokmanya Nagar 42")
        page = reverse("admin:survey_failedsave_change", args=[row.pk])
        self.assertEqual(self.client.get(page).status_code, 200)
        self.assertEqual(self.client.post(page, {"tries": 0}).status_code, 403)
        self.assertEqual(self.client.get(reverse("admin:survey_failedsave_add")).status_code, 403)
        self.client.post(admin_page, {"action": "delete_selected", "_selected_action": [row.pk], "post": "yes"})
        self.assertFalse(FailedSave.objects.exists())


class BeforeMigrateTests(FailedSaveCase):
    """New code on the old database: no table survey_failed_save, and no column written_off_uuid either."""

    def drop_table(self):
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE survey_failed_save RENAME TO survey_failed_save_away")

    def bring_table(self):
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE survey_failed_save_away RENAME TO survey_failed_save")

    def test_the_sync_goes_on_without_the_table(self):
        self.drop_table()
        run = self.sync(self.entry("e-1", RUNNING), self.entry("e-2", RUNNING, voided=True))
        self.assertEqual((run.status, run.records_ok, self.state()[0]), ("success", 1, "5"))

    def test_an_entry_that_failed_meanwhile_is_saved_after_the_migrate(self):
        for form, answers in ((pe.TRACKING, RUNNING), (pe.DAILY_REPORTING, DAILY_RUNNING)):
            with self.subTest(form):
                self.drop_table()
                entry = self.entry("e-1", answers, form)
                with connection.cursor() as cursor:
                    cursor.execute("ALTER TABLE mastersheet_toiletconstruction RENAME COLUMN written_off_uuid TO away")
                self.assertEqual(self.sync(entry).records_failed, 1)
                self.assertEqual(self.sync(entry).records_failed, 1, "listed again: tried again, not unchanged")
                with connection.cursor() as cursor:
                    cursor.execute("ALTER TABLE mastersheet_toiletconstruction RENAME COLUMN away TO written_off_uuid")
                self.bring_table()
                self.api.routes[ENTRY] = entry
                self.sync(forms=[form])         # no longer in the listing
                self.assertEqual(self.state()[0], "5")
                self.assertTrue(store.unchanged("avni", "e-1", entry["audit"]["Last modified at"]))
                self.assertFalse(FailedSave.objects.exists())
                self.clear()

    def test_an_entry_that_failed_meanwhile_and_cannot_be_read_any_more_is_given_up(self):
        for missing in (ENTRY, paths.subject("sub-1")):
            with self.subTest(missing):
                self.drop_table()
                entry = self.entry("e-1", RUNNING)
                with self.failing():
                    self.sync(entry)
                self.assertIsNone(Record.objects.get(external_id="e-1").last_modified_at)
                self.bring_table()
                self.api.routes[ENTRY] = entry
                route = self.api.routes.pop(missing)
                for _ in range(failed_saves.MAX_TRIES):
                    self.assertEqual(self.sync(forms=[pe.TRACKING]).records_failed, 1)
                self.api.calls = []
                run = self.sync(forms=[pe.TRACKING])
                self.assertEqual((run.records_failed, run.status), (0, "success"))
                self.assertNotIn(ENTRY, self.api.calls)
                self.assertEqual(self.extras[failed_saves.GIVEN_UP_EXTRA], "Lokmanya Nagar 42")
                self.api.routes[missing] = route
                self.sync(self.entry("e-1", RUNNING))       # corrected in AVNI
                self.assertEqual((self.state()[0], FailedSave.objects.count()), ("5", 0))
                self.clear()

    def test_a_void_that_failed_meanwhile_is_taken_out_after_the_migrate(self):
        self.sync(self.entry("e-1", RUNNING))
        self.drop_table()
        voided = self.entry("e-1", RUNNING, voided=True)
        with mock.patch.object(voided_entries, "undo", side_effect=ProgrammingError("no such column")):
            self.sync(voided)
        self.bring_table()
        self.api.routes[ENTRY] = voided
        self.sync(forms=[pe.TRACKING])
        self.assertEqual((self.state()[0], self.phases()), (None, (None, None)))

    def test_a_family_factsheet_is_not_lost_either(self):
        household = HouseholdData.objects.create(household_number="42", slum=self.slum, city=self.slum.electoral_ward.administrative_ward.city,
                                                 submission_date=timezone.now(), rhs_data={"rhs_uuid": "sub-1"})
        entry = self.entry("e-1", {"Use of toilet": "Yes"}, pe.FAMILY_FACTSHEET)
        with mock.patch.object(pe, "save_family_factsheet", side_effect=ProgrammingError("no such column")):
            self.sync(entry)
        self.sync(entry)
        household.refresh_from_db()
        self.assertEqual(household.ff_data["ff_uuid"], "e-1")

    def test_a_whole_city_goes_on_without_the_table(self):
        self.drop_table()
        voided = self.entry("e-0", RUNNING, voided=True)
        self.with_visits("sub-1", "0042", self.entry("e-1", dict(RUNNING, **{"Type of material support provided": "x" * 200})), voided)
        self.with_visits("sub-2", "0043", self.entry("e-2", RUNNING, subject="sub-2"))
        with transaction.atomic(), mock.patch.object(voided_entries, "live_entries", side_effect=self.database_error):
            for uuid in ("sub-1", "sub-2"):
                connector.sync_subject(uuid, sync_context(self.api))
        self.assertEqual(ToiletConstruction.objects.get().household_number, "43")
        self.assertIsNone(Record.objects.get(external_id="e-1").last_modified_at)

    def database_error(self, *args):
        with connection.cursor() as cursor:
            cursor.execute("SELECT no_such_column FROM survey_record")


class WholeCityTests(FailedSaveCase):
    def test_a_city_saved_again_goes_on_after_a_database_error_and_keeps_that_entry_on_the_list(self):
        city = self.slum.electoral_ward.administrative_ward.city
        self.with_visits("sub-1", "0042", self.entry("e-1", dict(RUNNING, **{"Type of material support provided": "x" * 200})))
        self.with_visits("sub-2", "0043", self.entry("e-2", RUNNING, subject="sub-2"))
        for uuid, number in (("sub-1", "42"), ("sub-2", "43")):
            HouseholdData.objects.create(household_number=number, slum=self.slum, city=city, submission_date=timezone.now(),
                                         rhs_data={"rhs_uuid": uuid})
        for apply, saved in ((False, 0), (True, 1)):
            household_resync.run(city.id, apply=apply, api=self.api, out=lambda *a: None)
            self.assertEqual(ToiletConstruction.objects.filter(household_number="43", status="5").count(), saved)
            self.assertEqual(FailedSave.objects.filter(external_id="e-1").count(), saved)
        self.assertFalse(ToiletConstruction.objects.filter(household_number="42").exists())
