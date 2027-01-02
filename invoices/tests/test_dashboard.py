import datetime
from decimal import Decimal as D

from django.contrib.auth.models import Group
from django.urls import reverse

from invoices import bills, dashboard, desk
from invoices.models import CitySetting, Invoice
from invoices.tests.bill_support import BillCase
from invoices.tests.support import DAY

TODAY = DAY(2026, 12, 12)


class DashboardCase(BillCase):
    def setUp(self):
        super().setUp()
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.city))[0])

    def enter(self, **fields):
        fields.setdefault("bill_total", str(bills.build(self.form(**fields), self.accounts, today=TODAY)["figures"].system_total))
        return bills.save(self.form(**fields), self.accounts, finish=True, today=TODAY)[0]


class FigureTests(DashboardCase):
    def test_tiles_count_entered_and_paid_bills_only(self):
        bills.mark_paid(self.enter(), self.accounts, TODAY, TODAY)
        bills.save(self.form(vendor=self.navkar, groups=[{"challan": "ch-2"}], bill_number="DRAFT"), self.accounts, today=TODAY)
        figures = dashboard.figures(self.accounts, self.city, DAY(2026, 12, 1), TODAY)
        self.assertEqual((figures["billed"]["count"], figures["paid"]["count"], figures["unpaid"]["count"]), (1, 1, 0))
        self.assertEqual(figures["billed"]["amount"], D("6646.16"))
        self.assertEqual([item["text"] for item in figures["for_you"] if "Draft" in item["text"]],
                         ["Draft DRAFT · Navkar Hardware and Trading"])

    def test_practice_and_cancelled_bills_count_nowhere(self):
        CitySetting.objects.filter(city=self.city).update(stage=1)
        self.enter()
        CitySetting.objects.filter(city=self.city).update(stage=2)
        bills.cancel(self.enter(bill_number="X2"), self.accounts, "Entered against the wrong vendor")
        figures = dashboard.figures(self.accounts, self.city, DAY(2026, 12, 1), TODAY)
        self.assertEqual((figures["billed"]["count"], figures["unpaid"]["count"]), (0, 0))

    def test_unpaid_oldest_days_and_by_vendor(self):
        self.enter()
        figures = dashboard.figures(self.accounts, self.city, DAY(2026, 12, 1), TODAY)
        self.assertEqual((figures["unpaid"]["count"], figures["unpaid"]["oldest_days"]), (1, 2))
        self.assertEqual([(row["vendor"], row["unpaid"]) for row in figures["by_vendor"]],
                         [("Shree Sai Krupa Enterprises", D("6646.16"))])

    def test_by_sponsor_adds_up_to_the_bills(self):
        bill = self.enter(transport="100")
        bill = Invoice.objects.get(pk=bill.pk)
        figures = dashboard.figures(self.accounts, self.city, DAY(2026, 12, 1), TODAY)
        self.assertEqual(sum(row["amount"] for row in figures["by_sponsor"]), bill.bill_total)
        self.assertEqual(figures["by_sponsor"][0]["houses"], 2)

    def test_six_months_of_billed_and_paid(self):
        bills.mark_paid(self.enter(), self.accounts, TODAY, TODAY)
        months = dashboard.figures(self.accounts, self.city, DAY(2026, 12, 1), TODAY)["months"]
        self.assertEqual(len(months), 6)
        self.assertEqual((months[-1]["label"], months[-1]["billed"], months[-1]["paid"]), ("Dec", D("6646.16"), D("6646.16")))


class DeskTests(DashboardCase):
    def test_cards_ready_first_with_expected_amount(self):
        cards = desk.cards(self.city, TODAY)
        self.assertEqual([(card["vendor"].name, card["state"]) for card in cards][:2],
                         [("Shree Sai Krupa Enterprises", "ready"), ("Navkar Hardware and Trading", "ready")])
        krupa = cards[0]
        self.assertEqual((krupa["houses_ready"], krupa["challans_ready"], krupa["expected"]), (2, 1, D("6646.16")))

    def test_waiting_vendor_and_vendor_with_nothing(self):
        from verification.models import Item
        Item.objects.filter(kind="challan", record_uuid="ch-2").update(status="waiting")
        cards = {card["vendor"].name: card for card in desk.cards(self.city, TODAY)}
        self.assertEqual((cards["Navkar Hardware and Trading"]["state"], cards["Navkar Hardware and Trading"]["challans_waiting"]),
                         ("waiting", 1))


