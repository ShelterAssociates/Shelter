"""Whether a household can go to a donor."""

from survey.models import Record
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, FACTSHEET, MONITORING, Clearance, Gap
from verification.services import decide, readiness
from verification.tests.support import DAY, Case, monitoring_visit


class ReadinessTests(Case):
    def setUp(self):
        super().setUp()
        self.household()
        self.toilet(p1=DAY(2026, 12, 5), completed=DAY(2026, 12, 10))
        self.challan()
        self.factsheet()
        monitoring_visit(self, phases=("1st phase", "2nd phase"))
        self.refresh()

    def verify(self, item, user=None):
        decide.verify(user or self.data, item.pk, item.fingerprint, item.step_order,
                      seen=[finding["code"] for finding in item.findings])

    def verify_all(self):
        for kind in (AGREEMENT, CHALLAN_HOUSE, FACTSHEET, MONITORING, CHALLAN):
            self.verify(self.item(kind))
        self.verify(self.item(CHALLAN), self.accounts)

    def entry(self):
        return readiness.households(self.slum.id)["hh-42"]

    def states(self):
        return {line["key"]: line["state"] for line in self.entry()["lines"]}

    def test_nothing_checked_is_not_ready(self):
        self.assertFalse(self.entry()["ready"])
        self.assertEqual(self.states(), {"agreement": "waiting", "p1": "waiting", "factsheet": "waiting", "m_p1": "waiting"})

    def test_everything_verified_at_every_level_is_ready(self):
        self.verify_all()
        self.assertTrue(self.entry()["ready"])
        self.assertEqual(set(self.states().values()), {"ok"})

    def test_a_challan_still_with_accounts_holds_the_household_back(self):
        for kind in (AGREEMENT, CHALLAN_HOUSE, FACTSHEET, CHALLAN):
            self.verify(self.item(kind))
        self.assertEqual(self.states()["p1"], "waiting")
        self.assertFalse(self.entry()["ready"])

    def test_a_phase_given_with_no_challan_is_missing(self):
        self.toilet("hh-42", uuid="toilet-new", p1=DAY(2026, 12, 5), p2=DAY(2026, 12, 9), completed=DAY(2026, 12, 10))
        self.refresh()
        self.verify_all()
        self.assertEqual(self.states()["p2"], "missing")
        self.assertIn("Phase 2 challan: Material given, no challan", readiness.missing_of(self.entry()))
        self.assertNotIn("Phase 1 challan", " ".join(readiness.missing_of(self.entry())))

    def test_an_accepted_missing_challan_counts_as_an_exception(self):
        self.toilet("hh-42", uuid="toilet-new", p1=DAY(2026, 12, 5), p2=DAY(2026, 12, 9), completed=DAY(2026, 12, 10))
        self.refresh()
        self.verify_all()
        decide.accept_gap(self.data, Gap.objects.get(kind="no_challan").pk, "no_challan_given", "Vendor gave no paper")
        entry = self.entry()
        self.assertEqual(self.states()["p2"], "exception")
        self.assertTrue(entry["ready"] and entry["exception"])

    def test_no_factsheet_is_not_ready(self):
        Record.objects.filter(external_id="ff-hh-42").update(is_voided=True)
        self.refresh()
        self.assertEqual(self.states()["factsheet"], "missing")

    def test_a_challan_still_waiting_is_named_with_its_number(self):
        for kind in (AGREEMENT, CHALLAN_HOUSE, FACTSHEET, MONITORING):
            self.verify(self.item(kind))
        self.assertEqual(readiness.missing_of(self.entry()), ["Phase 1 challan: Challan 351 is waiting"])

    def test_a_factsheet_is_not_due_before_the_toilet_is_completed(self):
        self.household("hh-7", "7")
        self.toilet("hh-7", p1=DAY(2026, 12, 5))
        self.refresh()
        lines = {line["key"]: line["state"] for line in readiness.households(self.slum.id)["hh-7"]["lines"]}
        self.assertEqual(lines["factsheet"], "not_due")
        self.assertFalse(readiness.households(self.slum.id)["hh-7"]["ready"])

    def test_a_rejected_item_is_named(self):
        self.verify_all()
        decide.reopen(self.data, self.item(AGREEMENT).pk, "Looking at this again")
        agreement = self.item(AGREEMENT)
        decide.reject(self.data, agreement.pk, agreement.fingerprint, agreement.step_order, comment="Back side is missing")
        self.assertEqual(readiness.missing_of(self.entry()), ["Agreement: rejected"])


class CheckTests(ReadinessTests):
    def test_a_household_outside_the_rule_is_none(self):
        self.toilet_row("90", agreement_date=DAY(2026, 6, 1))
        self.assertIsNone(readiness.check(self.slum, ["90"])["90"]["ready"])

    def test_a_house_number_is_matched_without_its_leading_zeros(self):
        self.verify_all()
        self.assertTrue(readiness.check(self.slum, ["0042"])["0042"]["ready"])

    def test_a_late_agreement_with_nothing_checked_is_not_ready(self):
        self.toilet_row("77", agreement_date=DAY(2026, 12, 3))
        checked = readiness.check(self.slum, ["77"])["77"]
        self.assertEqual((checked["ready"], checked["missing"]), (False, ["Nothing of this household has been checked yet"]))

    def test_a_city_switched_off_has_no_rule(self):
        self.city.verification_setting.is_on = False
        self.city.verification_setting.save()
        self.assertIsNone(readiness.check(self.slum, ["42"])["42"]["ready"])

    def test_clearance_keeps_what_the_allocation_rested_on(self):
        project = self.project()
        self.verify_all()
        readiness.clear(self.slum, readiness.check(self.slum, ["42"]), project.pk, self.data, "block")
        line = Clearance.objects.get()
        self.assertEqual((line.household_number, line.ready, line.rule, line.missing), ("42", True, "block", []))
        self.assertEqual({row["key"] for row in line.basis}, {"agreement", "p1", "factsheet", "m_p1"})
        self.assertTrue(all(row["fingerprint"] for row in line.basis))
