"""Records become items; later changes in AVNI send them back; gaps open and close."""

import datetime

from django.test import SimpleTestCase, override_settings

from verification.models import (
    AGREEMENT, CHALLAN, CHALLAN_HOUSE, CHANGED, FACTSHEET, REJECTED, SENT_AGAIN, VERIFIED, WAITING, WITHDRAWN, Gap,
    Item,
)
from verification.services import decide, facts, system_checks
from verification.tests.support import DAY, NOW, Case


class ArrivalTests(Case):
    def setUp(self):
        super().setUp()
        self.household()
        self.toilet(p1=DAY(2026, 12, 5))
        self.challan()

    def test_a_challan_its_household_and_the_agreement_arrive(self):
        self.refresh()
        self.assertEqual(sorted(Item.objects.values_list("kind", flat=True)), [AGREEMENT, CHALLAN, CHALLAN_HOUSE])
        challan = self.item(CHALLAN)
        self.assertEqual(challan.label, "Challan 351")
        self.assertEqual(challan.facts["day"], "2026-12-05")
        self.assertEqual(challan.facts["phase"], "p1")
        self.assertEqual(challan.uploaded_by, "asha@shelter")
        self.assertEqual((challan.status, challan.step_order), (WAITING, 1))
        self.assertEqual(list(challan.events.values_list("kind", flat=True)), ["arrived"])

    def test_the_household_line_carries_the_toilet_form_date(self):
        self.refresh()
        line = self.item(CHALLAN_HOUSE)
        self.assertEqual((line.household_number, line.facts["head"], line.facts["form_day"]), ("42", "Sunita Pawar", "2026-12-05"))
        self.assertEqual(line.findings, [])

    def test_the_agreement_is_read_from_the_tracking_form(self):
        self.refresh()
        agreement = self.item(AGREEMENT)
        self.assertEqual(agreement.facts["day"], "2026-12-02")
        self.assertEqual([photo["q"] for photo in agreement.facts["photos"]],
                         ["Photo of Agreement - Front", "Photo of Agreement - Back"])
        self.assertEqual(agreement.info["phases"]["p1"], "2026-12-05")

    def test_a_challan_before_the_start_day_is_left_out(self):
        self.challan("ch-old", number="9", day=DAY(2026, 11, 20))
        self.refresh()
        self.assertFalse(Item.objects.filter(record_uuid="ch-old").exists())

    def test_a_household_with_an_old_agreement_is_checked_when_it_is_on_a_new_challan(self):
        self.household("hh-7", "7", "Ramesh Kale")
        self.toilet("hh-7", agreement=DAY(2026, 10, 1))
        self.challan("ch-2", number="352", houses=("hh-7",))
        self.refresh()
        self.assertTrue(Item.objects.filter(kind=AGREEMENT, household_uuid="hh-7").exists())

    def test_a_household_with_an_old_agreement_and_no_new_challan_is_left_out(self):
        self.household("hh-7", "7")
        self.toilet("hh-7", agreement=DAY(2026, 10, 1))
        self.refresh()
        self.assertFalse(Item.objects.filter(household_uuid="hh-7").exists())

    def test_a_factsheet_arrives_with_its_two_photos(self):
        self.factsheet()
        self.refresh()
        self.assertEqual([photo["q"] for photo in self.item(FACTSHEET).facts["photos"]], ["Family Photo", "Toilet Photo"])

    def test_a_second_refresh_changes_nothing(self):
        self.refresh()
        before = list(Item.objects.values_list("id", "fingerprint", "status"))
        self.assertFalse(self.refresh()["arrived"])
        self.assertEqual(list(Item.objects.values_list("id", "fingerprint", "status")), before)

    def test_a_city_switched_off_collects_nothing(self):
        self.city.verification_setting.is_on = False
        self.city.verification_setting.save()
        self.refresh()
        self.assertFalse(Item.objects.exists())

    def test_a_household_of_another_slum_stops_the_line(self):
        self.challan("ch-3", number="353", houses=("hh-unknown",))
        self.refresh()
        line = self.item(CHALLAN_HOUSE, "ch-3")
        self.assertEqual(line.findings[0]["code"], "S10")
        self.assertTrue(line.findings[0]["stop"])


