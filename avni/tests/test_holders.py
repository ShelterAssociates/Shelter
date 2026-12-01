"""A HouseholdData row goes only when AVNI confirms no other live household holds its slum and number."""

from django.test import TestCase, override_settings

from avni import bundle, paths
from avni.client import AvniError, reset_client, use_client
from avni.provider import AvniProvider
from avni.sync import holders, households, structures
from avni.tests.support import (
    FakeApi, encounter_record, households_path, located, make_city, make_slum, page, program_encounter_record, subject_record,
)
from graphs.models import FollowupData, HouseholdData
from mastersheet.models import ToiletConstruction
from survey import connector
from survey.models import Record, SlumAlias, SyncDuplicate
from survey.store import SyncContext

HEAD = "group_og5bx85/Full_name_of_the_head_of_the_household"
AADHAAR = "group_el9cl08/Aadhar_number"
WATER = "group_el9cl08/Type_of_water_connection"


def household(uuid, number="0042", head=None, **overrides):
    observations = {"Full name of the head of the household": head} if head else {}
    return subject_record(uuid=uuid, number=number, observations=observations, **overrides)


def voided(uuid, **overrides):
    return household(uuid, voided=True, modified="2026-11-01T00:00:00.000Z", **overrides)


class HolderCase(TestCase):
    def setUp(self):
        self.city = make_city()
        self.slum = located(make_slum(self.city))
        self.api = FakeApi()
        self.context = SyncContext(AvniProvider(api=self.api))
        use_client(self.api)
        self.addCleanup(reset_client)

    def sync(self, record):
        self.api.routes[paths.subject(record["ID"])] = record
        return connector.sync_record("subject", record, self.context)

    def avni_lists(self, *records, **kwargs):
        self.api.routes[households_path(kwargs.get("slum", self.slum))] = page(list(records))

    def row(self, number="42"):
        return HouseholdData.objects.get(slum=self.slum, household_number=number)

    def seed(self):
        """Household 42 saved from registration hh-1, with a factsheet and a follow-up on its row."""
        first = household("hh-1", head="First Survey")
        first["observations"]["Aadhaar number"] = "1234"
        self.sync(first)
        HouseholdData.objects.update(ff_data={"Family_Photo": "kept.jpg"})
        FollowupData.objects.create(household_number="42", slum=self.slum, city=self.city,
                                    submission_date="2026-01-01T00:00:00Z", followup_data={})

    def survivor(self):
        record = household("hh-2", head="Second Survey")
        record["encounters"] = [encounter_record("enc-2", "Water", "hh-2", observations={"Type of water connection ?": "Own"})]
        self.api.routes[paths.subject("hh-2")] = record
        return record


class VoidedHouseholdTests(HolderCase):
    def test_row_stays_for_the_live_household_with_the_same_number(self):
        self.seed()
        self.avni_lists(self.survivor())
        self.sync(voided("hh-1"))
        row = self.row()
        self.assertEqual(row.rhs_data["rhs_uuid"], "hh-2")
        self.assertEqual(row.rhs_data[HEAD], "Second Survey")
        self.assertNotIn(AADHAAR, row.rhs_data, "nothing the voided registration answered stays")
        self.assertEqual(row.rhs_data[WATER], "Own", "its visits are read again too")
        self.assertEqual(row.ff_data, {"Family_Photo": "kept.jpg"}, "a KoboToolbox-era factsheet is no registration's")
        self.assertFalse(FollowupData.objects.exists(), "the voided registration's sanitation follow-up goes")


