"""Forged filters, notes and posts are refused in words or ignored, never a server error."""
import io
import json

import openpyxl
from django.urls import reverse

from verification.models import CHALLAN, Event
from verification.services import decide, report
from verification.tests.test_list_dates import DateCase


class ForgedValueTests(DateCase):
    def used(self, name, **query):
        answer = self.client.get(reverse("verification:" + name), dict(query, format="xlsx"))
        return dict(openpyxl.load_workbook(io.BytesIO(answer.content))["Filters used"].iter_rows(min_row=2, values_only=True))

    def post(self, name, data, *args):
        return self.client.post(reverse("verification:" + name, args=args), json.dumps(data), content_type="application/json")

    def test_filters(self):
        self.client.raise_request_exception = False
        for name, query in (("queue_json", {"city": "²"}), ("queue_json", {"slum": "²", "format": "xlsx"}), ("queue_json", {"slum": "9" * 30}),
                            ("queue_json", {"page": "²"}), ("queue_json", {"q": "a\x00"}), ("tasks", {"tab": "all", "city": "²"}),
                            ("tasks", {"tab": "all", "who": "a\x00"}), ("missing", {"q": "a\x00"}), ("missing", {"house": "a\x00", "format": "xlsx"}),
                            ("challans", {"number": "a\x00"}), ("challans", {"cycle": "fy-²²²²-27"}), ("records_json", {"uuids": "a\x00,b"})):
            self.assertEqual(self.client.get(reverse("verification:" + name), query).status_code, 200, (name, query))
        self.assertEqual(self.client.get(reverse("verification:photo_json"), {"item": "²"}).status_code, 400)

    def test_posts(self):
        item = self.item(CHALLAN, "ch-1")
        self.client.raise_request_exception = False
        for data in ({"action": "verify", "seen": 1}, {"action": "verify", "step_order": "²"}, {"action": "reject", "points": 1, "comment": "a\x00"}):
            self.assertIn(self.post("decide_json", data, item.pk).status_code, (200, 400, 403, 409), data)
        for data in ({"items": 1}, {"items": [{"id": "²"}]}):
            self.assertEqual(self.post("verify_json", data).status_code, 400, data)

    def test_a_note_is_cleaned_and_has_a_limit(self):
        item, user = self.item(CHALLAN, "ch-1"), self.user("boss_notes", superuser=True)
        decide.note(user, item.pk, "a\x00b\ud800c")
        self.assertEqual(Event.objects.filter(item=item, kind="note").latest("id").comment, "abc")
        with self.assertRaises(decide.Refused):
            decide.note(user, item.pk, "x" * (decide.MOST_TEXT + 1))

    def test_a_slum_of_another_city_is_not_named(self):
        slum = self.item(CHALLAN, "ch-1").slum
        self.assertEqual(self.used("queue_json", tab=CHALLAN, slum=slum.pk)["Slum"], slum.name)
        self.client.force_login(self.user("pune", "Data", "ulb:Pune"))
        self.assertEqual(self.used("queue_json", tab=CHALLAN, slum=slum.pk)["Slum"], "Outside your cities")
        words = list(self.used("missing", slum=slum.pk).values())
        self.assertIn("Outside your cities", words)
        self.assertNotIn(slum.name, words)

    def test_formulas_behind_a_tab_stay_text(self):
        self.assertEqual(report.safe(["\t=1+1", "\r=1", "plain", 5]), ["'\t=1+1", "'\r=1", "plain", 5])

