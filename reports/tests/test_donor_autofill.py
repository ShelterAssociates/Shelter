"""The donor card's numbers counted from the synced records, and the data team's check of them."""

import csv
import io
import json
from datetime import date

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from graphs.models import HouseholdData
from invoices.models import AvniSponsorName
from mastersheet.sheet import mhm
from notification.models import JobRun
from reports.models import (
    BeneficiaryIndicator, Deliverable, DonorCardEvent, MonthlyFigure, SponsorProjectDeliverable,
    SponsorProjectReportDetails, WorkProgressParameter,
)
from reports.services import autofill, donor_figures
from reports.services.autofill import ATTENDANCE, ATTENDANCE_DAY, MOBILIZATION, MOBILIZATION_DAY
from reports.services.donor_card import (
    NotReady, StaleDraft, card_data, carry_forward, finish, finish_warnings, month_state, ready_check, save_draft,
    seen_mark,
)
from reports.services.donor_setup import project_overview
from reports.services.monthly_report_service import (
    initialize_beneficiary_values, initialize_deliverables, initialize_monthly_work_progress,
)
from sponsor.models import Sponsor, SponsorProject, SponsorProjectDetails
from verification.tests.support import DAY, NOW, Case, make_slum, moment

NOV, DEC = date(2026, 11, 1), date(2026, 12, 1)
TODAY = date(2026, 12, 22)


class AutofillCase(Case):
    """One donor project, Oct to Dec 2026, in one slum with synced records."""

    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_superuser("shelter", "s@example.org", "x")
        self.checker = User.objects.create_user("datateam", password="x", is_staff=True)
        self.checker.groups.add(Group.objects.get_or_create(name="Data")[0])
        self.sponsor = Sponsor.objects.create(organization_name="HDFCLife", address="Pune", user=self.admin)
        self.sponsor_project = SponsorProject.objects.create(
            name="HDFC 2026", project_type="1", funds_sponsored=1, status="2", created_by=self.admin, sponsor=self.sponsor)
        self.details = SponsorProjectDetails.objects.create(
            sponsor=self.sponsor, sponsor_project=self.sponsor_project, slum=self.slum, household_code=[])
        AvniSponsorName.objects.create(avni_name="HDFCLife", sponsor=self.sponsor, confirmed_by=self.admin, confirmed_on=NOW)
        self.deliverable = Deliverable.objects.create(name="One Home One Toilet", rule="completed")
        self.parameters = {rule: WorkProgressParameter.objects.create(name=rule, rule=rule) for rule in (
            "agreements", "material", "completed", "building", "factsheets", "activities", "attended")}
        self.typed_only = WorkProgressParameter.objects.create(name="Typed by hand")
        self.people = {rule: BeneficiaryIndicator.objects.create(name=rule, rule=rule) for rule in ("individuals", "over_60")}
        self.project = self.make_project(self.sponsor_project, self.slum)
        self.month = self.project.monthly_reports.get(month=NOV)

    def make_project(self, sponsor_project, *slums, start=date(2026, 10, 1), end=DEC):
        project = SponsorProjectReportDetails.objects.create(sponsor_project=sponsor_project, start_month=start, end_month=end)
        SponsorProjectDeliverable.objects.create(project_report=project, deliverable=self.deliverable, target_value=100)
        project.project_locations.add(*slums)
        return project

    def house(self, number, donor=None, listed=False, p1=None, factsheet=None, people=None, **dates):
        uuid = "hh-%s" % number
        row = self.household(uuid, number)
        form = self.toilet(uuid, agreement=dates.pop("agreement", None), **dict(dates, **({"p1": p1} if p1 else {})))
        if donor:
            self.answer(form, "Select Sponsor Details", donor)
        if listed:
            self.details.household_code = self.details.household_code + [number]
            self.details.save()
        if factsheet:
            sheet = self.factsheet(uuid, number=number)
            sheet.household_number, sheet.record_datetime = number, moment(factsheet)
            sheet.save()
            HouseholdData.objects.filter(household_number=number).update(ff_data=people or {})
        return row

    def cells(self, month=None, project=None):
        """{rule: number} the records give for the month's work rows."""
        month = month or self.month
        lines = autofill.month_lines(month, autofill.ProjectRecords(project or month.project_report))
        return {found["rule"]: found["records"]["cells"].get(key, "by hand") for line, found in lines.items()
                if line.startswith("work") for key in list(found["records"]["cells"]) + list(found["records"]["by_hand"])}

    def line(self, rule):
        return "work:%d" % self.parameters[rule].id

    def value(self, rule, month=None):
        return (month or self.month).work_progress.get(parameter=self.parameters[rule]).value

    def key(self, rule, month=None):
        return "work:%d" % (month or self.month).work_progress.get(parameter=self.parameters[rule]).id

    def fill(self, today=TODAY):
        filled = autofill.fill_project(SponsorProjectReportDetails.objects.get(pk=self.project.pk), today)
        self.month.refresh_from_db()
        return filled


