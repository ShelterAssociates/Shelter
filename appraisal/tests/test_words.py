"""Both languages say the same things, with the same gaps to fill."""

import re

from django.test import SimpleTestCase

from appraisal.words import TEXTS


class WordsTests(SimpleTestCase):
    def test_every_text_is_there_in_both_languages_with_the_same_gaps(self):
        for name, (english, marathi) in TEXTS.items():
            self.assertTrue(english and marathi, name)
            self.assertEqual(sorted(re.findall(r"{(\w+)}", english)), sorted(re.findall(r"{(\w+)}", marathi)), name)
            if name != "other_language":
                self.assertRegex(marathi, "[\u0900-\u097f]", name)
