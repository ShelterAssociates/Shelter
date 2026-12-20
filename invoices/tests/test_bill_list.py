import datetime

from django.urls import reverse
from django.utils import timezone

from invoices.models import Invoice
from invoices.tests.test_dashboard import DashboardCase


class BillListTests(DashboardCase):
    def setUp(self):
        super().setUp()
        self.real = self.enter(bill_number="SK/1")
        self.trial = Invoice.objects.create(vendor=self.vendor, bill_number="TR/2", bill_date=datetime.date(2026, 12, 1),
                                            status="entered", is_practice=True, created_by=self.accounts, modified_by=self.accounts)
        self.copied = Invoice.objects.create(vendor=self.vendor, bill_number="OLD/3", bill_date=datetime.date(2026, 12, 15),
                                             status="entered", source="copied", created_by=self.accounts, modified_by=self.accounts)
        Invoice.objects.filter(pk=self.copied.pk).update(created_on=timezone.now() - datetime.timedelta(days=3))
        self.client.force_login(self.accounts)

    def numbers(self, **query):
        page = self.client.get(reverse("invoices:bills"), dict({"city": self.city.id}, **query))
        return [bill.bill_number for bill in page.context["page"]]

    def test_the_latest_added_bill_is_on_top(self):
        self.assertEqual(self.numbers(status=""), ["TR/2", "SK/1", "OLD/3"])

    def test_filter_by_where_the_bill_comes_from(self):
        self.assertEqual(self.numbers(source="trial"), ["TR/2"])
        self.assertEqual(self.numbers(source="page"), ["SK/1"])
        self.assertEqual(self.numbers(source="copied"), ["OLD/3"])

    def test_the_list_says_where_each_bill_comes_from(self):
        page = self.client.get(reverse("invoices:bills"), {"city": self.city.id, "status": ""})
        self.assertContains(page, "Old screen")
        self.assertContains(page, "Trial")
        self.assertContains(page, 'name="source"')
