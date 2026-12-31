import datetime
import io
from unittest import mock

from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from graphs.models import HouseholdData
from qgis_link.models import ChangeRequest, ProblemReport, SlumVerdict
from qgis_link.tests.support import make_person
from qgis_link.tests.test_control_access import PageCase
from qgis_link.views_base import PAGE_SIZE

NAME, PHONE = "MARKER-NAME", "9999900000"


def counts(missing=0, extra=0, twice=0):
    return {"houses": 10, "households": 9, "surveyed_not_on_map": missing, "on_map_not_surveyed": extra, "number_used_twice": twice}


class ReviewCase(PageCase):
    def setUp(self):
        super().setUp()
        self.asha = make_person("asha.gis")

    def report(self, slum=None, **fields):
        return ProblemReport.objects.create(**dict({
            "slum": slum or self.slum, "house_number": "35/2", "kind": "answer", "note": "Wrong toilet", "sent_by": self.asha,
            "sent_on": timezone.now()}, **fields))

    def asked(self, slum=None, **fields):
        return ChangeRequest.objects.create(**dict({
            "slum": slum or self.slum, "user": self.asha, "username": "asha.gis", "house_no": "35/2", "group": "rhs",
            "column_key": "ownership", "column_title": "Ownership", "old_value": "Rented", "new_value": "Own house",
            "reason": "Seen on site", "sent_on": timezone.now()}, **fields))

    def post(self, name, pk, **data):
        return self.as_(self.reviewer).post(reverse("qgis:" + name, args=[pk]), data)


class HousesTests(ReviewCase):
    def test_houses_tab_lists_slums_with_gaps_biggest_first(self):
        from avni.tests.support import make_slum

        big = make_slum(self.city, "Big gap", "BG1")
        with mock.patch("qgis_link.gaps.city_gaps", return_value={self.slum.pk: counts(2, 5), big.pk: counts(7)}):
            page = self.tab(self.reviewer, "houses")
        self.assertEqual([row["name"] for row in page.context["rows"]], ["Big gap", "Shivaji Nagar"])

    def test_slum_without_gaps_is_not_listed(self):
        with mock.patch("qgis_link.gaps.city_gaps", return_value={self.slum.pk: counts()}):
            page = self.tab(self.reviewer, "houses")
        self.assertEqual(page.context["rows"], [])
        self.assertContains(page, "every surveyed household is on the map")

    def test_excel_holds_numbers_only(self):
        HouseholdData.objects.create(slum=self.slum, city=self.city, household_number="0035", submission_date=timezone.now(), rhs_data={
            "Household_number": "0035", "group_og5bx85/Full_name_of_the_head_of_the_household": NAME,
            "group_el9cl08/Enter_the_10_digit_mobile_number": PHONE})
        response = self.as_(self.reviewer).get(reverse("qgis:houses_excel", args=[self.city.pk]))
        self.assertEqual(response.status_code, 200)
        cells = [str(cell.value) for sheet in load_workbook(io.BytesIO(response.content)) for row in sheet.iter_rows() for cell in row]
        self.assertIn("35", cells)
        for marker in (NAME, PHONE):
            self.assertFalse([cell for cell in cells if marker in cell])

    def test_reviewer_cannot_touch_another_city(self):
        client = self.as_(self.reviewer)
        report, asked = self.report(self.other_slum), self.asked(self.other_slum)
        self.assertEqual(client.get(reverse("qgis:houses_excel", args=[self.other_city.pk])).status_code, 403)
        self.assertEqual(self.post("verdict_save", self.other_slum.pk, verdict="verified").status_code, 403)
        self.assertEqual(self.post("report_answer", report.pk, status="fixed").status_code, 403)
        self.assertEqual(self.post("request_answer", asked.pk, state="accepted").status_code, 403)
        for tab in ("houses", "verdicts", "reports"):
            self.assertEqual(self.tab(self.reviewer, tab, city=self.other_city.pk).status_code, 403)
        self.assertEqual(self.tab(self.reviewer, "houses", slum=self.other_slum.pk).status_code, 403)
        page = self.tab(self.reviewer, "reports")
        self.assertNotContains(page, self.other_slum.name)
        self.assertFalse(SlumVerdict.objects.exists())

    def test_reviewer_with_no_city_sees_a_hint(self):
        alone = make_person("alone", cities=(), profile=False, permissions=("qgis_link.can_review_qgis_data",))
        for tab in ("houses", "verdicts", "reports"):
            self.assertContains(self.tab(alone, tab), "You do not cover any city yet")


