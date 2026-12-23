"""What a card holds: limits that keep its design whole, numbers that are missing, and equal space between its boxes."""

import json
import re

from datetime import timedelta

from django.test import override_settings

from reports.models import DonorCardEvent, MonthlyFigure, WorkProgressParameter
from reports.services import donor_card, donor_figures
from reports.services.donor_card import (
    NUMBER_LIMIT, card_data, card_html, clean_layout, copy_into_draft, even_rows, finish_problems, finish_warnings,
    previous_values, project_settings, save_draft, save_project_settings, seen_mark, whole_number,
)
from reports.services.monthly_report_service import initialize_beneficiary_values, initialize_monthly_work_progress
from reports.tests.support import add_photo_row
from reports.tests.test_donor_card_versions import VersionTestCase
from survey.tests.support import make_slum


class LimitTests(VersionTestCase):
    def save(self, body):
        self.month.refresh_from_db()
        return save_draft(self.month, body, seen_mark(self.month), self.user)

    def test_numbers(self):
        for typed, number in ((" 12 ", 12), ("12,345", 12345), ("1,23,456", 123456), ("999999", 999999), ("007", 7),
                              ("0", 0), (0, 0)):
            self.assertEqual(whole_number(typed), number, typed)
        for typed in ("1000000", 1000000, "-1", -1, "1.5", 1.5, "", " ", "1,2", "12,34567", "1e3", "٣", "९", None, True,
                      "9" * 400):
            self.assertIsNone(whole_number(typed), typed)

    def test_too_large_is_refused_with_its_name_and_never_cut(self):
        self.set_value("5")
        row = self.month.deliverable_achievements.get()
        problems = self.save({"values": {"deliverable:%d" % row.id: "1000000"}})

        self.assertEqual(list(problems.values()), ["One Home One Toilet: whole numbers only, from 0 to 999,999."])
        row.refresh_from_db()
        self.assertEqual(row.value, 5)

    def test_remarks_have_a_length_and_a_number_of_lines(self):
        self.assertEqual(self.save({"remarks": "x" * 1000}), {})
        self.assertEqual(self.save({"remarks": "\n".join("line" for _ in range(12))}), {})
        self.assertEqual(self.save({"remarks": "\n".join("line" for _ in range(13))}),
                         {"remarks": "Remarks: at most 12 lines. This has 13."})

    def test_a_card_saved_over_a_limit_still_opens_and_saves(self):
        row = self.month.deliverable_achievements.get()
        type(row).objects.filter(pk=row.pk).update(value=7654321)
        photo = add_photo_row(self.month, "c" * 90)
        type(self.month).objects.filter(pk=self.month.pk).update(remarks="r" * 1500)
        project = self.month.project_report
        project.card_settings = {"names": {"deliverable:%d" % row.deliverable_id: "n" * 80}}
        project.save()

        self.client.force_login(self.user)
        page = self.client.get("/reports/donor-report/%d/" % self.month.id)
        self.assertContains(page, "7654321")
        self.assertEqual(self.save({"values": {"deliverable:%d" % row.id: "7654321"}, "remarks": "r" * 1500,
                                    "captions": {str(photo.id): "c" * 90}}), {})
        self.assertEqual(save_project_settings(project, {"names": {"deliverable:%d" % row.deliverable_id: "n" * 80}}), {})
        self.assertEqual(project_settings(project)["names"]["deliverable:%d" % row.deliverable_id], "n" * 80)

    def test_the_admin_keeps_the_limits_too(self):
        self.client.force_login(self.user)
        row = self.month.deliverable_achievements.get()
        url = "/accounts/reports/sponsorprojectmonthlydeliverableachievement/%d/change/" % row.id
        body = {"monthly_report": self.month.id, "deliverable": row.deliverable_id}

        refused = self.client.post(url, dict(body, value=NUMBER_LIMIT + 1))
        self.assertContains(refused, "This number: whole numbers only, from 0 to 999,999.")
        self.assertEqual(self.client.post(url, dict(body, value=NUMBER_LIMIT)).status_code, 302)

        type(row).objects.filter(pk=row.pk).update(value=7654321)
        self.assertEqual(self.client.post(url, dict(body, value=7654321)).status_code, 302)

    def test_line_ends_and_empty_lines_round_the_remarks_do_not_count(self):
        self.assertEqual(self.save({"remarks": "\r\n\r\n" + "\r\n".join(["x" * 82] * 12) + "\n" * 60}), {})
        self.month.refresh_from_db()
        self.assertEqual(self.month.remarks, "\n".join(["x" * 82] * 12))

        mark = seen_mark(self.month)
        self.assertEqual(self.save({"remarks": self.month.remarks.replace("\n", "\r\n")}), {})
        self.assertEqual(seen_mark(self.month), mark)

    def test_saving_a_finished_month_unchanged_on_the_admin_screen_leaves_it_finished(self):
        self.make_ready()
        self.save({"remarks": "One line\nand another"})
        self.finish()
        self.client.force_login(self.user)
        url = "/accounts/reports/sponsorprojectmonthlyreportdetails/%d/change/" % self.month.id
        form = self.client.get(url).context["adminform"].form
        body = {name: "" if value is None else value for name, value in form.initial.items() if name in form.fields}
        body["remarks"] = body["remarks"].replace("\n", "\r\n")
        for formset in self.client.get(url).context["inline_admin_formsets"]:
            formset = formset.formset
            body.update({"%s-%s" % (formset.prefix, name): value for name, value in formset.management_form.initial.items()})
            for row in formset.forms:
                body.update({row.add_prefix(name): row[name].value() for name in row.fields
                             if row[name].value() is not None and name != "image"})

        answer = self.client.post(url, body)
        self.assertEqual(answer.status_code, 302, answer.context and answer.context["errors"])
        self.month.refresh_from_db()
        self.assertEqual(self.month.status, "completed")

    def test_a_version_over_todays_limits_is_copied_whole(self):
        self.make_ready()
        row = self.month.deliverable_achievements.get()
        type(row).objects.filter(pk=row.pk).update(value=7654321)
        type(self.month).objects.filter(pk=self.month.pk).update(remarks="\n".join("line" for _ in range(15)))
        version = self.finish()
        self.save({"values": {"deliverable:%d" % row.id: "5"}, "remarks": "short"})
        self.month.refresh_from_db()
        version.refresh_from_db()

        self.assertEqual(copy_into_draft(version, self.user), {})

        row.refresh_from_db()
        self.month.refresh_from_db()
        self.assertEqual((row.value, len(self.month.remarks.split("\n"))), (7654321, 15))

    def test_blocks_stay_on_the_page(self):
        far = {"dx": 40, "dy": 40}
        self.assertEqual(clean_layout({"remarks": far, "photo:2": far, "footer": far, "title": far}), {
            "remarks": {"dx": 20, "dy": 40}, "photo:2": {"dx": 16, "dy": 40}, "footer": {"dx": 20, "dy": 8}, "title": far})

    def test_more_than_the_card_has_room_for_is_said_before_finishing(self):
        self.make_ready()
        project = self.month.project_report
        master = self.month.deliverable_achievements.get().deliverable
        type(master).objects.filter(pk=master.pk).update(name="n" * 81)
        ids = [WorkProgressParameter.objects.create(name="Row %d" % n).id for n in range(13)]
        self.assertEqual(save_project_settings(project, {"parameters": ids}), {})  # two slums: each is a line

        city = project.project_locations.first().electoral_ward.administrative_ward.city
        project.project_locations.add(*[make_slum(city, "Slum %d" % n, "L%d" % n) for n in range(2)])
        self.assertIn("parameters", save_project_settings(project, {"parameters": ids[::-1]}))
        project.refresh_from_db()
        initialize_monthly_work_progress(self.month)
        self.month.refresh_from_db()

        said = [item["message"] for item in finish_problems(self.month)]
        self.assertEqual(len([line for line in said if "shorter name" in line]), 1, said)
        self.assertEqual(len([line for line in said if "at most 12 work progress rows" in line]), 1, said)

    def test_a_name_in_the_lists_keeps_the_cards_limit_unless_it_is_old(self):
        self.client.force_login(self.user)
        row = self.month.deliverable_achievements.get().deliverable
        url = "/accounts/reports/deliverable/%d/change/" % row.id

        self.assertContains(self.client.post(url, {"name": "n" * 41, "is_active": "on"}), "Name: at most 40 characters. This has 41.")
        type(row).objects.filter(pk=row.pk).update(name="n" * 60)
        self.assertEqual(self.client.post(url, {"name": "n" * 60, "abbrevation": "N", "is_active": "on"}).status_code, 302)

    def test_a_card_longer_than_a_page_makes_no_draft_pdf(self):
        self.client.force_login(self.user)
        answer = self.client.post("/reports/donor-report/%d/check-pdf/" % self.month.id, json.dumps({"page": None}),
                                  content_type="application/json")

        self.assertEqual(answer.status_code, 400)
        self.assertIn("longer than one page", answer.json()["message"])