class SystemCheckTests(Case):
    def setUp(self):
        super().setUp()
        self.household()

    def test_a_number_that_is_a_name_or_two_numbers_is_flagged(self):
        self.toilet(p1=DAY(2026, 12, 5))
        self.challan("ch-a", number="Ataulla Shaikh")
        self.challan("ch-b", number="008,003")
        self.challan("ch-c", number="A-351")
        self.refresh()
        self.assertIn("S2", self.codes(self.item(CHALLAN, "ch-a")))
        self.assertIn("S2", self.codes(self.item(CHALLAN, "ch-b")))
        self.assertNotIn("S2", self.codes(self.item(CHALLAN, "ch-c")))

    def test_no_photo_and_no_phase_stop_a_challan(self):
        self.challan(photos=(), phase="")
        self.refresh()
        stops = {finding["code"] for finding in self.item(CHALLAN).findings if finding["stop"]}
        self.assertEqual(stops, {"S1", "S6"})

    def test_the_same_number_or_photo_twice_in_a_slum_is_flagged(self):
        first = self.challan("ch-a", number="351")
        second = self.challan("ch-b", number="351")
        url = first.answers.get(question__name=facts.CHALLAN_PHOTO).value_text
        self.replace(second, facts.CHALLAN_PHOTO, url)
        self.refresh()
        self.assertTrue({"S4", "S5"} <= self.codes(self.item(CHALLAN, "ch-a")))

    def test_one_challan_entered_for_two_phases_is_not_flagged_and_each_names_the_other(self):
        # 2026-12-24: one paper challan with two phases is entered once per phase, with the same number and photo
        self.toilet(p1=DAY(2026, 12, 5), p2=DAY(2026, 12, 5))
        first = self.challan("ch-a", number="351", houses=("hh-42",))
        second = self.challan("ch-b", number=" 0351 ", phase="Phase 2", houses=("hh-42",), comment="Phase 1 and 2 on one challan")
        self.replace(second, facts.CHALLAN_PHOTO, first.answers.get(question__name=facts.CHALLAN_PHOTO).value_text)
        self.refresh()
        for uuid in ("ch-a", "ch-b"):
            self.assertFalse({"S4", "S5"} & self.codes(self.item(CHALLAN, uuid)))
        self.assertEqual(self.item(CHALLAN, "ch-a").info["same_challan"], ["Phase 2"])
        self.assertEqual(self.item(CHALLAN, "ch-b").info["same_challan"], ["Phase 1"])
        house = self.item(CHALLAN_HOUSE, "ch-b", "hh-42")
        self.assertEqual((house.info["same_challan"], house.info["comment"]), (["Phase 1"], "Phase 1 and 2 on one challan"))

    def test_a_placeholder_number_for_two_phases_is_not_one_challan(self):
        # "0000", "NA", "-": no digit other than zero, so not a paper challan's number; S5 stays, no other phase named
        for index, placeholder in enumerate(("0000", "NA", "-", "0")):
            first = self.challan("ch-a{}".format(index), number=placeholder)
            second = self.challan("ch-b{}".format(index), number=placeholder, phase="Phase 2")
            self.replace(second, facts.CHALLAN_PHOTO, first.answers.get(question__name=facts.CHALLAN_PHOTO).value_text)
        self.refresh()
        for index in range(4):
            for uuid in ("ch-a{}".format(index), "ch-b{}".format(index)):
                self.assertIn("S5", self.codes(self.item(CHALLAN, uuid)), uuid)
                self.assertEqual(self.item(CHALLAN, uuid).info["same_challan"], [], uuid)

    def test_one_challan_for_two_phases_matches_the_number_whole(self):
        # leading zeros, spaces and case do not count; 3510 is another number, never "the same" as 351
        self.challan("ch-a", number="A-0351")
        self.challan("ch-b", number=" a-351 ", phase="Phase 2", photos=("b",))
        self.challan("ch-c", number="3510", phase="Phase 2", photos=("c",))
        self.refresh()
        self.assertEqual(self.item(CHALLAN, "ch-a").info["same_challan"], ["Phase 2"])
        self.assertEqual(self.item(CHALLAN, "ch-b").info["same_challan"], ["Phase 1"])
        self.assertEqual(self.item(CHALLAN, "ch-c").info["same_challan"], [])

    def test_the_same_number_for_the_same_phase_is_still_flagged(self):
        self.challan("ch-a", number="351")
        self.challan("ch-b", number="351", photos=("b",))
        self.refresh()
        self.assertIn("S4", self.codes(self.item(CHALLAN, "ch-a")))
        self.assertNotIn("S5", self.codes(self.item(CHALLAN, "ch-a")))

    def test_the_same_challan_in_another_slum_is_shown_not_flagged(self):
        from verification.tests.support import make_slum
        from survey.models import Record
        self.toilet(p1=DAY(2026, 12, 5))
        self.challan("ch-a", number="926")
        other = make_slum(self.city, name="Bhim Nagar", code="BN1")
        twin = self.challan("ch-b", number="0926")
        Record.objects.filter(pk=twin.pk).update(slum=other, slum_name="Bhim Nagar")
        self.challan("ch-c", number="926", day=DAY(2026, 12, 6))
        Record.objects.filter(external_id="ch-c").update(slum=other, slum_name="Bhim Nagar")
        self.refresh()
        challan = self.item(CHALLAN, "ch-a")
        self.assertEqual(challan.info["shared_with"], ["Bhim Nagar"], "the same number on another day is another challan")
        self.assertEqual(challan.findings, [], "one challan for several slums is normal")

    def test_a_phase_not_marked_as_given_and_a_date_that_differs(self):
        self.toilet(p1=DAY(2026, 12, 20))
        self.challan("ch-a", phase="Phase 1")
        self.challan("ch-b", number="352", phase="Phase 2")
        self.refresh()
        self.assertEqual(self.codes(self.item(CHALLAN_HOUSE, "ch-a")), {"S13"})
        self.assertEqual(self.codes(self.item(CHALLAN_HOUSE, "ch-b")), {"S12"})

    @override_settings(VERIFICATION_DATE_TOLERANCE_DAYS=2)
    def test_two_days_apart_is_within_the_tolerance(self):
        self.toilet(p1=DAY(2026, 12, 7))
        self.challan()
        self.refresh()
        self.assertEqual(self.item(CHALLAN_HOUSE).findings, [])

    def test_a_household_on_two_challans_of_one_phase(self):
        self.toilet(p1=DAY(2026, 12, 5))
        self.challan("ch-a")
        self.challan("ch-b", number="352")
        self.refresh()
        self.assertIn("S14", self.codes(self.item(CHALLAN_HOUSE, "ch-a")))

    def test_an_agreement_with_no_photo_stops_and_one_side_is_flagged(self):
        self.household("hh-7", "7")
        self.toilet(photos=())
        self.toilet("hh-7", photos=("front",))
        self.refresh()
        self.assertTrue(self.item(AGREEMENT, household_uuid="hh-42").findings[0]["stop"])
        one_side = self.item(AGREEMENT, household_uuid="hh-7").findings[0]
        self.assertEqual((one_side["code"], one_side["stop"]), ("S20", False))

    def test_a_factsheet_whose_number_or_head_differs(self):
        self.toilet(completed=DAY(2026, 12, 10))
        self.factsheet(head="Someone Else", number="43")
        self.refresh()
        self.assertEqual(self.codes(self.item(FACTSHEET)), {"S33", "S34"})

    def test_a_factsheet_missing_a_photo_stops(self):
        self.toilet(completed=DAY(2026, 12, 10))
        self.factsheet(photos=("Family Photo",))
        self.refresh()
        self.assertIn("S30", {finding["code"] for finding in self.item(FACTSHEET).findings if finding["stop"]})


