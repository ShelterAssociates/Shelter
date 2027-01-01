from django.test import override_settings

from mastersheet.models import ToiletConstruction
from monitoring.models import Entry
from monitoring.tests.support import DAY, MonitoringCase, at, monitoring_visit
from verification.models import CitySetting


class RuleTests(MonitoringCase):
    def test_a_phase_given_with_no_visit_is_listed(self):
        self.toilet(p1=DAY(2026, 12, 8))
        self.refresh()
        self.build()
        entry = self.entry()
        self.assertEqual((entry.state, entry.cycle_start, entry.house_number, entry.is_current),
                         ("missing", DAY(2026, 12, 6), "42", True))
        self.assertTrue(entry.remaining)

    def test_a_visit_ticking_the_phase_covers_it_and_one_visit_can_cover_two(self):
        self.toilet(p1=DAY(2026, 12, 8), p2=DAY(2026, 12, 9))
        monitoring_visit(self, day=DAY(2026, 12, 12), phases=("1st phase", "2nd phase"))
        self.refresh()
        self.build()
        self.assertEqual({e.state for e in Entry.objects.all()}, {"waiting"})
        self.assertFalse(any(e.remaining for e in Entry.objects.all()))

    def test_a_visit_before_the_material_does_not_cover(self):
        self.toilet(p1=DAY(2026, 12, 8))
        monitoring_visit(self, day=DAY(2026, 12, 7), phases=("1st phase",))
        self.refresh()
        self.build()
        self.assertEqual(self.entry().state, "missing")

    def test_a_visit_on_the_day_given_covers(self):
        self.toilet(p1=DAY(2026, 12, 8))
        monitoring_visit(self, day=DAY(2026, 12, 8), phases=("1st phase",))
        self.refresh()
        self.build()
        self.assertEqual(self.entry().state, "waiting")

    def test_a_cancelled_agreement_is_dropped(self):
        self.toilet(p1=DAY(2026, 12, 8), cancelled=DAY(2026, 12, 10))
        self.refresh()
        self.build()
        self.assertFalse(Entry.objects.exists())

    def test_the_septic_tank_is_not_listed(self):
        self.toilet(p1=DAY(2026, 12, 8), st=DAY(2026, 12, 8))
        self.refresh()
        self.build()
        self.assertEqual(list(Entry.objects.values_list("phase", flat=True)), ["p1"])

    def test_days_before_the_floor_are_not_listed(self):
        self.toilet(p1=DAY(2026, 11, 20), p2=DAY(2026, 12, 9))
        self.refresh()
        self.build()
        self.assertEqual(list(Entry.objects.values_list("phase", flat=True)), ["p2"])

    def test_material_given_before_1_dec_2026_is_not_listed(self):
        # owner, 28-12-2026: only material delivered on or after 1 Dec 2026 is monitored (page, mail and card)
        self.toilet(p1=DAY(2026, 11, 30), p2=DAY(2026, 12, 1))
        self.refresh()
        self.build()
        self.assertEqual(list(Entry.objects.values_list("phase", flat=True)), ["p2"])

    def test_a_phase_cleared_in_avni_leaves_the_list_and_the_row_is_kept(self):
        record = self.toilet(p1=DAY(2026, 12, 8))
        self.refresh()
        self.build()
        self.replace(record, "Phase 1 delivery date (latest)", "")
        self.refresh()
        self.build()
        self.assertFalse(self.entry().is_current)

    def test_challan_state_follows_the_desk(self):
        self.toilet(p1=DAY(2026, 12, 8), p2=DAY(2026, 12, 9))
        self.challan("ch-1", "351", DAY(2026, 12, 8), "Phase 1")
        self.refresh()
        self.build()
        self.assertEqual(self.entry("p1").challan_state, "not_checked")
        self.assertEqual(self.entry("p2").challan_state, "no_challan")


class LegacyTests(MonitoringCase):
    def test_a_city_without_verification_is_read_from_the_toilet_rows(self):
        CitySetting.objects.all().delete()
        ToiletConstruction.objects.create(slum=self.slum, household_number="42", phase_one_material_date=DAY(2026, 12, 8),
                                          phase_two_material_date=DAY(2026, 12, 9))
        monitoring_visit(self, day=DAY(2026, 12, 12), phases=("1st phase",))
        self.build()
        entries = self.entries()
        self.assertEqual(entries[("hh-42", "p1")].state, "ok")
        self.assertEqual(entries[("hh-42", "p2")].state, "missing")
        self.assertEqual(entries[("hh-42", "p2")].challan_state, "n/a")

    def test_a_written_off_house_is_left_out_old_or_new(self):
        CitySetting.objects.all().delete()
        row = ToiletConstruction.objects.create(slum=self.slum, household_number="42", phase_one_material_date=DAY(2026, 12, 8))
        ToiletConstruction.objects.create(slum=self.slum, household_number="43", status="7", phase_one_material_date=DAY(2026, 12, 8))
        self.build()
        self.assertEqual(set(self.entries(is_current=True)), {("hh-42", "p1")})
        ToiletConstruction.objects.filter(pk=row.pk).update(status="7", written_off_uuid="trk-42")
        self.build()
        self.assertEqual(self.entries(is_current=True), {})

    @override_settings(MONITORING_LIST_FROM="2026-11-21")
    def test_days_before_verification_started_are_read_the_old_way_in_a_city_that_has_it(self):
        self.toilet(p2=DAY(2026, 12, 3))
        ToiletConstruction.objects.create(slum=self.slum, household_number="42", phase_one_material_date=DAY(2026, 11, 27))
        self.refresh()
        self.build()
        entries = self.entries()
        self.assertEqual(entries[("hh-42", "p1")].cycle_start, DAY(2026, 11, 21))
        self.assertEqual(entries[("hh-42", "p1")].challan_state, "n/a")
        self.assertEqual(entries[("hh-42", "p2")].cycle_start, DAY(2026, 11, 21))
        self.assertEqual(entries[("hh-42", "p2")].challan_state, "no_challan")


