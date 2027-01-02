"""The invoice screens in a real browser (Playwright, Chromium, 1366x768). Off unless INVOICES_E2E=1; needs node and Playwright.

    INVOICES_E2E=1 python manage.py test invoices.tests.test_browser --settings=shelter.test_settings

The flows are in browser_flows.js next to this file; screenshots, downloads and each flow's JSON go to INVOICES_E2E_DIR.
"""

import datetime
import json
import os
import re
import subprocess
import unittest
from unittest import mock

import openpyxl
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from invoices import bills, money, requests
from invoices.compose import Picture
from invoices.models import BOTH, TRIAL, BillEntrySwitch, ChangeRequest, CheckRequest, Invoice, InvoiceHouse, KitItem, Vendor, VendorRate
from invoices.tests.avni_support import DAY
from invoices.tests.bill_support import BillCase
from invoices.tests.support import make_slum
from shelter.middleware import SESSION_DEVICE_KEY, SESSION_FINGERPRINT_KEY
from sponsor.models import Sponsor
from survey.models import Answer, Concept, Record
from verification.management.commands.seed_verification import seed
from verification.models import Event, Item

ON = os.environ.get("INVOICES_E2E") == "1"
UNMONITORED = Picture.unmonitored      # the cases patch it away
DIR = os.environ.get("INVOICES_E2E_DIR", "/tmp/claude-1000/s/603063798080/scratchpad/e2e2")
FLOWS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "browser_flows.js")
NODE_PATH = os.environ.get("NODE_PATH", os.path.expanduser("~/node_modules"))
MARKUP = "<b>bold</b><script>x</script><img src=x onerror=window.__xss=1>"
PIXEL = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
INDIAN = re.compile(r"^-?₹\d{1,2}(,\d\d)*,\d{3}\.\d{2}$|^-?₹\d{1,3}\.\d{2,4}$")


