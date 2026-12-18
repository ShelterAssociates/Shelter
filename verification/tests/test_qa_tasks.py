"""Tasks and history page: tabs, grouping of a challan with its houses, joined history, paging, CSV, other cities."""

import datetime
import re
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, Item
from verification.services import decide
from verification.tests.support import make_city, make_slum

from verification.tests.qa_support import Base

TABS = ("mine", "sent_back", "exceptions", "done", "all", "gaps")


def review_buttons(html):
    """[(item id, text)] of the history's review buttons."""
    return [(int(pk), text) for pk, text in re.findall(r'data-vf-review="(\d+)">([^<]*)</button>', html)]


class TabTests(Base):
    def setUp(self):
        super().setUp()
        self.household("hh-43", "43", "Asha Jadhav")
        self.toilet("hh-43", p1=datetime.date(2026, 12, 5))
        self.challan("ch-2", number="400", houses=("hh-43",))
        self.refresh()
        self.decide(self.item(CHALLAN, "ch-2"), "reject", points=["CH7"])
        self.decide(self.item(AGREEMENT, "hh-43"), "exception", category="paper_lost", comment="Lost in the flood, cannot retake")
        self.decide(self.item(CHALLAN_HOUSE, "ch-1"), "reject", points=["HS1"])

    def test_every_tab_opens_grouped_and_one_line_each(self):
        for tab in TABS:
            self.page(tab=tab)
            self.page(tab=tab, one="1")

    def test_every_tab_opens_for_a_superuser_and_a_reader(self):
        for user in (self.user("boss", superuser=True), self.user("reader", "Thane")):
            self.as_user(user)
            for tab in TABS:
                self.page(tab=tab)
                self.page(tab=tab, one="1")

    def test_sent_back_grouped_shows_each_challan_once_with_its_houses(self):
        html = self.page(tab="sent_back")
        self.assertEqual(html.count("<strong>Challan 351</strong>"), 1)
        self.assertEqual(html.count("<strong>Challan 400</strong>"), 1)
        self.assertIn("House 42", html)
        one = self.page(tab="sent_back", one="1")
        self.assertIn("House 42 on challan 351", one)
        self.assertIn("<strong>Challan 400</strong>", one)

    def test_mine_grouped_lists_a_challan_once_with_every_house(self):
        self.household("hh-44", "44", "Mira Shinde")
        self.toilet("hh-44", p1=datetime.date(2026, 12, 5))
        self.challan("ch-3", number="500", houses=("hh-44",))
        self.refresh()
        html = self.page(tab="mine")
        self.assertEqual(html.count("<strong>Challan 500</strong>"), 1)
        self.assertIn("House 44", html)
        self.assertNotIn("<strong>Challan 400</strong>", html, "sent back, so it and its houses wait")

    def test_mine_shows_house_waiting_even_when_its_challan_waits_for_another_level(self):
        self.decide(self.item(CHALLAN, "ch-1"))
        self.as_user(self.data)
        html = self.page(tab="mine")
        self.assertNotIn("<strong>Challan 351</strong>", html, "house 42 on 351 was sent back; the challan is with Accounts")

    def test_exceptions_tab_lists_the_agreement(self):
        self.assertIn("Agreement, house 43", self.page(tab="exceptions"))
        self.assertIn("Agreement, house 43", self.page(tab="exceptions", one="1"))

    def test_toggle_links_keep_the_tab_and_filters(self):
        html = self.page(tab="all", kind="agreement", who="data")
        links = re.findall(r'<a href="\?([^"]*)"', html)
        toggle = [link for link in links if "one=1" in link]
        self.assertTrue(toggle, links)
        self.assertIn("tab=all", toggle[0])
        self.assertIn("kind=agreement", toggle[0])
        self.assertIn("who=data", toggle[0])