@override_settings(DONOR_CARD_AUTOFILL=True)
class CountingTests(AutofillCase):
    def rows(self):
        for month in self.project.monthly_reports.all():
            initialize_monthly_work_progress(month)

    def setUp(self):
        super().setUp()
        self.rows()

    def test_every_figure_is_a_total_up_to_the_end_of_the_month(self):
        self.house("1", listed=True, agreement=DAY(2026, 10, 2), p1=DAY(2026, 10, 9), completed=DAY(2026, 10, 30),
                   factsheet=DAY(2026, 11, 3))
        self.house("2", listed=True, agreement=DAY(2026, 11, 2), p1=DAY(2026, 11, 30), completed=DAY(2026, 12, 1))
        self.house("3", listed=True, agreement=DAY(2026, 12, 1))

        got = self.cells()
        self.assertEqual({rule: got[rule] for rule in ("agreements", "material", "completed", "building", "factsheets")},
                         {"agreements": 2, "material": 2, "completed": 1, "building": 1, "factsheets": 1})
        later = self.cells(self.project.monthly_reports.get(month=DEC))
        self.assertEqual((later["agreements"], later["completed"], later["building"]), (3, 2, 0))

    def test_a_late_entry_is_counted_in_the_month_it_belongs_to(self):
        self.house("1", listed=True, agreement=DAY(2026, 10, 2), completed=DAY(2026, 10, 30))
        october = self.project.monthly_reports.get(month=date(2026, 10, 1))

        self.assertEqual((self.cells(october)["completed"], self.cells()["completed"]), (1, 1))

    def test_a_cancelled_agreement_leaves_from_the_month_it_was_cancelled(self):
        self.house("1", listed=True, agreement=DAY(2026, 10, 2), cancelled=DAY(2026, 11, 20))
        october = self.project.monthly_reports.get(month=date(2026, 10, 1))

        self.assertEqual((self.cells(october)["agreements"], self.cells()["agreements"]), (1, 0))

    def test_the_first_challan_decides_when_material_was_given(self):
        self.house("1", listed=True, agreement=DAY(2026, 10, 2), p1=DAY(2026, 12, 8))
        self.challan("ch-1", "351", DAY(2026, 11, 5), "Phase 1", ("hh-1",))

        self.assertEqual(self.cells()["material"], 1)

    def test_a_house_belongs_by_the_list_then_by_the_donor_picked_in_avni(self):
        self.house("1", listed=True, agreement=DAY(2026, 11, 2))
        self.house("2", donor="HDFCLife", agreement=DAY(2026, 11, 2))
        self.house("3", donor="HDFCLife", agreement=DAY(2025, 11, 2))
        self.house("4", agreement=DAY(2026, 11, 2))
        self.house("5", donor="Somebody else", agreement=DAY(2026, 11, 2))

        self.assertEqual(self.cells()["agreements"], 2)
        lines = autofill.month_lines(self.month, autofill.ProjectRecords(self.project))
        self.assertIn("2 houses with work in the project's period not counted: no donor is known.",
                      sum(lines[self.line("agreements")]["records"]["gaps"].values(), []))

    def test_a_house_on_two_lists_is_counted_for_neither(self):
        other = SponsorProject.objects.create(name="Other", project_type="1", funds_sponsored=1, status="2",
                                              created_by=self.admin, sponsor=self.sponsor)
        SponsorProjectDetails.objects.create(sponsor=self.sponsor, sponsor_project=other, slum=self.slum, household_code=["1"])
        self.house("1", listed=True, agreement=DAY(2026, 11, 2))

        self.assertEqual(self.cells()["agreements"], 0)

    def test_people_come_from_the_factsheets_of_completed_homes(self):
        both = {"group_im2th52/Total_family_members": "5", "group_im2th52Number_of_members_over_60_years_of_age": "1"}
        self.house("1", listed=True, completed=DAY(2026, 11, 3), factsheet=DAY(2026, 11, 4), people=both)
        self.house("2", listed=True, completed=DAY(2026, 11, 3))
        self.house("3", listed=True, p1=DAY(2026, 11, 3), factsheet=DAY(2026, 11, 4), people=both)
        initialize_beneficiary_values(self.month)

        lines = autofill.month_lines(self.month, autofill.ProjectRecords(self.project))
        found = {rule: lines["beneficiary:%d" % row.id]["records"] for rule, row in self.people.items()}

        self.assertEqual({rule: list(records["cells"].values()) for rule, records in found.items()},
                         {"individuals": [5], "over_60": [1]})
        self.assertEqual(sum(found["individuals"]["gaps"].values(), []),
                         ["1 completed home has no family factsheet, so the people there are not counted."])

    def test_a_completed_toilet_without_a_date_is_said_not_counted(self):
        self.house("1", listed=True, agreement=DAY(2026, 11, 2))
        row = self.toilet_row("1")
        type(row).objects.filter(pk=row.pk).update(status="6", completion_date=None)  # past the signal that sets it

        lines = autofill.month_lines(self.month, autofill.ProjectRecords(self.project))[self.line("completed")]

        self.assertEqual(list(lines["records"]["cells"].values()), [0])
        self.assertIn("1 toilet marked completed with no completion date, so not counted here.",
                      sum(lines["records"]["gaps"].values(), []))

    def activity(self, uuid, day):
        entry = self.record("subject", uuid, subject_type=MOBILIZATION, when=moment(day))
        self.answer(entry, MOBILIZATION_DAY, day.isoformat(), day)
        return entry

    def attendance(self, uuid, day, **present):
        entry = self.record("encounter", uuid, subject="hh-1", encounter_type=ATTENDANCE, when=moment(day))
        self.answer(entry, ATTENDANCE_DAY, day.isoformat(), day)
        for who, count in present.items():
            self.answer(entry, "Number of %s present" % who, str(count))

    def test_activities_count_from_the_projects_first_month(self):
        self.household("hh-1", "1")
        for uuid, day in (("a", DAY(2026, 9, 30)), ("b", DAY(2026, 10, 1)), ("c", DAY(2026, 11, 30)), ("d", DAY(2026, 12, 1))):
            self.activity(uuid, day)
        self.attendance("x", DAY(2026, 9, 1), Men=50)
        self.attendance("y", DAY(2026, 11, 1), Men=3, Women=4, Girls=1)

        got = self.cells()

        self.assertEqual((got["activities"], got["attended"]), (2, 8))

    def test_a_slum_with_two_donors_leaves_its_activities_to_a_person(self):
        self.household("hh-1", "1")
        self.activity("b", DAY(2026, 11, 1))
        rival = Sponsor.objects.create(organization_name="Bank", address="Pune", user=self.admin)
        other = SponsorProject.objects.create(name="Bank 2026", project_type="1", funds_sponsored=1, status="2",
                                              created_by=self.admin, sponsor=rival)
        self.make_project(other, self.slum)

        lines = autofill.month_lines(self.month, autofill.ProjectRecords(self.project))
        records = lines[self.line("activities")]["records"]

        self.assertEqual((records["cells"], list(records["by_hand"].values())), ({}, [autofill.SHARED]))
        self.assertNotEqual(lines[self.line("agreements")]["records"]["cells"], {})

    def test_a_slum_with_no_records_is_not_a_silent_zero(self):
        empty = make_slum(self.city, "New slum", "NS1")
        self.project.project_locations.add(empty)
        self.house("1", listed=True, agreement=DAY(2026, 11, 2))

        records = autofill.month_lines(self.month, autofill.ProjectRecords(self.project))[self.line("agreements")]["records"]

        self.assertEqual((list(records["cells"].values()), list(records["by_hand"].values())), ([1], [autofill.NO_RECORDS]))


