"""Download Excel on the lists of data verification: what the filters show, every page of it, for the user's cities only."""

import io

import openpyxl

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from survey.models import Record
from verification.models import AGREEMENT, CHALLAN
from verification.services import decide, list_files, queue
from verification.tests.support import DAY
from verification.tests.test_list_dates import CYCLE, DateCase

TABS = ("mine", "sent_back", "exceptions", "gaps", "done", "all")


class ListFileTests(DateCase):
    def setUp(self):
        super().setUp()
        self.stranger = self.user("pune", "Data", "ulb:Pune")

    def book(self, name, *args, **query):
        response = self.client.get(reverse("verification:" + name, args=args), dict(query, format="xlsx"))
        self.assertEqual(response.status_code, 200, query)
        self.assertEqual(response["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertEqual(response["Cache-Control"], "private, no-store")
        return openpyxl.load_workbook(io.BytesIO(response.content))

    def lines(self, name, *args, **query):
        return list(self.book(name, *args, **query).worksheets[0].iter_rows(min_row=2, values_only=True))

    def used(self, name, *args, **query):
        return dict(self.book(name, *args, **query)["Filters used"].iter_rows(min_row=2, values_only=True))

    def test_all_challans_every_page_and_only_what_the_filters_show(self):
        self.assertEqual([row[0] for row in self.lines("challans")], ["900", "351"])
        self.assertEqual([row[0] for row in self.lines("challans", **CYCLE)], ["900"])
        self.assertEqual([row[0] for row in self.lines("challans", phase="p1", page="7")], ["351"])
        used = self.used("challans", phase="p2", **CYCLE)
        self.assertEqual((used["Phase"], used["Delivery date"], used["City"], used["Rows"]), ("Phase 2", "6-20 Dec 2026", "Every city", 1))
        for number in range(60):
            self.challan("more-{}".format(number), str(2000 + number), houses=("hh-43",))
        self.assertEqual(len(self.lines("challans")), 62)

    def test_the_file_of_all_challans_asks_no_question_per_row(self):
        self.lines("challans")
        with CaptureQueriesContext(connection) as few:
            self.lines("challans")
        for number in range(10):
            self.challan("more-{}".format(number), str(2000 + number), houses=("hh-43",))
        with CaptureQueriesContext(connection) as many:
            self.lines("challans")
        self.assertLessEqual(len(many), len(few) + 2)

    def test_the_check_list_every_page_with_its_filters(self):
        self.assertEqual(sorted(row[0].split()[-1] for row in self.lines("queue_json", tab=CHALLAN)), ["351", "900"])
        self.assertEqual([row[0].split()[-1] for row in self.lines("queue_json", tab=CHALLAN, **CYCLE)], ["900"])
        self.assertEqual(self.lines("queue_json", tab=CHALLAN, status="verified"), [])
        self.assertEqual(len(self.lines("queue_json", tab=AGREEMENT, page="9")), 2)
        used = self.used("queue_json", tab=CHALLAN, status="open", slum=str(self.slum.pk), city=str(self.city.pk))
        self.assertEqual((used["Show"], used["Slum"], used["City"]), ("Waiting for anyone", self.slum.name, str(self.city)))
        size, queue.PAGE = queue.PAGE, 1
        self.addCleanup(setattr, queue, "PAGE", size)
        self.assertEqual(len(self.lines("queue_json", tab=CHALLAN)), 2)

    def test_every_tab_of_tasks(self):
        self.decide(self.item(CHALLAN, "ch-1"))
        self.decide(self.item(CHALLAN, "ch-2"), "reject", comment="Not readable at all", category="unclear_photo")
        for tab in TABS:
            shown = self.get("tasks", tab=tab, one="1").context["rows"]
            self.assertEqual(len(self.lines("tasks", tab=tab, one="1")), len(shown), tab)
            self.assertEqual(len(self.lines("tasks", tab=tab)), len(self.get("tasks", tab=tab).context["rows"]), tab)
        self.assertEqual(self.lines("tasks", tab="sent_back", cycle="2026-11-21"), [])
        self.assertEqual(self.used("tasks", tab="all", what="reject", **CYCLE)["Dates"], "6-20 Dec 2026")
        self.assertEqual(self.book("tasks", tab="accounts").sheetnames, ["Change requests", "Papers asked for", "Filters used"])

    def test_the_history_holds_every_page(self):
        for number in range(105):
            decide.note(self.data, self.item(AGREEMENT, household_uuid="hh-42").pk, "Note number {}".format(number))
        self.assertEqual(len([row for row in self.lines("tasks", tab="all") if "Note number" in (row[7] or "")]), 105)

    def test_the_households_of_a_slum(self):
        self.assertEqual(sorted(row[0] for row in self.lines("slum", self.slum.pk)), ["42", "43"])
        self.assertEqual([row[0] for row in self.lines("slum", self.slum.pk, cycle="custom", **{"from": "2026-12-08", "to": "2026-12-08"})], ["43"])

    def test_another_city_gets_nothing_of_it(self):
        self.decide(self.item(CHALLAN, "ch-2"), "reject", comment="Not readable at all", category="unclear_photo")
        self.as_user(self.stranger)
        self.assertEqual(self.lines("challans"), [])
        self.assertEqual(self.lines("queue_json", tab=CHALLAN, status="all"), [])
        for tab in TABS + ("accounts",):
            self.assertEqual(self.lines("tasks", tab=tab), [], tab)
        response = self.client.get(reverse("verification:slum", args=[self.slum.pk]), {"format": "xlsx"})
        self.assertEqual(response.status_code, 404)

    def test_text_that_looks_like_a_formula_stays_text(self):
        Record.objects.filter(external_id="ch-1").update(subject_external_id="ch-1")
        self.challan("ch-bad", "=1+1", day=DAY(2026, 12, 12), houses=("hh-43",), comment="@SUM(A1)\x07")
        row = next(row for row in self.lines("challans") if "1+1" in row[0])
        self.assertEqual((row[0], row[2]), ("'=1+1", "'@SUM(A1)"))
        response = list_files.answer("x", [("A", (("B", 5),), [["+1"], ["-1"]])], [["City", "=1"]])
        book = openpyxl.load_workbook(io.BytesIO(response.content))
        self.assertEqual([cell.data_type for cell in book["A"]["A"]], ["s", "s", "s"])