class RecordsUnderAVoidedHouseholdTests(HolderCase):
    """An old void takes only the RHS answers; from AVNI_VOID_REMOVES_ALL_FROM on, a void takes the factsheet
    and toilet progress saved from the registration's own AVNI records too. KoboToolbox-era records always stay."""

    def seed_with_avni_records(self):
        self.seed()
        HouseholdData.objects.update(ff_data={"ff_uuid": "ff-1", "Family_Photo": "avni.jpg"})
        for uuid, encounter_type in (("ff-1", "Family factsheet"), ("dr-1", "Daily Reporting")):
            Record.objects.create(provider="avni", kind="program_encounter", external_id=uuid,
                                  subject_external_id="hh-1", encounter_type=encounter_type)
        ToiletConstruction.objects.create(slum=self.slum, household_number="42", source_uuid="dr-1")

    def test_old_void_takes_only_the_rhs(self):
        self.seed_with_avni_records()
        self.avni_lists(self.survivor())
        self.sync(voided("hh-1"))
        row = self.row()
        self.assertEqual(row.rhs_data["rhs_uuid"], "hh-2")
        self.assertNotIn(AADHAAR, row.rhs_data)
        self.assertEqual(row.ff_data["ff_uuid"], "ff-1")
        self.assertTrue(ToiletConstruction.objects.exists())

    @override_settings(AVNI_VOID_REMOVES_ALL_FROM="2026-11-01")
    def test_void_from_the_date_on_takes_the_records_under_the_registration(self):
        self.seed_with_avni_records()
        self.avni_lists(self.survivor())
        self.sync(voided("hh-1"))
        self.assertIsNone(self.row().ff_data)
        self.assertFalse(ToiletConstruction.objects.exists())

    @override_settings(AVNI_VOID_REMOVES_ALL_FROM="2026-11-01")
    def test_void_with_nobody_else_on_the_number_takes_them_too(self):
        self.seed_with_avni_records()
        self.sync(voided("hh-1"))
        self.assertFalse(HouseholdData.objects.exists())
        self.assertFalse(ToiletConstruction.objects.exists())

    @override_settings(AVNI_VOID_REMOVES_ALL_FROM="2026-11-01")
    def test_kobo_era_factsheet_and_toilet_progress_always_stay(self):
        self.seed()
        ToiletConstruction.objects.create(slum=self.slum, household_number="42")
        Record.objects.create(provider="avni", kind="program_encounter", external_id="dr-1",
                              subject_external_id="hh-1", encounter_type="Daily Reporting")
        self.avni_lists(self.survivor())
        self.sync(voided("hh-1"))
        self.assertEqual(self.row().ff_data, {"Family_Photo": "kept.jpg"})
        self.assertTrue(ToiletConstruction.objects.exists())

    @override_settings(AVNI_VOID_REMOVES_ALL_FROM="2026-11-01")
    def test_row_kept_because_avni_was_not_asked_keeps_its_records(self):
        self.seed_with_avni_records()
        self.api.routes[households_path(self.slum)] = AvniError(403, "listing", "forbidden")
        self.sync(voided("hh-1"))
        self.assertEqual(self.row().ff_data["ff_uuid"], "ff-1")
        self.assertTrue(ToiletConstruction.objects.exists())

    @override_settings(AVNI_VOID_REMOVES_ALL_FROM="2026-11-01")
    def test_survivor_saved_before_the_void_arrives_clears_them_too(self):
        self.seed_with_avni_records()
        self.api.routes[paths.subject("hh-1")] = voided("hh-1")
        Record.objects.filter(external_id="hh-1").delete()
        self.sync(self.survivor())
        self.assertEqual(self.row().rhs_data["rhs_uuid"], "hh-2")
        self.assertIsNone(self.row().ff_data)
        self.assertFalse(ToiletConstruction.objects.exists())


