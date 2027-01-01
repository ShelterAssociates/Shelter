"""An old write-off (status 7 without its AVNI entry) is never changed or deleted, by any writer or by hand."""

import io
import json
from datetime import date, datetime, timezone
from unittest import mock

import openpyxl
from django.contrib.auth.models import User
from django.contrib.messages import get_messages
from django.core.management import CommandError, call_command
from django.db import DatabaseError, connection, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone as django_timezone

from avni.sync import households, program_encounters, renumbered_toilets, voided_entries
from avni.tests.support import program_encounter_record
from graphs.models import HouseholdData
from master.models import Slum
from mastersheet import writeoff
from mastersheet.daily_reporting_sync import ToiletConstructionSync
from mastersheet.models import ToiletConstruction
from mastersheet.views import handle_uploaded_file
from notification.services import reporting
from survey import merging, versioning
from survey.models import Answer, Concept, Record, SlumDataVersion
from survey.tests.support import make_city, make_slum

DAY = date(2020, 3, 4)
UPLOAD_COLUMNS = ["Household number", "Date of Agreement", "Agreement Cancelled", "Date of Septic Tank supplied", "Material Supply Date 1st",
                  "Material Supply Date-2nd", "Material Supply Date-3rd", "Construction Completion Date", "Pocket", "Final Status", "Comment"]


class LockCase(TestCase):
    def setUp(self):
        self.city = make_city()
        self.slum = make_slum(self.city)
        self.old = self.house("43", status="7", agreement_date=DAY, phase_one_material_date=DAY, comment="वापरले नाही",
                              source_uuid="dr-43")
        self.before = self.stored(self.old)
        del connection.connection.notices[:]

    def house(self, number, slum=None, **fields):
        return ToiletConstruction.objects.create(slum=slum or self.slum, household_number=number, **fields)

    def stored(self, row):
        return ToiletConstruction.objects.filter(pk=row.pk).values().get()

    def rows(self, **filters):
        return ToiletConstruction.objects.filter(**filters)

    def warnings(self):
        return [text for text in connection.connection.notices if "write-off" in text]

    def assert_refused(self):
        """Unchanged because the database lock refused it."""
        self.assertEqual(self.stored(self.old), self.before)
        self.assertTrue(self.warnings())

    def assert_left_alone(self):
        """Unchanged, and the writer did not even try."""
        self.assertEqual(self.stored(self.old), self.before)
        self.assertEqual(self.warnings(), [])