@override_settings(DONOR_CARD_AUTOFILL=True)
class MissingTests(VersionTestCase):
    def setUp(self):
        super().setUp()
        self.make_ready()
        initialize_monthly_work_progress(self.month)
        initialize_beneficiary_values(self.month)
        self.row = self.month.work_progress.order_by("id").first()
        self.key, self.line = "work:%d" % self.row.id, "work:%d" % self.row.parameter_id
        others = {"work:%d" % row.id: row.value for row in self.month.work_progress.filter(parameter=self.row.parameter)
                  if row.id != self.row.id}
        self.figure = MonthlyFigure.objects.create(
            monthly_report=self.month, line=self.line, rule="agreements",
            records={"cells": others, "before": 0, "notes": [], "gaps": {}, "by_hand": {self.key: "Nobody knows."}})

    def cell(self):
        rows = card_data(self.month)["work"]["rows"]
        return [cell for row in rows for cell in row["cells"] if cell["id"] == self.row.id][0]

    def save(self, value):
        self.month.refresh_from_db()
        return save_draft(self.month, {"values": {self.key: value}}, seen_mark(self.month), self.user)

    def test_a_missing_number_is_a_dash_and_never_a_zero(self):
        self.assertTrue(self.cell()["missing"])
        html = card_html(card_data(self.month), for_pdf=True)
        self.assertIn('data-field="%s">–<' % self.key, html)
        self.assertNotIn("Nobody knows", html)

        self.client.force_login(self.user)
        page = self.client.get("/reports/donor-report/%d/" % self.month.id).content.decode()
        self.assertRegex(page, r'data-field="%s" value="" placeholder="missing"' % self.key)
        self.assertIn("Nobody knows.", page)
        self.assertIn("1 missing", page)

    def test_a_zero_typed_by_a_person_is_an_answer(self):
        self.assertEqual(self.save("0"), {})

        self.assertNotIn("missing", self.cell())
        event = DonorCardEvent.objects.get(field=self.key)
        self.assertEqual((event.before, event.after, event.who), ("Missing", "0", "shelter"))
        self.assertEqual(finish_warnings(self.month), [])

    def test_missing_numbers_warn_and_do_not_stop(self):
        name = self.row.parameter.name
        donor_figures.tick(self.month, self.line, name, self.user)

        self.assertEqual([item["message"] for item in finish_warnings(self.month)],
                         ["%s: number missing in 1 slum. The card shows – for it." % name])
        self.assertEqual(finish_problems(self.month), [])
        version = self.finish()
        self.assertIn("–", card_html(donor_card.version_card(version), for_pdf=True))
        self.assertIn("number missing in 1 slum", DonorCardEvent.objects.get(kind="finish").after)

    def test_a_line_with_no_number_at_all_has_nothing_to_tick(self):
        by_hand = {"work:%d" % row.id: "Nobody knows." for row in self.month.work_progress.filter(parameter=self.row.parameter)}
        MonthlyFigure.objects.filter(pk=self.figure.pk).update(records=dict(self.figure.records, cells={}, by_hand=by_hand))

        self.assertEqual(finish_problems(self.month), [])
        with self.assertRaises(donor_figures.NotChecked):
            donor_figures.tick(self.month, self.line, "x", self.user)

    def test_a_partly_filled_number_is_marked_with_its_reason(self):
        key = list(self.figure.records["cells"])[0]
        MonthlyFigure.objects.filter(pk=self.figure.pk).update(records=dict(
            self.figure.records, by_hand={}, gaps={key: ["2 houses not counted: no donor is known."]},
            cells=dict(self.figure.records["cells"], **{self.key: self.row.value})))

        self.assertEqual(donor_figures.gap_words(self.month),
                         {key: "Only partly filled. 2 houses not counted: no donor is known."})
        self.assertEqual(len(finish_warnings(self.month)), 1)
        self.assertNotIn("missing", self.cell())

    def test_switching_auto_fill_off_turns_no_gap_into_a_zero(self):
        with override_settings(DONOR_CARD_AUTOFILL=False):
            self.assertTrue(self.cell()["missing"])
            self.assertIn("number missing in 1 slum", finish_warnings(self.month)[0]["message"])
            MonthlyFigure.objects.all().delete()
            self.assertNotIn("missing", self.cell())
            self.assertEqual((finish_warnings(self.month), donor_figures.gap_words(self.month)), ([], {}))

    def test_a_box_can_be_emptied_again_where_the_records_have_nothing(self):
        self.assertEqual(self.save("5"), {})
        self.assertEqual(self.save(""), {})

        self.assertTrue(self.cell()["missing"])
        self.assertEqual([(event.before, event.after) for event in DonorCardEvent.objects.filter(field=self.key)],
                         [("5", "Missing"), ("Missing", "5")])
        other = list(self.figure.records["cells"])[0]
        self.month.refresh_from_db()
        self.assertIn(other, save_draft(self.month, {"values": {other: ""}}, seen_mark(self.month), self.user))

    def test_copying_a_version_keeps_the_dash(self):
        donor_figures.tick(self.month, self.line, "x", self.user)
        version = self.finish()
        self.save("5")
        self.month.refresh_from_db()

        self.assertEqual(copy_into_draft(version, self.user), {})

        self.assertTrue(self.cell()["missing"])

    def test_a_number_the_records_have_since_the_month_was_finished_is_no_zero(self):
        donor_figures.tick(self.month, self.line, "x", self.user)
        self.finish()
        records = dict(self.figure.records, by_hand={}, cells=dict(self.figure.records["cells"], **{self.key: 3}))
        MonthlyFigure.objects.filter(pk=self.figure.pk).update(records=records)

        self.assertTrue(self.cell()["missing"])
        self.assertEqual(donor_figures.gap_words(self.month)[self.key], "The records have a number now: 3.")

    def test_a_line_or_slum_nobody_has_read_the_records_for_is_missing(self):
        MonthlyFigure.objects.filter(pk=self.figure.pk).update(records=dict(self.figure.records, by_hand={}))
        type(self.row.parameter).objects.filter(pk=self.row.parameter_id).update(rule="agreements")

        self.assertEqual(donor_figures.gap_words(self.month), {self.key: donor_figures.NOT_READ})
        self.assertTrue(self.cell()["missing"])

    def test_a_month_typed_before_auto_fill_has_no_gaps(self):
        MonthlyFigure.objects.all().delete()
        type(self.row.parameter).objects.update(rule="agreements")
        self.month.work_progress.exclude(pk=self.row.pk).update(value=4)

        self.assertEqual(donor_figures.missing_boxes(self.month), set())

    def test_next_month_has_no_hint_of_a_missing_number(self):
        nov = self.month.project_report.monthly_reports.create(month=self.month.month.replace(day=1) + timedelta(days=31))
        initialize_monthly_work_progress(nov)
        same = nov.work_progress.get(location=self.row.location, parameter=self.row.parameter)

        self.assertNotIn("work:%d" % same.id, previous_values(nov))

    def test_a_slum_taken_off_the_project_counts_nowhere(self):
        self.month.project_report.project_locations.remove(self.row.location)

        self.assertNotIn(self.key, donor_figures.fields_of(self.month).get(self.line, {}))
        self.assertEqual(donor_figures.missing_boxes(self.month), set())


