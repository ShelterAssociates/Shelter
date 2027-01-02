"""Forged values in addresses and posts never reach a query as they are."""
from django.test import SimpleTestCase

from utils import day_range
from utils.asked import as_id, plain_text, texts


class AskedTests(SimpleTestCase):
    def test_ids(self):
        self.assertEqual([as_id(one) for one in ("12", 12, " 7 ", "²", "١", "-1", "1.0", "", None, "9" * 30, "a", [1])],
                         [12, 12, 7] + [None] * 9)

    def test_text(self):
        self.assertEqual([plain_text(one) for one in ("a\x00b", "a\ud800b", " a\r\nb ", "\u200b", None)], ["ab", "ab", "a\nb", "", ""])
        self.assertEqual(plain_text("क्\u200dष"), "क्\u200dष")

    def test_lists(self):
        self.assertEqual([texts(one) for one in (["a", 1, None], 1, "ab", None, {"a": 1})], [["a"], [], [], [], []])

    def test_a_forged_year_filters_nothing(self):
        for asked in ({"cycle": "fy-²²²²-27"}, {"fy": "²²²²"}, {"fy": "²²²²-27"}, {"cycle": "fy-٢٠٢٦-27"}):
            self.assertEqual(day_range.read(asked)["cycle"], "", asked)