class DatabaseLockTests(LockCase):
    def test_update_save_and_bulk_update_leave_an_old_write_off_unchanged(self):
        self.rows(pk=self.old.pk).update(status="5", comment="x")
        self.assert_refused()
        row = ToiletConstruction.objects.get(pk=self.old.pk)
        row.status, row.agreement_cancelled = "2", True
        row.save()
        self.assert_refused()
        row.household_number = "44"
        ToiletConstruction.objects.bulk_update([row], ["household_number", "status"])
        self.assert_refused()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE mastersheet_toiletconstruction SET written_off_uuid = 'x', completion_date = now()")
        self.assert_refused()

    def test_an_empty_text_uuid_is_an_old_write_off_too(self):
        row = self.house("45", status="7", written_off_uuid="")
        self.rows(pk=row.pk).update(comment="x")
        self.assertIsNone(self.stored(row)["comment"])
        self.assertEqual(ToiletConstruction.objects.filter(writeoff.frozen_q()).count(), 2)

    def test_delete_is_refused(self):
        for delete in (self.old.delete, self.rows(slum=self.slum).delete, self.slum.delete, self.city.delete):
            with self.assertRaisesMessage(DatabaseError, "is an old write-off and cannot be deleted"), transaction.atomic():
                delete()
        self.assertEqual(self.stored(self.old), self.before)

    def test_another_row_cannot_become_an_old_write_off(self):
        row = self.house("5", agreement_date=DAY)
        before = self.stored(row)
        self.rows(pk=row.pk).update(status="7", comment="x")
        self.assertEqual(self.stored(row), before)
        self.rows(pk=row.pk).update(status="7", written_off_uuid="")
        self.assertEqual(self.stored(row), before)

    def test_a_new_write_off_can_be_changed_and_undone(self):
        row = self.house("6", agreement_date=DAY)
        self.rows(pk=row.pk).update(status="7", written_off_uuid="trk-6", phase_one_material_date=DAY)
        self.rows(pk=row.pk).update(comment="x")
        self.assertEqual((self.stored(row)["status"], self.stored(row)["comment"]), ("7", "x"))
        self.rows(pk=row.pk).update(status="2", written_off_uuid=None, phase_one_material_date=None)
        self.assertEqual((self.stored(row)["status"], self.stored(row)["written_off_uuid"]), ("2", None))
        self.rows(pk=row.pk).update(status="7", written_off_uuid="trk-6")
        self.rows(pk=row.pk).delete()
        self.assertFalse(self.rows(pk=row.pk).exists())
        self.assertEqual(self.warnings(), [])

    def test_emptying_the_uuid_while_status_stays_7_is_refused(self):
        row = self.house("6", status="7", written_off_uuid="trk-6")
        before = self.stored(row)
        for empty in (None, ""):
            self.rows(pk=row.pk).update(written_off_uuid=empty, comment="x")
            self.assertEqual(self.stored(row), before)

    def test_every_other_row_is_free(self):
        for number, status in enumerate((None, "", "1", "2", "3", "4", "5", "6"), start=100):
            row = self.house(str(number))
            self.rows(pk=row.pk).update(status=status)
            self.assertIn(row, ToiletConstruction.objects.exclude(writeoff.frozen_q()))
            self.rows(pk=row.pk).update(comment="x")
            self.assertEqual((self.stored(row)["status"], self.stored(row)["comment"]), (status, "x"))
        self.rows(slum=self.slum).exclude(writeoff.frozen_q()).delete()
        self.assertEqual(list(ToiletConstruction.objects.all()), [self.old])

    def test_one_update_over_many_rows_changes_the_others(self):
        other = self.house("5")
        self.rows(slum=self.slum).update(comment="x")
        self.assertEqual(self.stored(other)["comment"], "x")
        self.assert_refused()

    def test_installing_twice_is_fine(self):
        for _ in range(2):
            self.assertTrue(writeoff.install_lock(connection))
            self.assertTrue(writeoff.lock_installed(connection))
        self.rows(pk=self.old.pk).update(comment="x")
        self.assert_refused()

    def test_a_trigger_switched_off_is_reported_and_switched_on_again(self):
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute("ALTER TABLE mastersheet_toiletconstruction DISABLE TRIGGER USER")
        self.assertFalse(writeoff.lock_installed(connection))
        writeoff.install_lock(connection)
        self.assertTrue(writeoff.lock_installed(connection))

    def test_dropping_the_column_takes_the_lock_along(self):
        """A deploy of older code drops the column; toilet rows must still be saved then."""
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute("ALTER TABLE mastersheet_toiletconstruction DROP COLUMN written_off_uuid CASCADE")
            cursor.execute("UPDATE mastersheet_toiletconstruction SET comment = 'saved'")
            self.assertEqual(cursor.rowcount, ToiletConstruction.objects.count())

    def test_nothing_is_installed_without_the_column_or_on_another_database(self):
        writeoff.remove_lock(connection)
        with mock.patch.object(writeoff, "COLUMN", "not_there"):
            self.assertFalse(writeoff.install_lock(connection))
        self.assertFalse(writeoff.lock_installed(connection))
        other = mock.Mock(vendor="sqlite")
        self.assertFalse(writeoff.install_lock(other))
        self.assertFalse(writeoff.lock_installed(other))
        writeoff.remove_lock(other)
        other.cursor.assert_not_called()

    def test_every_migrate_puts_the_lock_on(self):
        writeoff.remove_lock(connection)
        from django.apps import apps
        from django.db.models.signals import post_migrate
        post_migrate.send(sender=apps.get_app_config("mastersheet"), app_config=apps.get_app_config("mastersheet"), verbosity=0,
                          interactive=False, using="default")
        self.assertTrue(writeoff.lock_installed(connection))