class FilingRuleTests(MonitoringCase):
    def late_house(self, filed):
        self.another_house()
        self.refresh()
        self.build()
        record = self.toilet(p1=DAY(2026, 12, 4))
        self.touch(record, modified=filed)
        self.refresh()
        self.build(filed)
        return self.entry()

    def test_the_first_build_marks_every_entry_baseline_with_its_own_cycle(self):
        self.toilet(p1=DAY(2026, 12, 4))
        self.refresh()
        self.build()
        entry = self.entry()
        self.assertTrue(entry.baseline)
        self.assertEqual(entry.cycle_start, DAY(2026, 11, 21))

    def test_given_4_dec_filed_5_dec_counts_in_the_cycle_of_the_date(self):
        entry = self.late_house(at(2026, 12, 5, 11))
        self.assertEqual(entry.cycle_start, DAY(2026, 11, 21))
        self.assertFalse(entry.baseline)

    def test_given_4_dec_filed_7_dec_counts_in_the_cycle_of_the_date(self):
        self.assertEqual(self.late_house(at(2026, 12, 7, 11)).cycle_start, DAY(2026, 11, 21))

    def test_given_4_dec_filed_8_dec_counts_in_the_cycle_of_the_filing_day(self):
        self.assertEqual(self.late_house(at(2026, 12, 8, 11)).cycle_start, DAY(2026, 12, 6))


class ChangeTests(MonitoringCase):
    def test_a_changed_date_is_marked_and_the_house_moves_cycle(self):
        record = self.toilet(p1=DAY(2026, 12, 8))
        self.refresh()
        self.build()
        self.assertFalse(self.entry().changed)
        self.replace(record, "Phase 1 delivery date (latest)", "2026-12-23", DAY(2026, 12, 23))
        self.refresh()
        self.build(at(2026, 12, 24, 9))
        entry = self.entry()
        self.assertEqual((entry.changed, entry.previous_given, entry.given, entry.changes), (True, DAY(2026, 12, 8), DAY(2026, 12, 23), 1))
        self.assertEqual(entry.first_given, DAY(2026, 12, 8))
        self.assertEqual(entry.cycle_start, DAY(2026, 12, 21))

    def test_putting_the_old_date_back_clears_the_mark(self):
        record = self.toilet(p1=DAY(2026, 12, 8))
        self.refresh()
        self.build()
        self.replace(record, "Phase 1 delivery date (latest)", "2026-12-10", DAY(2026, 12, 10))
        self.refresh()
        self.build()
        self.replace(record, "Phase 1 delivery date (latest)", "2026-12-08", DAY(2026, 12, 8))
        self.refresh()
        self.build()
        self.assertFalse(self.entry().changed)
        self.assertEqual(self.entry().changes, 2)

    def test_building_twice_changes_nothing(self):
        self.toilet(p1=DAY(2026, 12, 8))
        self.refresh()
        self.build()
        self.build()
        self.assertEqual(Entry.objects.count(), 1)
        self.assertFalse(self.entry().changed)


class BackendTests(MonitoringCase):
    def test_someone_else_saving_after_the_first_mail_day_is_a_hint(self):
        record = self.toilet(p1=DAY(2026, 12, 8))
        self.touch(record, by="asha@shelter", modified_by="admin@shelter", modified=at(2026, 12, 23, 10))
        self.refresh()
        self.build()
        self.assertTrue(self.entry().backend)

    def test_the_filler_saving_again_or_an_early_edit_is_not(self):
        record = self.toilet(p1=DAY(2026, 12, 8))
        self.touch(record, by="asha@shelter", modified_by="asha@shelter", modified=at(2026, 12, 30, 10))
        self.refresh()
        self.build()
        self.assertFalse(self.entry().backend)
        self.touch(record, by="asha@shelter", modified_by="admin@shelter", modified=at(2026, 12, 22, 10))
        self.build()
        self.assertFalse(self.entry().backend)


class FailureTests(MonitoringCase):
    def test_one_slum_failing_does_not_stop_the_others(self):
        from unittest import mock
        from avni.tests.support import make_slum
        other = make_slum(self.city, "Second", "S2")
        self.toilet(p1=DAY(2026, 12, 8))
        self.refresh()
        from monitoring.services import build, rule
        real = rule.wanted

        def flaky(slum, setting, floor):
            if slum.pk == other.pk:
                raise RuntimeError("boom")
            return real(slum, setting, floor)

        with mock.patch.object(rule, "wanted", flaky), mock.patch.object(build, "slums_to_build", lambda city, floor: [other, self.slum]):
            totals = build.refresh_city(self.city)
        self.assertEqual(totals["failed"], 1)
        self.assertEqual(Entry.objects.count(), 1)
