"""A household's toilet progress follows it when AVNI renumbers it; records left behind earlier can be moved."""

from django.test import TestCase

from avni import paths
from avni.client import reset_client, use_client
from avni.provider import AvniProvider
from avni.sync import renumbered_toilets
from avni.tests.support import FakeApi, located, make_city, make_slum, subject_record
from graphs.models import HouseholdData
from mastersheet.models import ToiletConstruction
from survey import connector
from survey.models import Record
from survey.store import SyncContext


class ToiletCase(TestCase):
    """Household hh-1 is number 42; its Daily Reporting dr-1 is in the survey store."""

    def setUp(self):
        self.city = make_city()
        self.slum = located(make_slum(self.city))
        self.api = FakeApi()
        self.context = SyncContext(AvniProvider(api=self.api))
        use_client(self.api)
        self.addCleanup(reset_client)
        self.sync(subject_record("hh-1"))
        Record.objects.create(provider="avni", kind="program_encounter", external_id="dr-1",
                              subject_external_id="hh-1", encounter_type="Daily Reporting")

    def sync(self, record):
        self.api.routes[paths.subject(record["ID"])] = record
        return connector.sync_record("subject", record, self.context)

    def toilet(self, number="42", source="dr-1"):
        row = ToiletConstruction.objects.create(slum=self.slum, household_number=number, source_uuid=source)
        ToiletConstruction.objects.filter(id=row.id).update(status="6")
        return row

    def renumber(self, number="0050"):
        self.sync(subject_record("hh-1", number=number, modified="2026-11-20T10:14:15.544Z"))

    def numbers(self):
        return sorted(ToiletConstruction.objects.values_list("household_number", flat=True))


class RenumberTests(ToiletCase):
    def test_toilet_record_follows_the_household_to_its_new_number(self):
        self.toilet()
        self.renumber()
        self.assertEqual(self.numbers(), ["50"])
        self.assertEqual(ToiletConstruction.objects.get().status, "6")

    def test_toilet_record_not_from_this_households_daily_reporting_stays(self):
        self.toilet(source=None)
        self.renumber()
        self.assertEqual(self.numbers(), ["42"])

    def test_toilet_record_stays_when_the_new_number_has_one(self):
        self.toilet()
        self.toilet(number="50", source=None)
        self.renumber()
        self.assertEqual(self.numbers(), ["42", "50"])


class LeftBehindTests(ToiletCase):
    def left_behind(self):
        """As before the sync carried it along: the row is under 50, the toilet record still under 42."""
        self.toilet()
        HouseholdData.objects.update(household_number="50")

    def test_listing_moves_nothing(self):
        self.left_behind()
        self.assertEqual(renumbered_toilets.run(out=lambda *a: None), 1)
        self.assertEqual(self.numbers(), ["42"])

    def test_apply_moves_it_to_the_households_number(self):
        self.left_behind()
        self.assertEqual(renumbered_toilets.run(apply=True, out=lambda *a: None), 1)
        self.assertEqual(self.numbers(), ["50"])
        self.assertEqual(renumbered_toilets.run(apply=True, out=lambda *a: None), 0)

    def test_toilet_record_under_its_households_number_is_left_alone(self):
        self.toilet()
        self.assertEqual(renumbered_toilets.run(apply=True, out=lambda *a: None), 0)

    def test_not_moved_when_the_old_number_has_a_household_row(self):
        self.left_behind()
        HouseholdData.objects.create(household_number="42", slum=self.slum, city=self.city,
                                     submission_date="2026-12-01T00:00:00Z", rhs_data={"rhs_uuid": "hh-9"})
        self.assertEqual(renumbered_toilets.run(apply=True, out=lambda *a: None), 0)

    def test_not_moved_when_the_new_number_has_a_toilet_record(self):
        self.left_behind()
        self.toilet(number="50", source=None)
        self.assertEqual(renumbered_toilets.run(apply=True, out=lambda *a: None), 0)
        self.assertEqual(self.numbers(), ["42", "50"])
