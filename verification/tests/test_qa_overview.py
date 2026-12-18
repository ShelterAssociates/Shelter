"""The overview's waiting numbers agree with the lists and the emails about held houses."""

from verification.models import CHALLAN
from verification.services import decide, figures, mail

from verification.tests.qa_support import Base


class OverviewHeldTests(Base):
    def waiting(self):
        row, = figures.overview(self.data)["rows"]
        return dict(row["waiting"])

    def mailed(self):
        found = mail.due_items([(step, self.city.id) for step in mail.city_steps(self.city.id, None)], None)
        return sum(len(items) for (step, _), items in found.items() if step.name == "Data team")

    def test_overview_does_not_count_held_houses_as_waiting(self):
        self.assertEqual(self.waiting()["Data team"], self.mailed())
        challan = self.item(CHALLAN)
        decide.reject(self.data, challan.pk, challan.fingerprint, 1, points=["CH7"])
        self.assertEqual(self.waiting()["Data team"], self.mailed(),
                         "the overview still counts the house held by its sent-back challan as waiting for the data team")