@unittest.skipUnless(ON, "set INVOICES_E2E=1 to drive the pages in a browser")
@override_settings(SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class Browser(StaticLiveServerTestCase, BillCase):
    """BillCase's city, committed (no wrapping transaction) so the live server sees it."""

    @classmethod
    def _databases_support_transactions(cls):
        return False

    def setUp(self):
        super().setUp()
        seed()
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.city))[0])
        self.client.force_login(self.accounts)
        session = self.client.session
        for key in (SESSION_FINGERPRINT_KEY, SESSION_DEVICE_KEY):
            session.pop(key, None)
        session.save()
        patcher = mock.patch("verification.services.monitoring.unmonitored_on_challan", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        os.makedirs(DIR, exist_ok=True)

    def drive(self, flow, **extra):
        config = dict(base=self.live_server_url, session=self.client.cookies["sessionid"].value, city=self.city.id,
                      vendor=self.vendor.id, navkar=self.navkar.id, cement=self.cement.id, bricks=self.bricks.id, pan=self.pan.id,
                      shots=DIR, markup=MARKUP, **extra)
        done = subprocess.run(["node", FLOWS, flow, json.dumps(config)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=300, env=dict(os.environ, NODE_PATH=NODE_PATH))
        line = next((row for row in done.stdout.splitlines() if row.startswith("RESULT ")), None)
        if line is None:
            self.fail("browser_flows.js {} gave no result:\n{}\n{}".format(flow, done.stdout[-2000:], done.stderr[-2000:]))
        result = json.loads(line[len("RESULT "):])
        with open(os.path.join(DIR, flow + ".json"), "w") as handle:
            json.dump(result, handle, indent=1, ensure_ascii=False)
        return result

    def clean(self, result, refusals=()):
        """No flow error, no JavaScript error, no failed request except the refusals a flow expects."""
        self.assertNotIn("error", result, result.get("error"))
        self.assertEqual(result["pageErrors"], [])
        self.assertEqual([line for line in result["console"] if "status of 4" not in line], [])
        self.assertEqual([row for row in result["failed"] if not any(word in row for word in refusals)], [])

    def entered(self, vendor, groups, number):
        """A bill entered the way the page enters it: the paper total equal to the system's."""
        data = self.form(vendor=vendor, groups=groups, bill_number=number)
        total = bills.build(dict(data), self.accounts, None, require_number=False)["figures"].system_total
        data["bill_total"] = str(total)
        return bills.save(data, self.accounts, finish=True)[0]

    def test_long_bill(self):
        """11 challans and 8 items: one closed row per material, the totals the server works out, no sideways scroll."""
        from invoices.tests.support import add_kit, add_rate, make_material
        extra = [make_material(name, "p1", "3", 10 + order) for order, name in enumerate(
            ("Sanala", "Ready-mix Plaster", "Wall putty", "Waterproofing", "Binding wire", "Nails 2 inch"))]
        for material in extra:
            add_rate(self.vendor, material, "45.50", "18", DAY(2026, 11, 1), self.admin)
            for kit_type in "ABCD":
                add_kit(self.city, kit_type, "p1", material, "2", DAY(2026, 12, 1), self.admin)
        for number in range(10):
            houses = []
            for index in range(3):
                uuid, house = "lb-{}-{}".format(number, index), str(600 + number * 3 + index)
                self.household(uuid, house)
                self.tracking(uuid, bricks=230 - 50 * index, cement=4 - index // 2,
                              kit=("Type A - 3 walls and 1 door wall", "Type B - 2 walls and 1 door wall", "Type C - 1 wall and 1 door wall")[index])
                self.paper("agreement", uuid, uuid, number=house)
                houses.append((uuid, house))
            challan = "lb-ch-{}".format(number)
            self.challan(challan, str(500 + number), [uuid for uuid, house in houses], day=DAY(2026, 12, 5))
            self.paper("challan", challan)
            for uuid, house in houses:
                self.paper("challan_house", challan, uuid, number=house)
        result = self.drive("longbill")
        self.clean(result)
        names = [row["name"] for row in result["materials"]]
        self.assertEqual(len(names), 8, names)
        self.assertEqual(result["lineCount"], 88)
        self.assertTrue(all(not row["open"] for row in result["materials"]), result["materials"])
        self.assertEqual(result["shownOpen"], [11] * 8)
        self.assertTrue(all(row["challans"] == "Total of 11 challans" for row in result["materials"]), result["materials"])
        self.assertTrue(all("total of 11 challans" in row["qty"] for row in result["materials"]), result["materials"])
        self.assertLess(result["itemsHeight"], 800, result["itemsHeight"])
        groups = [{"challan": "ch-1"}] + [{"challan": "lb-ch-{}".format(number)} for number in range(10)]
        figures = bills.build(self.form(groups=groups), self.accounts, None, require_number=False)["figures"]
        self.assertEqual(result["system"], money.rupees(figures.system_total))
        self.assertLessEqual(result["width"]["scroll"], result["width"]["client"])
        self.assertLessEqual(result["widthOpen"]["scroll"], result["widthOpen"]["client"])

    def baml_challan(self):
        self.household("hh-3", "430")
        self.tracking("hh-3", sponsor="BAML")
        self.challan("ch-3", "125", ["hh-3"])
        self.paper("challan", "ch-3")
        self.paper("challan_house", "ch-3", "hh-3", number="430")
        self.paper("agreement", "hh-3", "hh-3", number="430")

    def test_one_sponsor_per_bill(self):
        """Challan 123 is HDFCLife, 125 BAML: adding 123 shows Sponsor: HDFCLife at the top and moves 125 to Other sponsors;
        removing it brings 125 back."""
        self.baml_challan()
        result = self.drive("sponsors", first="Challan 123")
        self.clean(result)
        self.assertEqual(len(result["before"]["ready"]), 2, result["before"])
        self.assertTrue(any("Sponsor: BAML" in row for row in result["before"]["ready"]), result["before"])
        self.assertEqual(result["after"]["header"], "Sponsor: HDFCLife")
        self.assertEqual(result["after"]["ready"], [])
        self.assertTrue(any("Challan 125" in row and "BAML" in row for row in result["after"]["other"]), result["after"])
        self.assertEqual(len(result["removed"]["ready"]), 2, result["removed"])
        self.assertEqual(result["removed"]["header"], "")

    def test_houses_of_one_sponsor_from_a_mixed_challan(self):
        """With mixing allowed, challan 123 (415 HDFCLife, 416 BAML) offers each sponsor's houses; adding BAML's bills 416 only."""
        from invoices.models import CitySetting
        CitySetting.objects.filter(city=self.city).update(challan_one_sponsor=False)
        self.tracking("hh-2", bricks=200, cement=3, kit="Type B - 2 walls and 1 door wall", sponsor="BAML", uuid="tr-hh-2-b",
                      when=DAY(2026, 12, 6))
        result = self.drive("sponsors", first="BAML")
        self.clean(result)
        self.assertEqual(len(result["before"]["ready"]), 2, result["before"])
        self.assertEqual(result["after"]["header"], "Sponsor: BAML")
        self.assertTrue(all(row["numbers"].replace("\u00a0", " ") == "Case 2: 416" for row in result["lines"]), result["lines"])
        self.assertTrue(any("415" in row and "HDFCLife" in row for row in result["after"]["other"]), result["after"])

    def test_look(self):
        """Screenshots of the bill page for a design review."""
        self.clean(self.drive("look"), refusals=("save.json",))

    # 1 -------------------------------------------------------------------------------------------------------------

    def test_normal_bill(self):
        """Overview → + New invoice → Krupa's card → bill page: nothing on the bill until challan 123 is added, ₹ with Indian commas,
        rate ₹8.50, quantities with units; bill number and total typed; the difference says it matches; Ctrl+S enters it at
        /invoices/<id>/ and the challan stays on the bill."""
        Answer.objects.filter(record__external_id="tr-hh-1", question__name="Number of bricks given").update(value_number=23000)
        result = self.drive("normal")
        self.clean(result)
        self.assertTrue(result["desk"]["url"].endswith("/invoices/new/?city={}".format(self.city.id)), result["desk"]["url"])
        self.assertEqual(result["desk"]["heading"], "Which vendor's bill is on your desk?")
        self.assertIn(str(self.city), result["desk"]["cities"])
        self.assertIn("Ready to bill", result["desk"]["cards"][0])
        self.assertFalse(any(row["onBill"] for row in result["chipsBeforeAdd"]), result["chipsBeforeAdd"])
        self.assertTrue(any(not row["onBill"] and "Challan 123" in row["text"] for row in result["chipsBeforeAdd"]), result["chipsBeforeAdd"])
        self.assertTrue(any(state == "todo" and "Click Add on each ready challan" in text for state, text in result["todoBeforeAdd"]),
                        result["todoBeforeAdd"])
        self.assertTrue(any(row["onBill"] and "Challan 123" in row["text"] for row in result["chipsAtStart"]), result["chipsAtStart"])
        rows = {row["material"]: row for row in result["lines"]}
        self.assertEqual(rows["Bricks-230 Phase-1"]["rate"], "₹8.50")
        self.assertTrue(rows["Bricks-230 Phase-1"]["qty"].startswith("23,200 "), rows["Bricks-230 Phase-1"]["qty"])
        self.assertEqual(rows["Bricks-230 Phase-1"]["amount"], "₹2,07,060.00")
        self.assertEqual(rows["Bricks-230 Phase-1"]["toggle"], "2 houses")
        self.assertEqual(rows["Bricks-230 Phase-1"]["numbers"].replace("\u00a0", " "), "Case 1: 415 | Case 2: 416")
        self.assertTrue(rows["Cement-4 Bags Phase-1"]["qty"].startswith("7 "), rows["Cement-4 Bags Phase-1"]["qty"])
        names = [row["name"] for row in result["materials"]]
        self.assertEqual(len(names), len(set(names)), names)
        self.assertEqual(sorted(names), sorted(set(row["material"] for row in result["lines"])))
        self.assertTrue(all(not row["open"] and row["shown"] == 0 for row in result["materials"]), result["materials"])
        bricks = next(row for row in result["materialsOpen"] if row["name"] == "Bricks-230 Phase-1")
        self.assertEqual((bricks["open"], bricks["shown"], bricks["amount"], bricks["rate"]), (True, 1, "₹2,07,060.00", "₹8.50"))
        self.assertTrue(bricks["qty"].startswith("23,200 "), bricks["qty"])
        self.assertEqual(rows["Bricks-230 Phase-1"]["challan"], "Challan 123")
        self.assertTrue(all(row["inputs"] == 0 and row["detailHidden"] for row in result["lines"]))
        self.assertTrue(all(INDIAN.match(row["amount"]) for row in result["lines"]), [row["amount"] for row in result["lines"]])
        self.assertEqual(result["systemTotal"], "₹2,09,868.40")
        self.assertEqual(result["focusAtStart"], "inv-number")
        self.assertEqual(result["diff"]["text"], "Matches")
        self.assertIn("is-ok", result["diff"]["className"])
        self.assertTrue(all(state == "done" for state, text in result["todoBeforeEnter"]), result["todoBeforeEnter"])
        self.assertEqual(result["message"], "Bill entered.")
        popup = result["enteredPopup"]
        self.assertEqual((popup["title"], popup["back"], popup["stay"]), ("Bill entered", "Go to New invoice", "Stay on this bill"))
        self.assertIn("is entered: ₹", popup["text"])
        bill = Invoice.objects.get()
        self.assertEqual(bill.status, "entered")
        self.assertTrue(result["url"].endswith("/invoices/{}/".format(bill.id)), result["url"])
        self.assertTrue(any(row["onBill"] and "Challan 123" in row["text"] for row in result["chipsAfter"]), result["chipsAfter"])
        self.assertTrue(any(row["onBill"] and "Challan 123" in row["text"] for row in result["reopened"]["chips"]))
        self.assertEqual(result["reopened"]["enterText"], "Save changes (Ctrl+S)")
        self.assertLessEqual(result["clicks"], 4, "clicks from the Overview to an entered bill (New invoice, the vendor, Add, Enter)")

    def test_breadcrumb_names_the_page(self):
        """Home › Accounts › Invoices › New invoice › the vendor; a saved bill names its number."""
        result = self.drive("normal")
        self.assertEqual(result["breadcrumb"], "Home › Accounts › Invoices › New invoice › Shree Sai Krupa Enterprises")
        self.assertEqual(result["reopened"]["breadcrumb"],
                         "Home › Accounts › Invoices › All bills › Shree Sai Krupa Enterprises, bill SK/412")

    def test_primary_link_buttons_are_readable(self):
        """'+ New invoice' and 'Enter this vendor's bill' are links styled as blue buttons: their text must not take the
        button's colour."""
        result = self.drive("normal")
        for name, seen in result["colours"].items():
            self.assertTrue(seen["text"], name)
            self.assertNotEqual(seen["color"], seen["background"], name)
            self.assertEqual(seen["color"], "rgb(247, 248, 249)", name)

    def test_no_red_remarks_before_typing(self):
        """A fresh bill page shows no red problems before anything is typed: the checklist already lists what is left."""
        result = self.drive("normal")
        self.assertEqual([text for kind, text in result["remarksAtStart"] if "is-stop" in kind], [])
        self.assertTrue(any(state == "todo" and "Bill number" in text for state, text in result["todoAtStart"]))

    def test_remove_a_challan_and_add_it_back_and_open_its_houses(self):
        """Remove takes challan 123 off the bill into 'Ready to add' and empties the items; Add puts it back; the
        'N houses' toggle shows the house buttons."""
        result = self.drive("removeadd")
        self.clean(result)
        self.assertTrue(any(row["onBill"] and "Challan 123" in row["text"] for row in result["start"]))
        self.assertTrue(any(row["ready"] and "Challan 123" in row["text"] for row in result["afterRemove"]), result["afterRemove"])
        self.assertFalse(any(row["onBill"] and "Challan 123" in row["text"] for row in result["afterRemove"]))
        self.assertIn("Add a challan and its items appear here", result["itemsAfterRemove"])
        self.assertTrue(any(row["onBill"] and "Challan 123" in row["text"] for row in result["afterAdd"]), result["afterAdd"])
        self.assertEqual(len(result["linesAfterAdd"]), result["linesAtStart"])
        self.assertFalse(result["toggled"]["hidden"])
        self.assertTrue(result["toggled"]["visible"])
        self.assertEqual(sorted(result["toggled"]["houses"]), ["415 (230)", "416 (200)"])
        self.assertEqual(result["expanded"], "true")

    # 2 -------------------------------------------------------------------------------------------------------------

    def test_total_off_by_five_needs_a_reason(self):
        """A difference over ₹1: a reason box in plain words (no codes), the difference in red, an open checklist item;
        Ctrl+S opens the pop-up and the top message says why; entered once a reason is written."""
        result = self.drive("off5")
        self.clean(result, refusals=("save.json",))
        self.assertIn("differs", result["remarks"])
        self.assertNotRegex(result["remarks"], r"\bA\d+\b")
        self.assertTrue(result["reasonBox"])
        self.assertIn("is-off", result["diff"]["className"])
        self.assertTrue(any(state == "todo" and text.startswith("Reason for") for state, text in result["todoWithReason"]))
        self.assertTrue(result["popupVisible"])
        self.assertEqual(result["popupTitle"], "The bill is not entered yet")
        self.assertIn("differs", result["popup"])
        self.assertIn("differs", result["refusedMessage"])
        self.assertIn("/invoices/new/", result["urlAfterRefused"])
        self.assertTrue(any(state == "done" and text.startswith("Reason for") for state, text in result["todoAfterReason"]))
        self.assertEqual(result["entered"], "Bill entered.")
        self.assertEqual(Invoice.objects.get().status, "entered")

    def test_error_popup_shows_the_field(self):
        """Entering without a bill number: the pop-up lists it, the box is outlined with its error written under it,
        Show me closes the pop-up and puts the cursor in the box; typing clears the error."""
        result = self.drive("showme")
        self.clean(result, refusals=("save.json",))
        self.assertTrue(result["popupVisible"])
        self.assertIn("bill number", result["popup"].lower())
        self.assertIn("is-problem", result["problemField"])
        self.assertIn("bill number", result["fieldError"].lower())
        self.assertTrue(result["popupClosed"])
        self.assertEqual(result["focus"], "inv-number")
        self.assertNotIn("is-problem", result["afterTyping"]["cls"])
        self.assertEqual(result["afterTyping"]["errors"], 0)

    # 3 -------------------------------------------------------------------------------------------------------------

    def waiting_challan(self, photos=(), level=2):
        Item.objects.filter(kind="challan", record_uuid="ch-2").update(
            status="waiting", step_order=level, label="Challan 124", phase="p2", facts={"photos": [{"q": "Challan photo", "url": url} for url in photos]})

    def test_check_now_with_photos(self):
        """Navkar's challan 124 waits: Check now shows the challan, its houses, two photos and a green 'you can verify'
        box; Verify stays off until both photos are opened; verifying adds the challan to the bill."""
        self.waiting_challan(["https://app.avniproject.org/media/one.jpg", "https://app.avniproject.org/media/two.jpg"])
        with mock.patch("verification.services.photos.sign", return_value=PIXEL):
            result = self.drive("checknow")
        self.clean(result)
        self.assertIn("Waiting for checks", result["navkarCard"])
        self.assertTrue(any(row["waiting"] and "Challan 124" in row["text"] and "Waiting for Accounts" in row["text"] for row in result["chipsBefore"]))
        self.assertTrue(result["checkButton"])
        self.assertTrue(result["dialogVisible"], "the Check now dialog is not visible")
        self.assertIn("is-clear", result["blockers"]["className"])
        self.assertIn("124", result["dialog"])
        self.assertIn("415", result["dialog"])
        self.assertEqual(result["photos"], 2)
        self.assertTrue(result["verifyDisabledAtStart"])
        self.assertEqual(result["verifyDisabledAfterEach"], [True, False])
        self.assertEqual(result["message"], "Verified and added to this bill.")
        self.assertEqual(Item.objects.get(kind="challan", record_uuid="ch-2").status, "verified")
        self.assertTrue(result["dialogClosed"])
        self.assertTrue(any(row["onBill"] and "Challan 124" in row["text"] for row in result["chipsAfter"]), result["chipsAfter"])

    def test_check_now_at_accounts_1_leaves_it_to_accounts_2(self):
        """After the check the challan stays under Check before adding, waits for the next level and offers no Check now."""
        from verification.models import Step
        first = Step.objects.get(kind="challan", order=2)
        Step.objects.filter(pk=first.pk).update(name="Accounts 1")
        Step.objects.create(kind="challan", order=3, name="Accounts 2", group=first.group)
        self.waiting_challan(["https://app.avniproject.org/media/one.jpg"])
        with mock.patch("verification.services.photos.sign", return_value=PIXEL):
            result = self.drive("checknow")
        self.clean(result)
        self.assertEqual(result["message"], "Checked. The challan now waits for Accounts 2; it can be added after that.")
        row = [row for row in result["chipsAfter"] if "Challan 124" in row["text"]][0]
        self.assertTrue(row["waiting"])
        self.assertIn("Waiting for Accounts 2", row["text"])
        self.assertIn("a second person must do this one", row["text"])
        self.assertFalse(row["text"].endswith("Check now"))

    def test_check_now_shows_what_to_compare(self):
        """The dialog shows the challan number, date, phase and houses to compare with the photos."""
        self.waiting_challan(["https://app.avniproject.org/media/one.jpg"])
        with mock.patch("verification.services.photos.sign", return_value=PIXEL):
            result = self.drive("checknow")
        for wanted in ("124", "Phase 2", "415", "07-Dec"):
            self.assertIn(wanted, result["dialog"])

    def test_check_now_says_why_it_cannot_verify(self):
        """With Needs monitoring switched on for the Accounts level (off by default): a house on the challan has no
        monitoring visit, the dialog says so before anything is clicked, names the house, and Verify stays off even after
        every photo is opened; nothing is verified."""
        from verification.models import Step
        Step.objects.filter(kind="challan", order=2).update(needs_monitoring=True)
        self.waiting_challan(["https://app.avniproject.org/media/one.jpg"])
        with mock.patch("verification.services.photos.sign", return_value=PIXEL), \
                mock.patch("verification.services.monitoring.unmonitored_on_challan", return_value=["415"]):
            result = self.drive("checknow")
        self.clean(result)
        self.assertIn("is-blocked", result["blockers"]["className"])
        self.assertIn("monitoring visit", result["blockers"]["text"])
        self.assertIn("House 415", result["blockers"]["text"])
        self.assertTrue(all(result["verifyDisabledAfterEach"]), result["verifyDisabledAfterEach"])
        self.assertNotEqual(Item.objects.get(kind="challan", record_uuid="ch-2").status, "verified")

    def test_check_now_without_photo_and_a_note(self):
        """No photo: the dialog says so and Verify stays off; it is not the data team's turn, so a note can be left."""
        self.waiting_challan()
        result = self.drive("waiting")
        self.clean(result)
        self.assertTrue(result["dialogVisible"])
        self.assertIn("AVNI has no photo of this challan", result["dialog"])
        self.assertTrue(result["verifyDisabled"])
        self.assertTrue(result["closedByEscape"])
        self.assertFalse(result["askButton"])
        self.assertEqual(result["noteMessage"], "Note saved on challan 124.")
        self.assertEqual(Event.objects.get(kind="note").comment, "Please check before Friday")

    def test_ask_the_data_team_with_a_note(self):
        """An unverified challan, a house's agreement sent back and a visit nobody checked: no Check now; one dialog lists them
        all, ticked, with a note, and the row then says who asked and when."""
        self.waiting_challan(level=1)
        sent_back = timezone.make_aware(datetime.datetime(2026, 12, 30, 9, 0))
        Item.objects.filter(kind="agreement", household_uuid="hh-1").update(
            status="rejected", rejected_on=sent_back, info={"phases": {"p2": "2026-12-07"}})
        Item.objects.filter(kind="challan_house", record_uuid="ch-2").update(phase="p2")
        Item.objects.create(kind="monitoring", slum=self.slum, city=self.city, record_uuid="v-1", household_uuid="hh-1", status="waiting",
                            fingerprint="f", facts={"day": "2026-12-08", "phases": ["p2"]})
        with mock.patch.object(Picture, "unmonitored", UNMONITORED):
            result = self.drive("waiting")
        self.clean(result)
        self.assertFalse(result["checkButton"])
        self.assertEqual(result["askRows"], [["verify the challan", True],
                                             ["verify the agreement: house 415sent back to the field team on 30-Dec-2026", True],
                                             ["check the Phase 2 monitoring visit: house 415", True]])
        self.assertEqual(result["askButtonText"], "Ask data team to verify the challan, the agreement and check the Phase 2 monitoring visit")
        self.assertEqual(result["message"], "Asked the data team. The challan stays here until they have verified it.")
        self.assertEqual(CheckRequest.objects.count(), 3)
        self.assertEqual({check.note for check in requests.open_checks_for(self.admin)}, {"The vendor comes on Monday"})
        self.assertFalse(any("Ask data team" in text for text in result["afterReload"]), result["afterReload"])
        self.assertTrue(any("to verify the agreement: house 415 (sent back to the field team on 30-Dec-2026)" in text and "Waiting for the data team" in text for text in result["afterReload"]),
                        result["afterReload"])

    # 4 -------------------------------------------------------------------------------------------------------------

    def test_request_a_change(self):
        """Open the houses, click 415 (230): the dialog; Send flags the house and its line with ⚑."""
        result = self.drive("request")
        self.clean(result, refusals=("paid.json",))
        self.assertEqual(result["entered"], "Bill entered.")
        self.assertTrue(result["dialogVisible"], "the change-request dialog is not visible")
        self.assertIn("House 415", result["dialog"])
        self.assertEqual(result["sent"], "Sent to the data team.")
        self.assertIn("⚑", result["houseAfter"])
        self.assertIn("⚑", result["toggleAfter"])
        self.assertIn("still open with the data team", result["remarksAfter"])
        self.assertEqual(ChangeRequest.objects.get().asked_value, "200")
        self.assertEqual(Invoice.objects.get().status, "entered")

    def test_header_buttons_stay_on_one_row(self):
        """On an entered bill the header's buttons (History, Cancel bill, Save changes) keep one row at 1366 px."""
        result = self.drive("request")
        self.assertEqual(result["head"]["rows"], 1, result["head"])
        self.assertLessEqual(result["head"]["right"], 1366)

    # 5 -------------------------------------------------------------------------------------------------------------

    def paid_bill(self):
        bill = self.entered(self.vendor, [{"challan": "ch-1"}], "SK/412")
        bills.mark_paid(bill, self.accounts)
        return bill

    def test_paid_locks_the_page(self):
        """No Mark paid button for now; a bill already paid opens locked: the locked strip shows, every input and button
        on the bill is disabled, also after a reload; History lists the events."""
        result = self.drive("paid", bill_id=self.paid_bill().pk)
        self.clean(result)
        for state in (result["after"], result["afterReload"]):
            self.assertTrue(state["locked"])
            self.assertEqual(state["lockedText"], "Paid: this bill is locked.")
            self.assertTrue(all(entry.endswith(":true") for entry in state["disabled"]), state["disabled"])
            self.assertTrue(state["todoHidden"])
        self.assertEqual(result["ctrlSOnPaid"], "")
        self.assertTrue(result["historyVisible"])
        self.assertIn("Marked paid", result["history"])
        self.assertEqual(Invoice.objects.get().status, "paid")

    def test_save_that_bill_again(self):
        """House 416's material went to 417 after the bill; 416 has new material that waits until that bill is saved again."""
        saved = self.entered(self.vendor, [{"challan": "ch-1"}], "SK/500")
        giver, challan = Record.objects.get(external_id="tr-hh-2"), Record.objects.get(external_id="ch-1")
        self.household("hh-7", "417")
        self.tracking("hh-7", bricks=200, cement=3, kit="Type B - 2 walls and 1 door wall")
        Answer.objects.filter(record=giver, question__name__in=("Phase 1 delivery date (latest)", "Number of bricks given")).delete()
        self.answer(giver, "Phase 1 delivery date (latest)", day=DAY(2026, 12, 12))
        self.answer(giver, "Number of bricks given", number=70)
        self.answer(giver, "Is the material is shifted ?", coded="Yes, Within the Slum")
        self.answer(giver, "Date material shifted", day=DAY(2026, 12, 8))
        self.answer(giver, "Phase 1 material shifted to", text="hh-7")
        Answer.objects.filter(record=challan, value_text="hh-2").delete()
        self.answer(challan, "Households served", text="hh-7")
        self.challan("ch-new", "203", ["hh-2"], day=DAY(2026, 12, 12))
        self.paper("agreement", "hh-7", "hh-7", number="417")
        self.paper("challan_house", "ch-1", "hh-7", number="417")
        self.paper("challan", "ch-new")
        self.paper("challan_house", "ch-new", "hh-2", number="416")
        result = self.drive("saveAgain", bill_id=saved.pk)
        self.clean(result)
        self.assertEqual([row["waiting"] for row in result["before"]], [True], result["before"])
        self.assertIn("It is only saved when you save it", result["remarks"])
        self.assertIn("house 416 is no longer on it, house 417 is on it now and on this bill instead", result["remarks"])
        self.assertTrue(result["reopened"] and all("417" in " ".join(row[2]) and "416" not in " ".join(row[2]) for row in result["reopened"]), result["reopened"])
        self.assertEqual(result["button"], "Save changes (Ctrl+S)")
        self.assertEqual([row["waiting"] for row in result["after"]], [False], (result["message"], result["after"]))
        self.assertEqual(sorted(set(InvoiceHouse.objects.values_list("household_number", flat=True))), ["415", "417"])

    def test_one_delivery_or_two(self):
        """House 416's material went outside its slum; house 9 of the next slum has challan 123 of that day with the same counts."""
        giver, other = Record.objects.get(external_id="tr-hh-2"), make_slum(self.city, name="Next Nagar", code="NN1")
        self.answer(giver, "Is the material is shifted ?", coded="Yes, Outside the Slum")
        self.answer(giver, "Date material shifted", day=DAY(2026, 12, 8))
        for number, bricks in (("9", 200), ("10", 210)):
            uuid = "hh-n" + number
            self.household(uuid, number, slum=other)
            entry = self.tracking(uuid, bricks=bricks, cement=3, kit="Type B - 2 walls and 1 door wall")
            Record.objects.filter(pk=entry.pk).update(slum=other)
            self.paper("agreement", uuid, uuid, number=number)
            self.paper("challan_house", "ch-n", uuid, number=number)
        self.challan("ch-n", "123", ["hh-n9", "hh-n10"], slum=other)
        self.paper("challan", "ch-n")
        Item.objects.filter(household_uuid__startswith="hh-n").update(slum=other)
        Item.objects.filter(record_uuid="ch-n").update(slum=other)
        result = self.drive("answerPair", slum=str(self.slum))
        self.clean(result)
        self.assertEqual([row["ready"] for row in result["before"] if "Challan 123" in row["text"]], [True, True], result["before"])
        self.assertIn("Is it the same material? Until then house 416 is not on this bill", result["remarks"])
        self.assertEqual(result["choices"], ["Not answered yet", "The same material", "Two deliveries"])
        for step, there in (("unanswered", False), ("two", True), ("same", True), ("reopened", True)):
            self.assertTrue(result[step] and all("415" in row and ("416" in row) == there for row in result[step]), (step, result[step]))
        def next_slum(step):
            return [row["text"] for row in result[step] if "Next Nagar" in row["text"]]
        self.assertEqual(len(next_slum("afterSame")), 1)
        self.assertIn("House 10", next_slum("afterSame")[0])
        self.assertNotIn("9, 10", next_slum("afterSame")[0])
        self.assertEqual(result["kept"], "The same material")
        self.assertIn("Houses 9, 10", next_slum("afterTwo")[0], result["again"])
        saved = Invoice.objects.get()
        self.assertEqual((saved.status, [text.split(":")[0] for text in saved.reasons.values()]), ("entered", ["Two deliveries"]))

    def test_paid_bill_offers_no_cancel_to_an_accountant(self):
        """Only an administrator cancels a paid bill, so an accountant's paid bill shows History only."""
        result = self.drive("paid", bill_id=self.paid_bill().pk)
        self.assertEqual(result["after"]["buttons"], ["History"])
        self.assertEqual(result["afterReload"]["buttons"], ["History"])

    def test_history_times_are_local(self):
        """History shows India time, the same clock as 'saved HH:MM'."""
        result = self.drive("paid", bill_id=self.paid_bill().pk)
        shown = re.findall(r"(\d\d):(\d\d)", result["historyText"])[0]
        now = result["browserNow"].split(":")
        gap = abs((int(shown[0]) * 60 + int(shown[1])) - (int(now[0]) * 60 + int(now[1])))
        self.assertLessEqual(min(gap, 1440 - gap), 2, (result["historyText"], result["browserNow"]))

    # 6 -------------------------------------------------------------------------------------------------------------

    def test_cancel_needs_a_long_reason(self):
        """'short' is refused inside the dialog, which stays open; a real reason cancels and locks the page."""
        result = self.drive("cancel")
        self.clean(result)
        self.assertTrue(result["dialogVisible"])
        self.assertIn("Write why (at least 10 characters).", result["shortError"])
        self.assertTrue(result["stillOpen"])
        self.assertEqual(result["message"], "Cancelled.")
        self.assertTrue(result["locked"].startswith("Cancelled"), result["locked"])
        self.assertTrue(result["disabledNumber"])
        self.assertEqual(Invoice.objects.get().status, "cancelled")

    # 7 -------------------------------------------------------------------------------------------------------------

    def test_draft_autosaves_and_can_be_thrown_away(self):
        """The draft saves itself about 5 s after the bill number; leaving with unsaved changes asks; Throw away draft
        goes back to the desk."""
        result = self.drive("autosave")
        self.clean(result)
        self.assertTrue(result["firstSave"].startswith("Draft saved"), result["firstSave"])
        self.assertLess(result["savedAfterMs"], 9000)
        self.assertRegex(result["urlAfterSave"], r"/invoices/\d+/$")
        self.assertIn("Throw away draft", result["buttons"])
        self.assertEqual(result["afterTransport"], "Not saved yet")
        self.assertEqual(result["leaveDialog"], "beforeunload")
        self.assertTrue(result["discardVisible"])
        self.assertTrue(result["urlAfterDiscard"].endswith("/invoices/new/?city={}".format(self.city.id)), result["urlAfterDiscard"])
        self.assertEqual(result["deskHeading"], "Which vendor's bill is on your desk?")
        self.assertEqual(Invoice.objects.exclude(status="cancelled").count(), 0)

    # 8 -------------------------------------------------------------------------------------------------------------

    def test_bill_date(self):
        """Default is today as DD-MM-YYYY; 31-02-2026 gets a message; Ctrl+S does not save it and shows the date box."""
        import datetime

        result = self.drive("date")
        self.clean(result, refusals=("preview.json",))
        self.assertEqual(result["dateDefault"], datetime.date.today().strftime("%d-%m-%Y"))
        self.assertEqual(result["dateLabel"], "Bill date")
        self.assertTrue(result["blurMessage"], "no message for 31-02-2026")
        self.assertTrue(result["saveMessage"], "no message when saving with 31-02-2026")
        self.assertTrue(result["savePopup"])
        self.assertIn("is-problem", result["saveField"])
        self.assertFalse(Invoice.objects.exists())
        self.assertEqual(result["goodTitle"], "10-Dec-2026")

    def test_corrected_date_clears_the_message(self):
        result = self.drive("date")
        self.assertEqual(result["goodMessage"], "")

    def test_typing_a_date_shows_no_error_midway(self):
        """Typing 09-12-2026 key by key does not flash messages or send previews the server refuses."""
        result = self.drive("date")
        self.assertEqual(result["whileTyping"], [])
        self.assertEqual(result["failedWhileTyping"], [])

    def test_impossible_date_is_named(self):
        """31-02-2026 is written DD-MM-YYYY: the message says the day does not exist."""
        result = self.drive("date")
        self.assertNotIn("Write the bill date as DD-MM-YYYY", result["blurMessage"])
        self.assertIn("not a day of the calendar", result["blurMessage"])

    # 9 -------------------------------------------------------------------------------------------------------------

    def test_quick_transport_changes_keep_the_last(self):
        """Transport 100 (its answer held back 2.5 s), then 250, then 300: the totals end on 300."""
        result = self.drive("race")
        self.clean(result)
        self.assertGreaterEqual(result["delayed"], 1)
        figures = result["figures"]

        def number(text):
            return float(text.replace("₹", "").replace(",", ""))

        self.assertEqual(figures["transport"], "300")
        self.assertEqual(number(figures["charges"]), 300)
        self.assertAlmostEqual(number(figures["system"]), number(figures["subtotal"]) + number(figures["gst"]) + 300, places=2)

    # 10 ------------------------------------------------------------------------------------------------------------

    def test_names_are_shown_as_text(self):
        """Vendor and sponsor names with <b>, <script> and <img onerror> are shown literally on the desk, the bill page
        (header and breadcrumb), the bills list, the overview and the rates page."""
        self.vendor.name = "Krupa " + MARKUP
        self.vendor.save()
        Sponsor.objects.filter(pk=self.hdfc.pk).update(organization_name="HDFC " + MARKUP)
        named = Concept.objects.create(key="avni-markup-sponsor", name="AVNI " + MARKUP)
        Answer.objects.filter(record__external_id__in=["tr-hh-1", "tr-hh-2"], question__name="Select Sponsor Details").update(
            value_text="AVNI " + MARKUP, answer=named)
        result = self.drive("escaping")
        self.clean(result)
        self.assertEqual(result["entered"], "Bill entered.")
        for name, page in result["pages"].items():
            self.assertEqual((page["b"], page["img"], page["script"], page["xss"]), (0, 0, 0, 0), name)
        self.assertTrue(result["pages"]["desk"]["text"])
        self.assertTrue(result["pages"]["worksheet"]["head"])
        self.assertTrue(result["pages"]["worksheet"]["crumb"])
        self.assertTrue(result["pages"]["bills"]["text"])
        self.assertTrue(result["pages"]["rates"]["title"])

    def test_unmapped_sponsor_is_named(self):
        """The houses' AVNI sponsor is not mapped here: the sponsors box names it, not 'No sponsor in AVNI'."""
        named = Concept.objects.create(key="avni-unknown-sponsor", name="Tata Trusts")
        Answer.objects.filter(record__external_id__in=["tr-hh-1", "tr-hh-2"], question__name="Select Sponsor Details").update(
            value_text="Tata Trusts", answer=named)
        result = self.drive("escaping")
        self.assertNotIn("No sponsor in AVNI", result["pages"]["worksheet"]["sponsors"])
        self.assertIn("Tata Trusts", result["pages"]["worksheet"]["sponsors"])

    # 11 ------------------------------------------------------------------------------------------------------------

    def test_every_tab(self):
        """With a city: bills filters, houses to bill, each Excel download (200, opens), requests Withdraw and Accept AVNI,
        rates (GST select, rate and price together refused, price with GST saved), kits."""
        bill = self.entered(self.vendor, [{"challan": "ch-1"}], "SK/412")
        values = {"what": "quantity", "material": self.bricks.id, "asked_value": "200", "note": "Challan says 200 bricks"}
        requests.ask_change(self.accounts, bill, dict(values, house="hh-1"))
        rejected = requests.ask_change(self.accounts, bill, dict(values, house="hh-2", asked_value="180"))
        ChangeRequest.objects.filter(pk=rejected.pk).update(status="rejected", answer_note="The challan photo says 200")
        result = self.drive("tabs")
        self.clean(result)
        self.assertEqual([name for name, href in result["tabs"]],
                         ["Overview", "All bills", "Houses to bill", "Requests", "Vendors", "Materials and kits"])
        self.assertEqual(result["vendorsPage"], "Vendors of Navi Mumbai")
        self.assertEqual(result["bills"]["all"], 1)
        self.assertIn("status=counted", result["bills"]["entered"]["url"])
        self.assertIn("SK/412", result["bills"]["entered"]["rows"][0])
        self.assertIn("No bill matches", result["bills"]["trial"][0])
        self.assertEqual(result["bills"]["statusOptions"], ["", "counted", "entered", "paid", "draft", "cancelled"])
        self.assertIn("SK/412", result["bills"]["search"][0])
        self.assertTrue(any("124" in row and "Navkar" in row for row in result["toBill"]), result["toBill"])
        self.assertEqual(len(result["downloads"]), 7)
        self.assertEqual(sorted(set(result["downloadStatuses"].values())), [200])
        for entry in result["downloads"]:
            book = openpyxl.load_workbook(entry["file"])
            self.assertTrue(book.sheetnames, entry["name"])
        self.assertIn("Request withdrawn.", result["afterWithdraw"]["notes"])
        self.assertIn("Open (0)", result["afterWithdraw"]["open"])
        self.assertTrue(any(note.startswith("AVNI accepted") for note in result["afterAccept"]["notes"]), result["afterAccept"])
        self.assertEqual(result["afterAccept"]["acceptLeft"], 0)
        self.assertEqual(result["gstOptions"], ["0", "0.1", "0.25", "1", "1.5", "3", "5", "6", "7.5", "12", "18", "28"])
        self.assertEqual(result["gstSelected"], "18")
        self.assertIn("Type the rate or the price including GST, not both", result["bothWays"])
        self.assertIn("New rate saved; the earlier one stays in the history.", result["rateSaved"])
        self.assertEqual(result["withGst"], "= ₹354.00 with GST")
        self.assertTrue(any("305.0847" in row for row in result["rateRows"]), result["rateRows"])
        self.assertTrue(VendorRate.objects.filter(vendor=self.vendor, material=self.cement, rate="305.0847").exists())
        self.assertIn("New kit row saved.", result["kitMessage"])
        self.assertEqual(result["kitAfter"], result["kitBefore"] + 1)
        self.assertTrue(KitItem.objects.filter(city=self.city, kit_type="A", phase="p1", material=self.bricks).exists())

    # 12 ------------------------------------------------------------------------------------------------------------

    def test_fits_1366_by_768(self):
        """No horizontal scroll on any invoices page; on the bill page the sticky header never covers the box being
        typed in, stays in view at the bottom, and its buttons fit the width."""
        result = self.drive("viewport")
        self.clean(result)
        for name, size in result["pages"].items():
            self.assertLessEqual(size["scroll"], size["client"], name)
        self.assertEqual(result["covered"], {"inv-number": False, "inv-total": False, "inv-toilet": False})
        self.assertTrue(result["headVisibleAtBottom"])
        self.assertTrue(all(right <= 1366 for name, right in result["head"]), result["head"])

    def test_completed_material_not_given(self):
        """The overview's fourth tile opens its houses by keyboard; the list shows a skeleton, takes 42 as 42 and not 142,
        keeps its filters in the address and the Excel link, says when nothing matches or loading fails, shows a comment as
        text, and fits a phone; the bill page only notes the houses."""
        from invoices.models import InvoiceHouse, InvoiceLine
        from invoices.tests.support import make_material
        from mastersheet.models import ToiletConstruction

        def completed(number, day, comment="", door=None, first=DAY(2026, 9, 5)):
            ToiletConstruction.objects.create(slum=self.slum, household_number=number, agreement_date=DAY(2026, 9, 1), status="6",
                                              phase_one_material_date=first, phase_two_material_date=DAY(2026, 9, 9),
                                              phase_three_material_date=door, completion_date=day, comment=comment)
        completed("42", DAY(2026, 10, 1), MARKUP)
        completed("142", DAY(2026, 10, 2), "The family fitted its own door before the third phase came; " * 4)
        completed("86", DAY(2026, 10, 3), door=DAY(2026, 9, 20), first=None)
        completed("7", DAY(2019, 5, 1))
        door = make_material("Door", "p3", order=9)
        bill = Invoice.objects.create(vendor=self.vendor, bill_number="DR/9", bill_date=DAY(2026, 10, 3), status="entered",
                                      created_by=self.admin, modified_by=self.admin)
        line = InvoiceLine.objects.create(invoice=bill, material=door, slum=self.slum, phase="p3", rate="100", gst_percent="0",
                                          source="toilet")
        InvoiceHouse.objects.create(line=line, slum=self.slum, household_number="142", material=door, phase="p3", quantity=1,
                                    qty_source="kit")
        with mock.patch("invoices.dashboard.not_given_since", return_value=DAY(2025, 4, 1)):
            result = self.drive("notgiven")
        self.assertNotIn("error", result, result.get("error"))
        self.assertEqual(result["pageErrors"], [])
        self.assertEqual([row for row in result["console"] if "ERR_FAILED" not in row], [])
        self.assertEqual(result["tile"], "Completed, material not given3 houses1 has a bill for it · since Apr 2025")
        self.assertEqual(result["skeletons"], 36)
        self.assertEqual([row[1] for row in result["first"]["rows"]], ["42", "86", "142"])
        self.assertEqual(result["first"]["rows"][0][5], MARKUP)
        self.assertEqual(result["xss"], [False, 0])
        self.assertEqual(result["first"]["count"], "3 houses, 1 has a bill for it")
        self.assertEqual([row[1] for row in result["search"]["rows"]], ["42"])
        self.assertIn("house=42", result["search"]["file"])
        self.assertEqual(result["reloaded"]["rows"], result["search"]["rows"])
        self.assertEqual([row[1] for row in result["billed"]["rows"]], ["142"])
        self.assertEqual(result["billLink"], reverse("invoices:invoice", args=[bill.pk]))
        self.assertEqual([row[1] for row in result["every"]["rows"]], ["7", "42", "86", "142"])
        self.assertEqual((result["none"]["rows"], result["none"]["count"], result["clear"]), ([["No house matches."]], "0 houses", True))
        self.assertIn("could not be loaded", result["broken"]["rows"][0][0])
        self.assertEqual(len(result["again"]["rows"]), 4)
        self.assertEqual(result["note"], [["inv-remark is-remark", "Completed, Phase 1 not given: house 86. No Phase 1 to bill for it."
                                           "Only a note: the whole list is on the Invoices overview."]])
        for name in ("overviewWidth", "listWidth", "phoneList"):
            self.assertLessEqual(result[name]["scroll"], result[name]["client"], name)

    # Bill entry switch, vendors and rates, menu -----------------------------------------------------------------

    def test_trial_line_and_kind(self):
        """Switch on trial: no trial banner on the overview or the bill; the new bill says New bill, trial."""
        BillEntrySwitch.objects.update_or_create(pk=1, defaults={"mode": TRIAL})
        result = self.drive("trialline")
        self.clean(result)
        self.assertEqual((result["overviewBanner"], result["worksheetBanner"]), (0, 0))
        self.assertEqual(result["kind"], "New bill, trial")

    def test_make_real(self):
        """A trial bill, after the switch moves to Both live: the banner offers Make this a real bill; it becomes entered."""
        BillEntrySwitch.objects.update_or_create(pk=1, defaults={"mode": TRIAL})
        trial = self.entered(self.vendor, [{"challan": "ch-1"}], "TR/1")
        BillEntrySwitch.objects.update_or_create(pk=1, defaults={"mode": BOTH})
        result = self.drive("makereal", trial=trial.pk)
        self.clean(result)
        self.assertEqual(result["kindBefore"], "Bill TR/1, trial")
        self.assertIn("make this trial bill real, or delete it", result["realTitle"])
        self.assertIn("inv-real", result["buttons"])
        self.assertIn("inv-delete", result["buttons"])
        self.assertNotIn("inv-paid", result["buttons"])
        self.assertEqual(result["kindAfter"], "Bill TR/1, entered")
        self.assertTrue(result["realHidden"])
        trial.refresh_from_db()
        self.assertFalse(trial.is_practice)

    def test_vendors_and_rates(self):
        """Add a vendor and switch it off; add a material; stop a rate from today."""
        self.accounts.is_superuser = True
        self.accounts.save()
        result = self.drive("setup")
        self.clean(result)
        self.assertEqual(result["vendorsTitle"], "Vendors of Navi Mumbai")
        self.assertRegex(result["landedOn"], r"^/invoices/rates/\d+/\?added=1$")
        self.assertEqual(result["state"], "Switched off")
        self.assertFalse(Vendor.objects.get(name="Om Traders").is_active)
        self.assertEqual(len(result["material"]), 1)
        self.assertEqual(result["inUseTitle"], "Rates in use today ({})".format(result["ratesToday"] - 1))
        self.assertEqual(result["stoppedTitle"], "Stopped (1)")

    def test_menu_badges(self):
        """The accountant's menu: the Accounts section, Trial on the new overview and New invoice."""
        result = self.drive("menu")
        self.clean(result)
        self.assertIn("Accounts", result["labels"])
        self.assertIn(["New invoice", "Trial"], result["items"])
        self.assertIn(["Invoices overview", "Trial"], result["items"])
        self.assertIn(["Invoices overview", ""], result["items"])

    def test_edit_quantities(self):
        """Navkar's kit pan changed from 1 to 3 on the bill: the reason is asked before it counts; entered and reopened."""
        result = self.drive("editqty")
        self.clean(result)
        self.assertTrue(result["editVisible"])
        self.assertTrue(any(text.startswith("415") and "kit 1" in text for text in result["inputs"]), result["inputs"])
        self.assertIn("Type what each house got", result["note"])
        self.assertIn("cannot be changed on the bill, correct them in AVNI", result["note"])
        self.assertEqual(result["columns"][0], "House")
        self.assertTrue(any(name.startswith("Pan") for name in result["columns"]), result["columns"])
        self.assertTrue(result["cancelVisible"])
        self.assertEqual(result["stillFocused"], "hh-1:{}".format(self.pan.id))
        self.assertIn("3", result["totalsAfter"])
        self.assertTrue(result["changedCell"])
        self.assertIn("1 change not saved yet", result["summary"])
        self.assertIn("kit 1 → 3", result["dialog"])
        self.assertIn("Choose the reason", result["okWithoutReason"])
        self.assertIn("Bill entered", result["message"])
        invoice = Invoice.objects.get(bill_number="NV/77")
        house = invoice.lines.get(material=self.pan).houses.get()
        self.assertEqual((str(house.quantity), house.change_reason), ("3.000", "Paper shows 3 pans"))
        self.assertTrue(any("changed from kit 1 to 3" in text for text in result["remarks"]), result["remarks"])
        pan = next(line for line in result["reopened"] if line["material"].startswith("Pan"))
        self.assertEqual((pan["qty"], pan["toggle"]), ("3 Nos", "1 house · changed"))
        self.assertIn("415 (3*)", pan["houses"])

    def test_rates_from_excel(self):
        """The popup after adding a vendor, the format download, an upload checked row by row, then saved."""
        import openpyxl
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "Rates"
        sheet.append(["Material", "Phase", "Unit", "Rate before GST", "Price with GST", "GST %", "From"])
        sheet.append(["Cement-4 Bags Phase-1", "Phase 1", "", 374, None, 18, None])
        sheet.append(["Door frame", "Phase 3", "Nos", 1000, None, 18, None])
        sheet.append(["Bricks-230 Phase-1", "Phase 1", "", 8.5, None, 5, None])
        path = os.path.join(DIR, "upload.xlsx")
        book.save(path)
        result = self.drive("rateupload", upload=path)
        self.clean(result)
        self.assertIn("is added. Now its materials and rates", result["popup"])
        self.assertTrue(result["popupHidden"])
        self.assertTrue(result["formatName"].startswith("rates-format-shree-sai-krupa-enterprises-"))
        self.assertEqual(result["checkTitle"], "Check before saving: upload.xlsx")
        self.assertIn("New rate · ▲ 10.0%", result["check"][0])
        self.assertIn("New material (Phase 3 (door))", result["check"][1])
        self.assertIn("No change", result["check"][2])
        self.assertIn("2 rates saved from upload.xlsx, 1 without change.", result["saved"])
        self.assertTrue(any(row.startswith("Door frame") for row in result["rows"]), result["rows"])

    def desk_papers(self):
        """Challan 124 waiting at the Data level with two photos, its house 415 and the agreement of 415 waiting too."""
        self.accounts.groups.add(Group.objects.get(name="Data"))
        photos = {"photos": [{"q": "Challan photo", "url": "https://app.avniproject.org/media/one.jpg"}]}
        challan = Item.objects.get(kind="challan", record_uuid="ch-2")
        Item.objects.filter(pk=challan.pk).update(status="waiting", step_order=1, label="Challan 124", phase="p2", facts=photos)
        Item.objects.filter(kind="challan_house", record_uuid="ch-2").update(status="waiting", step_order=1, facts={})
        Item.objects.filter(kind="agreement", household_uuid="hh-1").update(status="waiting", step_order=1, facts={
            "photos": [{"q": "Agreement front", "url": "https://app.avniproject.org/media/front.jpg"}]})
        household = reverse("verification:household", args=[self.slum.id, "415"])
        return challan, household

    def test_desk_verify_is_direct_and_verify_all_lists_switches(self):
        """On the desk, Verify on the challan step passes the challan and its house at once, without a question;
        Verify all lists every paper with a switch on, and only those left on are verified."""
        challan, household = self.desk_papers()
        with mock.patch("verification.services.photos.sign", return_value=PIXEL):
            result = self.drive("vfdesk", household=household, challan=challan.pk)
        self.clean(result)
        self.assertEqual(result["askedOnVerify"], 0)
        self.assertEqual(Item.objects.get(kind="challan_house", record_uuid="ch-2").status, "verified")
        self.assertEqual(Item.objects.get(pk=challan.pk).step_order, 2)
        challan, household = self.desk_papers()
        session = self.client.session
        for key in (SESSION_FINGERPRINT_KEY, SESSION_DEVICE_KEY):
            session.pop(key, None)
        session.save()
        with mock.patch("verification.services.photos.sign", return_value=PIXEL):
            result = self.drive("vfall", household=household, challan=challan.pk)
        self.clean(result)
        self.assertTrue(result["allOn"])
        self.assertEqual(len(result["list"]), 3, result["list"])
        self.assertTrue(result["button"].startswith("Verify 2 switched on"), result["button"])
        statuses = {item.kind: item.status for item in Item.objects.filter(record_uuid__in=["ch-2", "hh-1"])}
        self.assertEqual(statuses["challan_house"], "verified")
        self.assertEqual(statuses["agreement"], "waiting")