class CommandTests(LockCase):
    def run_command(self, *args):
        out, err = io.StringIO(), io.StringIO()
        call_command("writeoff_lock", *args, stdout=out, stderr=err)
        return out.getvalue(), err.getvalue()

    def test_check_remove_and_install(self):
        self.assertIn("is on", self.run_command("--check")[0])
        self.run_command("--remove")
        with self.assertRaisesMessage(CommandError, "NOT on"):
            self.run_command("--check")
        self.run_command("--install")
        self.assertIn("is on", self.run_command("--check")[0])

    def test_list_holds_every_old_write_off_with_every_column_in_a_stable_order(self):
        self.house("6", status="7", written_off_uuid="trk-6")
        self.house("5", agreement_date=DAY)
        first = self.house("12", status="7")
        out, err = self.run_command("--list")
        lines = out.splitlines()
        self.assertEqual([line.split(" {")[0] for line in lines],
                         ["slum {} house {}".format(self.slum.pk, number) for number in ("12", "43")])
        row = json.loads(lines[1].split(" ", 4)[4])
        columns = {field.attname for field in ToiletConstruction._meta.concrete_fields} - {"written_off_uuid"}
        self.assertEqual(set(row), columns)
        self.assertEqual((row["comment"], row["phase_one_material_date"], row["completion_date"]), ("वापरले नाही", "2020-03-04", None))
        self.assertIn("2 old write-off(s)", err)
        self.assertEqual(self.run_command("--list")[0], out)
        with mock.patch.object(writeoff, "has_column", return_value=False):      # before the migration: no uuid to look at
            self.assertIn("house {} ".format(first.household_number), self.run_command("--list")[0])


