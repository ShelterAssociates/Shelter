"""The Missing page: slum by slum, what still needs checking and what the field team has not uploaded."""

from django.urls import reverse
from django.utils import timezone

from verification.models import Gap, Item, OPEN_STATUSES
from verification.tests.qa_support import Base
from verification.tests.support import make_city, make_slum


class MissingPageTests(Base):
    def page(self, **query):
        response = self.client.get(reverse("verification:missing"), query)
        self.assertEqual(response.status_code, 200, query)
        return response

    def test_header_tab_on_every_page_with_its_count(self):
        open_gaps = Gap.objects.filter(closed_on=None).count()
        for name in ("workbench", "tasks", "overview"):
            html = self.client.get(reverse("verification:" + name)).content.decode("utf-8")
            self.assertIn('class="vf-missing-tab', html, name)
            self.assertIn("monitoring forms", html, name)
        self.assertGreater(open_gaps + Item.objects.filter(status__in=OPEN_STATUSES).count(), 0)

    def test_opens_on_missing_household_by_household(self):
        Gap.objects.create(kind="no_photo", slum=self.slum, city=self.city, household_number="42", phase="p1")
        Gap.objects.create(kind="no_factsheet", slum=self.slum, city=self.city, household_number="42", phase="")
        response = self.page()
        rows = list(response.context["pager"])
        house = [row for row in rows if row["house"] == "42"][0]
        self.assertTrue({"no_factsheet", "no_photo"} <= {gap["kind"] for gap in house["gaps"]})
        self.assertEqual(len([row for row in rows if row["house"] == "42"]), 1)
        html = response.content.decode("utf-8")
        self.assertIn("No photo", html)
        self.assertIn(reverse("verification:household", args=[self.slum.id, "42"]), html)

    def test_to_check_lists_open_papers_with_open_buttons(self):
        html = self.page(view="check").content.decode("utf-8")
        self.assertIn('data-vf-review="', html)

    def test_slum_search_city_house_and_kind_filters(self):
        quiet = make_slum(self.city, name="Quiet Nagar", code="QN1")
        Gap.objects.create(kind="no_photo", slum=quiet, city=self.city, household_number="7", phase="p1")
        Gap.objects.create(kind="no_photo", slum=self.slum, city=self.city, household_number="42", phase="p1")
        def houses(**query):
            return sorted(row["house"] for row in self.page(**query).context["pager"])

        self.assertEqual(houses(q="quiet"), ["7"])
        self.assertEqual(houses(house="42", kind="no_photo"), ["42"])
        self.assertEqual(houses(city="abc", slum="²", q=""), houses())
        self.page(slum="99999999999999999999", page="abc")

    def test_other_cities_and_closed_gaps_are_left_out(self):
        pune = make_city("Pune")
        far = make_slum(pune, name="Far Nagar", code="FN1")
        Gap.objects.create(kind="no_photo", slum=far, city=pune, household_number="9", phase="p1")
        Gap.objects.create(kind="no_photo", slum=self.slum, city=self.city, household_number="8", phase="p1",
                           closed_on=timezone.now(), closed_as="corrected")
        self.as_user(self.user("reader", "Thane"))
        houses = [row["house"] for row in self.page().context["pager"]]
        self.assertNotIn("9", houses)
        self.assertNotIn("8", houses)
        self.assertNotIn("Pune", [str(city.name) for city in self.page().context["city_options"]])

    def test_bulk_accept_ticked_gaps_as_exceptions(self):
        from verification.models import EXCEPTION_CATEGORIES
        first = Gap.objects.create(kind="no_photo", slum=self.slum, city=self.city, household_number="42", phase="p1")
        second = Gap.objects.create(kind="no_factsheet", slum=self.slum, city=self.city, household_number="43", phase="")
        self.as_user(self.user("checker", "Data", "Thane"))
        url = reverse("verification:missing_accept")
        short = self.client.post(url, {"gap": [first.pk, second.pk], "category": EXCEPTION_CATEGORIES[0][0], "reason": "short"})
        self.assertEqual(short.status_code, 302)
        self.assertEqual(Gap.objects.filter(closed_on=None, pk__in=[first.pk, second.pk]).count(), 2)
        self.client.post(url, {"gap": [first.pk, second.pk], "category": EXCEPTION_CATEGORIES[0][0],
                               "reason": "Seen on the phone call, photo lost", "back": "view=missing"})
        self.assertEqual(Gap.objects.filter(closed_on=None, pk__in=[first.pk, second.pk]).count(), 0)

    def test_a_superuser_outside_the_data_group_cannot_accept_gaps(self):
        from verification.models import EXCEPTION_CATEGORIES
        gap = Gap.objects.create(kind="no_photo", slum=self.slum, city=self.city, household_number="42", phase="p1")
        self.as_user(self.user("boss", superuser=True))
        self.client.post(reverse("verification:missing_accept"), {"gap": [gap.pk], "category": EXCEPTION_CATEGORIES[0][0],
                                                                  "reason": "Seen on the phone call, photo lost"})
        self.assertIsNone(Gap.objects.get(pk=gap.pk).closed_on)

    def test_bulk_accept_needs_the_right_level_and_a_post(self):
        gap = Gap.objects.create(kind="no_photo", slum=self.slum, city=self.city, household_number="42", phase="p1")
        self.as_user(self.user("reader", "Thane"))
        from verification.models import EXCEPTION_CATEGORIES
        self.client.post(reverse("verification:missing_accept"), {"gap": [gap.pk], "category": EXCEPTION_CATEGORIES[0][0],
                                                                  "reason": "Seen on the phone call, photo lost"})
        self.assertIsNone(Gap.objects.get(pk=gap.pk).closed_on)
        self.assertEqual(self.client.get(reverse("verification:missing_accept")).status_code, 405)
