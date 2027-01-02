"""The desk's copy of the register's "Households served" rule against answers the rule itself gave (register_rule/compare.py)."""

import json

from django.test import SimpleTestCase

from sanitation_desk.services import register, rule_history
from sanitation_desk.tests.register_rule import compare


class RuleCasesTests(SimpleTestCase):
    def test_every_reason_is_the_rules_own(self):
        with open(compare.KEPT) as handle:
            kept = json.load(handle)
        self.assertGreaterEqual(len(kept), 100)
        for number, one in enumerate(kept):
            self.assertEqual(compare.by_desk(one), one["reasons"], number)

    def test_the_fingerprint_is_of_the_rule_the_cases_were_made_with(self):
        self.assertEqual(rule_history.PORTED[register.FORM_UUID]["question:7f153327-8ded-47f7-9820-60d9832c28a8"],
                         "d9ca5b8332e237426c984c2bdb621e0a655691d295e57d311a1870bd2b6a9dd8")
