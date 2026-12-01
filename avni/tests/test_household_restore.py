"""restore_households: rows removed while AVNI still held a live registration come back as they were."""

import csv
import io
import os
import tempfile

from django.core.management import call_command
from django.test import TestCase

from avni import paths
from avni.client import AvniError, reset_client, use_client
from avni.sync import household_restore
from avni.tests.support import FakeApi, households_path, located, make_city, make_slum, page, subject_record
from graphs.models import FollowupData, HouseholdData, MemberData, MemberEncounterData, MemberProgramData
from survey import connector


class RestoreCase(TestCase):
    """Household 42: AVNI holds registration hh-2 live; the row, as an older copy has it, carried hh-1."""

    def setUp(self):
        self.city = make_city()
        self.slum = located(make_slum(self.city))
        folder = tempfile.mkdtemp()
        self.report, self.rows = os.path.join(folder, "report.csv"), os.path.join(folder, "rows.jsonl")
        household = subject_record("hh-2")
        self.api = FakeApi({households_path(self.slum): page([household]), paths.subject("hh-2"): household})

    def old_row(self):
        HouseholdData.objects.create(
            household_number="42", slum=self.slum, city=self.city, submission_date="2021-09-07T15:21:35.234Z",
            created_date="2018-03-20T00:00:00Z", ff_data={"Family_Photo": "kept.jpg"}, ff_kobo_id=207621,
            rhs_data={"rhs_uuid": "hh-1", "group_el9cl08/Aadhar_number": "1234"})
        FollowupData.objects.create(household_number="42", slum=self.slum, city=self.city,
                                    submission_date="2022-01-01T00:00:00Z", followup_data={"asked": "before"})
        member = MemberData.objects.create(slum=self.slum, household_number="42", member_uuid="mem-1",
                                           member_first_name="Asha", date_of_birth="1990-05-01", gender="2",
                                           member_data={"Education": "HSC"})
        program = MemberProgramData.objects.create(slum=self.slum, member=member, program_uuid="enr-1",
                                                   program_name="Menstrual hygiene", created_date="2025-09-01")
        MemberEncounterData.objects.create(slum=self.slum, member=member, program=program, encounter_uuid="fol-1",
                                           encounter_name="Menstrual hygiene Follow-up", created_date="2025-10-01")

    def find(self, **kwargs):
        return household_restore.find([self.slum.id], report=self.report, api=self.api, out=lambda *a: None, **kwargs)

    def exported(self):
        """The file export_removed_households writes from a copy that still has the row; the row is then removed."""
        self.find()
        self.old_row()
        self.assertEqual(household_restore.export_rows(self.report, self.rows, out=lambda *a: None), 1)
        HouseholdData.objects.all().delete()
        FollowupData.objects.all().delete()
        MemberData.objects.all().delete()
        return self.rows

    def restore(self, **kwargs):
        return household_restore.restore(self.exported(), out=lambda *a: None, **kwargs)

    def report_lines(self):
        with open(self.report, newline="", encoding="utf-8") as handle:
            return list(csv.DictReader(handle))


class FindTests(RestoreCase):
    def test_lists_the_live_household_with_no_row_and_writes_nothing(self):
        self.assertEqual(self.find(), 1)
        self.assertFalse(HouseholdData.objects.exists())
        self.assertEqual([(line["household_number"], line["avni_id"]) for line in self.report_lines()], [("42", "hh-2")])

    def test_household_with_a_row_is_not_listed(self):
        self.old_row()
        self.assertEqual(self.find(), 0)

    def test_only_the_household_numbers_asked_for(self):
        self.assertEqual(self.find(numbers=["0099"]), 0)
        self.assertEqual(self.find(numbers=["0042"]), 1)

    def test_slum_avni_cannot_list_is_skipped(self):
        self.api.routes[households_path(self.slum)] = AvniError(403, "listing", "forbidden")
        self.assertEqual(self.find(), 0)