@override_settings(DONOR_CARD_AUTOFILL=True)
class FillingTests(AutofillCase):
    def setUp(self):
        super().setUp()
        self.house("1", listed=True, agreement=DAY(2026, 10, 2), p1=DAY(2026, 10, 9), completed=DAY(2026, 11, 5))
        self.house("2", listed=True, agreement=DAY(2026, 11, 2))

    def test_the_last_month_is_filled_and_waits_for_a_check(self):
        filled = self.fill()

        self.assertEqual(list(filled), ["Oct 2026", "Nov 2026"])  # nobody had worked on October either
        self.assertEqual((self.value("agreements"), self.value("completed")), (2, 1))
        self.assertEqual(self.month.deliverable_achievements.get().value, 1)
        self.assertEqual(month_state(self.month)[1], "Ready to check")
        tiles = {tile["month"]: tile["label"] for tile in project_overview(self.project)["months"]}
        self.assertEqual(tiles, {"Oct 2026": "Ready to check", "Nov 2026": "Ready to check", "Dec 2026": "Not started"})
        event = DonorCardEvent.objects.get(field=self.key("agreements"), kind="number")
        self.assertEqual((event.source, event.who, event.before, event.after), ("records", "Nightly job", "0", "2"))

    def test_filling_again_changes_nothing(self):
        self.fill()
        before = (seen_mark(self.month), DonorCardEvent.objects.count())

        self.assertEqual(self.fill(), {"Oct 2026": 0, "Nov 2026": 0})
        self.assertEqual((seen_mark(self.month), DonorCardEvent.objects.count()), before)

    def test_new_records_move_a_number_nobody_typed(self):
        self.fill()
        self.house("3", listed=True, agreement=DAY(2026, 11, 28))

        self.fill()

        self.assertEqual(self.value("agreements"), 3)

    def test_a_typed_number_is_never_replaced(self):
        self.fill()
        save_draft(self.month, {"values": {self.key("agreements"): "44"}}, seen_mark(self.month), self.checker)
        self.house("3", listed=True, agreement=DAY(2026, 11, 28))

        self.fill()

        self.assertEqual(self.value("agreements"), 44)
        row = next(row for row in donor_figures.check_rows(self.month, card_data(self.month)) if row["line"] == self.line("agreements"))
        self.assertEqual((row["card"], row["records"], row["before"], row["added"]), (44, 3, 1, 2))

    def test_a_number_typed_before_the_history_began_is_never_replaced(self):
        initialize_monthly_work_progress(self.month)
        self.month.work_progress.filter(parameter=self.parameters["agreements"]).update(value=7)

        self.fill()

        self.assertEqual((self.value("agreements"), self.value("completed")), (7, 1))

    def test_a_zero_typed_on_purpose_is_kept(self):
        self.fill()
        save_draft(self.month, {"values": {self.key("agreements"): "0"}}, seen_mark(self.month), self.checker)

        self.fill()

        self.assertEqual(self.value("agreements"), 0)

    def test_an_editor_left_open_overnight_must_reload(self):
        self.fill()
        old = seen_mark(self.month)
        self.house("3", listed=True, agreement=DAY(2026, 11, 28))
        self.fill()

        self.assertNotEqual(seen_mark(self.month), old)

    def test_opening_the_month_brings_forward_only_lines_without_a_rule(self):
        october = self.project.monthly_reports.get(month=date(2026, 10, 1))
        initialize_monthly_work_progress(october)
        october.work_progress.update(value=9)
        MonthlyFigure.objects.all().delete()
        self.details.household_code = []
        self.details.save()

        self.fill()
        self.assertEqual(carry_forward(self.month, self.checker), "")

        self.assertEqual(self.month.work_progress.get(parameter=self.typed_only).value, 9)
        self.assertEqual(self.value("agreements"), 0)

    @override_settings(DONOR_CARD_AUTOFILL=False)
    def test_nothing_happens_while_it_is_switched_off(self):
        self.assertEqual(self.fill(), {})
        self.assertEqual((MonthlyFigure.objects.count(), DonorCardEvent.objects.count()), (0, 0))
        self.assertEqual(month_state(self.month)[1], "Not started")

    def test_the_job_fills_every_project_that_is_due(self):
        self.project.monthly_reports.filter(month=NOV).update(month=autofill.last_ended_month(timezone.localdate()))
        call_command("run_job", "donor_cards", "--trigger", "cron", stdout=io.StringIO())

        self.assertEqual(JobRun.objects.get(job_key="donor_cards").status, "success")
        self.assertTrue(MonthlyFigure.objects.exists())

    @override_settings(DONOR_CARD_AUTOFILL=False)
    def test_the_job_is_harmless_while_switched_off(self):
        call_command("run_job", "donor_cards", "--trigger", "cron", stdout=io.StringIO())

        self.assertEqual(JobRun.objects.get(job_key="donor_cards").status, "success")
        self.assertEqual(MonthlyFigure.objects.count(), 0)


