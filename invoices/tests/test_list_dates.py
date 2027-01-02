"""The one date filter on the lists of the invoices pages."""

import io
import json
import re

import openpyxl

from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone

from invoices.models import ChangeRequest
from invoices.tests.support import DAY, make_city, make_user
from invoices.tests.test_requests import RequestCase
from verification.tests.support import moment

CYCLE, EARLIER = {"cycle": "2026-12-06"}, {"cycle": "2026-11-21"}


class ListDateTests(RequestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.accounts)

    def get(self, name, *args, **query):
        response = self.client.get(reverse("invoices:" + name, args=args), query)
        self.assertEqual(response.status_code, 200, query)
        return response

    def book(self, name, **query):
        return openpyxl.load_workbook(io.BytesIO(self.get(name, format="xlsx", **query).content))

    def lines(self, name, sheet=0, **query):
        return list(self.book(name, **query).worksheets[sheet].iter_rows(min_row=2, values_only=True))

    def challans(self, **query):
        return [row["group"]["challan"]["number"] for row in self.get("to_bill", city=self.city.id, **query).context["groups"]]

    def test_houses_to_bill_by_delivery_date_and_its_file(self):
        every = self.challans()
        self.assertIn("124", every)         # delivered 7 Dec
        self.assertIn("124", self.challans(**CYCLE))
        self.assertNotIn("124", self.challans(**EARLIER))
        self.assertEqual(self.challans(cycle="fy-2026-27"), every)
        for query in ({}, CYCLE, EARLIER):
            self.assertEqual([row[3] for row in self.lines("to_bill", city=self.city.id, **query)], self.challans(**query), query)
        book = self.book("to_bill", city=self.city.id, q="navkar 415", **CYCLE)
        self.assertEqual([row[3] for row in book.worksheets[0].iter_rows(min_row=2, values_only=True)], ["124"])
        used = dict(book["Filters used"].iter_rows(min_row=2, values_only=True))
        self.assertEqual((used["Delivery date"], used["Search"], used["Rows"]), ("6-20 Dec 2026", "navkar 415", 1))
        self.assertEqual(self.lines("to_bill", city=self.city.id, q="nowhere"), [])

    def test_requests_by_the_day_they_were_asked(self):
        old, new = self.ask(), self.ask(house="hh-2")
        ChangeRequest.objects.filter(pk=old.pk).update(asked_on=moment(DAY(2026, 6, 10)), status="rejected", answered_on=timezone.now())
        ChangeRequest.objects.filter(pk=new.pk).update(asked_on=moment(DAY(2026, 12, 8)))
        page = self.get("requests", **CYCLE).context
        self.assertEqual(([row.pk for row in page["open"]], list(page["answered"])), ([new.pk], []))
        self.assertEqual(([row[1] for row in self.lines("requests", **CYCLE)], self.lines("requests", 1, **CYCLE)), (["416"], []))
        self.assertEqual([row[1] for row in self.lines("requests", 1, cycle="custom", to="2026-06-30")], ["415"])
        page = self.get("requests", cycle="custom", to="2026-06-30").context
        self.assertEqual((list(page["open"]), [row.pk for row in page["answered"]]), ([], [old.pk]))
        self.assertEqual(list(self.get("requests").context["answered"]), [], "only the last 60 days when no date is chosen")

    def test_another_city_gets_nothing_of_the_files(self):
        self.ask()
        pune = make_city("Pune")
        stranger = make_user("other", "Account")
        stranger.groups.add(Group.objects.get_or_create(name=str(pune))[0])
        self.client.force_login(stranger)
        self.assertEqual((self.lines("requests"), self.lines("requests", 1)), ([], []))
        self.assertEqual(self.lines("to_bill", city=self.city.id), [])

    def test_the_worksheet_gives_the_ranges_and_each_challan_its_day(self):
        page = self.get("worksheet", self.vendor.id)
        self.assertContains(page, "Delivery date")
        data = json.loads(re.search(r'<script type="application/json" id="inv-data"[^>]*>(.*?)</script>', page.content.decode("utf-8"), re.S).group(1))
        self.assertIn("fy-2026-27", data["ranges"])
        groups = self.get("ready_json", city=self.city.id, vendor=self.navkar.id).json()["groups"]
        self.assertTrue(groups)
        for group in groups:
            self.assertRegex(group["challan"]["date"], r"^2026-12-\d\d$")