class VerdictTests(ReviewCase):
    def test_verdict_is_saved_and_shown(self):
        self.post("verdict_save", self.slum.pk, verdict="under_review", note="<b>Check</b> lane 4")
        found = SlumVerdict.objects.get()
        self.assertEqual((found.slum, found.verdict, found.set_by), (self.slum, "under_review", self.reviewer))
        self.assertContains(self.tab(self.reviewer, "verdicts"), "&lt;b&gt;Check&lt;/b&gt; lane 4")
        self.assertEqual(len(self.tab(self.reviewer, "verdicts", verdict="not_reviewed").context["rows"]), 0)
        self.assertEqual(len(self.tab(self.reviewer, "verdicts", verdict="under_review").context["rows"]), 1)

    def test_a_search_with_an_odd_letter_is_no_error(self):
        page = self.tab(self.reviewer, "verdicts", q="Shiva\x00ji")
        self.assertEqual((page.status_code, page.context["query"]), (200, "Shivaji"))

    def test_unknown_verdict_is_refused(self):
        self.post("verdict_save", self.slum.pk, verdict="perfect")
        self.assertFalse(SlumVerdict.objects.exists())

    def test_verdict_needs_post(self):
        response = self.as_(self.reviewer).get(reverse("qgis:verdict_save", args=[self.slum.pk]))
        self.assertRedirects(response, reverse("qgis:tab", args=["verdicts"]))
        self.assertFalse(SlumVerdict.objects.exists())

    def test_answer_never_redirects_outside(self):
        response = self.post("verdict_save", self.slum.pk, verdict="verified", q="//evil.example", next="https://evil.example/")
        self.assertTrue(response["Location"].startswith(reverse("qgis:tab", args=["verdicts"]) + "?"))


class ReportTests(ReviewCase):
    def test_report_from_plugin_shows_on_the_tab(self):
        self.report()
        page = self.tab(self.reviewer, "reports")
        self.assertContains(page, "Wrong toilet")
        self.assertContains(page, "/mastersheet/sheet/?slum={}&amp;houses=35%2F2".format(self.slum.pk))
        self.assertEqual([item["waiting"] for item in page.context["tabs"] if item["key"] == "reports"], [1])

    def test_many_reports_come_in_pages(self):
        now = timezone.now()
        ProblemReport.objects.bulk_create([
            ProblemReport(slum=self.slum, kind="other", note="Note {}".format(number), sent_by=self.asha,
                          sent_on=now + datetime.timedelta(seconds=number)) for number in range(PAGE_SIZE + 2)])
        self.asked()
        first = self.tab(self.reviewer, "reports")
        self.assertEqual((len(first.context["waiting"]), first.context["waiting_page"].paginator.count), (PAGE_SIZE, PAGE_SIZE + 2))
        self.assertContains(first, "?reports=2#ql-reports")
        second = self.tab(self.reviewer, "reports", reports=2)
        self.assertEqual([item["row"].note for item in second.context["waiting"]],
                         ["Note {}".format(number) for number in (PAGE_SIZE, PAGE_SIZE + 1)])
        self.assertEqual(len(second.context["requests"]), 1, "the other lists keep their own page")

    def test_answering_on_page_two_stays_there(self):
        for number in range(PAGE_SIZE + 2):
            last = self.asked(house_no=str(number))
        page = self.tab(self.reviewer, "reports", requests=2)
        self.assertContains(page, '<input type="hidden" name="requests" value="2">')
        response = self.post("request_answer", last.pk, state="accepted", requests="2", city=self.city.pk)
        self.assertRedirects(response, "/qgis/reports/?city={}&requests=2#ql-requests".format(self.city.pk))
        response = self.post("report_answer", self.report().pk, status="fixed", reports="<b>")
        self.assertRedirects(response, "/qgis/reports/#ql-reports")

    def test_answer_is_kept(self):
        report = self.report()
        self.post("report_answer", report.pk, status="not_a_problem")
        report.refresh_from_db()
        self.assertEqual(report.status, "open")
        self.post("report_answer", report.pk, status="fixed", answer="Corrected in AVNI")
        report.refresh_from_db()
        self.assertEqual((report.status, report.answer, report.answered_by), ("fixed", "Corrected in AVNI", self.reviewer))

    def test_answered_report_is_not_answered_again(self):
        report = self.report(status="fixed", answer="Done", answered_on=timezone.now())
        self.post("report_answer", report.pk, status="not_a_problem", answer="No")
        report.refresh_from_db()
        self.assertEqual((report.status, report.answer), ("fixed", "Done"))

    def test_note_is_escaped(self):
        self.report(note="<script>alert(1)</script>")
        page = self.tab(self.reviewer, "reports")
        self.assertContains(page, "&lt;script&gt;alert(1)&lt;/script&gt;")
        self.assertNotContains(page, "<script>alert(1)")


