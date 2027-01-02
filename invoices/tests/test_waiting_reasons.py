from django.urls import reverse

from invoices import api, checks
from invoices.models import CheckRequest
from invoices.tests.bill_support import BillCase
from verification.management.commands.seed_verification import seed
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
        waits = {"waits": "waiting for the data team"}
        stops = [checks.remark(code, "", **(waits if code in ("A3", "A4") else {})) for code in (
            "A3", "A4", "A4", "A6", "A14", "A14", "A14")]
        blocks = api.blocks(stops)
        self.assertEqual(blocks[0], {"text": "Challan: waiting for the data team", "who": "Ask the data team to check it first",
                                     "team": "data"})
        self.assertEqual(blocks[1]["text"], "2 house lines on the challan: waiting for the data team")
        self.assertEqual([(block["who"], block["team"]) for block in api.blocks(stops, can_check=True)[:2]], [("Check now", "you")] * 2)
        self.assertIn("data team corrects", blocks[2]["who"])
        self.assertEqual(blocks[3]["text"], "No quantity for 3 house items")
        self.assertEqual(api.blocks([checks.remark("A3", "")])[0]["text"], "Challan: its phase is not known")
        sponsor = api.blocks([checks.remark("A22", "")] * 2)[0]
        self.assertEqual(sponsor["text"], "No sponsor in AVNI for 2 houses")
        self.assertIn("data team picks the sponsor in AVNI", sponsor["who"])

    def test_a_waiting_challan_lists_its_reasons_and_whether_it_was_asked(self):
        seed()
        Item.objects.filter(kind="challan", record_uuid="ch-1").update(status="waiting")
        group = self.ready()["123"]
        self.assertEqual(group["state"], "waiting")
        self.assertEqual(group["blocks"][0]["text"], "Challan: waiting for the data team")
        self.assertFalse(any(paper["asked"] for paper in group["papers"]))
        CheckRequest.objects.create(item=Item.objects.get(kind="challan", record_uuid="ch-1"), vendor=self.vendor,
                                    asked_by=self.accounts)
        group = self.ready()["123"]
        self.assertTrue(all(paper["asked"] for paper in group["papers"]), group["papers"])
        self.assertEqual([(row["text"], row["asked_by"]) for row in group["asks"]], [("verify the challan", self.accounts.username)])
        self.assertTrue(group["asks"][0]["asked_on"])
