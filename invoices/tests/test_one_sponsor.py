from invoices import api, bills, compose
from invoices.models import CitySetting
from invoices.tests.bill_support import BILL_DAY, BillCase
from invoices.tests.support import DAY


class OneSponsorCase(BillCase):
    def setUp(self):
        super().setUp()
        from django.contrib.auth.models import Group
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.city))[0])
        self.tracking("hh-2", bricks=200, cement=3, kit="Type B - 2 walls and 1 door wall", sponsor="BAML",
                      uuid="tr-hh-2-b", when=DAY(2026, 12, 6))

    def codes(self, groups):
        draft = bills.build(self.form(groups=groups), self.accounts, None, require_number=False, today=BILL_DAY)
        return {remark.code: remark for remark in draft["remarks"]}, draft

    def challan_123(self):
        return {g["challan"]["number"]: g for g in compose.ready(self.city, self.vendor, BILL_DAY)}["123"]

    def mixed_allowed(self):
        CitySetting.objects.filter(city=self.city).update(challan_one_sponsor=False)


class OneSponsorPerChallanTests(OneSponsorCase):
    def setUp(self):
        super().setUp()
        CitySetting.objects.update_or_create(city=self.city, defaults={"challan_one_sponsor": True})

    def test_by_default_a_challan_may_hold_several_sponsors(self):
        CitySetting.objects.filter(city=self.city).delete()
        self.assertFalse(compose.one_sponsor(self.city))
        self.assertTrue(CitySetting.objects.create(city=self.city) and not CitySetting.objects.get(city=self.city).challan_one_sponsor)

    def test_when_on_a_challan_of_two_sponsors_waits(self):
        group = self.challan_123()
        self.assertEqual(group["state"], "waiting")
        self.assertIn("A29", group["waiting_codes"])
        self.assertEqual(api.blocks(group["waiting_codes"])[0]["text"], "Houses of more than one sponsor on this challan")
        found, draft = self.codes([{"challan": "ch-1"}])
        self.assertEqual(found["A29"].kind, "stop")

    def test_when_on_a_challan_is_billed_whole(self):
        with self.assertRaises(bills.Refused) as refused:
            self.codes([{"challan": "ch-1", "houses": ["hh-1"]}])
        self.assertIn("billed whole", refused.exception.message)


class MixedChallanTests(OneSponsorCase):
    def setUp(self):
        super().setUp()
        self.mixed_allowed()

    def test_a_mixed_challan_lists_its_sponsors(self):
        group = self.challan_123()
        self.assertNotIn("A29", group.get("waiting_codes", []))
        sponsors = api.group_json(group)["sponsors"]
        self.assertEqual([(item["name"], item["houses"]) for item in sponsors], [("BAML", ["416"]), ("HDFCLife", ["415"])])

    def test_the_whole_mixed_challan_on_one_bill_stops(self):
        found, draft = self.codes([{"challan": "ch-1"}])
        self.assertEqual(found["A28"].kind, "stop")
        self.assertIn("BAML", found["A28"].text)
        self.assertIn("HDFCLife", found["A28"].text)

    def test_the_houses_of_one_sponsor_are_billed(self):
        found, draft = self.codes([{"challan": "ch-1", "houses": ["hh-1"]}])
        self.assertNotIn("A28", found)
        self.assertEqual({house["number"] for line in draft["lines"] for house in line["houses"]}, {"415"})

    def test_houses_not_on_the_challan_are_refused(self):
        with self.assertRaises(bills.Refused):
            self.codes([{"challan": "ch-1", "houses": ["hh-9"]}])


class OneSponsorPerBillTests(OneSponsorCase):
    def test_two_challans_of_different_sponsors_stop(self):
        self.mixed_allowed()
        self.household("hh-3", "430")
        self.tracking("hh-3", sponsor="BAML")
        self.challan("ch-3", "125", ["hh-3"])
        self.paper("challan", "ch-3")
        self.paper("challan_house", "ch-3", "hh-3", number="430")
        self.paper("agreement", "hh-3", "hh-3", number="430")
        found, draft = self.codes([{"challan": "ch-1", "houses": ["hh-1"]}, {"challan": "ch-3"}])
        self.assertEqual(found["A28"].kind, "stop")
        found, draft = self.codes([{"challan": "ch-1", "houses": ["hh-2"]}, {"challan": "ch-3"}])
        self.assertNotIn("A28", found)


class SavedSubsetTests(OneSponsorCase):
    def test_a_saved_bill_keeps_the_houses_it_took(self):
        self.mixed_allowed()
        data = self.form(groups=[{"challan": "ch-1", "houses": ["hh-1"]}])
        data["bill_total"] = str(bills.build(dict(data), self.accounts, None, require_number=False, today=BILL_DAY)["figures"].system_total)
        bill = bills.save(data, self.accounts, finish=True, today=BILL_DAY)[0]
        groups, picks = bills.stored_groups(bill)
        self.assertEqual(groups, [{"challan": "ch-1", "houses": ["hh-1"]}])


class SplitAcrossBillsTests(OneSponsorCase):
    def test_the_other_sponsors_houses_go_on_a_second_bill(self):
        self.mixed_allowed()
        data = self.form(groups=[{"challan": "ch-1", "houses": ["hh-2"]}], bill_number="BAML/1")
        data["bill_total"] = str(bills.build(dict(data), self.accounts, None, require_number=False, today=BILL_DAY)["figures"].system_total)
        bills.save(data, self.accounts, finish=True, today=BILL_DAY)
        group = self.challan_123()
        self.assertEqual(group["state"], "ready")
        self.assertEqual([(item["name"], item["houses"]) for item in api.group_json(group)["sponsors"]], [("HDFCLife", ["415"])])
        found, draft = self.codes([{"challan": "ch-1", "houses": ["hh-1"]}])
        self.assertNotIn("A1", found)
        self.assertEqual({house["number"] for line in draft["lines"] for house in line["houses"]}, {"415"})
