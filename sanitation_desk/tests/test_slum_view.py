"""What the desk lists for a slum: live challans with flags, households from the synced copy, suggestions."""

from datetime import date, datetime, timedelta, timezone

from django.test import TestCase

from avni import paths
from avni.tests.support import located, make_city, make_slum
from sanitation_desk.services import live, register, slum_view
from sanitation_desk.tests import support
from survey.models import Answer, Concept, Record, SlumAlias

WHEN = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)


class SlumCase(TestCase):
    def setUp(self):
        self.city = make_city("Thane")
        self.slum = located(make_slum(self.city))
        for uuid, number in (("hh-1", "0578"), ("hh-2", "0579"), ("hh-3", "12A"), ("hh-4", "0042")):
            self.subject(uuid, number)
        self.track("hh-1")
        self.track("hh-2", items=("Bricks",))
        self.track("hh-3", status="Agreement cancelled")

    def subject(self, uuid, number, voided=False):
        return Record.objects.create(provider="avni", kind="subject", external_id=uuid, subject_external_id=uuid,
                                     subject_type="Household", slum=self.slum, city=self.city, household_number=number,
                                     record_datetime=WHEN, is_voided=voided)

    def track(self, household, given=("Phase 1",), items=("Bricks", "Cement"), day=date(2026, 12, 16),
              status="Not started yet", when=WHEN, uuid=None):
        record = Record.objects.create(provider="avni", kind="program_encounter", external_id=uuid or "trk-" + household,
                                       subject_external_id=household, subject_type="Household", program=register.PROGRAM,
                                       encounter_type=register.TRACKING, slum=self.slum, city=self.city,
                                       record_datetime=when, last_modified_at=when)
        self.answer(record, register.STATUS, status)
        for phase in given:
            self.answer(record, register.GIVEN, phase)
        for item in items:
            self.answer(record, "Phase 1 items given", item)
        if day:
            # as the sync stores it: the UTC instant of India midnight, i.e. 18:30 the evening before
            midnight = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) - timedelta(hours=5, minutes=30)
            self.answer(record, "Phase 1 delivery date (latest)", day.isoformat(), moment=midnight)
        return record

    def answer(self, record, question, text, moment=None):
        concept, _ = Concept.objects.get_or_create(key=question.lower().replace(" ", "-")[:120], defaults={"name": question})
        Answer.objects.create(record=record, question=concept, value_text=text, value_date=moment)

    def copy_challan(self, uuid, number, phase="Phase 1", items=("Bricks", "Cement"), households=("hh-1",), voided=False):
        record = Record.objects.create(provider="avni", kind="subject", external_id=uuid, subject_external_id=uuid,
                                       subject_type=register.SUBJECT_TYPE, slum=self.slum, city=self.city, household_number=number,
                                       record_datetime=WHEN, last_modified_at=WHEN, is_voided=voided)
        self.answer(record, "First name", number)
        self.answer(record, "Material phase", phase)
        self.answer(record, "Delivery date", "2026-12-16", moment=datetime(2026, 12, 15, 18, 30, tzinfo=timezone.utc))
        for item in items:
            self.answer(record, "Phase 1 items given", item)
        for household in households:
            self.answer(record, "Households served", household)
        self.answer(record, "Challan photo", "https://example.test/photo.jpg")
        return record

    def listing(self, location=support.LOCATION):
        return paths.subjects(register.SUBJECT_TYPE, live.EVERYTHING, location, size=live.PAGE_SIZE)