class SyncTests(LockCase):
    TRACKING = {"Date of agreement": "2026-01-05", "Phase 1 delivery date (latest)": "2026-01-10", "Construction status": "Under construction"}
    DAILY = {"Date of agreement": "2026-01-05", "Date on which bricks are given": "2026-01-10"}

    def test_shifting_to_a_written_off_house_leaves_it_unchanged(self):
        giver = self.house("5", agreement_date=DAY, phase_one_material_date=DAY, phase_two_material_date=DAY,
                           phase_three_material_date=DAY, septic_tank_date=DAY)
        for typed in ("43", "043"):
            giver.p1_material_shifted_to = giver.p2_material_shifted_to = typed
            giver.p3_material_shifted_to = giver.st_material_shifted_to = typed
            giver.save()
            self.assert_left_alone()
            stored = self.stored(giver)
            self.assertEqual({stored[name] for name in ("phase_one_material_date", "phase_two_material_date",
                                                        "phase_three_material_date", "septic_tank_date")}, {DAY})
        self.assertEqual(self.rows(slum=self.slum).count(), 2)

    def test_shifting_to_143_or_430_still_works(self):
        self.house("143")
        giver = self.house("5", agreement_date=DAY, phase_one_material_date=DAY, p1_material_shifted_to="143")
        self.assertIsNone(self.stored(giver)["phase_one_material_date"])
        self.assertEqual(self.rows(household_number="143").get().phase_one_material_date, DAY)
        self.house("6", agreement_date=DAY, phase_one_material_date=DAY, p1_material_shifted_to="430")
        self.assertEqual(self.rows(household_number="430").get().phase_one_material_date, DAY)

    def test_an_old_write_off_gives_nothing_to_another_house(self):
        row = self.house("50", status="7", phase_one_material_date=DAY, p1_material_shifted_to="51")
        row.save()
        self.assertFalse(self.rows(household_number="51").exists())
        self.assertEqual(self.stored(row)["phase_one_material_date"], DAY)

    def test_tracking_daily_and_factsheet_leave_it_unchanged(self):
        self.assertFalse(program_encounters.save_tracking(self.TRACKING, self.slum.name, "43", "trk-1"))
        self.assertFalse(program_encounters.save_daily_reporting(self.DAILY, self.slum.name, "43", "dr-1"))
        HouseholdData.objects.create(slum=self.slum, city=self.city, household_number="43", submission_date=django_timezone.now(), rhs_data={})
        household = households.Household("Thane", self.slum.name, "43", None, {})
        record = program_encounter_record(encounter_type="Family factsheet", observations={"Use of toilet": "Yes"})
        program_encounters.save_family_factsheet(record, household)
        self.assert_left_alone()
        self.assertEqual(HouseholdData.objects.get().ff_data["ff_uuid"], "penc-1")

    def test_a_new_write_off_is_still_written_by_the_sync(self):
        row = self.house("6", status="7", written_off_uuid="trk-6")
        self.assertTrue(program_encounters.save_tracking(self.TRACKING, self.slum.name, "6", "trk-7"))
        self.assertEqual(self.stored(row)["status"], "5")

    def test_sync_continues_after_a_frozen_row(self):
        household = {number: households.Household("Thane", self.slum.name, number, None, {}) for number in ("43", "44")}
        run = reporting.start("test")
        with run.step("tracking") as step:
            with mock.patch.object(households, "fetch_household", side_effect=lambda uuid, api=None: household[uuid]):
                saved = [program_encounters.save_program_encounter_record(
                    program_encounter_record("trk-" + number, "Toilet Material & Construction Tracking", number, observations=self.TRACKING))
                    for number in ("43", "44")]
            self.assertEqual((saved, step.skipped, step.failed), ([False, True], 1, 0))
        self.assertEqual(self.rows(household_number="44").get().status, "5")
        self.assert_left_alone()

    def test_a_writer_that_forgets_does_not_break_the_transaction(self):
        with transaction.atomic():
            self.rows(household_number="43").update(status="5")
            self.house("44", agreement_date=DAY)
        self.assertTrue(self.rows(household_number="44").exists())
        self.assert_refused()

    def entry(self, uuid, encounter_type, answers, voided=True):
        when = datetime(2026, 1, 12, tzinfo=timezone.utc)
        record = Record.objects.create(provider="avni", kind="program_encounter", external_id=uuid, subject_external_id="hh-43",
                                       encounter_type=encounter_type, slum=self.slum, city=self.city, household_number="43",
                                       record_datetime=when, last_modified_at=when, is_voided=voided)
        for name, value in answers.items():
            concept = Concept.objects.create(key=name.lower()[:120], name=name)
            Answer.objects.create(record=record, question=concept, value_text=value)
        return record

    def test_a_void_leaves_it_unchanged(self):
        self.entry("dr-43", "Daily Reporting", {"Comment if any ?": "वापरले नाही", "Date of agreement": "2020-03-04"})
        self.assertEqual(voided_entries.undo("dr-43"), [])
        self.assert_left_alone()

    def test_a_voided_factsheet_leaves_it_unchanged(self):
        row = self.house("50", status="7", factsheet_done=date(2026, 1, 12))
        record = self.entry("ff-50", "Family factsheet", {})
        Record.objects.filter(pk=record.pk).update(household_number="50")
        HouseholdData.objects.create(slum=self.slum, city=self.city, household_number="50", submission_date=django_timezone.now(),
                                     rhs_data={}, ff_data={"ff_uuid": "ff-50"})
        self.assertEqual({change["table"] for change in voided_entries.undo("ff-50")}, {"factsheet"})
        self.assertEqual(self.stored(row)["factsheet_done"], date(2026, 1, 12))
        self.assertEqual(self.warnings(), [])

    def test_renumbering_leaves_it_unchanged(self):
        self.entry("dr-43", "Daily Reporting", {}, voided=False)
        HouseholdData.objects.create(slum=self.slum, city=self.city, household_number="50", submission_date=django_timezone.now(),
                                     rhs_data={"rhs_uuid": "hh-43"})
        self.assertFalse(households.carry_toilet_record("hh-43", self.slum.pk, "43", self.slum.pk, "50"))
        self.assertEqual(renumbered_toilets.run(apply=True, out=lambda line: None), 0)
        self.assert_left_alone()

    @override_settings(AVNI_VOID_REMOVES_ALL_FROM="2026-01-01")
    def test_removing_the_household_leaves_it_unchanged(self):
        self.entry("dr-43", "Daily Reporting", {})
        row = HouseholdData.objects.create(slum=self.slum, city=self.city, household_number="43", submission_date=django_timezone.now(),
                                           rhs_data={"rhs_uuid": "hh-43"})
        households.remove_records_under({"ID": "hh-43"}, row)
        self.assert_left_alone()

    def test_the_desk_removes_no_answer_from_it(self):
        from sanitation_desk.models import RecordChange
        from sanitation_desk.services import entries
        entries.HANDLERS["tracking"].mirror_removals(RecordChange(
            record_uuid="dr-43", plan={"planned": {"changes": {"Phase 1 delivery date (latest)": None}}}, status="verified"))
        self.assert_left_alone()

    def test_the_old_kobo_sync_leaves_it_unchanged(self):
        sync = ToiletConstructionSync(self.slum, User.objects.first())
        factsheet = [{"group_vq77l17/Household_number": "43", "_submission_time": "2026-01-12T01:02:03",
                      "group_ne3ao98/Use_of_toilet": "01"}]
        sync.survey_record = [{
            "_submission_time": "2026-01-12T01:02:03", "Date_of_reporting": "2026-01-12T00:00:00",
            "House_numbers_where_ifted_from_HH_to_HH": "from43to44", "House_numbers_of_hou_truction_is_complete": "43,45",
        }]
        with mock.patch.object(sync, "fetch_kobo_FF_data", return_value=factsheet), mock.patch.object(sync, "fetch_kobo_data"):
            sync.fetch_data()
        self.assert_left_alone()
        self.assertEqual(self.rows(household_number="45").get().completion_date, date(2026, 1, 12))


