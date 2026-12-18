"""The review pop-up's data for a challan: the challan and its house lines, with the slum."""

import datetime

from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE

from verification.tests.qa_support import Base


class ChallanBundleTests(Base):
    def setUp(self):
        super().setUp()
        self.household("hh-43", "43", "Asha Jadhav")
        self.toilet("hh-43", p1=datetime.date(2026, 12, 5))
        self.challan("ch-2", number="400", houses=("hh-42", "hh-43"), phase="Phase 2")
        self.refresh()

    def test_challan_bundle_reviews_only_the_challan_and_its_house_lines(self):
        data = self.item_data(self.item(CHALLAN, "ch-2"))
        self.assertEqual(data["item"]["kind"], CHALLAN)
        lines = [house["line"] for house in data["houses"]]
        self.assertEqual([line["kind"] for line in lines], [CHALLAN_HOUSE, CHALLAN_HOUSE])
        self.assertEqual(sorted(line["house"] for line in lines), ["42", "43"])
        self.assertEqual({line["label"].split(" on challan ")[1] for line in lines}, {"400"},
                         "only lines of this challan, never of challan 351")
        for house in data["houses"]:
            self.assertEqual(set(house) & {"line", "agreement", "factsheet", "monitoring"},
                             {"line", "agreement", "factsheet", "monitoring"})

    def test_slum_name_is_on_the_challan_and_every_line(self):
        data = self.item_data(self.item(CHALLAN, "ch-2"))
        self.assertEqual(data["item"]["slum"], "Lokmanya Nagar")
        self.assertEqual(data["item"]["slum_id"], self.slum.id)
        for house in data["houses"]:
            self.assertEqual(house["line"]["slum"], "Lokmanya Nagar")

    def test_a_house_line_or_agreement_alone_carries_the_slum(self):
        for kind in (CHALLAN_HOUSE, AGREEMENT):
            item = self.item(kind, household_uuid="hh-42") if kind == AGREEMENT else self.item(kind, "ch-1")
            data = self.item_data(item)
            self.assertEqual(data["item"]["slum"], "Lokmanya Nagar", kind)

    def test_a_challan_rejected_shows_its_lines_held_and_not_decidable(self):
        self.decide(self.item(CHALLAN, "ch-2"), "reject", points=["CH7"])
        data = self.item_data(self.item(CHALLAN, "ch-2"))
        self.assertTrue(all(house["line"]["held"] for house in data["houses"]))
        self.assertTrue(all(not house["line"]["can"]["decide"] for house in data["houses"]))
        self.assertFalse(data["houses"][0]["agreement"]["held"], "an agreement is never held by a challan")

    def test_the_decide_answer_of_a_rejected_challan_has_no_house_lines_to_decide(self):
        response = self.decide(self.item(CHALLAN, "ch-2"), "reject", points=["CH7"])
        item = self.json_of(response)["item"]
        self.assertEqual(item["status_name"], "Sent back")
        self.assertFalse(item["can"]["decide"])