class VoidedHouseholdOtherCasesTests(HolderCase):

    def test_row_goes_when_avni_lists_no_other_household(self):
        self.seed()
        self.sync(voided("hh-1"))
        self.assertFalse(HouseholdData.objects.exists())
        self.assertIn(households_path(self.slum), self.api.calls)

    def test_a_voided_or_differently_numbered_household_is_no_survivor(self):
        self.seed()
        self.avni_lists(voided("hh-2"), household("hh-3", number="0043"))
        self.sync(voided("hh-1"))
        self.assertFalse(HouseholdData.objects.exists())

    def test_survivor_registered_as_another_subject_type_keeps_the_row(self):
        self.seed()
        other = household("hh-2", head="Second Survey", subject_type="Structure")
        self.api.routes[paths.subject("hh-2")] = other
        self.api.routes[households_path(self.slum, "Structure")] = page([other])
        self.sync(voided("hh-1"))
        self.assertEqual(self.row().rhs_data["rhs_uuid"], "hh-2")

    def test_survivor_at_the_slums_second_location_keeps_the_row(self):
        self.seed()
        SlumAlias.objects.create(slum=self.slum, provider="avni", external_id="loc-second", is_primary=False)
        path = paths.subjects("Household", holders.EVERYTHING, "loc-second", size=holders.PAGE_SIZE)
        self.api.routes[path] = page([self.survivor()])
        self.sync(voided("hh-1"))
        self.assertEqual(self.row().rhs_data["rhs_uuid"], "hh-2")

    def test_row_stays_when_avni_cannot_be_asked(self):
        self.seed()
        self.api.routes[households_path(self.slum)] = AvniError(403, "listing", "forbidden")
        self.sync(voided("hh-1"))
        self.assertEqual(self.row().rhs_data["rhs_uuid"], "hh-1")
        self.assertTrue(FollowupData.objects.exists())

    def test_row_stays_when_the_slum_has_no_avni_location(self):
        self.seed()
        SlumAlias.objects.all().delete()
        self.sync(voided("hh-1"))
        self.assertTrue(HouseholdData.objects.exists())

    def test_saving_a_voided_household_by_hand_keeps_the_row_for_the_survivor(self):
        self.seed()
        self.avni_lists(self.survivor())
        self.api.routes[paths.subject("hh-1")] = voided("hh-1")
        households.save_household_record(voided("hh-1"))
        self.assertEqual(self.row().rhs_data["rhs_uuid"], "hh-2")


@override_settings(AVNI_VOID_REMOVES_ALL_FROM="2026-11-01")
class RecheckTests(HolderCase):
    def kept_while_avni_was_not_asked(self):
        self.seed()
        self.api.routes[households_path(self.slum)] = AvniError(403, "listing", "forbidden")
        self.sync(voided("hh-1"))
        self.context = SyncContext(AvniProvider(api=self.api))

    def test_row_goes_once_avni_confirms_nobody_holds_the_number(self):
        self.kept_while_avni_was_not_asked()
        del self.api.routes[households_path(self.slum)]
        self.assertEqual(households.recheck_voided(self.context), 1)
        self.assertFalse(HouseholdData.objects.exists())

    def test_row_goes_to_the_survivor_once_avni_answers(self):
        self.kept_while_avni_was_not_asked()
        self.avni_lists(self.survivor())
        self.assertEqual(households.recheck_voided(self.context), 0)
        self.assertEqual(self.row().rhs_data["rhs_uuid"], "hh-2")

    @override_settings(AVNI_VOID_REMOVES_ALL_FROM="2026-12-02")
    def test_row_of_a_registration_voided_before_the_date_is_left_as_it_is(self):
        self.kept_while_avni_was_not_asked()
        del self.api.routes[households_path(self.slum)]
        self.assertEqual(households.recheck_voided(self.context), 0)
        self.assertEqual(self.row().rhs_data["rhs_uuid"], "hh-1")

    def test_rows_of_live_households_are_not_touched(self):
        self.seed()
        self.assertEqual(households.recheck_voided(self.context), 0)
        self.assertEqual(self.api.calls.count(households_path(self.slum)), 0)


class RenumberedHouseholdTests(HolderCase):
    def test_household_still_under_the_old_number_gets_a_row_of_its_own(self):
        self.seed()
        self.avni_lists(self.survivor())
        self.sync(household("hh-1", number="0050", head="First Survey", modified="2026-10-01T00:00:00.000Z"))
        moved, stayed = self.row("50"), self.row("42")
        self.assertEqual((moved.rhs_data["rhs_uuid"], moved.ff_data), ("hh-1", {"Family_Photo": "kept.jpg"}))
        self.assertEqual((stayed.rhs_data["rhs_uuid"], stayed.rhs_data[HEAD], stayed.rhs_data[WATER]), ("hh-2", "Second Survey", "Own"))
        self.assertNotIn(AADHAAR, stayed.rhs_data)

    def test_row_moves_with_the_household_when_nobody_else_holds_the_old_number(self):
        self.seed()
        self.sync(household("hh-1", number="0050", modified="2026-10-01T00:00:00.000Z"))
        row = HouseholdData.objects.get()
        self.assertEqual((row.household_number, row.ff_data), ("50", {"Family_Photo": "kept.jpg"}))

    def test_row_still_moves_when_avni_cannot_be_asked(self):
        self.seed()
        self.api.routes[households_path(self.slum)] = AvniError(403, "listing", "forbidden")
        self.sync(household("hh-1", number="0050", modified="2026-10-01T00:00:00.000Z"))
        self.assertEqual(list(HouseholdData.objects.values_list("household_number", flat=True)), ["50"])