class FieldRuleTests(ReviewCase):
    def test_every_note_and_answer_field_says_what_not_to_type(self):
        """The site's request log keeps what is typed on a page."""
        rule = "No names, phone or Aadhaar numbers here."
        self.report()
        self.asked()
        self.assertContains(self.tab(self.reviewer, "reports"), rule, count=2)
        self.assertContains(self.tab(self.reviewer, "verdicts"), rule, count=1)


class RequestTests(ReviewCase):
    def test_request_shows_old_new_and_reason_oldest_first(self):
        self.asked(reason="Second")
        self.asked(reason="First", sent_on=timezone.now() - datetime.timedelta(days=2))
        page = self.tab(self.reviewer, "reports")
        self.assertEqual([item["row"].reason for item in page.context["requests"]], ["First", "Second"])
        for text in ("Rented", "Own house"):
            self.assertContains(page, text)

    def test_the_old_value_is_not_called_the_present_one(self):
        self.asked(state="data_changed")
        page = self.tab(self.reviewer, "reports")
        self.assertContains(page, "<dt>Old value</dt><dd>Rented</dd>")
        self.assertNotContains(page, "<dt>Now</dt>")

    def test_accept_and_refuse(self):
        first, second = self.asked(), self.asked(house_no="36")
        self.post("request_answer", first.pk, state="accepted")
        self.post("request_answer", second.pk, state="refused")
        second.refresh_from_db()
        self.assertEqual(second.state, "waiting", "a refusal needs a note")
        self.post("request_answer", second.pk, state="refused", note="Not so on site")
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((first.state, second.state, second.note), ("accepted", "refused", "Not so on site"))

    def test_withdrawn_request_cannot_be_answered(self):
        asked = self.asked(state="withdrawn")
        self.post("request_answer", asked.pk, state="accepted")
        asked.refresh_from_db()
        self.assertEqual(asked.state, "withdrawn")

    def test_reason_is_escaped(self):
        self.asked(reason="<img src=x>", new_value="<b>x</b>")
        page = self.tab(self.reviewer, "reports")
        self.assertContains(page, "&lt;img src=x&gt;")
        self.assertNotContains(page, "<img src=x>")

    def test_answers_need_csrf(self):
        client = self.as_(self.reviewer, enforce_csrf_checks=True)
        asked = self.asked()
        self.assertEqual(client.post(reverse("qgis:request_answer", args=[asked.pk]), {"state": "accepted"}).status_code, 403)
