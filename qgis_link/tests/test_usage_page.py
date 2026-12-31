import datetime
import io

from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from qgis_link import activity
from qgis_link.models import ChangeRequest, Download
from qgis_link.tests.support import make_person, signed_in
from qgis_link.tests.test_control_access import ALL_TABS, PageCase
from qgis_link.views_usage import filters_from

BLIND_SPOT = "does not mean that no copy was made"


def ask(slum, user, **fields):
    """A change request whose values can be told apart on any page."""
    return ChangeRequest.objects.create(**dict({
        "slum": slum, "user": user, "username": user.username, "house_no": "35", "group": "rhs", "column_key": "k",
        "column_title": "Ownership", "old_value": "MARKER-OLD", "new_value": "MARKER-NEW", "reason": "MARKER-WHY",
        "sent_on": timezone.now()}, **fields))


class OddAddressTests(PageCase):
    def test_a_day_no_calendar_holds_is_left_out(self):
        today = timezone.localdate()
        for start, end in (("0001-01-01", ""), ("", "0001-01-02"), ("9999-12-31", ""), ("", "9999-12-31"), ("0001-01-01", "9999-12-31")):
            for address in ("usage", "changes"):
                self.assertEqual(self.tab(self.root, address, start=start, end=end).status_code, 200, (address, start, end))
            found = self.tab(self.viewer, "usage", start=start, end=end).context["found"]
            self.assertEqual((found.start, found.end), (today - datetime.timedelta(days=29), today))

    def test_a_city_or_person_that_is_not_there_narrows_nothing(self):
        for value in ("999999", "-1", "abc", "9" * 30, "\x00"):
            page = self.tab(self.viewer, "usage", city=value, person=value)
            self.assertEqual((page.context["found"].city_id, page.context["found"].user_id), (None, None), value)