class RowOfAnotherHouseholdTests(HolderCase):
    def held_by(self, uuid, record):
        HouseholdData.objects.create(
            household_number="42", slum=self.slum, city=self.city, submission_date="2020-01-01T00:00:00Z",
            rhs_data={"rhs_uuid": uuid, HEAD: "Already Here", AADHAAR: "9999"},
        )
        if record is not None:
            self.api.routes[paths.subject(uuid)] = record

    def test_row_is_left_alone_while_its_household_is_still_there_in_avni(self):
        self.held_by("hh-2", household("hh-2"))
        self.assertFalse(self.sync(household("hh-1", head="Newcomer")))
        self.assertEqual(self.row().rhs_data, {"rhs_uuid": "hh-2", HEAD: "Already Here", AADHAAR: "9999"})
        group = SyncDuplicate.objects.get()
        self.assertEqual((group.kind, group.status, sorted(group.external_ids)), ("household", "open", ["hh-1", "hh-2"]))

    def test_row_of_a_voided_household_starts_empty_for_the_one_that_takes_it(self):
        self.held_by("hh-2", voided("hh-2"))
        self.assertTrue(self.sync(household("hh-1", head="Newcomer")))
        data = self.row().rhs_data
        self.assertEqual((data["rhs_uuid"], data[HEAD]), ("hh-1", "Newcomer"))
        self.assertNotIn(AADHAAR, data)
        self.assertFalse(SyncDuplicate.objects.exists())

    def test_row_of_a_household_that_moved_to_another_number_starts_empty(self):
        self.held_by("hh-2", household("hh-2", number="0077"))
        self.assertTrue(self.sync(household("hh-1", head="Newcomer")))
        self.assertEqual(self.row().rhs_data["rhs_uuid"], "hh-1")
        self.assertNotIn(AADHAAR, self.row().rhs_data)

    def test_household_taking_a_row_gets_its_visits_read_again(self):
        self.held_by("hh-1", voided("hh-1"))
        self.sync(self.survivor())
        self.assertEqual((self.row().rhs_data["rhs_uuid"], self.row().rhs_data[WATER]), ("hh-2", "Own"))

    def test_row_is_left_alone_when_its_household_cannot_be_read(self):
        self.held_by("hh-2", None)
        self.assertFalse(self.sync(household("hh-1", head="Newcomer")))
        self.assertEqual(self.row().rhs_data, {"rhs_uuid": "hh-2", HEAD: "Already Here", AADHAAR: "9999"})

    def test_socio_economic_survey_writer_leaves_the_row_alone_too(self):
        self.held_by("hh-2", household("hh-2"))
        record = household("hh-1", head="Newcomer", subject_type="Detailed Socio Economic Survey")
        self.assertFalse(structures.save_structure_record(record, self.context))
        self.assertEqual(self.row().rhs_data, {"rhs_uuid": "hh-2", HEAD: "Already Here", AADHAAR: "9999"})


class OfflineBundleTests(HolderCase):
    """A bundle load cannot ask AVNI, so a voided household keeps its row until the nightly re-check."""

    def test_voided_household_keeps_its_row(self):
        self.seed()
        api = bundle.FileApi({("subject", "hh-1"): voided("hh-1")})
        connector.sync_record("subject", voided("hh-1"), SyncContext(AvniProvider(api=api)))
        self.assertEqual(self.row().rhs_data["rhs_uuid"], "hh-1")


class HeldInRowTests(TestCase):
    def test_registration_visits_and_factsheet_are_saved_again(self):
        self.assertTrue(holders.held_in_row("subject", household("hh-1")))
        self.assertTrue(holders.held_in_row("encounter", encounter_record(encounter_type="Sanitation")))
        self.assertTrue(holders.held_in_row("program_encounter", program_encounter_record(encounter_type="Family factsheet")))

    def test_toilet_progress_and_mobilisation_are_left_as_they_are(self):
        self.assertFalse(holders.held_in_row("program_encounter", program_encounter_record(encounter_type="Daily Reporting")))
        self.assertFalse(holders.held_in_row("encounter", encounter_record(encounter_type="Daily Mobilization Activity")))
