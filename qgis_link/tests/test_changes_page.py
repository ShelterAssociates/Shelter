"""The Changes tab: who may see old and new values, the filters, the Excel file and the map's data."""

import datetime
import io
import json
import re
from unittest import mock

from django.contrib.gis.geos import Polygon
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from qgis_link.models import ChangeRequest
from qgis_link.tests.support import make_person
from qgis_link.tests.test_control_access import PageCase
from qgis_link.tests.test_usage_page import ask

EXCEL = "qgis:changes_excel"
RING = [[72.98, 19.2], [72.9801, 19.2], [72.9801, 19.2001], [72.98, 19.2]]


def drawn(*houses):
    """What changes.map_data gives: [(number, state or "")]."""
    return {"slum": "Shivaji Nagar", "bounds": [72.98, 19.2, 72.981, 19.201], "outline": None,
            "houses": [{"no": number, "shape": RING, "changed": state} for number, state in houses]}


class ChangesCase(PageCase):
    def setUp(self):
        super().setUp()
        self.asha, self.ravi = make_person("asha.gis"), make_person("ravi.gis", cities=("Pune",))

    def houses(self, user=None, **query):
        page = self.tab(user or self.manager, "changes", **query)
        return [change["row"].house_no for change in page.context["changes"]]

    def excel(self, user, **query):
        response = self.as_(user).get(reverse(EXCEL), query)
        self.assertEqual(response.status_code, 200)
        return load_workbook(io.BytesIO(response.content))


class WhoSeesTests(ChangesCase):
    def test_only_manager_and_reviewer_open_it(self):
        ask(self.slum, self.asha)
        for user in (self.viewer, self.staff):
            self.assertEqual(self.tab(user, "changes").status_code, 403, user.username)
            self.assertEqual(self.as_(user).get(reverse(EXCEL)).status_code, 403, user.username)
        for user in (self.manager, self.reviewer):
            self.assertContains(self.tab(user, "changes"), "MARKER-NEW")

    def test_reviewer_sees_own_cities_only(self):
        ask(self.slum, self.asha)
        ask(self.other_slum, self.ravi, house_no="7", new_value="MARKER-PUNE")
        page = self.tab(self.reviewer, "changes")
        for text in ("MARKER-PUNE", "ravi.gis", self.other_slum.name):
            self.assertNotContains(page, text)
        self.assertEqual(self.houses(), ["7", "35"])
        self.assertEqual(self.tab(self.reviewer, "changes", city=self.other_city.pk).status_code, 403)
        self.assertEqual(self.tab(self.reviewer, "changes", slum=self.other_slum.pk).status_code, 403)
        for query in ({"city": self.other_city.pk}, {"slum": self.other_slum.pk}):
            self.assertEqual(self.as_(self.reviewer).get(reverse(EXCEL), query).status_code, 403)
        cells = [cell.value for sheet in self.excel(self.reviewer) for row in sheet.iter_rows() for cell in row]
        self.assertIn("MARKER-NEW", cells)
        self.assertNotIn("MARKER-PUNE", cells)

    def test_reviewer_with_no_city_sees_a_hint(self):
        alone = make_person("alone", cities=(), profile=False, permissions=("qgis_link.can_review_qgis_data",))
        self.assertContains(self.tab(alone, "changes"), "You do not cover any city yet")

    def test_reviewer_gets_no_link_to_a_page_that_refuses_them(self):
        ask(self.slum, self.asha)
        link = reverse("qgis:person", args=[self.asha.pk])
        self.assertNotContains(self.tab(self.reviewer, "changes"), link)
        self.assertContains(self.tab(self.manager, "changes"), link)

    def test_nothing_is_kept_by_a_browser(self):
        self.assertIn("no-store", self.tab(self.manager, "changes")["Cache-Control"])
        self.assertIn("no-store", self.as_(self.manager).get(reverse(EXCEL))["Cache-Control"])


