"""Cases found in review: moves, scope, waivers, fingerprints, locks, labels and the household rule."""

import datetime

from django.contrib.auth.models import Group
from django.db import IntegrityError, transaction

from master.models import Slum
from survey.models import Record
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, FACTSHEET, CHANGED, VERIFIED, WITHDRAWN, Gap, Item, Step
from verification.services import decide, gaps, readiness
from verification.tests.support import DAY, NOW, Case, make_slum, monitoring_visit


class ReviewCase(Case):
    def setUp(self):
        super().setUp()
        self.household()

    def verify(self, item, user=None, **extra):
        decide.verify(user or self.data, item.pk, item.fingerprint, item.step_order,
                      seen=[finding["code"] for finding in item.findings], **extra)


class MoveTests(ReviewCase):
    def test_a_household_moved_to_another_slum_follows_and_the_refresh_does_not_fail(self):
        self.toilet(p1=DAY(2026, 12, 5))
        self.refresh()
        self.verify(self.item(AGREEMENT))
        other = make_slum(self.city, name="Other slum", code="OS1")
        Record.objects.filter(external_id__in=("hh-42", "toilet-hh-42")).update(slum=other)
        counts = self.refresh(NOW + datetime.timedelta(days=1))
        agreement = self.item(AGREEMENT)
        self.assertEqual((agreement.slum, agreement.status), (other, VERIFIED))
        self.assertEqual(counts["moved"], 1)
        self.assertTrue(agreement.events.filter(comment__startswith="Moved in AVNI").exists())


class ScopeTests(ReviewCase):
    def test_a_phase_before_the_start_day_is_not_asked_for(self):
        self.toilet(agreement=DAY(2026, 10, 1), p1=DAY(2026, 10, 10), p2=DAY(2026, 12, 5), completed=DAY(2026, 12, 8))
        self.challan("ch-old", number="10", day=DAY(2026, 10, 10), phase="Phase 1")
        self.challan("ch-new", number="20", day=DAY(2026, 12, 5), phase="Phase 2")
        self.factsheet()
        monitoring_visit(self, day=DAY(2026, 12, 7), phases=("2nd phase",))
        self.refresh()
        self.assertFalse(Gap.objects.filter(kind="no_challan").exists(), "phase 1 has its challan, before the start day")
        for item in Item.objects.exclude(kind=CHALLAN):
            self.verify(item)
        challan = self.item(CHALLAN, "ch-new")
        self.verify(challan)
        self.verify(self.item(CHALLAN, "ch-new"), self.accounts)
        entry = readiness.households(self.slum.id)["hh-42"]
        self.assertEqual([line["key"] for line in entry["lines"]], ["agreement", "p2", "factsheet", "m_p2"])
        self.assertTrue(entry["ready"])

    def test_a_phase_given_after_the_start_day_with_no_challan_is_chased_for_an_old_agreement(self):
        self.toilet(agreement=DAY(2026, 10, 1), p1=DAY(2026, 12, 6))
        self.refresh()
        self.assertEqual(sorted(Gap.objects.values_list("kind", "phase")), [("no_challan", "p1"), ("no_monitoring", "p1")])

    def test_a_challan_in_a_neighbouring_slum_counts(self):
        self.toilet(p1=DAY(2026, 12, 5))
        other = make_slum(self.city, name="Next door", code="ND1")
        paper = self.challan("ch-next")
        Record.objects.filter(pk=paper.pk).update(slum=other)
        self.refresh()
        self.assertFalse(Gap.objects.filter(slum=self.slum, kind="no_challan").exists())

    def test_a_household_checked_once_stays_in_the_rule_when_its_papers_vanish(self):
        self.toilet(p1=DAY(2026, 12, 5))
        self.refresh()
        Record.objects.filter(external_id="toilet-hh-42").update(is_voided=True)
        Record.objects.filter(external_id="hh-42").update(is_voided=True)
        self.refresh()
        self.assertEqual(self.item(AGREEMENT).status, WITHDRAWN)
        checked = readiness.check(self.slum, ["42"])["42"]
        self.assertIs(checked["ready"], False)


