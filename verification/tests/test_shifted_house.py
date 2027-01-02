"""A challan whose house was changed because the material was shifted: what the data team sees."""

from verification.models import CHALLAN, CHALLAN_HOUSE, VERIFIED, WAITING, WITHDRAWN, Gap, Item
from verification.services import facts
from verification.tests.support import DAY, NOW, Case


class ShiftedHouseTests(Case):
    def setUp(self):
        super().setUp()
        for uuid, number in (("hh-43", "43"), ("hh-161", "161")):
            self.household(uuid, number)
        self.giver = self.toilet("hh-43", p1=DAY(2026, 12, 5))
        self.toilet("hh-161", p1=DAY(2026, 12, 5))
        self.record_of_challan = self.challan(houses=("hh-43",))

    def shift(self):
        self.answer(self.giver, facts.SHIFTED, "Yes, Within the Slum")
        self.answer(self.giver, facts.SHIFTED_TO["p1"], "hh-161")
        self.replace(self.record_of_challan, facts.SERVED, "hh-161")
        self.answer(self.record_of_challan, facts.CHALLAN_COMMENT, "House 43 changed to 161: Phase 1 material shifted on 12-12-2026")

    def test_new_material_after_the_shift_needs_its_own_challan(self):
        self.shift()
        self.answer(self.giver, facts.SHIFTED_ON, "", DAY(2026, 12, 12))
        missing = Gap.objects.filter(kind="no_challan", household_uuid="hh-43")
        self.refresh()
        self.assertFalse(missing.exists())
        self.replace(self.giver, facts.PHASE_DATES["p1"], "", DAY(2026, 12, 15))
        self.refresh()
        self.assertTrue(missing.exists())

    def test_the_challan_stays_as_checked_and_only_the_new_house_waits(self):
        self.refresh()
        Item.objects.update(status=VERIFIED, decided_on=NOW)
        before = self.item(CHALLAN)
        self.assertEqual(before.status, VERIFIED)
        self.shift()
        self.refresh()
        after = self.item(CHALLAN)
        self.assertEqual((after.status, after.fingerprint), (VERIFIED, before.fingerprint))
        self.assertEqual(self.item(CHALLAN_HOUSE, household_uuid="hh-43").status, WITHDRAWN)
        new = self.item(CHALLAN_HOUSE, household_uuid="hh-161")
        self.assertEqual((new.status, new.step_order), (WAITING, 1))

    def test_the_giving_house_is_not_missing_a_challan(self):
        self.shift()
        self.refresh()
        self.assertFalse(Gap.objects.filter(kind="no_challan", household_uuid="hh-43").exists())

    def test_without_the_shift_it_would_be(self):
        self.replace(self.record_of_challan, facts.SERVED, "hh-161")
        self.refresh()
        self.assertTrue(Gap.objects.filter(kind="no_challan", household_uuid="hh-43").exists())