class UploadTests(LockCase):
    def upload(self, *rows):
        book = openpyxl.Workbook()
        book.active.append(UPLOAD_COLUMNS)
        for number, status in rows:
            book.active.append([number, datetime(2026, 1, 5), None, None, datetime(2026, 1, 6), None, None, None, 1, status, "uploaded"])
        data = io.BytesIO()
        book.save(data)
        data.seek(0)
        return handle_uploaded_file(data, [], self.slum.pk)

    def test_upload_reports_it(self):
        answer = self.upload(("43", "Completed"), ("44", "Under construction"))
        self.assertEqual(answer["Toilet construction error"], ["house 43 is written off: left as it is"])
        self.assertEqual(answer["newly created TC"], ["44"])
        self.assert_left_alone()

    def test_upload_cannot_write_a_house_off(self):
        row = self.house("5", agreement_date=DAY)
        before = self.stored(row)
        answer = self.upload(("5", "Written-off"), ("6", "written-off"))
        self.assertEqual(len(answer["Toilet construction error"]), 2)
        self.assertEqual(self.stored(row), before)
        self.assertFalse(self.rows(household_number="6").exists())

    def test_a_house_of_a_slum_with_the_same_name_is_not_taken_for_this_one(self):
        twin = make_slum(self.city, name=self.slum.name, code="LN2")
        other = self.house("5", slum=twin, agreement_date=DAY)
        self.house("6", slum=twin, status="7")
        before = self.stored(other)
        answer = self.upload(("5", "Under construction"), ("6", "Under construction"))
        self.assertEqual(answer["newly created TC"], ["5", "6"])
        self.assertEqual(self.stored(other), before)


