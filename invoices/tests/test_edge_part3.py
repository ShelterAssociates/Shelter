"""Edge cases and security probes for invoices part 3: JSON endpoints, requests, rate cards, kits and the direct check."""

import json
import re
from decimal import Decimal as D
from unittest import mock

from django.contrib.auth.models import Group, Permission
from django.test import Client, SimpleTestCase
from django.urls import reverse

from invoices import money, suggest
from invoices.models import ChangeRequest, CheckRequest, Invoice, KitItem, Material, VendorRate
from invoices.tests.avni_support import DAY
from invoices.tests.bill_support import BillCase
from invoices.tests.support import make_city, make_slum, make_user, make_vendor
from invoices.tests.test_suggest import draft
from verification.management.commands.seed_verification import seed
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, VERIFIED, WAITING, Item
from verification.tests.support import Case as VerificationCase

INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc\s*=)[^>]*>", re.IGNORECASE)
INLINE_HANDLER = re.compile(r"<[^>]*\son[a-z]+\s*=", re.IGNORECASE)
JSON_BLOCK = re.compile(r'<script type="application/json".*?</script>', re.DOTALL)
MARKUP = "<script>alert(1)</script>"

GET_ROUTES = ("vendors_json", "ready_json", "toilet_json")
POST_ROUTES = ("preview_json", "save_json", "request_json", "check_request_json")
BILL_POST_ROUTES = ("paid_json", "unpaid_json", "cancel_json", "discard_json")


class EdgeCase(BillCase):
    def setUp(self):
        super().setUp()
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.city))[0])
        self.pune = make_city("Pune")
        self.pune_slum = make_slum(self.pune, "Pune Nagar", "PN1")
        self.pune_vendor = make_vendor(self.pune, "Pune Traders")
        self.stranger = make_user("pune-acc", "Account", "Pune")
        self.data = make_user("anita", "Data", str(self.city))
        self.data.user_permissions.add(Permission.objects.get(codename="can_view_mastersheet"))
        self.client.raise_request_exception = False
        self.client.force_login(self.accounts)

    def post(self, name, data, raw=None, **kwargs):
        content = raw if raw is not None else json.dumps(data)
        return self.client.post(reverse("invoices:" + name, kwargs=kwargs), content, content_type="application/json")

    def get(self, name, **params):
        return self.client.get(reverse("invoices:" + name), params)

    def total(self):
        return self.post("preview_json", self.form()).json()["figures"]["system_total"]

    def save(self, **fields):
        return self.post("save_json", self.form(**fields)).json()["invoice"]

    def entered(self):
        return self.post("save_json", dict(self.form(bill_total=self.total()), finish=True)).json()["invoice"]

    def ask(self, bill, **fields):
        values = {"id": bill["id"], "house": "hh-1", "what": "quantity", "material": self.bricks.id,
                  "asked_value": "200", "note": "Challan says 200"}
        values.update(fields)
        return self.post("request_json", values)

    def every_url(self, bill_id, request_id):
        """(method, url) of every invoices route."""
        gets = [reverse("invoices:" + name) for name in GET_ROUTES + ("new", "requests", "rates", "kits")]
        gets += [reverse("invoices:history_json", args=[bill_id]), reverse("invoices:invoice", args=[bill_id]),
                 reverse("invoices:rates_vendor", args=[self.vendor.id]), reverse("invoices:kits_city", args=[self.city.id])]
        posts = [reverse("invoices:" + name) for name in POST_ROUTES]
        posts += [reverse("invoices:" + name, args=[bill_id]) for name in BILL_POST_ROUTES]
        posts += [reverse("invoices:request_action_json", args=[request_id, "withdraw"]),
                  reverse("invoices:request_action_json", args=[request_id, "accept"])]
        return [("get", url) for url in gets] + [("post", url) for url in posts]


