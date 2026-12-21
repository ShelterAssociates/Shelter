"""Verify, reject, exception, reopen: who may, in what order, and what is refused."""

from django.contrib.auth.models import Group

from verification.models import (
    AGREEMENT, CHALLAN, CHALLAN_HOUSE, REJECTED, VERIFIED, WAITING, AppendOnlyError, Event, Gap, Step,
)
from verification.services import decide, steps
from verification.tests.support import DAY, Case, monitoring_visit


class DecideCase(Case):
    def setUp(self):
        super().setUp()
        self.household()
        self.toilet(p1=DAY(2026, 12, 5))
        self.challan()
        monitoring_visit(self)
        self.refresh()

    def do(self, action, item, user=None, **extra):
        return getattr(decide, action)(user or self.data, item.pk, item.fingerprint, item.step_order, **extra)

    def refused(self, status, action, item, user=None, **extra):
        with self.assertRaises(decide.Refused) as caught:
            self.do(action, item, user, **extra)
        self.assertEqual(caught.exception.status, status, str(caught.exception))
        return str(caught.exception)


class LevelTests(DecideCase):
    def test_a_challan_passes_data_then_accounts(self):
        event = self.do("verify", self.item(CHALLAN))
        challan = self.item(CHALLAN)
        self.assertEqual((challan.status, challan.step_order), (WAITING, 2))
        self.assertEqual((event.step_name, event.points["CH1"], event.user), ("Data team", True, self.data))
        self.do("verify", challan, self.accounts)
        challan = self.item(CHALLAN)
        self.assertEqual(challan.status, VERIFIED)
        self.assertIsNotNone(challan.decided_on)

    def test_an_agreement_has_one_level(self):
        self.do("verify", self.item(AGREEMENT))
        self.assertEqual(self.item(AGREEMENT).status, VERIFIED)

    def test_accounts_cannot_decide_the_data_level(self):
        self.assertIn("Data team", self.refused(403, "verify", self.item(CHALLAN), self.accounts))

    def test_data_cannot_decide_the_accounts_level(self):
        self.do("verify", self.item(CHALLAN))
        self.refused(403, "verify", self.item(CHALLAN))

    def test_one_person_cannot_pass_two_levels_even_in_both_groups(self):
        self.data.groups.add(Group.objects.get(name="Account"))
        self.do("verify", self.item(CHALLAN))
        self.assertIn("second person", self.refused(403, "verify", self.item(CHALLAN)))

    def test_a_user_of_another_city_is_refused(self):
        outsider = self.user("pune", "Data", "Pune")
        self.assertIn("outside your cities", self.refused(403, "verify", self.item(CHALLAN), outsider))

    def test_a_city_with_its_own_levels_uses_only_those(self):
        Step.objects.create(kind=CHALLAN, city=self.city, order=1, name="Thane data", group=Group.objects.get(name="Data"))
        self.do("verify", self.item(CHALLAN))
        self.assertEqual(self.item(CHALLAN).status, VERIFIED)

    def test_a_level_switched_off_is_skipped(self):
        Step.objects.filter(kind=CHALLAN, order=2).update(is_active=False)
        self.do("verify", self.item(CHALLAN))
        self.assertEqual(self.item(CHALLAN).status, VERIFIED)

    def test_a_superuser_in_no_group_holds_no_level(self):
        boss = self.user("boss", superuser=True)
        self.assertEqual(steps.my_steps(boss), set())
        self.assertIn("waiting for", self.refused(403, "verify", self.item(CHALLAN), boss))

    def test_one_person_in_both_groups_may_not_do_two_levels_of_one_paper(self):
        both = self.user("both", "Data", "Account", "Thane")
        self.do("verify", self.item(CHALLAN), both)
        self.assertIn("second person", self.refused(403, "verify", self.item(CHALLAN), both))
        self.do("verify", self.item(CHALLAN), self.accounts)
        decide.reopen(both, self.item(CHALLAN).pk, "Checking the amounts again")
        self.assertEqual(self.item(CHALLAN).status, WAITING)

    def test_the_levels_a_user_holds(self):
        self.assertEqual(len(steps.my_steps(self.data)), 5, "challan, household line, agreement, factsheet, monitoring")
        self.assertEqual(len(steps.my_steps(self.accounts)), 1)