@override_settings(DONOR_CARD_AUTOFILL=True)
class CheckTests(AutofillCase):
    def setUp(self):
        super().setUp()
        self.house("1", listed=True, agreement=DAY(2026, 10, 2), completed=DAY(2026, 11, 5))
        self.fill()
        self.url = "/reports/donor-report/%d/" % self.month.id
        self.client.force_login(self.checker)

    def post(self, body):
        self.month.refresh_from_db()
        body = dict({"seen": seen_mark(self.month)}, **body)
        response = self.client.post(self.url + "check/", json.dumps(body), content_type="application/json")
        self.month.refresh_from_db()
        return response

    def tick_all(self):
        for line, name in donor_figures.shown_lines(card_data(self.month)):
            if MonthlyFigure.objects.filter(monthly_report=self.month, line=line).exists():
                donor_figures.tick(self.month, line, name, self.checker)

    def test_the_editor_shows_the_lines_to_check(self):
        page = self.client.get(self.url)

        self.assertContains(page, "Check the numbers")
        self.assertContains(page, 'data-line="%s"' % self.line("agreements"))
        self.assertContains(page, "Records: 1 till last month, +0 this month.")

    def test_a_month_is_finished_only_when_every_line_is_ticked(self):
        left = [line["message"] for line in ready_check(self.month) if line["open"] == "check"]
        self.assertIn("agreements is not checked yet.", left)

        self.tick_all()

        self.assertEqual([line for line in ready_check(self.month) if line["open"] == "check"], [])
        with self.assertRaises(NotReady) as refused:
            finish(self.month, self.checker, "", 100)
        self.assertNotIn("check", [line["open"] for line in refused.exception.problems])

    def test_ticking_a_line(self):
        response = self.post({"line": self.line("agreements"), "do": "tick"})

        figure = MonthlyFigure.objects.get(monthly_report=self.month, line=self.line("agreements"))
        self.assertEqual((response.status_code, figure.is_checked, figure.checked_by), (200, True, self.checker))
        self.assertEqual(DonorCardEvent.objects.filter(kind="tick").get().after, "Checked: 1")

    def test_only_the_data_team_ticks(self):
        self.client.force_login(User.objects.create_user("clerk", password="x", is_staff=True))

        self.assertEqual(self.post({"line": self.line("agreements"), "do": "tick"}).status_code, 403)
        self.assertContains(self.client.get(self.url), "Only the data team can check them.")

    def test_a_different_number_needs_a_reason(self):
        save_draft(self.month, {"values": {self.key("agreements"): "5"}}, seen_mark(self.month), self.checker)

        refused = self.post({"line": self.line("agreements"), "do": "tick"})
        self.assertEqual((refused.status_code, refused.json()["message"]), (400, donor_figures.REASON_NEEDED))

        self.assertEqual(self.post({"line": self.line("agreements"), "do": "tick", "reason": "4 not synced yet"}).status_code, 200)
        self.assertEqual(DonorCardEvent.objects.filter(kind="tick").get().reason, "4 not synced yet")

    def test_the_records_number_can_be_put_back(self):
        save_draft(self.month, {"values": {self.key("agreements"): "5"}}, seen_mark(self.month), self.checker)

        self.assertEqual(self.post({"line": self.line("agreements"), "do": "use"}).status_code, 200)

        self.assertEqual(self.value("agreements"), 1)
        self.house("2", listed=True, agreement=DAY(2026, 11, 28))
        self.fill()
        self.assertEqual(self.value("agreements"), 2)

    def test_changing_a_ticked_number_takes_its_tick_off(self):
        self.tick_all()
        save_draft(self.month, {"values": {self.key("agreements"): "5"}}, seen_mark(self.month), self.checker)

        unticked = MonthlyFigure.objects.filter(monthly_report=self.month, is_checked=False)
        self.assertEqual([figure.line for figure in unticked], [self.line("agreements")])

    def test_records_that_change_after_the_tick_take_it_off(self):
        self.tick_all()
        self.house("2", listed=True, agreement=DAY(2026, 11, 28))

        self.fill()

        unticked = MonthlyFigure.objects.filter(monthly_report=self.month, is_checked=False)
        self.assertEqual([figure.line for figure in unticked], [self.line("agreements")])
        self.assertEqual(self.value("agreements"), 2)

    def test_a_finished_month_is_left_alone_and_says_how_many_numbers_moved(self):
        self.tick_all()
        self.month.versions.create(number=1, snapshot={}, created_by=self.admin)
        type(self.month).objects.filter(pk=self.month.pk).update(status="completed")
        self.house("2", listed=True, agreement=DAY(2026, 11, 28))

        self.fill()

        self.assertEqual((self.value("agreements"), self.month.status), (1, "completed"))
        self.assertEqual(month_state(self.month)[1], "Completed v1 · 1 number changed since")
        labels = [tile["label"] for tile in project_overview(self.project)["months"]]
        self.assertIn("Completed v1 · 1 number changed since", labels)

    def test_a_next_version_needs_a_new_tick_where_the_records_moved(self):
        self.tick_all()
        self.month.versions.create(number=1, snapshot={}, created_by=self.admin)
        type(self.month).objects.filter(pk=self.month.pk).update(status="completed")
        self.house("2", listed=True, agreement=DAY(2026, 11, 28))
        self.fill()
        left = [item["line"] for item in ready_check(self.month) if item["open"] == "check"]
        self.assertEqual(left, [self.line("agreements")])

        save_draft(self.month, {"remarks": "Changed."}, seen_mark(self.month), self.checker)

        self.assertFalse(self.month.figures.get(line=self.line("agreements")).is_checked)
        self.assertEqual(self.month.figures.filter(is_checked=False).count(), 1)

    def test_a_number_saved_while_it_is_ticked_is_never_ticked_unseen(self):
        mark = seen_mark(self.month)
        save_draft(self.month, {"values": {self.key("agreements"): "500"}}, mark, self.checker)

        with self.assertRaises(StaleDraft):
            donor_figures.tick(self.month, self.line("agreements"), "agreements", self.checker, "", mark)

    def test_the_tile_counts_only_lines_the_card_shows(self):
        chosen = [self.parameters["agreements"].id]
        SponsorProjectReportDetails.objects.filter(pk=self.project.pk).update(
            card_settings={"parameters": chosen, "indicators": []})
        self.project.project_deliverables.all().delete()
        self.month = type(self.month).objects.get(pk=self.month.pk)
        self.assertEqual(month_state(self.month)[1], "Ready to check")

        donor_figures.tick(self.month, self.line("agreements"), "agreements", self.checker)

        project = SponsorProjectReportDetails.objects.get(pk=self.project.pk)
        tiles = {tile["month"]: tile["label"] for tile in project_overview(project)["months"]}
        self.assertEqual((month_state(self.month)[1], tiles["Nov 2026"]), ("Draft", "Draft"))

    def test_a_number_brought_forward_says_when_its_month_changed(self):
        october = self.project.monthly_reports.get(month=date(2026, 10, 1))
        typed_only = WorkProgressParameter.objects.create(name="Typed only")
        chosen = list(WorkProgressParameter.objects.values_list("id", flat=True))
        SponsorProjectReportDetails.objects.filter(pk=self.project.pk).update(card_settings={"parameters": chosen})
        for month in (october, self.month):
            initialize_monthly_work_progress(month)
        old, new = (month.work_progress.get(parameter=typed_only) for month in (october, self.month))
        save_draft(october, {"values": {"work:%d" % old.id: "50"}}, seen_mark(october), self.checker)
        self.month = type(self.month).objects.get(pk=self.month.pk)
        self.assertEqual(carry_forward(self.month), "Oct 2026")
        self.assertEqual(donor_figures.moved_since_brought(self.month), {})

        save_draft(october, {"values": {"work:%d" % old.id: "60"}}, seen_mark(october), self.checker)

        self.assertEqual(donor_figures.gap_words(self.month)["work:%d" % new.id],
                         "Brought forward from an earlier month. Oct 2026 says 60 now.")
        self.assertIn("Oct 2026 says 60 now", " ".join(item["message"] for item in finish_warnings(self.month)))

    def test_a_tick_from_an_old_page_is_refused(self):
        self.assertEqual(self.post({"line": self.line("agreements"), "do": "tick", "seen": "old"}).status_code, 409)
        self.assertEqual(self.post({"line": "work:999999", "do": "tick"}).status_code, 400)
        self.assertEqual(self.post({"line": ["x"], "do": "tick"}).status_code, 400)

    def test_what_is_stored_holds_counts_only(self):
        stored = json.dumps([figure.records for figure in MonthlyFigure.objects.all()])

        self.assertNotIn("Sunita", stored)
        self.assertNotIn("hh-1", stored)

    @override_settings(DONOR_CARD_AUTOFILL=False)
    def test_switching_it_off_again_brings_back_the_old_way(self):
        self.assertNotContains(self.client.get(self.url), "Check the numbers")
        self.assertEqual([line for line in ready_check(self.month) if line["open"] == "check"], [])
        self.assertEqual(self.post({"line": self.line("agreements"), "do": "tick"}).status_code, 400)


