"""The desk's browser helpers that can be tested without a browser, run with node."""

import os
import shutil
import subprocess
import unittest

from django.test import SimpleTestCase

HERE = os.path.join(os.path.dirname(__file__), "js")


@unittest.skipIf(shutil.which("node") is None, "node is not installed")
class BrowserHelperTests(SimpleTestCase):
    def test_house_numbers_match_whole_numbers_only(self):
        result = subprocess.run(["node", os.path.join(HERE, "match.test.js")], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(result.returncode, 0, result.stdout.decode())