class HouseholdTests(SlumCase):
    def test_households_carry_their_newest_tracking_entry_from_the_copy(self):
        self.track("hh-1", items=("Sanala",), when=datetime(2026, 12, 1, tzinfo=timezone.utc), uuid="trk-old")
        found = slum_view.households(self.slum)
        self.assertEqual(sorted(found), ["hh-1", "hh-2", "hh-3", "hh-4"])
        first = found["hh-1"]
        self.assertEqual((first["number"], first["tracking"]["ID"]), ("0578", "trk-hh-1"))
        self.assertEqual(first["tracking"]["observations"]["Phase 1 items given"], ["Bricks", "Cement"])
        self.assertEqual(first["tracking"]["observations"][register.GIVEN], ["Phase 1"])
        self.assertIsNone(found["hh-4"]["tracking"])

    def test_the_tracking_copy_carries_the_shifted_material_record(self):
        record = Record.objects.get(external_id="trk-hh-1")
        stored = '{"ph":{"Phase 1":{"d":"2026-12-16"}},"v":1}'
        self.answer(record, register.SHIFTED, stored)
        found = slum_view.households(self.slum)
        self.assertEqual(found["hh-1"]["tracking"]["observations"][register.SHIFTED], stored)
        self.assertNotIn(register.SHIFTED, found["hh-2"]["tracking"]["observations"])

    def test_a_household_whose_phase_came_by_shifting_needs_attention(self):
        self.answer(Record.objects.get(external_id="trk-hh-1"), register.SHIFTED, '{"ph":{"Phase 1":{"d":"2026-12-16"}},"v":1}')
        challan = support.challan(materials=("Bricks", "Cement"), households=("hh-4",))
        found = slum_view.candidates(self.slum, challan, [challan])
        self.assertEqual({row["number"]: row["reason"] for row in found["attention"]}["0578"],
                         "Phase 1 came by shifting from another household (it is in that household's challan)")
        self.assertEqual(found["fits"], [])

    def test_voided_households_are_left_out(self):
        self.subject("hh-9", "0999", voided=True)
        self.assertNotIn("hh-9", slum_view.households(self.slum))


class CandidateTests(SlumCase):
    def test_households_are_split_into_those_that_fit_and_those_that_need_attention(self):
        challan = support.challan(materials=("Bricks", "Cement"), households=("hh-4",))
        found = slum_view.candidates(self.slum, challan, [challan])
        self.assertEqual([row["number"] for row in found["fits"]], ["0578"])
        self.assertEqual({row["number"]: row["reason"] for row in found["attention"]}, {
            "0579": "Cement not ticked in Phase 1 items given in its tracking entry",
            "12A": "agreement cancelled",
        })

    def test_a_household_on_another_challan_for_the_same_material_needs_attention(self):
        challan = support.challan(materials=("Bricks",), households=("hh-4",))
        other = support.challan("ch-2", number="0364", materials=("Bricks",), households=("hh-1",))
        found = slum_view.candidates(self.slum, challan, [challan, other])
        self.assertEqual({row["number"]: row["reason"] for row in found["attention"]}["0578"],
                         "already in challan 0364 for Bricks")

    def test_the_editor_can_ask_under_the_values_being_typed(self):
        challan = support.challan(materials=("Bricks", "Cement"), households=("hh-4",))
        found = slum_view.candidates(self.slum, challan, [challan], materials=["Bricks"])
        self.assertEqual([row["number"] for row in found["fits"]], ["0578", "0579"])
        self.assertIn("16-12-2026", found["fits"][0]["summary"])


class ResolveTests(SlumCase):
    def test_pasted_numbers_match_with_or_without_leading_zeros_and_any_case(self):
        found = slum_view.resolve_numbers(self.slum, "578, 0579\n12a  999")
        self.assertEqual([row["number"] for row in found["found"]], ["0578", "0579", "12A"])
        self.assertEqual(found["missing"], ["999"])
        self.assertEqual(found["ambiguous"], [])

    def test_a_number_two_households_share_is_never_guessed(self):
        self.subject("hh-5", "042")
        found = slum_view.resolve_numbers(self.slum, "42")
        self.assertEqual(found["found"], [])
        self.assertEqual(found["ambiguous"], [{"text": "42", "matches": ["0042", "042"]}])

    def test_a_letter_typed_apart_belongs_to_the_number_before_it_and_repeats_are_said_once(self):
        found = slum_view.resolve_numbers(self.slum, "12 A, 0578 579; 999, 999")
        self.assertEqual([row["number"] for row in found["found"]], ["12A", "0578", "0579"])
        self.assertEqual(found["missing"], ["999"])
        self.assertEqual(slum_view.split_numbers("12 a\t42 B 7"), ["12a", "42B", "7"])

    def test_a_uuid_of_the_slum_is_accepted_as_it_is(self):
        self.assertEqual(slum_view.resolve_numbers(self.slum, "hh-3")["found"], [{"uuid": "hh-3", "number": "12A"}])