class AdminTests(LockCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(User.objects.create_superuser("boss", "b@example.org", "x"))
        self.other = self.house("5", agreement_date=DAY)

    def url(self, name, row, model="mastersheet_toiletconstruction"):
        return reverse("admin:{}_{}".format(model, name), args=[row.pk])

    def test_admin_is_read_only(self):
        page = self.client.get(self.url("change", self.old))
        self.assertContains(page, "House 43 is an old write-off")
        self.assertNotContains(page, 'name="_save"')
        self.assertEqual(self.client.post(self.url("change", self.old), {"household_number": "43", "slum": self.slum.pk}).status_code, 403)
        self.assert_left_alone()

    def test_staff_without_toilet_rights_learn_nothing(self):
        self.client.force_login(User.objects.create_user("clerk", password="x", is_staff=True))
        page = self.client.get(self.url("change", self.old))
        self.assertEqual(page.status_code, 403)
        self.assertNotIn(b"write-off", page.content)
        self.assertNotIn("write-off", str(list(get_messages(page.wsgi_request))))

    def test_admin_cannot_delete_it(self):
        self.client.post(self.url("delete", self.old), {"post": "yes"})
        answer = self.client.post(reverse("admin:mastersheet_toiletconstruction_changelist"),
                                  {"action": "delete_selected", "_selected_action": [self.old.pk, self.other.pk], "post": "yes"})
        self.assertContains(answer, "1 old written-off house(s): never changed or deleted")
        self.assertEqual(self.rows(slum=self.slum).count(), 2)
        self.assert_left_alone()

    def test_the_slum_its_wards_and_city_cannot_be_deleted(self):
        ward = self.slum.electoral_ward
        for name, obj in (("slum", self.slum), ("electoralward", ward), ("administrativeward", ward.administrative_ward),
                          ("city", self.city), ("cityreference", self.city.name)):
            answer = self.client.post(self.url("delete", obj, "master_" + name), {"post": "yes"})
            self.assertContains(answer, "1 old written-off house(s): never changed or deleted")
        self.assertEqual(self.stored(self.old), self.before)

    def test_a_slum_without_one_can_be_deleted(self):
        empty = make_slum(self.city, name="Empty", code="E1")
        self.house("1", slum=empty)
        self.client.post(self.url("delete", empty, "master_slum"), {"post": "yes"})
        self.assertFalse(Slum.objects.filter(pk=empty.pk).exists())

    def test_written_off_is_not_offered_for_another_row(self):
        for url in (self.url("change", self.other), reverse("admin:mastersheet_toiletconstruction_add")):
            self.assertNotContains(self.client.get(url), "Written-off")
        self.client.post(self.url("change", self.other), {"household_number": "5", "slum": self.slum.pk, "status": "7"})
        self.assertNotEqual(self.stored(self.other)["status"], "7")
        answer = self.client.post(self.url("change", self.other), {"household_number": "5", "slum": self.slum.pk, "comment": "seen"})
        self.assertEqual((answer.status_code, self.stored(self.other)["comment"]), (302, "seen"))

    def test_a_new_write_off_keeps_its_status_in_admin(self):
        row = self.house("6", status="7", written_off_uuid="trk-6")
        self.assertContains(self.client.get(self.url("change", row)), "Written-off")
        self.client.post(self.url("change", row), {"household_number": "6", "slum": self.slum.pk, "status": "7", "comment": "seen"})
        stored = self.stored(row)
        self.assertEqual((stored["status"], stored["comment"], stored["written_off_uuid"]), ("7", "seen", "trk-6"))


class SlumTests(LockCase):
    def setUp(self):
        super().setUp()
        self.boss = User.objects.create_superuser("boss", "b@example.org", "x")
        self.client.force_login(self.boss)
        self.empty = make_slum(self.city, name="Empty", code="E1")

    def test_version_switch_stops(self):
        with self.assertRaisesMessage(writeoff.FrozenWriteOff, "holds 1 old written-off house(s)"):
            versioning.start_new_version(self.slum.pk)
        self.assertFalse(SlumDataVersion.objects.exists())
        pending = SlumDataVersion.objects.create(slum=self.slum, version=2, started_on=django_timezone.now())
        with self.assertRaisesMessage(writeoff.FrozenWriteOff, "holds 1 old written-off house(s)"):
            versioning.go_live(self.slum.pk)
        pending.refresh_from_db()
        self.assertIsNone(pending.switched_on)
        self.assert_left_alone()

    def test_a_slum_without_one_still_switches(self):
        self.house("1", slum=self.empty)
        versioning.start_new_version(self.empty.pk)
        versioning.go_live(self.empty.pk)
        self.assertFalse(self.rows(slum=self.empty).exists())

    def test_the_pages_say_why(self):
        answer = self.client.post(reverse("survey:start_version", args=[self.slum.pk]), {"confirm": "START"}, follow=True)
        self.assertContains(answer, "holds 1 old written-off house(s)")
        for data in ({"dry_run": "1"}, {"confirm": "MERGE"}):
            answer = self.client.post(reverse("survey:merge_slum", args=[self.empty.pk]), dict(data, source_id=self.slum.pk), follow=True)
            self.assertContains(answer, "holds 1 old written-off house(s)")
        answer = self.client.post(reverse("admin:survey_slumdataversion_add"), {
            "slum": self.slum.pk, "version": "2", "started_on_0": "2026-01-01", "started_on_1": "00:00:00", "note": ""})
        self.assertContains(answer, "holds 1 old written-off house(s)")
        self.assertFalse(SlumDataVersion.objects.exists())

    def test_its_slum_is_not_merged_away_or_moved(self):
        with self.assertRaises(writeoff.FrozenWriteOff):
            merging.merge(self.slum.pk, self.empty.pk)
        with self.assertRaisesMessage(CommandError, "holds 1 old written-off house(s)"):
            call_command("adopt_slum_data", "--from", str(self.slum.pk), "--into", str(self.empty.pk), stdout=io.StringIO())
        self.assert_left_alone()