class UsagePageTests(PageCase):
    def setUp(self):
        super().setUp()
        self.asha, self.ravi = make_person("asha.gis", first_name="Asha"), make_person("ravi.gis")
        self.sign_in, _ = signed_in(self.asha)

    def note(self, kind="download", user=None, slum=None, days=0, **detail):
        return activity.note(kind, user or self.asha, laptop=self.sign_in.laptop, slum=slum or self.slum, detail=detail,
                             happened_on=timezone.now() - datetime.timedelta(days=days))

    def lines(self, **query):
        return [line["username"] for line in self.tab(self.viewer, "usage", **query).context["lines"]]

    def test_viewer_sees_usage_and_nothing_else(self):
        for key in ALL_TABS:
            self.assertEqual(self.tab(self.viewer, key).status_code, 200 if key == "usage" else 403, key)
        self.note()
        client = self.as_(self.viewer)
        for address in (reverse("qgis:person", args=[self.asha.pk]), reverse("qgis:usage_excel")):
            self.assertEqual(client.get(address).status_code, 200)
        for address in (reverse("qgis:tab", args=["usage"]), reverse("qgis:person", args=[self.asha.pk])):
            page = client.get(address).content.decode()
            page = page[page.index('class="ql-page"'):]
            self.assertNotIn("/qgis/people/", page)
            self.assertNotIn('method="post"', page)

    def test_reviewer_without_permission_is_403(self):
        client = self.as_(self.reviewer)
        for address in (reverse("qgis:tab", args=["usage"]), reverse("qgis:usage_excel"), reverse("qgis:person", args=[self.asha.pk])):
            self.assertEqual(client.get(address).status_code, 403)

    def test_page_says_what_it_cannot_see(self):
        self.assertContains(self.tab(self.viewer, "usage"), BLIND_SPOT)
        self.assertContains(self.as_(self.viewer).get(reverse("qgis:person", args=[self.asha.pk])), BLIND_SPOT)

    def test_figures_come_first_and_in_words(self):
        self.note("sign_in")
        page = self.tab(self.viewer, "usage")
        self.assertContains(page, "1 person used the plugin in the last 30 days, 1 in the last 7 days and 1 today.")
        self.assertIn("ravi.gis", [someone["username"] for someone in page.context["quiet"]])

    def test_changes_are_counted_and_linked_only_for_those_who_may_see_them(self):
        self.assertContains(self.tab(self.viewer, "usage"), "No change was asked for in these days.")
        ask(self.slum, self.asha)
        ask(self.slum, self.asha, house_no="36")
        ask(self.other_slum, self.ravi, sent_on=timezone.now() - datetime.timedelta(days=60))
        page = self.tab(self.viewer, "usage")
        self.assertContains(page, "2 changes asked for in these days, by 1 person in 1 slum.")
        self.assertNotContains(page, reverse("qgis:tab", args=["changes"]))
        self.assertNotContains(page, "MARKER-")
        page = self.tab(self.manager, "usage", city=self.city.pk)
        self.assertContains(page, "See each change")
        self.assertIn("city={}".format(self.city.pk), page.context["changes"]["url"])
        self.assertContains(page, "/qgis/changes/?city={}&amp;state=unanswered".format(self.city.pk))

    def test_what_to_look_at_links_to_the_rows_that_were_counted(self):
        for person, slum, days in ((self.asha, self.slum, 0), (self.asha, self.other_slum, 0), (self.ravi, self.slum, 0), (self.asha, self.slum, 40)):
            when = timezone.now() - datetime.timedelta(days=days)
            ask(slum, person, sent_on=when)
            self.note("refused", user=person, days=days, why="wrong_password")
            Download.objects.create(sign_in=signed_in(person)[0], slum=slum, slum_name=slum.name, kind="data", has_personal=True, created_on=when)
        for query in ({}, {"person": self.asha.pk}, {"city": self.city.pk}, {"person": self.asha.pk, "city": self.city.pk}):
            client = self.as_(self.manager)
            links = client.get(reverse("qgis:tab", args=["usage"]), query).context["attention"]
            self.assertEqual(len(links), 3)
            for link in links:
                self.assertEqual(client.get(link["url"]).context["page"].paginator.count, int(link["number"]), (query, link))

    def test_a_reviewer_gets_no_link_to_another_city(self):
        both = self.person("both", "can_review_qgis_data", "can_view_qgis_usage")
        ask(self.other_slum, self.ravi)
        self.assertEqual(self.tab(both, "usage", city=self.other_city.pk).context["changes"]["url"], "")
        self.assertEqual(self.tab(both, "usage").context["changes"]["link"], "See each change in your cities")

    def test_empty_panel(self):
        page = self.tab(self.viewer, "usage")
        self.assertContains(page, "Nobody has used the plugin in the last 30 days.")
        self.assertContains(page, "Nothing was done in these days")

    def test_filters(self):
        self.note(rows=1, what="data")
        self.note(user=self.ravi, slum=self.other_slum, rows=2, what="data")
        self.note("sign_in", days=10)
        self.assertEqual(self.lines(), ["ravi.gis", "asha.gis", "asha.gis"])
        self.assertEqual(self.lines(person=self.ravi.pk), ["ravi.gis"])
        self.assertEqual(self.lines(city=self.other_city.pk), ["ravi.gis"])
        self.assertEqual(self.lines(kind="sign_in"), ["asha.gis"])
        today = timezone.localdate().isoformat()
        self.assertEqual(self.lines(start=today, end=today), ["ravi.gis", "asha.gis"])

    def test_filters_that_cannot_be_read_are_left_out(self):
        request = RequestFactory().get("/", {"start": "yesterday", "end": "2026-02-30", "city": "\u00b2", "person": "x", "kind": "<b>"})
        found, today = filters_from(request), timezone.localdate()
        self.assertEqual((found.start, found.end), (today - datetime.timedelta(days=29), today))
        self.assertEqual((found.city_id, found.user_id, found.kind), (None, None, ""))
        turned = filters_from(RequestFactory().get("/", {"start": "2026-12-31", "end": "2026-12-01"}))
        self.assertEqual((turned.start.day, turned.end.day), (1, 31))

    def test_person_page_shows_every_kind(self):
        for kind in activity.TITLES:
            self.note(kind)
        page = self.as_(self.viewer).get(reverse("qgis:person", args=[self.asha.pk]))
        self.assertEqual(len(page.context["lines"]), len(activity.KINDS))
        self.assertContains(page, "GIS-PC-1")
        self.assertContains(page, "Read only")

    def test_person_page_holds_no_survey_answer(self):
        ask(self.slum, self.asha)
        address = reverse("qgis:person", args=[self.asha.pk])
        page = self.as_(self.viewer).get(address)
        self.assertContains(page, "Ownership")
        self.assertNotContains(page, "MARKER-")
        self.assertNotContains(page, reverse("qgis:tab", args=["changes"]))
        self.assertContains(self.as_(self.manager).get(address), "/qgis/changes/?person={}".format(self.asha.pk))

    def test_a_cut_list_says_so(self):
        address = reverse("qgis:person", args=[self.asha.pk])
        for number in range(51):
            ask(self.slum, self.asha, house_no=str(number))
            if number == 49:
                self.assertNotContains(self.as_(self.viewer).get(address), "are shown.")
        self.assertContains(self.as_(self.viewer).get(address), "The newest 50 of 51 are shown.")

    def test_account_without_plugin_has_no_page(self):
        self.assertEqual(self.as_(self.viewer).get(reverse("qgis:person", args=[self.staff.pk])).status_code, 404)

    def test_excel_has_the_lines_of_the_screen(self):
        self.note(rows=1, what="data")
        self.note(user=self.ravi, rows=2, what="data")
        response = self.as_(self.viewer).get(reverse("qgis:usage_excel"), {"person": self.ravi.pk})
        self.assertIn("attachment", response["Content-Disposition"])
        cells = [cell.value for sheet in load_workbook(io.BytesIO(response.content)) for row in sheet.iter_rows() for cell in row]
        self.assertIn("ravi.gis", cells)
        self.assertNotIn("asha.gis", [row[1].value for row in load_workbook(io.BytesIO(response.content))["Lines"].iter_rows()])

    def test_names_are_escaped(self):
        self.slum.name = "<b>slum</b>"
        self.slum.save()
        self.note(rows=1, what="data")
        page = self.tab(self.viewer, "usage")
        self.assertContains(page, "&lt;b&gt;slum&lt;/b&gt;")
        self.assertNotContains(page, "<b>slum</b>")

    def test_long_lists_are_paged(self):
        for days in range(51):
            self.note("tool", days=days % 5, tool="find")
        page = self.tab(self.viewer, "usage", kind="tool")
        self.assertEqual(len(page.context["lines"]), 50)
        self.assertContains(page, "kind=tool&amp;page=2")