class HistoryGroupingTests(Base):
    def at(self, moment):
        return mock.patch("verification.services.decide.timezone.now", return_value=moment)

    def done_buttons(self, **query):
        return review_buttons(self.page(tab="all", what="verified", **query))

    def test_one_person_challan_and_houses_within_two_minutes_join(self):
        self.verify_many(self.item(CHALLAN), self.item(CHALLAN_HOUSE))
        buttons = self.done_buttons()
        self.assertEqual(len(buttons), 1)
        self.assertEqual(len(self.done_buttons(one="1")), 2)

    def test_joined_row_opens_the_challan_it_is_labelled_with(self):
        self.verify_many(self.item(CHALLAN), self.item(CHALLAN_HOUSE))
        (pk, text), = self.done_buttons()
        self.assertEqual(text, "Challan 351")
        self.assertEqual(pk, self.item(CHALLAN).pk, "the row says Challan 351, so the button should open the challan")

    def test_joined_row_opens_the_challan_when_houses_are_decided_first(self):
        self.verify_many(self.item(CHALLAN_HOUSE), self.item(CHALLAN))
        (pk, text), = self.done_buttons()
        self.assertEqual((pk, text), (self.item(CHALLAN).pk, "Challan 351"))

    def test_one_line_each_names_the_house_on_a_house_event(self):
        self.verify_many(self.item(CHALLAN), self.item(CHALLAN_HOUSE))
        html = self.page(tab="all", what="verified", one="1")
        house = self.item(CHALLAN_HOUSE).pk
        cell = re.search(r'<td><button[^>]*data-vf-review="{}">(.*?)</td>'.format(house), html, re.S).group(1)
        self.assertIn("42", cell, "one line each: the house event's Item cell does not say which house: " + cell)

    def test_different_people_do_not_join(self):
        start = timezone.now()
        with self.at(start):
            self.decide(self.item(CHALLAN_HOUSE))
        self.as_user(self.user("pratik", "Data", "Thane"))
        with self.at(start + datetime.timedelta(seconds=30)):
            self.decide(self.item(CHALLAN))
        self.assertEqual(len(self.done_buttons()), 2)

    def test_two_people_with_the_same_full_name_do_not_join(self):
        start = timezone.now()
        first = self.user("anita.k", "Data", "Thane")
        second = self.user("anita.p", "Data", "Thane")
        for person in (first, second):
            person.first_name, person.last_name = "Anita", "K"
            person.save()
        self.as_user(first)
        with self.at(start):
            self.decide(self.item(CHALLAN_HOUSE))
        self.as_user(second)
        with self.at(start + datetime.timedelta(seconds=30)):
            self.decide(self.item(CHALLAN))
        self.assertEqual(len(self.done_buttons()), 2, "two different people must not be shown as one decision")

    def test_different_kinds_of_decision_do_not_join(self):
        start = timezone.now()
        with self.at(start):
            self.decide(self.item(CHALLAN_HOUSE), "reject", points=["HS1"])
        with self.at(start + datetime.timedelta(seconds=30)):
            self.decide(self.item(CHALLAN))
        html = self.page(tab="done")
        self.assertEqual(len(review_buttons(html)), 2)

    def test_more_than_two_minutes_apart_do_not_join(self):
        start = timezone.now()
        with self.at(start):
            self.decide(self.item(CHALLAN_HOUSE))
        with self.at(start + datetime.timedelta(seconds=121)):
            self.decide(self.item(CHALLAN))
        self.assertEqual(len(self.done_buttons()), 2)

    def test_exactly_two_minutes_apart_join(self):
        start = timezone.now()
        with self.at(start):
            self.decide(self.item(CHALLAN_HOUSE))
        with self.at(start + datetime.timedelta(seconds=120)):
            self.decide(self.item(CHALLAN))
        self.assertEqual(len(self.done_buttons()), 1)

    def test_an_agreement_never_joins_a_challan(self):
        self.verify_many(self.item(CHALLAN), self.item(AGREEMENT), self.item(CHALLAN_HOUSE))
        self.assertEqual(len(self.done_buttons()), 3, "the agreement sits between, so nothing joins here")
        self.assertEqual(len(review_buttons(self.page(tab="done"))), 3)

    def test_two_challans_decided_together_stay_apart(self):
        self.household("hh-43", "43", "Asha Jadhav")
        self.toilet("hh-43", p1=datetime.date(2026, 12, 5))
        self.challan("ch-2", number="400", houses=("hh-43",))
        self.refresh()
        self.verify_many(self.item(CHALLAN, "ch-1"), self.item(CHALLAN_HOUSE, "ch-1"),
                         self.item(CHALLAN, "ch-2"), self.item(CHALLAN_HOUSE, "ch-2"))
        texts = sorted(text for _, text in self.done_buttons())
        self.assertEqual(texts, ["Challan 351", "Challan 400"])

    def test_rejections_stay_one_line_each_with_their_own_reasons(self):
        start = timezone.now()
        house = self.item(CHALLAN_HOUSE)
        with self.at(start):
            decide.reject(self.data, house.pk, house.fingerprint, 1, points=["HS1"], comment="Not on the paper")
            challan = self.item(CHALLAN)
            decide.reject(self.data, challan.pk, challan.fingerprint, 1, points=["CH7"], comment="Not on the paper")
        html = self.page(tab="done")
        self.assertEqual(len(review_buttons(html)), 2, "a rejection is never joined: each reason stays with its paper")
        self.assertEqual(html.count("Not on the paper"), 2)
        self.assertIn("Blank photo", html)
        self.assertIn("House number or name is not on the challan", html)


