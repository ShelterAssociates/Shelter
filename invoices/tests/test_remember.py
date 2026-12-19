from django.contrib.auth.models import Group
from django.urls import reverse

from invoices import compose
from invoices.api import group_json
from invoices.tests.support import make_city, sanitation_city
from invoices.tests.test_dashboard import TODAY, DashboardCase


class CityChoiceTests(DashboardCase):
    def setUp(self):
        super().setUp()
        self.pune = sanitation_city(make_city("Pune"))
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.pune))[0])
        self.client.force_login(self.accounts)

    def chosen(self, **query):
        return self.client.get(reverse("invoices:dashboard"), query).context["city"]

    def test_pune_is_the_first_choice(self):
        self.assertEqual(self.chosen(), self.pune)

    def test_the_last_city_comes_back_after_signing_in_again(self):
        self.assertEqual(self.chosen(city=self.city.id), self.city)
        kept = self.client.cookies["invoices_city"].value
        self.client.logout()
        self.client.force_login(self.accounts)
        self.client.cookies["invoices_city"] = kept
        self.assertEqual(self.chosen(), self.city)

    def test_a_remembered_city_the_user_lost_falls_back_to_pune(self):
        self.client.cookies["invoices_city"] = str(self.city.id)
        self.accounts.groups.remove(Group.objects.get(name=str(self.city)))
        self.assertEqual(self.chosen(), self.pune)


class BillSearchTests(DashboardCase):
    def setUp(self):
        super().setUp()
        self.bill = self.enter()
        self.client.force_login(self.accounts)

    def found(self, **query):
        query.setdefault("city", self.city.id)
        return [bill.pk for bill in self.client.get(reverse("invoices:bills"), query).context["page"]]

    def test_search_finds_a_bill_by_house_number_vendor_or_slum(self):
        self.assertEqual(self.found(q="415"), [self.bill.pk])
        self.assertEqual(self.found(q="sai krupa"), [self.bill.pk])
        self.assertEqual(self.found(q=self.bill.lines.first().slum.name[:5]), [self.bill.pk])
        self.assertEqual(self.found(q="999"), [])

    def test_the_last_filters_come_back_and_can_be_cleared(self):
        self.found(status="paid", q="415")
        response = self.client.get(reverse("invoices:bills"), {"city": self.city.id})
        self.assertRedirects(response, reverse("invoices:bills") + "?city={}&status=paid&q=415".format(self.city.id),
                             fetch_redirect_response=False)
        self.found(status="")
        self.assertEqual(self.client.get(reverse("invoices:bills"), {"city": self.city.id}).status_code, 200)


class HouseNumberTests(DashboardCase):
    def test_challans_carry_their_house_numbers_in_order(self):
        groups = compose.ready(self.city, self.vendor, TODAY)
        self.assertEqual(group_json(groups[0])["house_numbers"], ["415", "416"])

    def test_houses_to_bill_lists_the_numbers(self):
        self.client.force_login(self.accounts)
        self.assertContains(self.client.get(reverse("invoices:to_bill"), {"city": self.city.id}), "415, 416")


class BillKindTests(DashboardCase):
    def test_a_new_bill_says_so_and_a_saved_one_shows_its_number(self):
        self.client.force_login(self.accounts)
        new = self.client.get(reverse("invoices:worksheet", args=[self.vendor.id]))
        self.assertContains(new, "New bill")
        self.assertContains(new, "adding a new bill")
        saved = self.client.get(reverse("invoices:invoice", args=[self.enter().pk]))
        self.assertContains(saved, "Bill SK/412, entered")
        self.assertContains(saved, "‹ All bills")
        self.assertEqual(saved.context["title"], "Bill SK/412")
        self.assertEqual(saved.context["crumbs"][1][0], "All bills")