class ChangeTests(Case):
    def setUp(self):
        super().setUp()
        self.household()
        self.entry = self.toilet(p1=DAY(2026, 12, 5))
        self.paper = self.challan()
        self.refresh()
        self.later = NOW + datetime.timedelta(days=1)

    def decide(self, action, item, user=None, **extra):
        return getattr(decide, action)(user or self.data, item.pk, item.fingerprint, item.step_order, **extra)

    def new_photo(self):
        self.replace(self.paper, facts.CHALLAN_PHOTO, "https://s3.ap-south-1.amazonaws.com/media/new.jpg")

    def test_a_rejected_challan_with_a_new_photo_is_sent_again(self):
        self.decide("reject", self.item(CHALLAN), comment="The photo is too dark to read")
        self.new_photo()
        self.refresh(self.later)
        challan = self.item(CHALLAN)
        self.assertEqual((challan.status, challan.step_order), (SENT_AGAIN, 1))
        event = challan.events.get(kind="sent_again")
        self.assertEqual(event.changes[0]["field"], "photos")
        self.assertEqual(event.changes[0]["after"][0]["url"], "https://s3.ap-south-1.amazonaws.com/media/new.jpg")

    def test_a_rejected_challan_that_did_not_change_stays_rejected(self):
        self.decide("reject", self.item(CHALLAN), comment="The photo is too dark to read")
        self.refresh(self.later)
        self.assertEqual(self.item(CHALLAN).status, REJECTED)

    def test_a_verified_agreement_that_changes_comes_back_to_the_first_level(self):
        self.decide("verify", self.item(AGREEMENT))
        self.assertEqual(self.item(AGREEMENT).status, VERIFIED)
        self.replace(self.entry, "Photo of Agreement - Front", "https://s3.ap-south-1.amazonaws.com/media/other.jpg")
        self.refresh(self.later)
        agreement = self.item(AGREEMENT)
        self.assertEqual((agreement.status, agreement.step_order, agreement.decided_on), (CHANGED, 1, None))

    def test_a_challan_at_the_second_level_that_changes_returns_to_the_first(self):
        self.decide("verify", self.item(CHALLAN))
        self.assertEqual(self.item(CHALLAN).step_order, 2)
        self.new_photo()
        self.refresh(self.later)
        self.assertEqual((self.item(CHALLAN).status, self.item(CHALLAN).step_order), (CHANGED, 1))

    def test_a_new_challan_photo_sends_the_household_lines_back_too(self):
        self.decide("verify", self.item(CHALLAN_HOUSE))
        self.new_photo()
        self.refresh(self.later)
        self.assertEqual(self.item(CHALLAN_HOUSE).status, CHANGED)

    def test_an_item_nobody_decided_is_updated_quietly(self):
        self.new_photo()
        self.refresh(self.later)
        challan = self.item(CHALLAN)
        self.assertEqual(challan.status, WAITING)
        self.assertEqual(challan.facts["photos"][0]["url"], "https://s3.ap-south-1.amazonaws.com/media/new.jpg")
        self.assertEqual(list(challan.events.values_list("kind", flat=True)), ["arrived"])

    def test_a_voided_challan_is_withdrawn_and_comes_back_when_restored(self):
        self.paper.is_voided = True
        self.paper.save()
        self.refresh(self.later)
        self.assertEqual({self.item(CHALLAN).status, self.item(CHALLAN_HOUSE).status}, {WITHDRAWN})
        self.paper.is_voided = False
        self.paper.save()
        self.refresh(self.later)
        self.assertEqual(self.item(CHALLAN).status, WAITING)

    def void(self, voided):
        self.paper.is_voided = voided
        self.paper.save()
        self.refresh(self.later)

    def test_a_paper_that_leaves_and_returns_unchanged_keeps_its_decisions(self):
        self.decide("verify", self.item(CHALLAN_HOUSE))
        self.decide("verify", self.item(CHALLAN))
        self.void(True)
        self.assertEqual({self.item(CHALLAN).status, self.item(CHALLAN_HOUSE).status}, {WITHDRAWN})
        self.void(False)
        self.assertEqual(self.item(CHALLAN_HOUSE).status, VERIFIED)
        self.assertEqual((self.item(CHALLAN).status, self.item(CHALLAN).step_order), (WAITING, 2))

    def test_a_paper_that_returns_changed_is_checked_again(self):
        self.decide("verify", self.item(CHALLAN_HOUSE))
        self.void(True)
        self.new_photo()
        self.void(False)
        line = self.item(CHALLAN_HOUSE)
        self.assertEqual((line.status, line.step_order), (WAITING, 1))
        self.assertTrue(line.events.last().changes)

    def test_an_agreement_whose_toilet_entry_is_voided_comes_back_as_changed(self):
        self.decide("verify", self.item(AGREEMENT))
        self.entry.is_voided = True
        self.entry.save()
        self.refresh(self.later)
        self.assertEqual(self.item(AGREEMENT).status, CHANGED)

    def test_a_household_taken_off_the_challan_is_withdrawn(self):
        self.household("hh-7", "7")
        self.replace(self.paper, facts.SERVED, "hh-7")
        self.refresh(self.later)
        self.assertEqual(self.item(CHALLAN_HOUSE, household_uuid="hh-42").status, WITHDRAWN)
        self.assertEqual(self.item(CHALLAN_HOUSE, household_uuid="hh-7").status, WAITING)

    def test_who_uploaded_does_not_change_the_fingerprint(self):
        before = self.item(CHALLAN).fingerprint
        self.paper.last_modified_by = "ravi@shelter"
        self.paper.save()
        self.refresh(self.later)
        self.assertEqual(self.item(CHALLAN).fingerprint, before)
        self.assertEqual(self.item(CHALLAN).info["modified_by"], "ravi@shelter")


