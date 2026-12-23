"""The donor card editor's marks for changed numbers, Seen and the From the records box, in a real browser.

Off unless DONOR_E2E=1; needs node and Playwright:

    DONOR_E2E=1 python manage.py test reports.tests.test_donor_browser --settings=shelter.test_settings
"""

import json
import os
import subprocess
import unittest

from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings

from reports.tests.test_donor_autofill import AutofillCase
from shelter.middleware import SESSION_DEVICE_KEY, SESSION_FINGERPRINT_KEY
from verification.tests.support import DAY

ON = os.environ.get("DONOR_E2E") == "1"
DIR = os.environ.get("DONOR_E2E_DIR", "/tmp/donor-e2e")
FLOWS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "donor_browser_flows.js")
NODE_PATH = os.environ.get("NODE_PATH", os.path.expanduser("~/node_modules"))


@unittest.skipUnless(ON, "set DONOR_E2E=1 to drive the editor in a browser")
@override_settings(SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False, DONOR_CARD_AUTOFILL=True)
class Browser(StaticLiveServerTestCase, AutofillCase):
    """AutofillCase's project, committed (no wrapping transaction) so the live server sees it."""

    @classmethod
    def _databases_support_transactions(cls):
        return False

    def setUp(self):
        super().setUp()
        self.house("1", listed=True, agreement=DAY(2026, 10, 2), p1=DAY(2026, 10, 9), completed=DAY(2026, 11, 5))
        self.house("2", listed=True, agreement=DAY(2026, 11, 2))
        self.fill()
        self.house("3", listed=True, agreement=DAY(2026, 11, 28))
        self.fill()
        os.makedirs(DIR, exist_ok=True)

    def session_of(self, user):
        self.client.force_login(user)
        session = self.client.session
        for key in (SESSION_FINGERPRINT_KEY, SESSION_DEVICE_KEY):
            session.pop(key, None)
        session.save()
        return self.client.cookies["sessionid"].value

    def drive(self, flow, user):
        config = dict(base=self.live_server_url, session=self.session_of(user), month=self.month.id,
                      field=self.key("agreements"), shots=DIR)
        done = subprocess.run(["node", FLOWS, flow, json.dumps(config)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=300, env=dict(os.environ, NODE_PATH=NODE_PATH))
        line = next((row for row in done.stdout.splitlines() if row.startswith("RESULT ")), None)
        if line is None:
            self.fail("donor_browser_flows.js {} gave no result:\n{}\n{}".format(flow, done.stdout[-2000:], done.stderr[-2000:]))
        result = json.loads(line[len("RESULT "):])
        self.assertNotIn("error", result, result.get("error"))
        self.assertEqual(result["pageErrors"], [])
        self.assertEqual([row for row in result["console"] if "status of 4" not in row], [])
        return result

    def test_data_team_sees_the_mark_and_marks_it_seen(self):
        result = self.drive("checker", self.checker)

        self.assertTrue(result["before"]["outlined"])
        self.assertTrue(result["before"]["note"].startswith("Changed from 2 to 3 on"), result["before"])
        self.assertIn("1 change to see", result["before"]["status"])
        self.assertTrue(result["before"]["summary"])
        self.assertEqual(result["after"], {"outlined": False, "noteHidden": True, "summary": False, "status": "Ready to check"})
        self.assertIn("2 → 3", result["readings"])
        self.assertIn("first reading", result["readings"])
        self.assertTrue(result["afterReload"]["noteHidden"])

    def test_other_staff_see_the_mark_without_buttons(self):
        staff = User.objects.create_user("office", password="x", is_staff=True)

        result = self.drive("staff", staff)

        self.assertTrue(result["outlined"])
        self.assertTrue(result["note"].startswith("Changed from 2 to 3 on"), result)
        self.assertEqual(result["seenButtons"], 0)
