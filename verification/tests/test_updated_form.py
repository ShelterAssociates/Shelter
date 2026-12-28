"""The team opens an earlier Monitoring Form again and ticks a phase given later, instead of filling a new form."""

from monitoring.models import Entry
from monitoring.services import build
from survey.models import Record
from verification.models import CHANGED, MONITORING, Gap, Item
from verification.services import facts, monitoring, readiness
from verification.tests.support import DAY, NOW, Case, moment, monitoring_visit

TICKS = {"p1": "1st phase", "p2": "2nd phase", "p3": "3rd phase"}


class UpdatedFormTests(Case):
    def setUp(self):
        super().setUp()
        self.household()

    def update_form(self, visit, phase, day):
        """What AVNI sends after an edit: the same entry and visit date, one more tick, a new last-modified time."""
        self.answer(visit, facts.MONITOR_PHASES, TICKS[phase])
        Record.objects.filter(pk=visit.pk).update(last_modified_at=moment(day))

    def states(self):
        found = monitoring.by_household(self.slum.id, DAY(2026, 12, 1))["hh-42"]
        return {phase: entry["state"] for phase, entry in found.items()}

    def open_phases(self):
        return sorted(Gap.objects.filter(kind="no_monitoring", closed_on=None).values_list("phase", flat=True))

    def test_the_updated_form_covers_the_later_phase_whichever_phase_it_is(self):
        for number, phase in enumerate(("p1", "p2", "p3"), 50):
            with self.subTest(phase=phase):
                house = "hh-{}".format(number)
                self.household(house, str(number))
                other = "p2" if phase == "p1" else "p1"
                self.toilet(house, **{other: DAY(2026, 12, 3), phase: DAY(2026, 12, 9)})
                visit = monitoring_visit(self, house=house, day=DAY(2026, 12, 5), phases=(TICKS[other],))
                self.refresh()
                self.assertTrue(Gap.objects.filter(household_uuid=house, kind="no_monitoring", phase=phase, closed_on=None).exists())
                self.update_form(visit, phase, DAY(2026, 12, 10))
                self.refresh()
                self.assertFalse(Gap.objects.filter(household_uuid=house, kind="no_monitoring", closed_on=None).exists())
                entry = monitoring.by_household(self.slum.id, DAY(2026, 12, 1))[house][phase]
                self.assertEqual((entry["state"], entry["updated"]), ("waiting", "2026-12-10"))
                self.assertEqual(monitoring.detail(entry), "Visit of 05-12-2026, form updated 10-12-2026")

    def test_updated_on_the_day_the_phase_was_given_counts(self):
        self.toilet(p3=DAY(2026, 12, 9))
        visit = monitoring_visit(self, day=DAY(2026, 12, 5), phases=())
        self.update_form(visit, "p3", DAY(2026, 12, 9))
        self.refresh()
        self.assertEqual(self.open_phases(), [])

    def test_ticked_in_advance_and_never_updated_after_still_needs_a_visit(self):
        self.toilet(p3=DAY(2026, 12, 9))
        visit = monitoring_visit(self, day=DAY(2026, 12, 5), phases=())
        self.update_form(visit, "p3", DAY(2026, 12, 6))
        self.refresh()
        self.assertEqual(self.open_phases(), ["p3"])
        self.assertIn("S43", self.codes(self.item(MONITORING)))

    def test_updated_without_ticking_the_phase_still_needs_a_visit(self):
        self.toilet(p1=DAY(2026, 12, 3), p3=DAY(2026, 12, 9))
        visit = monitoring_visit(self, day=DAY(2026, 12, 5), phases=("1st phase",))
        Record.objects.filter(pk=visit.pk).update(last_modified_at=moment(DAY(2026, 12, 12)))
        self.refresh()
        self.assertEqual(self.open_phases(), ["p3"])

    def test_the_checker_is_told_and_a_verified_visit_comes_back_to_be_checked(self):
        from verification.services import decide

        self.toilet(p1=DAY(2026, 12, 3), p3=DAY(2026, 12, 9))
        visit = monitoring_visit(self, day=DAY(2026, 12, 5), phases=("1st phase",))
        self.refresh()
        item = self.item(MONITORING)
        decide.verify(self.data, item.pk, item.fingerprint, item.step_order, seen=[])
        self.assertEqual(self.states(), {"p1": "ok", "p3": "missing"})
        self.update_form(visit, "p3", DAY(2026, 12, 10))
        self.refresh()
        item = self.item(MONITORING)
        self.assertEqual(item.status, CHANGED)
        self.assertEqual(self.codes(item), {"S46"})
        self.assertIn("the door, given later (09-12-2026); the form was updated on 10-12-2026", item.findings[0]["text"])
        self.assertEqual(self.states(), {"p1": "waiting", "p3": "waiting"})

    def test_a_form_from_before_the_start_day_updated_for_a_phase_in_scope_counts(self):
        self.toilet(p1=DAY(2026, 11, 20), p3=DAY(2026, 12, 9))
        visit = monitoring_visit(self, day=DAY(2026, 11, 25), phases=("1st phase",))
        self.refresh()
        self.assertFalse(Item.objects.filter(kind=MONITORING).exists())
        self.assertEqual(self.open_phases(), ["p3"])
        self.update_form(visit, "p3", DAY(2026, 12, 10))
        self.refresh()
        self.assertEqual(self.open_phases(), [])
        self.assertEqual(self.states(), {"p3": "waiting"})

    def test_an_unchanged_visit_already_verified_is_not_sent_back_by_the_new_field(self):
        from verification.services import decide

        self.toilet(p1=DAY(2026, 12, 3))
        monitoring_visit(self, day=DAY(2026, 12, 5), phases=("1st phase",))
        self.refresh()
        item = self.item(MONITORING)
        decide.verify(self.data, item.pk, item.fingerprint, item.step_order, seen=[])
        info = dict(item.info)
        info.pop("updated")
        Item.objects.filter(pk=item.pk).update(info=info)
        self.refresh()
        self.assertEqual(self.item(MONITORING).status, "verified")

    def test_the_monitoring_page_list_and_the_donor_lines_follow(self):
        self.toilet(p1=DAY(2026, 12, 7), p3=DAY(2026, 12, 9))
        visit = monitoring_visit(self, day=DAY(2026, 12, 8), phases=("1st phase",))
        self.refresh()
        build.refresh_city(self.city, NOW)
        self.assertEqual(Entry.objects.get(phase="p3").state, "missing")
        self.update_form(visit, "p3", DAY(2026, 12, 10))
        self.refresh()
        build.refresh_city(self.city, NOW)
        entry = Entry.objects.get(phase="p3")
        self.assertEqual((entry.state, entry.visit_day), ("waiting", DAY(2026, 12, 10)))
        self.assertEqual(Entry.objects.get(phase="p1").visit_day, DAY(2026, 12, 8))
        lines = {line["key"]: line["state"] for line in readiness.households(self.slum.id)["hh-42"]["lines"]}
        self.assertEqual(lines["m_p3"], "waiting")

    def test_the_mastersheet_reads_it_the_same_way(self):
        from mastersheet.sheet import monitoring as sheet

        visit = monitoring_visit(self, day=DAY(2026, 12, 5), phases=("1st phase",))
        def status():
            return sheet.phase_status("p3", DAY(2026, 12, 9), False, sheet.visits_by_house(self.slum.id)["42"])
        self.assertEqual(status(), (sheet.DUE, None))
        self.update_form(visit, "p3", DAY(2026, 12, 10))
        self.assertEqual(status(), (sheet.DONE, DAY(2026, 12, 10)))
