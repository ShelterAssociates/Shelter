from django.urls import reverse

from invoices import api
from invoices.models import CheckRequest
from invoices.tests.bill_support import BillCase
from verification.models import Item


class WaitingReasonTests(BillCase):
    def ready(self):
        self.client.force_login(self.accounts)
        self.accounts.groups.add(*self.admin.groups.all())
        from django.contrib.auth.models import Group
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.city))[0])
        data = self.client.get(reverse("invoices:ready_json"), {"vendor": self.vendor.pk, "city": self.city.id}).json()
        return {group["challan"]["number"]: group for group in data["groups"] if group["challan"]}

    def test_blocks_say_why_and_who_acts(self):
        blocks = api.blocks(["A3", "A4", "A4", "A6", "A14", "A14", "A14"])
        self.assertEqual(blocks[0], {"text": "Challan not verified", "who": "Check now, or ask the data team", "team": "you"})
        self.assertEqual(blocks[1]["text"], "2 house lines on the challan not verified")
        self.assertIn("data team corrects", blocks[2]["who"])
        self.assertEqual(blocks[3]["text"], "No quantity for 3 house items")
        sponsor = api.blocks(["A22", "A22"])[0]
        self.assertEqual(sponsor["text"], "No sponsor in AVNI for 2 houses")
        self.assertIn("data team picks the sponsor in AVNI", sponsor["who"])

    def test_a_waiting_challan_lists_its_reasons_and_whether_it_was_asked(self):
        Item.objects.filter(kind="challan", record_uuid="ch-1").update(status="waiting")
        group = self.ready()["123"]
        self.assertEqual(group["state"], "waiting")
        self.assertEqual(group["blocks"][0]["text"], "Challan not verified")
        self.assertFalse(any(paper["asked"] for paper in group["papers"]))
        CheckRequest.objects.create(item=Item.objects.get(kind="challan", record_uuid="ch-1"), vendor=self.vendor,
                                    asked_by=self.accounts)
        group = self.ready()["123"]
        self.assertTrue(all(paper["asked"] for paper in group["papers"]), group["papers"])
        self.assertTrue(group["asked_on"])