class ListTests(ChangesCase):
    def test_every_part_of_a_change_is_shown(self):
        ask(self.slum, self.asha, state="refused", note="The owner lives there", answered_by=self.reviewer, answered_on=timezone.now())
        page = self.tab(self.manager, "changes")
        for text in ("asha.gis", "Shivaji Nagar", "house 35", "Ownership", "MARKER-OLD", "MARKER-NEW", "MARKER-WHY", "Refused",
                     "answered by reviewer", "The owner lives there", "1 change asked for in 1 house of 1 slum, by 1 person."):
            self.assertContains(page, text)

    def test_empty_values_and_a_closed_account(self):
        asked = ask(self.slum, self.asha, old_value="")
        self.asha.delete()
        asked.refresh_from_db()
        page = self.tab(self.manager, "changes")
        self.assertContains(page, "(empty)")
        self.assertContains(page, "asha.gis")
        self.assertEqual(page.context["people"], [])

    def test_nothing_asked_yet(self):
        self.assertContains(self.tab(self.manager, "changes"), "Nobody has asked for a change yet.")
        self.assertContains(self.tab(self.manager, "changes", state="done"), "No change matches these filters.")

    def test_filters(self):
        now = timezone.now()
        ask(self.slum, self.asha, house_no="1", sent_on=now - datetime.timedelta(days=200))
        ask(self.slum, self.asha, house_no="2", state="data_changed", sent_on=now - datetime.timedelta(days=9))
        ask(self.other_slum, self.ravi, house_no="3", state="done", sent_on=now)
        self.assertEqual(self.houses(), ["3", "2", "1"], "without dates, an old request is not hidden")
        self.assertEqual(self.houses(state="unanswered"), ["2", "1"])
        self.assertEqual(self.houses(state="done"), ["3"])
        self.assertEqual(self.houses(person=self.ravi.pk), ["3"])
        self.assertEqual(self.houses(city=self.city.pk), ["2", "1"])
        first = (timezone.localdate() - datetime.timedelta(days=20)).isoformat()
        last = (timezone.localdate() - datetime.timedelta(days=2)).isoformat()
        self.assertEqual(self.houses(start=first, end=last), ["2"])
        self.assertEqual(self.houses(start=last, end=first), ["2"])
        self.assertEqual(self.houses(state="<b>", person="x", start="yesterday", slum="\u00b2"), ["3", "2", "1"])

    def test_a_person_without_a_change_stays_chosen(self):
        page = self.tab(self.manager, "changes", person=self.viewer.pk)
        self.assertContains(page, '<option value="{}" selected>Someone without a change</option>'.format(self.viewer.pk))
        self.assertContains(page, "No change matches these filters.")

    def test_text_typed_by_people_is_escaped(self):
        bad = "<script>alert(1)</script>"
        ask(self.slum, self.asha, new_value=bad, old_value=bad, reason=bad, house_no="<b>1</b>", note=bad, column_title=bad)
        for query in ({}, {"slum": self.slum.pk}):
            page = self.tab(self.manager, "changes", **query).content.decode()
            self.assertNotIn(bad, page)
            self.assertNotIn("<b>1</b>", page)

    def test_long_lists_are_paged_and_keep_the_filters(self):
        for number in range(51):
            ask(self.slum, self.asha, house_no=str(number))
        page = self.tab(self.manager, "changes", state="unanswered")
        self.assertEqual(len(page.context["changes"]), 50)
        self.assertContains(page, "state=unanswered&amp;page=2")

    def test_queries_do_not_grow_with_the_list(self):
        def queries():
            client = self.as_(self.manager)
            with CaptureQueriesContext(connection) as found:
                client.get(reverse("qgis:tab", args=["changes"]))
            return len(found)

        ask(self.slum, self.asha, answered_by=self.reviewer)
        few = queries()
        for number in range(20):
            ask(self.slum, self.asha, house_no=str(number), answered_by=self.reviewer)
        self.assertLessEqual(queries(), few)