class CancelledAndShiftedTests(ReviewCase):
    def test_a_cancellation_after_verification_sends_the_agreement_back_and_blocks_the_donor(self):
        entry = self.toilet(p1=DAY(2026, 12, 5))
        self.refresh()
        self.verify(self.item(AGREEMENT))
        self.answer(entry, "Date on which agreement is cancelled", "2026-12-10", DAY(2026, 12, 10))
        self.refresh(NOW + datetime.timedelta(days=1))
        agreement = self.item(AGREEMENT)
        self.assertEqual(agreement.status, CHANGED)
        self.assertTrue(any(finding["code"] == "S24" and finding["stop"] for finding in agreement.findings))
        lines = {line["key"]: line for line in readiness.households(self.slum.id)["hh-42"]["lines"]}
        self.assertEqual((lines["agreement"]["state"], lines["agreement"]["detail"]), ("missing", "The agreement is cancelled"))

    def test_a_shift_marked_later_sends_the_household_line_back(self):
        entry = self.toilet(p1=DAY(2026, 12, 5))
        self.challan()
        self.refresh()
        self.verify(self.item(CHALLAN_HOUSE))
        self.answer(entry, "Is the material is shifted ?", "Yes")
        self.refresh(NOW + datetime.timedelta(days=1))
        self.assertEqual(self.item(CHALLAN_HOUSE).status, CHANGED)


class WaiverTests(ReviewCase):
    def setUp(self):
        super().setUp()
        self.toilet(p1=DAY(2026, 12, 5))
        self.challan("ch-2", number="352", photos=(), phase="Phase 1")
        self.toilet("hh-42", uuid="toilet-new", p1=DAY(2026, 12, 5), p2=DAY(2026, 12, 9))
        self.refresh()

    def test_accounts_alone_cannot_waive_a_missing_challan(self):
        gap = Gap.objects.get(kind="no_challan")
        with self.assertRaises(decide.Refused) as caught:
            decide.accept_gap(self.accounts, gap.pk, "no_challan_given", "The vendor never gave one")
        self.assertEqual(caught.exception.status, 403)
        decide.accept_gap(self.data, gap.pk, "no_challan_given", "The vendor never gave one")

    def test_an_exception_on_a_challan_closes_only_its_own_gaps(self):
        Gap.objects.create(kind="date_mismatch", slum=self.slum, city=self.city, household_uuid="hh-42", phase="p1",
                           record_uuid="ch-2", household_number="42")
        challan = self.item(CHALLAN, "ch-2")
        decide.verify_with_exception(self.data, challan.pk, challan.fingerprint, 1, "paper_lost", "The paper was lost")
        self.assertEqual(Gap.objects.get(kind="no_photo").closed_as, "excepted")
        self.assertIsNone(Gap.objects.get(kind="date_mismatch").closed_on)


class LabelAndLevelTests(ReviewCase):
    def test_a_long_challan_number_is_cut_to_fit(self):
        self.toilet(p1=DAY(2026, 12, 5))
        self.challan(number=",".join(str(number) for number in range(100, 140)))
        self.refresh()
        self.assertLessEqual(len(self.item(CHALLAN).label), 120)

    def test_two_levels_of_one_order_for_every_city_are_refused(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Step.objects.create(kind=CHALLAN, order=1, name="Twin", group=Group.objects.get(name="Data"))

    def test_a_level_removed_in_admin_finishes_the_paper_with_a_line_of_history(self):
        self.toilet(p1=DAY(2026, 12, 5))
        self.challan()
        self.refresh()
        self.verify(self.item(CHALLAN))
        Step.objects.filter(kind=CHALLAN, order=2).delete()
        self.refresh()
        challan = self.item(CHALLAN)
        self.assertEqual(challan.status, VERIFIED)
        self.assertIn("removed", challan.events.last().comment)

    def test_reopen_clears_the_exception_mark(self):
        self.toilet(p1=DAY(2026, 12, 5))
        self.refresh()
        agreement = self.item(AGREEMENT)
        decide.verify_with_exception(self.data, agreement.pk, agreement.fingerprint, 1, "other", "Kept at the ULB office")
        decide.reopen(self.data, agreement.pk, "Paper came back from the office")
        self.assertFalse(self.item(AGREEMENT).exception)