class CommandTests(AutofillCase):
    def test_compare_reads_and_writes_nothing(self):
        self.house("1", listed=True, agreement=DAY(2026, 10, 2))
        self.house("2", listed=True, agreement=DAY(2026, 11, 2))
        initialize_monthly_work_progress(self.month)
        self.month.work_progress.filter(parameter=self.parameters["agreements"]).update(value=1)
        out, notes = io.StringIO(), io.StringIO()

        call_command("donor_card_compare", stdout=out, stderr=notes)

        rows = {row["Line"]: row for row in csv.DictReader(io.StringIO(out.getvalue()))}
        self.assertEqual((rows["agreements"]["Typed"], rows["agreements"]["Records, total so far"],
                          rows["agreements"]["Typed matches"]), ("1", "2", "this month only"))
        self.assertIn("no rule for Typed by hand", notes.getvalue())
        self.assertEqual((MonthlyFigure.objects.count(), DonorCardEvent.objects.count()), (0, 0))
        self.assertEqual(self.value("agreements"), 1)

    def test_rules_are_suggested_for_the_standard_names_only(self):
        Deliverable.objects.all().update(rule="")
        out = io.StringIO()
        call_command("donor_card_rules", stdout=out)
        self.assertIn("One Home One Toilet: no rule, suggested: completed", out.getvalue())
        self.assertIn("Typed by hand: no rule, stays typed", out.getvalue())
        self.assertEqual(Deliverable.objects.get().rule, "")

        call_command("donor_card_rules", "--set", stdout=io.StringIO())
        self.assertEqual(Deliverable.objects.get().rule, "completed")


class CupTests(AutofillCase):
    def test_cups_count_from_the_projects_first_month(self):
        cups = Deliverable.objects.create(name="Menstrual Hygiene Management", rule="cups")
        SponsorProjectDeliverable.objects.create(project_report=self.project, deliverable=cups, target_value=10)
        self.household("hh-1", "1")
        for uuid, day in (("m1", DAY(2026, 9, 1)), ("m2", DAY(2026, 10, 5)), ("m3", DAY(2026, 12, 5))):
            entry = self.record("enrolment", "enr-" + uuid, subject=uuid, subject_type=mhm.MEMBER, number="1")
            entry.program = mhm.PROGRAM
            entry.save()
            self.answer(entry, mhm.CUP_GIVEN, day.isoformat(), day)
        initialize_deliverables(self.month)

        lines = autofill.month_lines(self.month, autofill.ProjectRecords(self.project))

        self.assertEqual(list(lines["deliverable:%d" % cups.id]["records"]["cells"].values()), [1])