class StaleTests(DecideCase):
    def test_an_old_fingerprint_is_refused(self):
        challan = self.item(CHALLAN)
        with self.assertRaises(decide.Refused) as caught:
            decide.verify(self.data, challan.pk, "old", challan.step_order)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.item(CHALLAN).events.count(), 1)

    def test_a_level_someone_else_decided_is_refused(self):
        challan = self.item(CHALLAN)
        self.do("verify", challan)
        with self.assertRaises(decide.Refused) as caught:
            decide.verify(self.user("data2", "Data", "Thane"), challan.pk, challan.fingerprint, 1)
        self.assertEqual(caught.exception.status, 409)

    def test_a_decided_item_cannot_be_decided_again(self):
        agreement = self.item(AGREEMENT)
        self.do("verify", agreement)
        self.refused(409, "verify", agreement)


class VerifyTests(DecideCase):
    def test_what_the_system_found_must_be_ticked_as_seen(self):
        self.challan("ch-2", number="008,003")
        self.refresh()
        challan = self.item(CHALLAN, "ch-2")
        self.assertIn("more than one challan number", self.refused(400, "verify", challan))
        event = self.do("verify", challan, seen=["S2"])
        self.assertEqual(event.seen, ["S2"])

    def test_a_stopped_item_cannot_be_verified(self):
        self.challan("ch-2", number="352", photos=())
        self.refresh()
        self.assertIn("Verify with exception", self.refused(400, "verify", self.item(CHALLAN, "ch-2"), seen=["S1"]))

    def test_the_event_keeps_what_was_on_screen(self):
        challan = self.item(CHALLAN)
        event = self.do("verify", challan, comment="  Clear photo  ")
        self.assertEqual((event.fingerprint, event.facts["number"], event.comment), (challan.fingerprint, "351", "Clear photo"))


class RejectTests(DecideCase):
    def test_a_rejection_names_the_points_and_needs_a_comment(self):
        challan = self.item(CHALLAN)
        self.refused(400, "reject", challan, comment="short")
        event = self.do("reject", challan, points=["CH2", "CH3", "NOPE"], comment="Number and date do not match the paper")
        self.assertEqual(event.points, {"CH2": False, "CH3": False})
        challan = self.item(CHALLAN)
        self.assertEqual(challan.status, REJECTED)
        self.assertIsNotNone(challan.rejected_on)

    def test_a_ticked_reason_needs_no_note(self):
        event = self.do("reject", self.item(CHALLAN), points=["CH2"])
        self.assertEqual((event.points, event.comment), ({"CH2": False}, ""))

    def test_a_rejection_with_no_point_is_filed_under_other(self):
        event = self.do("reject", self.item(CHALLAN), comment="Something else is wrong here")
        self.assertEqual(event.points, {"OTHER": False})

    def test_the_second_level_can_reject(self):
        self.do("verify", self.item(CHALLAN))
        self.do("reject", self.item(CHALLAN), self.accounts, comment="Amount does not match the bill")
        self.assertEqual(self.item(CHALLAN).status, REJECTED)


