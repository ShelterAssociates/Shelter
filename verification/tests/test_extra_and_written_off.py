"""Extra material and write-offs as the data team sees them: no false remark on an extra challan, and the word "written off"."""

import json

from django.test import SimpleTestCase, override_settings

from mastersheet.extra_material import DELIVERIES
from verification.models import AGREEMENT, CHALLAN_HOUSE, VERIFIED, Gap, Item
from verification.services import facts, readiness
from verification.services.refresh import same_delivery
from verification.tests.support import DAY, NOW, Case


def extra(*days):
    return json.dumps({"v": 1, "list": [{"on": day, "d": day, "items": ["Bricks"], "qty": {}, "vendors": []} for day in days]})


class SameDeliveryTests(SimpleTestCase):
    def test_challans_of_different_deliveries(self):
        days = [DAY(2026, 12, 5), DAY(2026, 12, 9)]
        self.assertTrue(same_delivery(DAY(2026, 12, 5), DAY(2026, 12, 5), days[:1]))
        self.assertTrue(same_delivery(DAY(2026, 12, 5), DAY(2026, 12, 9), days[:1]), "without extra material as it always was")
        self.assertFalse(same_delivery(DAY(2026, 12, 5), DAY(2026, 12, 10), days))
        self.assertTrue(same_delivery(DAY(2026, 12, 9), DAY(2026, 12, 9), days))
        self.assertTrue(same_delivery(None, DAY(2026, 12, 9), days))
        self.assertFalse(same_delivery(DAY(2026, 12, 5), DAY(2026, 12, 5), [DAY(2026, 12, 5)] * 2), "both came on one day")


class ExtraChallanTests(Case):
    def setUp(self):
        super().setUp()
        self.household()
        self.entry = self.toilet(p1=DAY(2026, 12, 5))
        self.challan()

    def codes_of(self, uuid):
        return self.codes(self.item(CHALLAN_HOUSE, record_uuid=uuid))

    def test_an_extra_challan_is_neither_late_nor_double(self):
        self.challan("ch-2", "360", DAY(2026, 12, 15))
        self.refresh()
        self.assertTrue({"S13", "S14"} <= self.codes_of("ch-2"))
        self.assertIn("S14", self.codes_of("ch-1"))
        self.answer(self.entry, DELIVERIES["p1"], extra("2026-12-15"))
        self.refresh()
        self.assertFalse({"S13", "S14"} & (self.codes_of("ch-1") | self.codes_of("ch-2")))
        self.assertEqual(self.item(CHALLAN_HOUSE, record_uuid="ch-2").info["extra_days"], ["2026-12-15"])

    def test_a_second_challan_for_the_normal_delivery_still_is(self):
        self.answer(self.entry, DELIVERIES["p1"], extra("2026-12-15"))
        self.challan("ch-2", "360", DAY(2026, 12, 6))
        self.refresh()
        self.assertIn("S14", self.codes_of("ch-1"))
        self.assertIn("S14", self.codes_of("ch-2"))

    def test_a_checked_paper_is_not_opened_again_by_an_extra(self):
        self.refresh()
        Item.objects.update(status=VERIFIED, decided_on=NOW)
        before = self.item(CHALLAN_HOUSE)
        self.answer(self.entry, DELIVERIES["p1"], extra("2026-12-15"))
        self.refresh()
        after = self.item(CHALLAN_HOUSE)
        self.assertEqual((after.status, after.fingerprint), (VERIFIED, before.fingerprint))


class WrittenOffTests(Case):
    def setUp(self):
        super().setUp()
        self.household()
        self.entry = self.toilet(p1=DAY(2026, 12, 5), cancelled=DAY(2026, 12, 10))
        self.challan()

    def words(self):
        self.refresh()
        agreement, house = self.item(AGREEMENT), self.item(CHALLAN_HOUSE)
        said = [finding["text"] for item in (agreement, house) for finding in item.findings if finding["code"] in ("S11", "S24")]
        lines = {line["key"]: line for line in readiness.households(self.slum.id)["hh-42"]["lines"]}
        return said + [lines["agreement"]["detail"]], agreement

    def test_written_off_is_not_called_cancelled(self):
        self.answer(self.entry, facts.WRITE_OFF, "Yes")
        said, agreement = self.words()
        self.assertEqual(said, ["The house is written off; a written-off household cannot go to a donor",
                                "This household is written off", "The house is written off"])
        self.assertTrue(agreement.facts["written_off"])

    @override_settings(WRITE_OFF_FROM_AVNI=False)
    def test_with_write_offs_switched_off_the_house_is_cancelled_here_too(self):
        self.answer(self.entry, facts.WRITE_OFF, "Yes")
        said, agreement = self.words()
        self.assertTrue(all("cancelled" in text for text in said), said)
        self.assertNotIn("written_off", agreement.facts)

    def test_the_data_team_is_not_asked_for_a_visit(self):
        self.refresh()
        self.assertTrue(Gap.objects.filter(kind="no_monitoring", closed_on=None).exists())
        self.toilet_row(status="7", written_off_uuid="toilet-hh-42")
        self.refresh()
        self.assertFalse(Gap.objects.filter(kind="no_monitoring", closed_on=None).exists())

    def test_any_other_cancelled_house_is_as_before(self):
        for answers in ((), ((facts.WRITE_OFF, "No"),), ((facts.WRITE_OFF, "Yes"), (facts.SHIFTED, "Yes, Within the Slum"))):
            for question, value in answers:
                self.replace(self.entry, question, value)
            said, agreement = self.words()
            self.assertTrue(all("cancelled" in text for text in said), said)
            self.assertNotIn("written_off", agreement.facts)