class ChallanRowTests(SlumCase):
    def test_rows_are_newest_first_with_numbers_and_flags(self):
        challans = [
            support.challan("ch-1", number="0366", day="2026-12-15T18:30:00.000Z", materials=("Bricks", "Cement"),
                            households=("hh-1", "hh-2")),
            support.challan("ch-2", number="366", day="2026-12-16", households=("hh-4",)),
            support.challan("ch-3", number="0361", day="2026-12-08T18:30:00.000Z", materials=(), households=("hh-1",)),
        ]
        rows = slum_view.challan_rows(self.slum, challans=challans)["rows"]
        self.assertEqual([row["number"] for row in rows], ["0366", "366", "0361"])
        first, second, third = rows
        self.assertEqual((first["day"], first["day_shown"], first["phase"]), ("2026-12-16", "16-12-2026", "Phase 1"))
        self.assertEqual([h["number"] for h in first["households"]], ["0578", "0579"])
        self.assertIn("Looks like 366", first["flags"])
        self.assertIn("1 household needs attention", first["flags"])
        self.assertEqual(first["attention"], [{"uuid": "hh-2", "number": "0579",
                                               "reason": "Cement not ticked in Phase 1 items given in its tracking entry"}])
        self.assertEqual([h.get("reason", "") for h in first["households"]],
                         ["", "Cement not ticked in Phase 1 items given in its tracking entry"])
        self.assertEqual(second["attention"], [{"uuid": "hh-4", "number": "0042",
                                                "reason": "no Toilet Material & Construction Tracking entry yet"}])
        self.assertIn("Looks like 0366", second["flags"])
        self.assertIn("No materials recorded", third["flags"])

    def test_the_same_number_typed_twice_is_flagged_as_the_same(self):
        challans = [support.challan("ch-1", number="0366", households=("hh-1",)),
                    support.challan("ch-2", number=" 0366 ", households=("hh-1",))]
        rows = slum_view.challan_rows(self.slum, challans=challans)["rows"]
        self.assertIn("Same number as another challan", rows[0]["flags"])

    def test_the_same_number_for_another_phase_is_not_flagged_and_each_names_the_other(self):
        challans = [support.challan("ch-1", number="0366", households=("hh-1",)),
                    support.challan("ch-2", number="0366", phase="Phase 2", materials=("Tiles",), households=("hh-1",))]
        rows = {row["uuid"]: row for row in slum_view.challan_rows(self.slum, challans=challans)["rows"]}
        self.assertNotIn("Same number as another challan", rows["ch-1"]["flags"])
        self.assertEqual((rows["ch-1"]["also_for"], rows["ch-2"]["also_for"]), (["Phase 2"], ["Phase 1"]))

    def test_the_other_phase_is_named_as_data_verification_matches_the_number(self):
        # leading zeros, spaces and case do not count; 3670 is another number
        challans = [support.challan("ch-1", number="0367", households=("hh-1",)),
                    support.challan("ch-2", number=" 367 ", phase="Phase 2", materials=("Tiles",), households=("hh-1",)),
                    support.challan("ch-3", number="3670", phase="Septic tank", materials=(), households=("hh-1",)),
                    support.challan("ch-4", number="a-0012", households=("hh-2",)),
                    support.challan("ch-5", number="A-12", phase="Phase 2", materials=("Tiles",), households=("hh-2",))]
        rows = {row["uuid"]: row for row in slum_view.challan_rows(self.slum, challans=challans)["rows"]}
        self.assertEqual({uuid: row["also_for"] for uuid, row in rows.items()},
                         {"ch-1": ["Phase 2"], "ch-2": ["Phase 1"], "ch-3": [], "ch-4": ["Phase 2"], "ch-5": ["Phase 1"]})
        self.assertNotIn("Same number as another challan", rows["ch-1"]["flags"])

    def test_a_placeholder_number_names_no_other_phase(self):
        for placeholder in ("0000", "0", "NA", "No", "-"):
            challans = [support.challan("ch-1", number=placeholder, households=("hh-1",)),
                        support.challan("ch-2", number=placeholder, phase="Phase 2", materials=("Tiles",), households=("hh-1",))]
            rows = slum_view.challan_rows(self.slum, challans=challans)["rows"]
            self.assertEqual([row["also_for"] for row in rows], [[], []], placeholder)

    def test_a_voided_entry_names_no_other_phase(self):
        challans = [support.challan("ch-1", number="0366", households=("hh-1",)),
                    support.challan("ch-2", number="366", phase="Phase 2", materials=("Tiles",), voided=True)]
        rows = {row["uuid"]: row for row in slum_view.challan_rows(self.slum, challans=challans)["rows"]}
        self.assertEqual(rows["ch-1"]["also_for"], [])

    def test_a_comma_in_the_number_is_flagged(self):
        comma = "Comma in the number: the app refuses it; enter one challan number per entry"
        challans = [support.challan("ch-1", number="0366,0367", households=("hh-1",)),
                    support.challan("ch-2", number="0368", households=("hh-1",))]
        rows = {row["uuid"]: row for row in slum_view.challan_rows(self.slum, challans=challans)["rows"]}
        self.assertIn(comma, rows["ch-1"]["flags"])
        self.assertNotIn(comma, rows["ch-2"]["flags"])

    def test_a_number_alike_for_another_phase_is_not_flagged(self):
        challans = [support.challan("ch-1", number="0366", households=("hh-1",)),
                    support.challan("ch-2", number="366", phase="Phase 2", materials=("Tiles",), households=("hh-1",))]
        rows = slum_view.challan_rows(self.slum, challans=challans)["rows"]
        self.assertEqual([flag for row in rows for flag in row["flags"] if flag.startswith("Looks like")], [])

    def test_the_challan_list_comes_from_our_own_copy_without_asking_avni(self):
        self.copy_challan("ch-1", "0366", households=("hh-1", "hh-2"))
        self.copy_challan("ch-9", "0999", voided=True)
        listing = slum_view.challan_rows(self.slum)
        self.assertEqual([row["uuid"] for row in listing["rows"]], ["ch-1"])
        row = listing["rows"][0]
        self.assertEqual((row["number"], row["day"], row["phase"], row["materials"], row["photos"]),
                         ("0366", "2026-12-16", "Phase 1", ["Bricks", "Cement"], 1))
        self.assertEqual([h["number"] for h in row["households"]], ["0578", "0579"])
        self.assertEqual(row["attention"][0]["number"], "0579")
        self.assertEqual(listing["challans"][0]["observations"]["Households served"], ["hh-1", "hh-2"])

    def test_a_household_the_copy_does_not_know_is_shown_by_its_uuid(self):
        self.assertEqual(slum_view.challan_rows(self.slum, challans=[support.challan(households=("hh-unknown",))])["rows"][0]["households"],
                         [{"uuid": "hh-unknown", "number": "hh-unknown", "known": False}])