class ExceptionTests(DecideCase):
    def setUp(self):
        super().setUp()
        self.challan("ch-2", number="352", photos=())
        self.refresh()
        self.blank = self.item(CHALLAN, "ch-2")

    def test_it_needs_a_category_and_a_reason(self):
        self.refused(400, "verify_with_exception", self.blank, category="", reason="The paper was lost in the rain")
        self.refused(400, "verify_with_exception", self.blank, category="paper_lost", reason="lost")

    def test_it_passes_a_stopped_item_to_the_next_level_and_is_marked(self):
        event = self.do("verify_with_exception", self.blank, category="paper_lost", reason="The paper was lost in the rain")
        blank = self.item(CHALLAN, "ch-2")
        self.assertEqual((blank.status, blank.step_order, blank.exception), (WAITING, 2, True))
        self.assertEqual((event.kind, event.category, event.comment), ("verified_exception", "paper_lost", "The paper was lost in the rain"))

    def test_the_next_level_can_agree_with_the_exception_and_the_mark_stays(self):
        self.do("verify_with_exception", self.blank, category="paper_lost", reason="The paper was lost in the rain")
        self.refused(400, "verify", self.item(CHALLAN, "ch-2"), self.accounts)
        self.do("verify", self.item(CHALLAN, "ch-2"), self.accounts, seen=["S1"])
        blank = self.item(CHALLAN, "ch-2")
        self.assertEqual((blank.status, blank.exception), (VERIFIED, True))

    def test_a_reopened_exception_is_stopped_again_at_the_first_level(self):
        self.do("verify_with_exception", self.blank, category="paper_lost", reason="The paper was lost in the rain")
        decide.reopen(self.data, self.blank.pk, "The paper was found again")
        self.refused(400, "verify", self.item(CHALLAN, "ch-2"), seen=["S1"])

    def test_it_closes_the_no_photo_gap(self):
        self.assertTrue(Gap.objects.filter(kind="no_photo", closed_on__isnull=True).exists())
        self.do("verify_with_exception", self.blank, category="paper_lost", reason="The paper was lost in the rain")
        self.assertEqual(Gap.objects.get(kind="no_photo").closed_as, "excepted")

    def test_a_level_can_switch_it_off(self):
        Step.objects.filter(kind=CHALLAN, order=1).update(allow_exception=False)
        self.refused(403, "verify_with_exception", self.blank, category="paper_lost", reason="The paper was lost in the rain")

    def test_a_normal_verification_at_the_first_level_drops_the_mark(self):
        agreement = self.item(AGREEMENT)
        self.do("verify_with_exception", agreement, category="other", reason="Signature page is with the ULB")
        decide.reopen(self.data, agreement.pk, "Checking this one again")
        self.do("verify", self.item(AGREEMENT))
        self.assertFalse(self.item(AGREEMENT).exception)


class ReopenAndNoteTests(DecideCase):
    def test_a_verified_item_can_be_reopened_with_a_reason(self):
        agreement = self.item(AGREEMENT)
        self.do("verify", agreement)
        with self.assertRaises(decide.Refused):
            decide.reopen(self.data, agreement.pk, "oops")
        decide.reopen(self.data, agreement.pk, "Verified the wrong household")
        agreement = self.item(AGREEMENT)
        self.assertEqual((agreement.status, agreement.step_order, agreement.decided_on), (WAITING, 1, None))
        self.assertEqual(agreement.events.last().kind, "reopened")

    def test_someone_with_no_level_cannot_reopen(self):
        reader = self.user("reader", "Thane")
        agreement = self.item(AGREEMENT)
        self.do("verify", agreement)
        with self.assertRaises(decide.Refused) as caught:
            decide.reopen(reader, agreement.pk, "Verified the wrong household")
        self.assertEqual(caught.exception.status, 403)

    def test_anyone_who_can_read_the_slum_can_write_a_note(self):
        reader = self.user("reader", "Thane")
        event = decide.note(reader, self.item(CHALLAN_HOUSE).pk, " Asked the team leader ")
        self.assertEqual((event.kind, event.comment, event.user), ("note", "Asked the team leader", reader))
        self.assertEqual(self.item(CHALLAN_HOUSE).status, WAITING)

    def test_history_is_never_changed_or_deleted(self):
        event = self.do("verify", self.item(AGREEMENT))
        event.comment = "changed"
        with self.assertRaises(AppendOnlyError):
            event.save()
        with self.assertRaises(AppendOnlyError):
            event.delete()
        self.assertEqual(Event.objects.get(pk=event.pk).comment, "")
