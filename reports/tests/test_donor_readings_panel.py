"""The editor's "From the records" panel: each reading of the records, newest first, with what it changed."""

from django.contrib.auth.models import User
from django.test import override_settings

from reports.models import DonorCardEvent
from reports.services import donor_history, donor_readings
from reports.services.donor_card import save_draft, seen_mark
from reports.tests.test_donor_autofill import AutofillCase
from verification.tests.support import DAY


@override_settings(DONOR_CARD_AUTOFILL=True)
class ReadingsPanelTests(AutofillCase):
    def setUp(self):
        super().setUp()
        self.house("1", listed=True, agreement=DAY(2026, 10, 2), p1=DAY(2026, 10, 9), completed=DAY(2026, 11, 5))
        self.house("2", listed=True, agreement=DAY(2026, 11, 2))
        self.fill()
        self.url = "/reports/donor-report/%d/readings/" % self.month.id
        self.client.force_login(self.checker)

    def another(self, number, day=28):
        self.house(number, listed=True, agreement=DAY(2026, 11, day))
        self.fill()

    def test_readings_newest_first_with_changes(self):
        self.another("3")

        shown, older = donor_readings.readings(self.month)

        self.assertFalse(older)
        self.assertEqual([(reading["first"], reading["changed"]) for reading in shown][0], (False, 1))
        row = shown[0]["rows"][0]
        self.assertEqual((row["before"], row["after"]), (2, 3))
        self.assertTrue(shown[-1]["first"])

    def test_first_reading_lists_every_number(self):
        shown, _ = donor_readings.readings(self.month)

        self.assertEqual(len(shown), 1)
        self.assertEqual(shown[0]["changed"], DonorCardEvent.objects.filter(monthly_report=self.month, kind="reading").count())
        names = [row["name"] for row in shown[0]["rows"]]
        self.assertIn("agreements · %s" % self.slum.name, names)

    def test_typed_box_marked(self):
        save_draft(self.month, {"values": {self.key("agreements"): "44"}}, seen_mark(self.month), self.checker)
        self.another("3")

        row = donor_readings.readings(self.month)[0][0]["rows"][0]

        self.assertEqual(row["typed"], 44)

    def test_paged_with_older_flag(self):
        self.another("3")
        self.another("4", day=29)

        shown, older = donor_readings.readings(self.month, most=2)

        self.assertEqual((len(shown), older), (2, True))

    def test_view_renders_the_panel(self):
        self.another("3")

        answer = self.client.get(self.url).json()

        self.assertIn("first reading", answer["html"])
        self.assertIn("2 → 3", answer["html"])
        self.assertFalse(answer["older"])

    def test_staff_only(self):
        self.client.force_login(User.objects.create_user("visitor", password="x"))

        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_names_are_escaped(self):
        donor_history.log_month(self.month, "reading", source="records", field=self.key("agreements"),
                                label="<b>bold</b>", before="2", after="5")

        html = self.client.get(self.url).json()["html"]

        self.assertNotIn("<b>bold</b>", html)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", html)

    @override_settings(DONOR_CARD_AUTOFILL=False)
    def test_switched_off_empty(self):
        self.assertEqual(donor_readings.readings(self.month), ([], False))