class RestoreTests(RestoreCase):
    def test_without_apply_nothing_is_written(self):
        counts = self.restore()
        self.assertEqual((counts["rows missing"], counts["members missing"]), (1, 1))
        self.assertFalse(HouseholdData.objects.exists())
        self.assertFalse(MemberData.objects.exists())

    def test_row_and_follow_up_come_back_as_they_were(self):
        counts = self.restore(apply=True)
        row = HouseholdData.objects.get(slum=self.slum, household_number="42")
        self.assertEqual(row.rhs_data, {"rhs_uuid": "hh-1", "group_el9cl08/Aadhar_number": "1234"})
        self.assertEqual((row.ff_data, row.ff_kobo_id, row.city_id), ({"Family_Photo": "kept.jpg"}, 207621, self.city.id))
        self.assertEqual(str(row.submission_date)[:10], "2021-09-07")
        self.assertEqual(FollowupData.objects.get().followup_data, {"asked": "before"})
        self.assertEqual(counts["rows put back"], 1)

    def test_members_come_back_with_their_enrolments_and_visits(self):
        counts = self.restore(apply=True)
        member = MemberData.objects.get()
        self.assertEqual((member.member_uuid, member.household_number, member.member_data), ("mem-1", "42", {"Education": "HSC"}))
        self.assertEqual(str(member.date_of_birth), "1990-05-01")
        program = MemberProgramData.objects.get()
        visit = MemberEncounterData.objects.get()
        self.assertEqual((program.member_id, program.program_uuid), (member.id, "enr-1"))
        self.assertEqual((visit.member_id, visit.program_id, visit.encounter_uuid), (member.id, program.id, "fol-1"))
        self.assertEqual(counts["members put back"], 1)

    def test_avni_is_not_read(self):
        self.restore(apply=True)
        self.assertEqual([call for call in self.api.calls if "locationIds" not in call], [])

    def test_member_who_is_in_the_table_is_left_alone(self):
        path = self.exported()
        MemberData.objects.create(slum=self.slum, household_number="42", member_uuid="mem-1", member_first_name="Now")
        counts = household_restore.restore(path, apply=True, out=lambda *a: None)
        self.assertEqual(MemberData.objects.get().member_first_name, "Now")
        self.assertEqual((counts["rows put back"], counts["members put back"]), (1, 0))

    def test_members_still_come_back_when_the_row_is_already_there(self):
        path = self.exported()
        HouseholdData.objects.create(household_number="42", slum=self.slum, city=self.city,
                                     submission_date="2026-12-01T00:00:00Z", rhs_data={"rhs_uuid": "hh-1"})
        counts = household_restore.restore(path, apply=True, out=lambda *a: None)
        self.assertEqual((counts["rows put back"], counts["members put back"]), (0, 1))

    def test_row_that_is_there_again_is_left_alone(self):
        path = self.exported()
        HouseholdData.objects.create(household_number="42", slum=self.slum, city=self.city,
                                     submission_date="2026-12-01T00:00:00Z", rhs_data={"rhs_uuid": "hh-2"})
        counts = household_restore.restore(path, apply=True, out=lambda *a: None)
        self.assertEqual((counts["rows already there"], counts["rows put back"]), (1, 0))
        self.assertEqual(HouseholdData.objects.get().rhs_data, {"rhs_uuid": "hh-2"})

    def test_second_run_puts_nothing_back_twice(self):
        path = self.exported()
        household_restore.restore(path, apply=True, out=lambda *a: None)
        household_restore.restore(path, apply=True, out=lambda *a: None)
        self.assertEqual((HouseholdData.objects.count(), FollowupData.objects.count(), MemberData.objects.count(),
                          MemberEncounterData.objects.count()), (1, 1, 1, 1))


class CommandTests(RestoreCase):
    def setUp(self):
        super(CommandTests, self).setUp()
        use_client(self.api)
        connector.reset_provider()
        self.addCleanup(reset_client)

    def test_find_takes_slums_as_a_comma_separated_list(self):
        out = io.StringIO()
        call_command("restore_households", "--find", "--slum", "{},999999".format(self.slum.id), "--report", self.report, stdout=out)
        self.assertEqual([line["household_number"] for line in self.report_lines()], ["42"])

    def test_rows_are_put_back_only_with_apply(self):
        path = self.exported()
        call_command("restore_households", "--rows", path, stdout=io.StringIO())
        self.assertFalse(HouseholdData.objects.exists())
        call_command("restore_households", "--rows", path, "--apply", stdout=io.StringIO())
        self.assertTrue(HouseholdData.objects.exists())
