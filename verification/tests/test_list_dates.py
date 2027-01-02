"""The one date filter on the lists of data verification."""

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from verification.models import AGREEMENT, CHALLAN, Event
from verification.tests.qa_support import Base
from verification.tests.support import DAY, moment

CYCLE, EARLIER = {"cycle": "2026-12-06"}, {"cycle": "2026-11-21"}


class DateCase(Base):
    """Challan 351 of 5 Dec (cycle 21 Nov to 5 Dec) and 900 of 9 Dec (cycle 6 to 20 Dec)."""

    def setUp(self):
        super().setUp()
        self.household("hh-43", "43")
        self.toilet("hh-43", agreement=DAY(2026, 12, 8))
        self.challan("ch-2", "900", day=DAY(2026, 12, 9), phase="Phase 2", houses=("hh-43",))
        self.refresh()

    def get(self, name, *args, **query):
        response = self.client.get(reverse("verification:" + name, args=args), query)
        self.assertEqual(response.status_code, 200, query)
        return response


class AllChallansDateTests(DateCase):
    def numbers(self, **query):
        return [row["number"] for row in self.get("challans", **query).context["pager"]]

    def test_delivery_date_by_cycle_year_and_own_dates(self):
        self.assertEqual(self.numbers(), ["900", "351"])
        self.assertEqual(self.numbers(**CYCLE), ["900"])
        self.assertEqual(self.numbers(**EARLIER), ["351"])
        self.assertEqual(self.numbers(cycle="fy-2026-27"), ["900", "351"])
        self.assertEqual(self.numbers(cycle="fy-2025-26"), [])
        self.assertEqual(self.numbers(cycle="custom", **{"from": "2026-12-06"}), ["900"])
        self.assertEqual(self.numbers(cycle="nonsense"), ["900", "351"])

    def test_the_dates_work_with_the_other_filters_and_stay_in_the_page_links(self):
        self.assertEqual(self.numbers(phase="p1", **CYCLE), [])
        for number in range(60):
            self.challan("more-{}".format(number), str(2000 + number), day=DAY(2026, 12, 10), houses=("hh-43",))
        page = self.get("challans", **CYCLE)
        self.assertContains(page, "cycle=2026-12-06&amp;page=2")
        self.assertContains(page, "6-20 Dec 2026")

    def test_a_cycle_reads_no_answers_of_the_others(self):
        self.get("challans")
        with CaptureQueriesContext(connection) as every:
            self.get("challans")
        with CaptureQueriesContext(connection) as one:
            self.get("challans", **CYCLE)
        self.assertLessEqual(len(one), len(every))


class WorkbenchDateTests(DateCase):
    def numbers(self, **query):
        return [row["label"].split()[-1] for row in self.rows(**query)]

    def test_the_list_and_every_tab_count_follow_the_dates(self):
        every, found = self.tabs(), self.tabs(**CYCLE)
        self.assertEqual(sorted(self.numbers()), ["351", "900"])
        self.assertEqual(self.numbers(**CYCLE), ["900"])
        self.assertEqual(self.numbers(**EARLIER), ["351"])
        self.assertEqual((every[CHALLAN], found[CHALLAN]), (2, 1))
        self.assertEqual((every[AGREEMENT], found[AGREEMENT]), (2, 1))
        self.assertEqual(len(self.rows(AGREEMENT, **CYCLE)), 1)

    def test_the_page_keeps_the_choice(self):
        page = self.get("workbench", **CYCLE)
        self.assertContains(page, '<option value="2026-12-06" selected>')
        self.assertContains(page, 'name="from"')


class TaskDateTests(DateCase):
    def setUp(self):
        super().setUp()
        self.decide(self.item(CHALLAN, "ch-1"))
        self.decide(self.item(CHALLAN, "ch-2"), "reject", comment="Not readable at all", category="unclear_photo")
        Event.objects.filter(item__record_uuid="ch-1").update(created_on=moment(DAY(2026, 12, 2)))
        Event.objects.filter(item__record_uuid="ch-2").update(created_on=moment(DAY(2026, 12, 11)))

    def test_every_tab_opens_with_dates(self):
        for tab in ("mine", "sent_back", "exceptions", "gaps", "accounts", "done", "all"):
            self.assertContains(self.get("tasks", tab=tab, **CYCLE), "cycle=2026-12-06")

    def test_done_and_its_file_follow_the_day_of_the_decision(self):
        every = self.page(tab="done")
        self.assertIn("351", every)
        self.assertNotIn("Challan 351", self.page(tab="done", **CYCLE))
        text = self.client.get(reverse("verification:tasks"), dict(CYCLE, tab="all", format="csv")).content.decode("utf-8")
        self.assertIn("Challan 900", text)
        self.assertNotIn("Challan 351", text)
        self.assertIn('value="2026-12-06" selected', self.page(tab="all", **CYCLE))

    def test_sent_back_follows_the_date_of_the_paper(self):
        self.assertEqual(len(self.get("tasks", tab="sent_back", **CYCLE).context["rows"]), 1)
        self.assertEqual(len(self.get("tasks", tab="sent_back", **EARLIER).context["rows"]), 0)


class SlumDateTests(DateCase):
    def houses(self, **query):
        return [row["number"] for row in self.get("slum", self.slum.pk, **query).context["rows"]]

    def test_households_with_a_paper_of_the_dates(self):
        self.assertEqual(sorted(self.houses()), ["42", "43"])
        self.assertEqual(self.houses(cycle="custom", **{"from": "2026-12-08", "to": "2026-12-08"}), ["43"])

    def test_the_file_and_the_links_follow(self):
        query = {"cycle": "custom", "from": "2026-12-08", "to": "2026-12-08"}
        self.assertContains(self.get("slum", self.slum.pk, **query), "from=2026-12-08")
        text = self.get("slum", self.slum.pk, format="csv", **query).content.decode("utf-8")
        self.assertEqual(len(text.strip().splitlines()), 2)


class MissingDateTests(DateCase):
    def test_a_financial_year(self):
        self.assertEqual(self.get("missing", view="check", cycle="fy-2025-26").context["check_total"], 0)
        self.assertGreater(self.get("missing", view="check", cycle="fy-2026-27").context["check_total"], 0)