class MissingChallanTests(SlumCase):
    def test_a_phase_given_in_tracking_with_no_challan_is_suggested_with_the_challans_it_fits(self):
        challans = [
            support.challan("ch-1", number="0366", materials=("Bricks", "Cement"), households=("hh-2",)),
            support.challan("ch-2", number="0300", day="2026-10-01", materials=("Bricks",), households=("hh-4",)),
        ]
        found = slum_view.missing_challans(self.slum, challans)
        self.assertEqual([(row["number"], row["phase"], row["day_shown"]) for row in found], [("0578", "Phase 1", "16-12-2026")])
        self.assertEqual([c["number"] for c in found[0]["fits"]], ["0366"])

    def test_a_phase_that_came_by_shifting_is_not_suggested(self):
        # it is on the giving household's challan; a Phase 1 date changed since the shift is suggested again
        record = Record.objects.get(external_id="trk-hh-1")
        self.answer(record, register.SHIFTED, '{"ph":{"Phase 1":{"d":"2026-12-16"}},"v":1}')
        challans = [support.challan("ch-1", number="0366", materials=("Bricks", "Cement"), households=("hh-2",))]
        self.assertEqual(slum_view.missing_challans(self.slum, challans), [])
        record.answers.filter(question__name=register.SHIFTED).update(value_text='{"ph":{"Phase 1":{"d":"2026-12-10"}},"v":1}')
        self.assertEqual([row["number"] for row in slum_view.missing_challans(self.slum, challans)], ["0578"])