class SpacingTests(VersionTestCase):
    def test_every_row_has_equal_space_at_both_edges_and_between_its_boxes(self):
        for widths, counts in ((donor_card.PEOPLE_WIDTHS, range(5, 10)), (donor_card.PHOTO_WIDTHS, range(1, 10))):
            for count in counts:
                first = donor_card.in_rows(list(range(count)))[0]
                width = donor_card.PHOTO_WIDTH_OF_SIX if widths is donor_card.PHOTO_WIDTHS and count == 6 else widths[len(first)]
                rows = even_rows(list(range(count)), width)
                self.assertEqual(sum(len(row["boxes"]) for row in rows), count)
                self.assertEqual(len({row["width"] for row in rows}), 1)
                for row in rows:
                    box, gap = float(row["width"][:-1]), float(row["gap"][:-1])
                    self.assertAlmostEqual(len(row["boxes"]) * box + (len(row["boxes"]) + 1) * gap, 100, 1)
                    self.assertGreater(gap, 1.5, (count, len(row["boxes"])))

    def test_the_drawn_rows_carry_that_space(self):
        for number in range(7):
            add_photo_row(self.month, "Photo %d" % number)
        html = card_html(card_data(self.month), for_pdf=True)

        self.assertEqual(re.findall(r'class="photo-card" style="width:([0-9.]+)%;margin-left:([0-9.]+)%"', html),
                         [("21.800", "2.560")] * 4 + [("21.800", "8.650")] * 3)