class MapTests(ChangesCase):
    def shown(self, *houses, **query):
        with mock.patch("qgis_link.changes.map_data", return_value=drawn(*houses)) as asked:
            page = self.tab(self.manager, "changes", slum=self.slum.pk, **query)
        self.assertEqual(page.status_code, 200)
        return page, asked

    def data(self, page):
        return json.loads(re.search(r'<script id="ql-map-data" type="application/json">(.*?)</script>', page.content.decode(), re.S).group(1))

    def test_map_only_for_a_chosen_slum(self):
        ask(self.slum, self.asha)
        page = self.tab(self.manager, "changes")
        self.assertNotContains(page, "ql-map-data")
        self.assertNotContains(page, "changes_map.js")
        self.assertContains(page, "?slum={}#ql-map".format(self.slum.pk))
        self.assertEqual(self.tab(self.manager, "changes", slum=99999).status_code, 404)

    def test_map_data_travels_as_json(self):
        ask(self.slum, self.asha)
        page, asked = self.shown(("35", "waiting"), ("</script><b>", ""))
        kept = self.data(page)
        self.assertEqual([house["no"] for house in kept["map"]["houses"]], ["35", "</script><b>"])
        self.assertEqual(kept["titles"]["waiting"], "Waiting")
        self.assertContains(page, "changes_map.js")
        self.assertNotIn("MARKER-", json.dumps(kept), "values are in the list, not in the map's data")

    def test_list_beside_the_map_says_the_same_in_words(self):
        ask(self.slum, self.asha, house_no="35")
        ask(self.slum, self.asha, house_no="35", state="done", column_title="Water")
        ask(self.slum, self.asha, house_no="9")
        page, asked = self.shown(("35", "waiting"))
        found = page.context["map"]["houses"]
        self.assertEqual([(house["no"], house["drawn"], len(house["changes"])) for house in found], [("9", False, 1), ("35", True, 2)])
        self.assertContains(page, "Not drawn on the map", count=1)
        self.assertEqual([state["key"] for state in page.context["map"]["states"]], ["waiting", "done"])

    def test_map_follows_the_filters(self):
        ask(self.slum, self.asha, house_no="1")
        ask(self.slum, self.asha, house_no="2", state="done")
        ask(self.other_slum, self.ravi, house_no="3", state="done")
        page, asked = self.shown(state="done")
        slum, rows = asked.call_args[0]
        self.assertEqual((slum.pk, [row.house_no for row in rows]), (self.slum.pk, ["2"]))

    def test_slum_without_a_drawing(self):
        ask(self.slum, self.asha)
        nothing = {"slum": self.slum.name, "bounds": None, "outline": None, "houses": []}
        with mock.patch("qgis_link.changes.map_data", return_value=nothing):
            page = self.tab(self.manager, "changes", slum=self.slum.pk)
        self.assertContains(page, "No house of this slum is drawn yet")
        self.assertContains(page, "MARKER-NEW")

    def test_with_the_real_drawing(self):
        self.slum.shape = Polygon([(x, y) for x, y in RING])
        self.slum.save()
        ask(self.slum, self.asha)
        kept = self.data(self.tab(self.manager, "changes", slum=self.slum.pk))["map"]
        self.assertEqual(kept["slum"], self.slum.name)
        self.assertEqual(len(kept["bounds"]), 4)
        self.assertEqual(kept["outline"]["type"], "Polygon")


class ExcelTests(ChangesCase):
    def test_lines_and_filters(self):
        ask(self.slum, self.asha, house_no="1")
        ask(self.slum, self.asha, house_no="2", state="done", answered_by=self.reviewer, answered_on=timezone.now())
        book = self.excel(self.manager, state="done")
        rows = list(book["Changes"].iter_rows(values_only=True))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][1:11], ("asha.gis", None, "Thane", "Shivaji Nagar", "2", "Ownership", "MARKER-OLD", "MARKER-NEW",
                                         "MARKER-WHY", "Done"))
        self.assertEqual(rows[1][12], "reviewer")
        self.assertIn(("State", "Done"), list(book["About"].iter_rows(values_only=True)))

    def test_a_formula_stays_text(self):
        bad = '=HYPERLINK("http://evil.example","x")'
        ask(self.slum, self.asha, old_value=bad, new_value="+1", reason="@x", note=" -2", house_no="=1")
        for row in list(self.excel(self.manager)["Changes"].iter_rows())[1:]:
            for cell in row:
                self.assertNotEqual(cell.data_type, "f")
                self.assertFalse(str(cell.value or "").lstrip()[:1] in ("=", "+", "-", "@"), cell.value)

    def test_reading_changes_nothing(self):
        ask(self.slum, self.asha)
        before = list(ChangeRequest.objects.values())
        self.excel(self.manager)
        self.tab(self.manager, "changes", slum=self.slum.pk)
        self.assertEqual(list(ChangeRequest.objects.values()), before)
        self.assertEqual(self.as_(self.manager).post(reverse(EXCEL)).status_code, 405)
