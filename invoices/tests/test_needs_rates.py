from django.urls import reverse

from invoices import compose, desk
from invoices.models import VendorRate
from invoices.tests.test_dashboard import TODAY, DashboardCase


class NeedsRatesTests(DashboardCase):
    def setUp(self):
        super().setUp()
        from django.db import models
        models.QuerySet(VendorRate).filter(vendor=self.navkar).delete()

    def test_a_challan_without_rates_waits_for_rates(self):
        groups = compose.ready(self.city, self.navkar, TODAY)
        self.assertEqual(len(groups), 1)
        group = groups[0]
        self.assertEqual((group["state"], group["waiting_codes"], group["houses_to_bill"]), ("waiting", ["A12"], 1))
        self.assertIn("Phase 2", group["waiting"][0])
        self.assertEqual(group["house_numbers"], ["415"])

    def test_the_card_says_rates_are_needed(self):
        card = next(card for card in desk.build_cards(self.city, TODAY) if card["vendor"] == self.navkar)
        self.assertEqual((card["state"], card["needs_rates"]), ("waiting", 1))
        self.client.force_login(self.accounts)
        page = self.client.get(reverse("invoices:new"), {"city": self.city.id})
        self.assertContains(page, "1 challan needs rates")
        self.assertContains(page, reverse("invoices:rates_vendor", args=[self.navkar.pk]))

    def test_the_bill_page_lists_it_with_the_reason(self):
        self.client.force_login(self.accounts)
        data = self.client.get(reverse("invoices:ready_json"), {"vendor": self.navkar.pk, "city": self.city.id}).json()
        group = data["groups"][0]
        self.assertEqual(group["state"], "waiting")
        self.assertTrue(group["needs_rates"])
        self.assertIn("rates for Phase 2", ", ".join(group["waits_for"]))