class PagingAndCsvTests(Base):
    def setUp(self):
        super().setUp()
        agreement = self.item(AGREEMENT)
        for number in range(105):
            decide.note(self.data, agreement.pk, "Note number {}".format(number))

    def test_paging_links_keep_tab_filters_and_one(self):
        html = self.page(tab="all", kind="agreement", what="note", one="1")
        older = re.search(r'href="\?([^"]*page=2[^"]*)"', html)
        self.assertIsNotNone(older, "an Older link")
        link = older.group(1).replace("&amp;", "&")
        for part in ("tab=all", "kind=agreement", "what=note", "one=1", "page=2"):
            self.assertIn(part, link)
        second = self.client.get(reverse("verification:tasks") + "?" + link).content.decode("utf-8")
        self.assertIn("Page 2 of 2", second)
        newer = re.search(r'href="\?([^"]*page=1[^"]*)"', second).group(1).replace("&amp;", "&")
        self.assertIn("one=1", newer)
        self.assertIn("kind=agreement", newer)

    def test_paging_links_grouped_have_no_one(self):
        html = self.page(tab="all", kind="agreement")
        link = re.search(r'href="\?([^"]*page=2[^"]*)"', html).group(1)
        self.assertNotIn("one=1", link)
        self.assertIn("kind=agreement", link)

    def test_a_page_number_already_in_the_url_does_not_repeat(self):
        html = self.page(tab="all", page="2")
        for link in re.findall(r'href="\?([^"]*page=[^"]*)"', html):
            self.assertEqual(link.count("page="), 1, link)

    def test_done_tab_pages(self):
        self.assertIn("Page 1 of", self.page(tab="all"))

    def test_csv_still_downloads_with_one_and_filters(self):
        for extra in ({}, {"one": "1"}, {"kind": "agreement"}):
            response = self.client.get(reverse("verification:tasks"), dict(tab="all", format="csv", **extra))
            self.assertEqual(response["Content-Type"], "text/csv")
            body = response.content.decode("utf-8")
            self.assertEqual(body.count("Note number"), 105)

    def test_csv_of_the_done_tab(self):
        self.decide(self.item(CHALLAN))
        response = self.client.get(reverse("verification:tasks"), {"tab": "done", "format": "csv"})
        self.assertEqual(response["Content-Type"], "text/csv")
        self.assertIn("Challan 351", response.content.decode("utf-8"))


class OtherCityTests(Base):
    def setUp(self):
        super().setUp()
        self.pune = make_city("Pune")
        self.pune_slum = make_slum(self.pune, "Pune Peth", "PP1")
        self.pune_user = self.user("pune", "Data", "Pune")

    def test_another_city_sees_nothing_of_this_city_on_any_tab(self):
        self.decide(self.item(CHALLAN), "reject", points=["CH7"])
        self.decide(self.item(AGREEMENT), "exception", category="paper_lost", comment="Lost in the flood, cannot retake")
        self.as_user(self.pune_user)
        for tab in TABS:
            for one in ("", "1"):
                html = self.page(tab=tab, one=one)
                for text in ("Challan 351", "Lokmanya Nagar", "Agreement, house 42"):
                    self.assertNotIn(text, html, (tab, one, text))
        csv = self.client.get(reverse("verification:tasks"), {"tab": "all", "format": "csv"}).content.decode("utf-8")
        self.assertNotIn("Lokmanya Nagar", csv)

    def test_a_house_line_in_my_city_does_not_show_a_challan_of_another_city(self):
        Item.objects.filter(kind=CHALLAN_HOUSE).update(city=self.pune, slum=self.pune_slum)
        self.as_user(self.pune_user)
        html = self.page(tab="mine")
        self.assertNotIn("Lokmanya Nagar", html, "the Thane challan's slum leaks onto the Pune list")
        self.assertNotIn("<strong>Challan 351</strong>", html, "the Thane challan leaks onto the Pune list")

    def test_a_house_event_in_my_city_does_not_show_a_challan_of_another_city_in_history(self):
        Item.objects.filter(kind=CHALLAN_HOUSE).update(city=self.pune, slum=self.pune_slum)
        self.as_user(self.pune_user)
        html = self.page(tab="all")
        self.assertNotIn("Lokmanya Nagar", html)

    def test_sent_back_of_another_city(self):
        house = self.item(CHALLAN_HOUSE)
        decide.reject(self.data, house.pk, house.fingerprint, 1, points=["HS1"])
        Item.objects.filter(kind=CHALLAN_HOUSE).update(city=self.pune, slum=self.pune_slum)
        self.as_user(self.pune_user)
        html = self.page(tab="sent_back")
        self.assertNotIn("Lokmanya Nagar", html, "the Thane challan's slum leaks onto the Pune sent-back list")


class SentBackTabTests(Base):
    def test_a_house_sent_back_on_a_challan_that_was_not_shows_when_it_was_sent_back(self):
        self.decide(self.item(CHALLAN_HOUSE), "reject", points=["HS1"])
        html = self.page(tab="sent_back")
        row = re.search(r"<tr><td><strong>Challan 351</strong>.*?</tr>", html, re.S).group(0)
        cells = re.findall(r"<td>(.*?)</td>", row, re.S)
        self.assertIn("Sent back", row)
        self.assertTrue(cells[6].strip(), "the Sent back on column is empty for the row of a house sent back: " + repr(cells[6]))