class AccessTests(EdgeCase):
    def setUp(self):
        super().setUp()
        self.bill = self.save()
        self.change = self.ask(self.bill).json()["request"]

    def test_signed_out_gets_401_json_or_the_login_page_on_every_url(self):
        self.client.logout()
        for method, url in self.every_url(self.bill["id"], self.change["id"]):
            response = getattr(self.client, method)(url, "{}", content_type="application/json") if method == "post" \
                else self.client.get(url)
            if url.endswith(".json"):
                self.assertEqual((url, response.status_code), (url, 401))
                self.assertIn("error", response.json())
            else:
                self.assertEqual((url, response.status_code), (url, 302))
                self.assertIn("login", response["Location"])
        answer = self.client.post(reverse("invoices:answer_request", args=[self.change["id"]]), {"action": "corrected"})
        self.assertEqual(answer.status_code, 302)
        self.assertEqual(ChangeRequest.objects.get().status, "open")

    def test_data_team_user_is_refused_on_every_url(self):
        self.client.force_login(self.data)
        for method, url in self.every_url(self.bill["id"], self.change["id"]):
            response = getattr(self.client, method)(url, "{}", content_type="application/json") if method == "post" \
                else self.client.get(url)
            self.assertEqual((url, response.status_code), (url, 403))
        self.assertEqual(Invoice.objects.get().status, "draft")

    def test_inactive_accountant_is_signed_out_everywhere(self):
        self.accounts.is_active = False
        self.accounts.save()
        for method, url in self.every_url(self.bill["id"], self.change["id"]):
            response = getattr(self.client, method)(url, "{}", content_type="application/json") if method == "post" \
                else self.client.get(url)
            self.assertIn((url, response.status_code), [(url, 401), (url, 302), (url, 403)])

    def test_accountant_of_another_city_cannot_act_on_the_bill(self):
        self.client.force_login(self.stranger)
        for name in BILL_POST_ROUTES:
            response = self.post(name, {"reason": "Cancelled by someone else"}, pk=self.bill["id"])
            self.assertEqual((name, response.status_code), (name, 403))
        self.assertEqual(self.client.get(reverse("invoices:history_json", args=[self.bill["id"]])).status_code, 403)
        self.assertEqual(self.ask(self.bill).status_code, 403)
        self.assertEqual(Invoice.objects.get().status, "draft")

    def test_accountant_of_another_city_cannot_save_over_the_bill(self):
        self.client.force_login(self.stranger)
        response = self.post("save_json", self.form(id=self.bill["id"], version=self.bill["version"], transport="999"))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Invoice.objects.get().transport, D("0"))

    def test_accountant_of_another_city_cannot_withdraw_or_accept_a_request(self):
        self.client.force_login(self.stranger)
        for action in ("withdraw", "accept"):
            response = self.post("request_action_json", {"reason": "not mine"}, pk=self.change["id"], action=action)
            self.assertEqual((action, response.status_code), (action, 403))
        self.assertEqual(ChangeRequest.objects.get().status, "open")

    def test_request_without_a_bill_cannot_be_withdrawn_by_another_city(self):
        """A request with no bill (made in the admin) is still guarded by its slum's city."""
        loose = ChangeRequest.objects.create(slum=self.slum, household_number="415", household_uuid="hh-1",
                                             what="quantity", asked_by=self.accounts, note="From the admin")
        self.client.force_login(self.stranger)
        response = self.post("request_action_json", {"reason": "not mine at all"}, pk=loose.id, action="withdraw")
        self.assertEqual(response.status_code, 403)
        loose.refresh_from_db()
        self.assertEqual(loose.status, "open")

    def test_rate_card_of_another_citys_vendor_cannot_be_opened_or_added_to(self):
        self.client.force_login(self.stranger)
        url = reverse("invoices:rates_vendor", args=[self.vendor.id])
        self.assertEqual(self.client.get(url).status_code, 403)
        response = self.client.post(url, {"material": self.bricks.id, "rate": "1", "gst_percent": "5",
                                          "valid_from": "2027-01-01"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(VendorRate.objects.filter(rate=D("1")).exists())
        self.assertNotContains(self.client.get(reverse("invoices:rates"), follow=True), self.vendor.name)

    def test_kit_page_of_another_city_refuses_a_post(self):
        self.client.force_login(self.stranger)
        before = KitItem.objects.count()
        response = self.client.post(reverse("invoices:kits_city", args=[self.city.id]),
                                    {"kit_type": "A", "phase": "p2", "material": self.pan.id, "qty_per_house": "9",
                                     "valid_from": "2027-01-01"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(KitItem.objects.count(), before)

    def test_ready_list_for_a_vendor_of_another_city_is_refused(self):
        """A vendor of another city is not offered for this city's houses."""
        response = self.get("ready_json", city=self.city.id, vendor=self.pune_vendor.id)
        self.assertEqual(response.status_code, 400)

    def test_bill_with_a_vendor_of_another_city_is_refused(self):
        """A Navi Mumbai challan cannot be billed by a Pune vendor."""
        response = self.post("preview_json", self.form(vendor=self.pune_vendor))
        self.assertEqual(response.status_code, 400)

    def test_check_request_cannot_be_tied_to_a_bill_of_another_city(self):
        """The bill named in a check request must be one the user bills for."""
        paper = Item.objects.create(kind="agreement", slum=self.pune_slum, city=self.pune, record_uuid="p-hh",
                                    household_uuid="p-hh", status=WAITING, fingerprint="f")
        self.client.force_login(self.stranger)
        response = self.post("check_request_json", {"item": paper.id, "id": self.bill["id"]})
        self.assertIn(response.status_code, (400, 403))
        self.assertFalse(CheckRequest.objects.filter(invoice_id=self.bill["id"]).exists())


class CsrfTests(EdgeCase):
    def setUp(self):
        super().setUp()
        self.bill = self.save()
        self.change = self.ask(self.bill).json()["request"]
        self.strict = Client(enforce_csrf_checks=True)
        self.strict.force_login(self.accounts)

    def test_every_post_without_the_token_is_refused(self):
        for method, url in self.every_url(self.bill["id"], self.change["id"]):
            if method == "post":
                response = self.strict.post(url, json.dumps(self.form()), content_type="application/json")
                self.assertEqual((url, response.status_code), (url, 403))
        self.assertEqual(Invoice.objects.count(), 1)
        for url, data in ((reverse("invoices:rates_vendor", args=[self.vendor.id]),
                           {"material": self.bricks.id, "rate": "1", "gst_percent": "5", "valid_from": "2027-01-01"}),
                          (reverse("invoices:kits_city", args=[self.city.id]),
                           {"kit_type": "A", "phase": "p2", "material": self.pan.id, "qty_per_house": "9",
                            "valid_from": "2027-01-01"})):
            self.assertEqual(self.strict.post(url, data).status_code, 403)
        data_client = Client(enforce_csrf_checks=True)
        data_client.force_login(self.data)
        answer = data_client.post(reverse("invoices:answer_request", args=[self.change["id"]]), {"action": "corrected"})
        self.assertEqual(answer.status_code, 403)
        self.assertEqual(ChangeRequest.objects.get().status, "open")

    def test_post_with_the_token_from_the_page_passes(self):
        page = self.strict.get(reverse("invoices:new"))
        token = re.search(r'data-token="([^"]+)"', page.content.decode()).group(1)
        response = self.strict.post(reverse("invoices:preview_json"), json.dumps(self.form()),
                                    content_type="application/json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)


class MethodTests(EdgeCase):
    def setUp(self):
        super().setUp()
        self.bill = self.save()
        self.change = self.ask(self.bill).json()["request"]

    def test_get_on_every_post_route_is_405(self):
        for method, url in self.every_url(self.bill["id"], self.change["id"]):
            if method == "post":
                self.assertEqual((url, self.client.get(url).status_code), (url, 405))
        self.client.force_login(self.data)
        self.assertEqual(self.client.get(reverse("invoices:answer_request", args=[self.change["id"]])).status_code, 405)

    def test_post_on_every_get_route_is_405(self):
        for name in GET_ROUTES + ("new", "requests"):
            self.assertEqual((name, self.client.post(reverse("invoices:" + name)).status_code), (name, 405))
        for url in (reverse("invoices:history_json", args=[self.bill["id"]]), reverse("invoices:invoice", args=[self.bill["id"]])):
            self.assertEqual((url, self.client.post(url).status_code), (url, 405))

    def test_unknown_request_action_is_404(self):
        response = self.client.post("/invoices/api/request/{}/delete.json".format(self.change["id"]), "{}",
                                    content_type="application/json")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(ChangeRequest.objects.get().status, "open")


class BodyTests(EdgeCase):
    def assert_refused(self, response, statuses=(400,)):
        self.assertIn(response.status_code, statuses, response.content[:300])
        self.assertIn("error", response.json())

    def test_empty_body_is_refused_on_every_post(self):
        for name in POST_ROUTES:
            self.assert_refused(self.post(name, None, raw=""))

    def test_json_list_is_refused(self):
        for name in POST_ROUTES:
            self.assert_refused(self.post(name, None, raw=json.dumps([self.form()])))

    def test_body_of_300_kb_is_refused(self):
        big = dict(self.form(), padding="x" * 300 * 1024)
        for name in POST_ROUTES:
            self.assert_refused(self.post(name, big))

    def test_bytes_that_are_not_utf8_are_refused(self):
        for name in POST_ROUTES:
            self.assert_refused(self.post(name, None, raw=b"\xff\xfe{\x00"))

    def test_deeply_nested_arrays_are_refused_not_a_crash(self):
        """JSON nested 50,000 deep (100 KB, under the size limit) answers 400, not a server error."""
        nested = "[" * 50000 + "]" * 50000
        for name in ("preview_json", "save_json"):
            response = self.post(name, None, raw='{"groups": ' + nested + "}")
            self.assertEqual((name, response.status_code), (name, 400))

    def test_huge_flat_array_of_groups_is_refused(self):
        response = self.post("preview_json", self.form(groups=[{"challan": "ch-1"}] * 5000))
        self.assert_refused(response)

    def test_unicode_bill_number_round_trips(self):
        saved = self.save(bill_number="बिल/१२ – SK 7")
        self.assertEqual(Invoice.objects.get(pk=saved["id"]).bill_number, "बिल/१२ – SK 7")
        self.assertContains(self.client.get(reverse("invoices:invoice", args=[saved["id"]])), "\\u092c")

    def test_null_fields_are_refused(self):
        for field in ("vendor", "bill_date", "groups"):
            data = self.form()
            data[field] = None
            self.assert_refused(self.post("preview_json", data))
        response = self.post("preview_json", self.form(reasons=None, sponsor_projects=None, transport=None, loading=None,
                                                       bill_total=None))
        self.assertEqual(response.status_code, 200)

    def test_bill_id_that_is_not_a_number_does_not_make_a_new_bill(self):
        """An id that is negative, text or a float is refused instead of silently saving a new bill."""
        found = []
        for bad in ("-1", "abc", 1.5, True, " 1"):
            response = self.post("save_json", self.form(id=bad, version=1, bill_number="SK/" + str(bad)))
            found.append((bad, response.status_code in (400, 404)))
            Invoice.objects.filter(status="draft").update(status="cancelled")
        self.assertEqual((found, Invoice.objects.count()), ([(bad, True) for bad, ok in found], 0))

    def test_huge_bill_id_is_404_not_a_crash(self):
        response = self.post("save_json", self.form(id="9" * 30, version=1))
        self.assertIn(response.status_code, (400, 404))
        self.assertEqual(self.client.post("/invoices/api/{}/paid.json".format("9" * 30)).status_code, 404)
        self.assertEqual(self.client.get("/invoices/api/{}/history.json".format("9" * 30)).status_code, 404)
        self.assertEqual(self.client.get("/invoices/{}/".format("9" * 30)).status_code, 404)

    def test_superscript_digit_ids_are_refused_not_a_crash(self):
        """'²' passes str.isdigit() but int() rejects it: every id read that way must answer 400, not 500."""
        found = [self.get("vendors_json", city="²").status_code,
                 self.get("ready_json", city=str(self.city.id), vendor="²").status_code,
                 self.get("toilet_json", city=str(self.city.id), vendor=str(self.vendor.id), slum="²", phase="p1").status_code,
                 self.post("preview_json", self.form(id="²")).status_code,
                 self.post("check_request_json", {"item": "²"}).status_code,
                 self.post("preview_json", dict(self.form(), vendor="²")).status_code,
                 self.post("preview_json", self.form(groups=[{"slum": "²", "phase": "p1", "houses": ["hh-1"]}])).status_code]
        self.assertEqual(found, [400] * 7)

    def test_request_ids_sent_as_strings_and_numbers(self):
        saved = self.save()
        response = self.ask(saved, id=str(saved["id"]), material=str(self.bricks.id))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.ask(saved, material=-5, house="hh-1").status_code, 200)
        self.assertEqual(self.ask(saved, house=["hh-1"]).status_code, 400)
        self.assertEqual(self.ask(saved, what=None).status_code, 400)


class LineJsonTests(EdgeCase):
    def test_quantities_are_sent_as_plain_numbers(self):
        """430 bricks reach the page as "430", not "4.3E+2" (shown as is next to the unit)."""
        data = self.post("preview_json", self.form()).json()
        bricks = [line for line in data["lines"] if line["material"]["id"] == self.bricks.id][0]
        self.assertEqual(bricks["quantity"], "430")
        self.assertEqual(sorted(house["quantity"] for house in bricks["houses"]), ["200", "230"])


class RequestEdgeTests(EdgeCase):
    def setUp(self):
        super().setUp()
        self.bill = self.save()

    def respond(self, change_id, action, note="", **extra):
        self.client.force_login(self.data)
        data = dict({"action": action, "note": note}, **extra)
        response = self.client.post(reverse("invoices:answer_request", args=[change_id]), data)
        self.client.force_login(self.accounts)
        return response

    def test_asking_on_a_cancelled_bill_is_refused(self):
        """A cancelled bill withdraws its requests; a new one cannot be asked on it."""
        bill = self.bill
        self.assertEqual(self.post("cancel_json", {"reason": "Vendor sent a corrected bill"}, pk=bill["id"]).status_code, 200)
        self.assertTrue(Invoice.objects.get(pk=bill["id"]).lines.exists())
        response = self.ask(bill)
        self.assertEqual(response.status_code, 409)
        self.assertFalse(ChangeRequest.objects.filter(invoice_id=bill["id"], status="open").exists())

    def test_asking_on_a_house_of_another_bill_is_400(self):
        other = self.save(vendor=self.navkar, bill_number="NV/1", groups=[{"challan": "ch-2"}])
        response = self.ask(other, house="hh-2", material="")
        self.assertEqual(response.status_code, 400)

    def test_asking_twice_for_the_same_thing_keeps_one_open_request(self):
        """The same house, value and material asked twice keeps one open request, like a check request."""
        self.ask(self.bill)
        self.ask(self.bill)
        self.assertEqual(ChangeRequest.objects.filter(status="open").count(), 1)

    def test_answering_an_answered_request_changes_nothing(self):
        change = self.ask(self.bill).json()["request"]
        self.respond(change["id"], "reject", "AVNI is right, 230 bricks")
        for action in ("corrected", "reject"):
            response = self.respond(change["id"], action, "Changed my mind about it")
            self.assertEqual(response.status_code, 302)
        row = ChangeRequest.objects.get()
        self.assertEqual((row.status, row.answer_note), ("rejected", "AVNI is right, 230 bricks"))

    def test_reject_with_a_nine_character_reason_is_refused(self):
        change = self.ask(self.bill).json()["request"]
        for note in ("123456789", "   123456789   ", "\t\n123456789\n"):
            self.respond(change["id"], "reject", note)
        self.assertEqual(ChangeRequest.objects.get().status, "open")
        self.respond(change["id"], "reject", "1234567890")
        self.assertEqual(ChangeRequest.objects.get().status, "rejected")

    def test_data_user_of_another_city_cannot_answer(self):
        change = self.ask(self.bill).json()["request"]
        pune_data = make_user("pune-data", "Data", "Pune")
        self.client.force_login(pune_data)
        response = self.client.post(reverse("invoices:answer_request", args=[change["id"]]),
                                    {"action": "corrected", "note": "Not my city"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(ChangeRequest.objects.get().status, "open")

    def test_unknown_answer_action_changes_nothing(self):
        change = self.ask(self.bill).json()["request"]
        for action in ("done", "withdrawn", "", "CORRECTED"):
            self.respond(change["id"], action, "Some note of length")
        self.assertEqual(ChangeRequest.objects.get().status, "open")

    def test_answer_ignores_a_next_address(self):
        change = self.ask(self.bill).json()["request"]
        for target in ("https://evil.example/", "//evil.example", "/\\evil.example"):
            response = self.respond(change["id"], "note", "Looking at it", next=target)
            self.assertEqual(response["Location"], reverse("verification:tasks") + "?tab=accounts")
        response = self.client.post(reverse("invoices:answer_request", args=[change["id"]]) + "?next=https://evil.example/",
                                    {"action": "note", "note": "x"})
        self.assertNotIn("evil", response.get("Location", ""))

    def test_long_note_is_cut_to_1000_characters(self):
        change = self.ask(self.bill, note="n" * 5000).json()["request"]
        self.assertEqual(len(ChangeRequest.objects.get(pk=change["id"]).note), 1000)
        self.respond(change["id"], "reject", "r" * 5000)
        self.assertEqual(len(ChangeRequest.objects.get(pk=change["id"]).answer_note), 1000)

    def test_markup_in_notes_is_stored_as_text_and_shown_escaped(self):
        change = self.ask(self.bill, note=MARKUP, asked_value="<b>200</b>").json()["request"]
        self.assertEqual(ChangeRequest.objects.get().note, MARKUP)
        self.client.force_login(self.data)
        page = self.client.get(reverse("verification:tasks") + "?tab=accounts").content.decode()
        self.assertNotIn(MARKUP, page)
        self.assertNotIn("<b>200</b>", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.respond(change["id"], "reject", MARKUP + " reason")
        page = self.client.get(reverse("invoices:requests")).content.decode()
        self.assertNotIn(MARKUP, page)
        self.assertIn("&lt;script&gt;", page)

    def test_check_request_twice_returns_the_same_check(self):
        seed()
        paper = Item.objects.filter(kind="agreement", household_uuid="hh-2").get()
        Item.objects.filter(pk=paper.pk).update(status=WAITING)
        first = self.post("check_request_json", {"item": paper.id, "id": self.bill["id"]}).json()["check"]
        second = self.post("check_request_json", {"item": str(paper.id)}).json()["check"]
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(self.post("check_request_json", {"item": 99999999}).status_code, 404)


class DirectCheckEdgeTests(VerificationCase):
    def setUp(self):
        super().setUp()
        self.challan = self.item(CHALLAN, "ch-1")
        Item.objects.filter(pk=self.challan.pk).update(step_order=2)  # the data team passed it
        self.house = self.item(CHALLAN_HOUSE, "ch-1", "hh-1")
        self.agreement = self.item(AGREEMENT, "hh-1", "hh-1")
        patcher = mock.patch("verification.services.monitoring.unmonitored_on_challan", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.raise_request_exception = False
        self.client.force_login(self.accounts)

    def item(self, kind, record, house="", findings=()):
        return Item.objects.create(kind=kind, slum=self.slum, city=self.city, record_uuid=record, household_uuid=house,
                                   status=WAITING, step_order=1, fingerprint="f", findings=list(findings))

    def direct(self, item, data=None, raw=None):
        content = raw if raw is not None else json.dumps({"fingerprint": "f"} if data is None else data)
        return self.client.post(reverse("verification:verify_direct_json", args=[item.id]), content,
                                content_type="application/json")

    def status(self, item):
        item.refresh_from_db()
        return item.status

    def test_accountant_of_another_city_cannot_see_or_pass_the_challan(self):
        self.client.force_login(self.user("pune-acc", "Account", "Pune"))
        self.assertIn(self.direct(self.challan).status_code, (403, 404))
        self.assertEqual(self.status(self.challan), WAITING)

    def test_data_user_cannot_verify_directly(self):
        self.client.force_login(self.data)
        self.assertEqual(self.direct(self.challan).status_code, 403)
        self.assertEqual(self.status(self.house), WAITING)

    def test_superuser_outside_the_accounts_group_cannot_verify_directly(self):
        self.client.force_login(self.user("boss", superuser=True))
        response = self.direct(self.challan)
        self.assertEqual(response.status_code, 403, response.content[:300])
        self.assertEqual((self.status(self.challan), self.status(self.house)), (WAITING, WAITING))

    def test_superuser_in_the_accounts_group_can_verify_directly(self):
        self.client.force_login(self.user("boss", "Account", superuser=True))
        response = self.direct(self.challan)
        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual((self.status(self.challan), self.status(self.house)), (VERIFIED, WAITING), "the house is the data team's check")

    def test_accounts_wait_for_the_data_team(self):
        Item.objects.filter(pk=self.challan.pk).update(step_order=1)
        response = self.direct(self.challan)
        self.assertEqual((response.status_code, response.json()["error"]), (403, "Waiting for the data team."))
        self.assertEqual(self.status(self.challan), WAITING)

    def test_agreement_id_is_refused(self):
        self.assertEqual(self.direct(self.agreement).status_code, 400)
        self.assertEqual(self.status(self.agreement), WAITING)

    def test_challan_house_id_is_refused(self):
        self.assertEqual(self.direct(self.house).status_code, 400)
        self.assertEqual(self.status(self.house), WAITING)

    def test_already_verified_challan_is_409(self):
        self.assertEqual(self.direct(self.challan).status_code, 200)
        self.assertEqual(self.direct(self.challan).status_code, 409)

    def test_stale_fingerprint_is_409(self):
        self.assertEqual(self.direct(self.challan, {"fingerprint": "old"}).status_code, 409)
        self.assertEqual(self.direct(self.challan, {}).status_code, 409)
        self.assertEqual(self.status(self.challan), WAITING)

    def test_findings_not_seen_are_refused(self):
        Item.objects.filter(pk=self.challan.pk).update(findings=[{"code": "S4", "text": "Same number twice", "stop": False}])
        self.assertEqual(self.direct(self.challan, {"fingerprint": "f", "seen": ["S5"]}).status_code, 400)
        self.assertEqual(self.direct(self.challan, {"fingerprint": "f", "seen": "S4"}).status_code, 400)
        self.assertEqual(self.status(self.challan), WAITING)

    def test_seen_sent_as_a_number_or_object_is_refused_not_a_crash(self):
        """'seen' that is not a list answers 400, not a server error."""
        Item.objects.filter(pk=self.challan.pk).update(findings=[{"code": "S4", "text": "Same number twice", "stop": False}])
        found = [(seen, self.direct(self.challan, {"fingerprint": "f", "seen": seen}).status_code) for seen in (5, 1.5, True)]
        self.assertEqual(found, [(5, 400), (1.5, 400), (True, 400)])
        self.assertEqual(self.status(self.challan), WAITING)

    def test_unreadable_or_nested_body_is_refused_not_a_crash(self):
        """A body nested 50,000 deep answers 400 or 409, not a server error."""
        self.assertEqual(self.direct(self.challan, raw="not json").status_code, 409)
        response = self.direct(self.challan, raw='{"seen": ' + "[" * 50000 + "]" * 50000 + "}")
        self.assertIn(response.status_code, (400, 409))
        self.assertEqual(self.status(self.challan), WAITING)

    def test_get_is_405(self):
        self.assertEqual(self.client.get(reverse("verification:verify_direct_json", args=[self.challan.id])).status_code, 405)


class RateEdgeTests(EdgeCase):
    def add(self, **values):
        data = dict({"material": self.bricks.id, "gst_percent": "5", "valid_from": "2027-01-01"}, **values)
        return self.client.post(reverse("invoices:rates_vendor", args=[self.vendor.id]), data, follow=True)

    def new_rows(self):
        return VendorRate.objects.filter(valid_from=DAY(2027, 1, 1))

    def test_rate_zero_negative_and_five_decimals_are_refused(self):
        for rate in ("0", "0.0000", "-5", "-0.0001", "8.12345", "NaN", "Infinity", "", " "):
            self.assertEqual((rate, self.add(rate=rate).status_code), (rate, 200))
        self.assertFalse(self.new_rows().exists())

    def test_rate_written_with_an_exponent_is_refused(self):
        """'1e3' is refused like a bill amount, not stored as 1000."""
        self.add(rate="1e3")
        self.assertFalse(self.new_rows().exists())

    def test_rate_too_large_for_the_table_is_refused_not_a_crash(self):
        """A rate of 11 whole digits or '1e30' answers with a message, not a server error."""
        found = [(rate, self.add(rate=rate).status_code) for rate in ("99999999999", "1e30")]
        self.assertEqual(found, [("99999999999", 200), ("1e30", 200)])
        self.assertFalse(self.new_rows().exists())

    def test_price_with_gst_too_large_is_refused_not_a_crash(self):
        """A price including GST of '1e40' is refused with a message, not a server error."""
        response = self.add(price_with_gst="1e40", gst_percent="18")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.new_rows().exists())

    def test_price_including_gst_with_gst_zero_is_the_rate(self):
        self.add(price_with_gst="1,250.50", gst_percent="0")
        self.assertEqual(self.new_rows().get().rate, D("1250.5"))

    def test_price_including_gst_too_small_to_leave_a_rate_is_refused(self):
        self.add(price_with_gst="0.00001", gst_percent="18")
        self.assertFalse(self.new_rows().exists())

    def test_no_gst_vendor_given_18_by_price_is_refused(self):
        self.client.post(reverse("invoices:rates_vendor", args=[self.navkar.id]),
                         {"material": self.pan.id, "price_with_gst": "590", "gst_percent": "18", "valid_from": "2027-01-01"})
        self.assertFalse(self.new_rows().exists())

    def test_gst_written_as_18_point_00_is_read(self):
        self.add(rate="9", gst_percent="18.00")
        self.assertEqual(self.new_rows().get().gst_percent, D("18"))

    def test_dates_in_other_shapes_are_refused(self):
        for day in ("31-12-2026", "2026-02-30", "2026-13-01", "", "2026/12/31"):
            self.add(rate="9", valid_from=day)
        self.assertEqual(VendorRate.objects.filter(rate=D("9")).count(), 0)

    def test_material_given_oddly_is_refused_not_a_crash(self):
        """A material id of '²', '-1', 'abc' or an inactive material is refused with a message, not a server error."""
        found = [(material, self.add(rate="9", material=material).status_code) for material in ("²", "-1", "abc", "1.0")]
        self.assertEqual(found, [("²", 200), ("-1", 200), ("abc", 200), ("1.0", 200)])
        inactive = Material.objects.create(name="Old cement", phase="p1", unit="2", display_order=9, is_active=False)
        self.add(rate="9", material=inactive.id)
        self.assertEqual(VendorRate.objects.filter(rate=D("9")).count(), 0)

    def test_rate_page_with_markup_names_is_escaped(self):
        self.vendor.name = MARKUP
        self.vendor.save()
        Material.objects.filter(pk=self.bricks.pk).update(name='"><img src=x onerror="alert(2)">')
        page = self.client.get(reverse("invoices:rates_vendor", args=[self.vendor.id])).content.decode()
        self.assertNotIn(MARKUP, page)
        self.assertNotIn('<img src=x onerror="alert(2)">', page)


class KitEdgeTests(EdgeCase):
    def add(self, **values):
        data = dict({"kit_type": "A", "phase": "p2", "material": self.pan.id, "valid_from": "2027-01-01"}, **values)
        return self.client.post(reverse("invoices:kits_city", args=[self.city.id]), data)

    def new_rows(self):
        return KitItem.objects.filter(valid_from=DAY(2027, 1, 1))

    def test_quantity_zero_takes_the_item_out_from_that_day(self):
        self.add(qty_per_house="0")
        self.assertIn(self.pan, KitItem.kit_for(self.city, "A", "p2", DAY(2026, 12, 31)))
        self.assertNotIn(self.pan, KitItem.kit_for(self.city, "A", "p2", DAY(2027, 1, 2)))
        self.assertIn(self.pan, KitItem.kit_for(self.city, "B", "p2", DAY(2027, 1, 2)))

    def test_negative_or_four_decimal_quantity_is_refused(self):
        for quantity in ("-1", "1.0005", "abc", "", "NaN"):
            self.assertEqual((quantity, self.add(qty_per_house=quantity).status_code), (quantity, 200))
        self.assertFalse(self.new_rows().exists())

    def test_quantity_too_large_for_the_table_is_refused_not_a_crash(self):
        """A per-house quantity of 1e10 or 1e30 answers with a message, not a server error."""
        found = [(quantity, self.add(qty_per_house=quantity).status_code) for quantity in ("10000000000", "1e30")]
        self.assertEqual(found, [("10000000000", 200), ("1e30", 200)])
        self.assertFalse(self.new_rows().exists())

    def test_material_of_another_phase_is_refused(self):
        self.add(material=self.bricks.id, qty_per_house="1")
        self.add(material=self.pan.id, phase="p1", qty_per_house="1")
        self.add(kit_type="Other", qty_per_house="1")
        self.add(kit_type="a", qty_per_house="1")
        self.assertFalse(self.new_rows().exists())

    def test_dates_in_other_shapes_are_refused(self):
        for day in ("31-12-2026", "2026-02-30", "2027-1-1x"):
            self.add(qty_per_house="2", valid_from=day)
        self.assertFalse(KitItem.objects.filter(qty_per_house=D("2")).exists())

    def test_kit_page_with_a_city_that_does_not_exist_is_refused(self):
        self.assertEqual(self.client.get(reverse("invoices:kits_city", args=[999999])).status_code, 403)
        self.assertEqual(self.client.get("/invoices/kits/{}/".format("9" * 30)).status_code, 403)


class TemplateTests(EdgeCase):
    def setUp(self):
        super().setUp()
        self.bill = self.save()
        self.ask_value = self.post("request_json", {"id": self.bill["id"], "house": "hh-1", "what": "quantity",
                                                    "material": self.bricks.id, "asked_value": "200", "note": "Check it"})

    def pages(self):
        found = []
        for url in (reverse("invoices:new"), reverse("invoices:invoice", args=[self.bill["id"]]),
                    reverse("invoices:vendors"), reverse("invoices:materials"), reverse("invoices:rates_vendor", args=[self.vendor.id]),
                    reverse("invoices:kits"), reverse("invoices:kits_city", args=[self.city.id]),
                    reverse("invoices:requests")):
            response = self.client.get(url)
            self.assertEqual((url, response.status_code), (url, 200))
            found.append((url, response))
        self.client.force_login(self.data)
        response = self.client.get(reverse("verification:tasks") + "?tab=accounts")
        self.assertEqual(response.status_code, 200)
        found.append(("tasks", response))
        self.client.force_login(self.accounts)
        return found

    def test_every_inline_script_carries_the_header_nonce(self):
        for url, response in self.pages():
            header = response.get("Content-Security-Policy", "")
            nonce = re.search(r"'nonce-([^']+)'", header)
            self.assertTrue(nonce, url)
            for tag in INLINE_SCRIPT.findall(response.content.decode()):
                self.assertIn('nonce="{}"'.format(nonce.group(1)), tag, url)

    def test_no_inline_event_handlers(self):
        for url, response in self.pages():
            page = JSON_BLOCK.sub("", response.content.decode())
            self.assertEqual((url, INLINE_HANDLER.findall(page)), (url, []))

    def test_markup_in_vendor_slum_and_material_names_is_escaped_everywhere(self):
        self.vendor.name = MARKUP
        self.vendor.save()
        self.slum.name = "</script><script>alert(3)</script>"
        self.slum.save()
        Material.objects.filter(pk=self.bricks.pk).update(name="<img src=x>")
        for url, response in self.pages():
            page = response.content.decode()
            for raw in (MARKUP, "</script><script>alert(3)", "<img src=x>"):
                self.assertNotIn(raw, page, url)


class MoneyTextTests(SimpleTestCase):
    def test_negative_and_huge_amounts(self):
        self.assertEqual(money.rupees(D("-123456789012.345")), "-₹1,23,45,67,89,012.35")
        self.assertEqual(money.rupees(D("99999999999999.99")), "₹9,99,99,99,99,99,999.99")
        self.assertEqual(money.rupees(D("1E+15")), "₹1,00,00,00,00,00,00,000.00")

    def test_half_a_paisa_rounds_away_from_zero(self):
        self.assertEqual([money.rupees(D(v)) for v in ("0.005", "-0.005", "0.004", "-0.004", "0.015", "2.675")],
                         ["₹0.01", "-₹0.01", "₹0.00", "₹0.00", "₹0.02", "₹2.68"])

    def test_floats_and_text_are_read_as_typed(self):
        self.assertEqual(money.rupees(0.1 + 0.2), "₹0.30")
        self.assertEqual(money.rupees("1234.5"), "₹1,234.50")


class HintEdgeTests(SimpleTestCase):
    def test_two_hundred_lines_give_at_most_three_hints(self):
        lines = [("Item {}".format(n), ["1", "1"], "100", "5") for n in range(200)]
        hints = suggest.difference_hints(draft("105", lines=lines))
        self.assertTrue(hints)
        self.assertLessEqual(len(hints), 3)

    def test_bill_below_the_system_by_one_house_asks_about_an_extra_house(self):
        house_cost = money.line([D("230")], D("8.50"), D("5"), True).line_total
        hints = suggest.difference_hints(draft(str(-house_cost)))
        self.assertTrue(any("less" in hint and "extra" in hint for hint in hints), hints)
        self.assertFalse(any("transport" in hint for hint in hints))

    def test_huge_difference_gives_no_house_hint_and_no_crash(self):
        hints = suggest.difference_hints(draft("99999999999.99"))
        self.assertEqual(len(hints), 1)
        self.assertIn("transport", hints[0])

    def test_no_gst_vendor_gets_no_gst_slab_hint(self):
        hints = suggest.difference_hints(draft("100", gst_added=False))
        self.assertFalse(any("GST" in hint for hint in hints))

    def test_median_of_huge_and_negative_amounts(self):
        self.assertEqual(suggest.median([D("-5"), D("1E+12"), D("3")]), D("3"))
        self.assertEqual(suggest.median([D("0.005"), D("0.004")]), D("0.00"))