class ReviewCountTests(DashboardCase):
    def test_unpaid_download_counts_each_open_request_once(self):
        import io

        import openpyxl

        from invoices import downloads, requests
        bill = self.enter()
        requests.ask_change(self.accounts, bill, {"house": "hh-1", "what": "quantity", "material": self.bricks.id,
                                                  "asked_value": "200"})
        self.assertGreater(bill.lines.count(), 1)
        book = openpyxl.load_workbook(io.BytesIO(downloads.workbook("unpaid", self.city, TODAY)[1]))
        header, *rows = book.active.iter_rows(values_only=True)
        self.assertEqual([row[header.index("Open requests")] for row in rows], [1])

    def test_ready_tile_counts_each_house_once(self):
        self.client.force_login(self.accounts)
        response = self.client.get(reverse("invoices:dashboard"), {"city": self.city.id})
        houses = {uuid for card in desk.cards(self.city, datetime.date.today()) for uuid in card["house_ids"]}
        self.assertEqual(response.context["ready_houses"], len(houses))

    def test_paid_and_cancelled_change_the_modified_time(self):
        bill = self.enter()
        before = Invoice.objects.get(pk=bill.pk).modified_on
        bills.mark_paid(bill, self.accounts)
        self.assertGreater(Invoice.objects.get(pk=bill.pk).modified_on, before)


class CityListTests(DashboardCase):
    def test_only_cities_with_the_sanitation_programme_are_offered(self):
        from invoices.access import cities_for
        from invoices.tests.support import make_city, sanitation_city
        sangli, pune = make_city("Sangli"), sanitation_city(make_city("Pune"))
        self.assertEqual({str(city) for city in cities_for(self.admin)}, {str(self.city), "Pune"})
        self.assertNotIn(sangli, cities_for(self.admin))


class CardCacheTests(DashboardCase):
    def test_cards_are_kept_until_a_bill_changes(self):
        from django.core.cache import caches
        from django.test import override_settings

        with override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
                                       "invoices": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                                                    "LOCATION": "invoices-test"}}):
            caches["invoices"].clear()
            first = desk.cards(self.city, TODAY)
            self.assertEqual(desk.cards(self.city, TODAY)[0]["houses_ready"], first[0]["houses_ready"])
            self.enter()
            after = {card["vendor"].name: card for card in desk.cards(self.city, TODAY)}
            self.assertEqual(after["Shree Sai Krupa Enterprises"]["state"], "none")


class PageTests(DashboardCase):
    def test_dashboard_desk_and_tabs_render(self):
        self.client.force_login(self.accounts)
        for name in ("dashboard", "new", "bills", "to_bill", "downloads", "requests", "vendors", "materials", "kits"):
            response = self.client.get(reverse("invoices:" + name), {"city": self.city.id})
            self.assertEqual(response.status_code, 200, name)
            self.assertNotContains(response, " onclick=")
        self.assertContains(self.client.get(reverse("invoices:dashboard"), {"city": self.city.id}),
                            "Old overview and download (archive)")
        self.assertContains(self.client.get(reverse("invoices:new"), {"city": self.city.id}),
                            "Which vendor's bill is on your desk?")


class CacheKeyTests(DashboardCase):
    def test_the_cards_key_is_safe_for_every_cache_backend(self):
        from django.core.cache.backends.base import memcache_key_warnings
        self.enter()
        key = desk.stamp(self.city, TODAY)
        self.assertEqual(list(memcache_key_warnings(key)), [])
        self.assertLessEqual(len(key), 100)
