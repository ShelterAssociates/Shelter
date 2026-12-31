"""House numbers compare alike on the server and in the plugin: both sides check the same file of examples."""

import hashlib
import json
import os

from django.test import SimpleTestCase

from mastersheet.sheet.legacy import normalize_household_number
from qgis_link.numbers import match_key

EXAMPLES = os.path.join(os.path.dirname(__file__), "house_numbers.json")
# Changing the examples changes this value. Then copy the file and the value to the plugin's repository too.
EXAMPLES_SHA256 = "b2ab56a33702af24039a79f58ad70e14c09413623037956aef9e706adf37f149"


def examples():
    with open(EXAMPLES, "rb") as handle:
        return handle.read()


class HouseNumberTests(SimpleTestCase):
    def test_shared_examples(self):
        self.assertEqual(hashlib.sha256(examples()).hexdigest(), EXAMPLES_SHA256)
        for value, expected in json.loads(examples().decode("utf-8")):
            self.assertEqual(match_key(value), expected, repr(value))

    def test_a_raised_digit_is_no_error(self):
        self.assertEqual(match_key("35\u00b2"), "35\u00b2")
        self.assertEqual(match_key("\uff13\uff15\u00b2"), "\uff13\uff15\u00b2")

    def test_a_drawn_house_meets_its_mastersheet_row(self):
        """The mastersheet strips zeros its own way ('0035/2' -> '35/2'), so both spellings must give one key."""
        for value, expected in json.loads(examples().decode("utf-8")):
            if isinstance(value, str) and value.strip():
                self.assertEqual(match_key(normalize_household_number(value)), expected, repr(value))