class GapTests(Case):
    def setUp(self):
        super().setUp()
        self.household()

    def kinds(self, **filters):
        """Open gaps about papers; monitoring gaps have tests of their own."""
        return sorted(Gap.objects.filter(closed_on__isnull=True, **filters).exclude(kind="no_monitoring").values_list("kind", "phase"))

    def test_material_given_with_no_challan_opens_a_gap_per_phase(self):
        self.toilet(p1=DAY(2026, 12, 5), p2=DAY(2026, 12, 9))
        self.challan(phase="Phase 1")
        self.refresh()
        self.assertEqual(self.kinds(), [("no_challan", "p2")])
        self.assertEqual(Gap.objects.get(kind="no_challan").detail["given"], "2026-12-09")

    def test_the_gap_closes_when_the_challan_arrives(self):
        self.toilet(p1=DAY(2026, 12, 5), p2=DAY(2026, 12, 9))
        self.refresh()
        self.assertEqual(len(self.kinds()), 2)
        self.challan(phase="Phase 1")
        self.challan("ch-2", number="352", phase="Phase 2", day=DAY(2026, 12, 9))
        self.refresh()
        self.assertEqual(self.kinds(), [])
        self.assertEqual(set(Gap.objects.exclude(kind="no_monitoring").values_list("closed_as", flat=True)), {"corrected"})

    def test_material_given_before_the_start_day_is_not_chased(self):
        self.toilet(p1=DAY(2026, 11, 20), p2=DAY(2026, 12, 9))
        self.challan(phase="Phase 2", day=DAY(2026, 12, 9))
        self.refresh()
        self.assertEqual(self.kinds(), [])

    def test_an_accepted_gap_is_not_opened_again(self):
        self.toilet(p1=DAY(2026, 12, 5))
        self.refresh()
        decide.accept_gap(self.data, Gap.objects.get(kind="no_challan").pk, "no_challan_given", "The vendor never issued a challan")
        self.refresh()
        self.assertEqual(self.kinds(), [])
        gap = Gap.objects.get(kind="no_challan")
        self.assertEqual((gap.closed_as, gap.excepted_by, gap.exception_category), ("excepted", self.data, "no_challan_given"))

    def test_a_challan_for_a_phase_not_given_and_a_date_that_differs(self):
        self.toilet(p1=DAY(2026, 12, 20))
        self.challan("ch-a", phase="Phase 1")
        self.challan("ch-b", number="352", phase="Phase 2")
        self.refresh()
        self.assertEqual(self.kinds(), [("challan_no_delivery", "p2"), ("date_mismatch", "p1")])

    def test_no_photo_is_a_gap(self):
        self.toilet(photos=())
        self.refresh()
        self.assertEqual(self.kinds(), [("no_photo", "")])

    @override_settings(VERIFICATION_FACTSHEET_DAYS=15)
    def test_a_completed_toilet_with_no_factsheet_after_the_wait(self):
        self.toilet(completed=DAY(2026, 12, 10))
        self.refresh()
        self.assertEqual(self.kinds(), [])
        self.refresh(NOW + datetime.timedelta(days=10))
        self.assertEqual(self.kinds(), [("no_factsheet", "")])

    def test_verifying_a_line_with_a_seen_date_difference_accepts_its_gap(self):
        self.toilet(p1=DAY(2026, 12, 20))
        self.challan()
        self.refresh()
        line = self.item(CHALLAN_HOUSE)
        decide.verify(self.data, line.pk, line.fingerprint, line.step_order, seen=["S13"])
        self.assertEqual(Gap.objects.get(kind="date_mismatch").closed_as, "excepted")


class PaperNumberTests(SimpleTestCase):
    """One rule for "the same paper challan" on the desk, the check list and All challans."""

    def test_a_real_number_has_a_digit_other_than_zero(self):
        for number in ("351", "0351", "A-0351", "10", "७", " 1 "):
            self.assertTrue(system_checks.is_real_number(number), number)
        for number in ("", None, "0", "0000", " 00 ", "No", "NA", "-", "n/a", "०००"):
            self.assertFalse(system_checks.is_real_number(number), number)

    def test_the_paper_key_is_the_whole_number_or_none(self):
        self.assertEqual(system_checks.same_paper_key(" A 0351 "), system_checks.same_paper_key("a351"))
        self.assertNotEqual(system_checks.same_paper_key("351"), system_checks.same_paper_key("3510"))
        self.assertNotEqual(system_checks.same_paper_key("351"), system_checks.same_paper_key("1351"))
        self.assertIsNone(system_checks.same_paper_key("0000"))
        self.assertIsNone(system_checks.same_paper_key("NA"))
