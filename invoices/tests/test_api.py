import json
from io import StringIO

from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.urls import reverse

from invoices.models import Invoice, InvoiceEvent
from invoices.tests.bill_support import BillCase
from invoices.tests.support import make_user


class ApiCase(BillCase):
    def setUp(self):
        super().setUp()
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.city))[0])
        self.client.force_login(self.accounts)

    def post(self, name, data, **kwargs):
        return self.client.post(reverse("invoices:" + name, kwargs=kwargs), json.dumps(data), content_type="application/json")

    def get(self, name, **params):
        return self.client.get(reverse("invoices:" + name), params)

    def total(self):
        return self.post("preview_json", self.form()).json()["figures"]["system_total"]


class AccessTests(ApiCase):
    def test_signed_out_gets_401_json_and_page_redirects(self):
        self.client.logout()
        self.assertEqual(self.get("vendors_json", city=self.city.id).status_code, 401)
        self.assertEqual(self.client.get(reverse("invoices:new")).status_code, 302)

    def test_only_the_account_group_uses_invoices(self):
        self.client.force_login(make_user("data", "Data"))
        self.assertEqual(self.get("vendors_json", city=self.city.id).status_code, 403)
        self.assertEqual(self.client.get(reverse("invoices:new")).status_code, 403)

    def test_city_outside_the_users_cities_is_refused(self):
        self.client.force_login(make_user("thane", "Account"))
        self.assertEqual(self.get("vendors_json", city=self.city.id).status_code, 400)
        self.assertEqual(self.post("preview_json", self.form()).status_code, 403)

    def test_methods_are_limited(self):
        self.assertEqual(self.client.get(reverse("invoices:save_json")).status_code, 405)
        self.assertEqual(self.client.post(reverse("invoices:vendors_json")).status_code, 405)

    def test_unreadable_body_is_400(self):
        response = self.client.post(reverse("invoices:preview_json"), "not json", content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("error", response.json())

    def test_bill_of_another_city_cannot_be_opened(self):
        bill = self.post("save_json", self.form()).json()["invoice"]
        self.client.force_login(make_user("thane", "Account"))
        self.assertEqual(self.client.get(reverse("invoices:invoice", args=[bill["id"]])).status_code, 403)
        self.assertEqual(self.client.get(reverse("invoices:history_json", args=[bill["id"]])).status_code, 403)


class ReadTests(ApiCase):
    def test_vendors_with_work_first(self):
        vendors = self.get("vendors_json", city=self.city.id).json()["vendors"]
        self.assertEqual([(v["name"], v["houses_ready"]) for v in vendors][:2],
                         [("Shree Sai Krupa Enterprises", 2), ("Navkar Hardware and Trading", 1)])

    def test_ready_groups(self):
        groups = self.get("ready_json", city=self.city.id, vendor=self.vendor.id).json()["groups"]
        self.assertEqual([(g["challan"]["number"], g["challan"]["day"], g["state"]) for g in groups],
                         [("123", "05-Dec-2026", "ready")])
        self.assertEqual(sorted(h["number"] for h in groups[0]["houses"]), ["415", "416"])

    def test_waiting_challan_says_in_short_words_what_it_waits_for(self):
        from verification.models import Item
        Item.objects.filter(kind="challan", record_uuid="ch-2").update(status="waiting")
        groups = self.get("ready_json", city=self.city.id, vendor=self.navkar.id).json()["groups"]
        self.assertEqual(groups[0]["waits_for"], ["challan check"])

    def test_ready_keeps_the_open_bills_own_challan(self):
        saved = self.post("save_json", self.form()).json()["invoice"]
        self.assertEqual(self.get("ready_json", city=self.city.id, vendor=self.vendor.id).json()["groups"], [])
        groups = self.get("ready_json", city=self.city.id, vendor=self.vendor.id, id=saved["id"]).json()["groups"]
        self.assertEqual([g["challan"]["number"] for g in groups], ["123"])

    def test_ready_with_a_bill_of_another_city_is_refused(self):
        saved = self.post("save_json", self.form()).json()["invoice"]
        self.client.force_login(make_user("thane", "Account"))
        self.assertIn(self.get("ready_json", city=self.city.id, vendor=self.vendor.id, id=saved["id"]).status_code, (400, 403))

    def test_preview_has_lines_figures_and_remarks(self):
        data = self.post("preview_json", self.form()).json()
        self.assertEqual(sorted(line["material"]["name"] for line in data["lines"]),
                         ["Bricks-230 Phase-1", "Cement-4 Bags Phase-1"])
        self.assertEqual([r["code"] for r in data["remarks"] if r["kind"] == "stop"], ["A18"])
        self.assertTrue(data["rupees"]["system_total"].startswith("₹"))

    def test_toilet_group_needs_a_known_phase(self):
        self.assertEqual(self.get("toilet_json", city=self.city.id, vendor=self.vendor.id, slum=self.slum.id,
                                  phase="p9").status_code, 400)


class WriteTests(ApiCase):
    def test_save_enter_pay_round_trip(self):
        saved = self.post("save_json", dict(self.form(bill_total=self.total()), finish=True)).json()["invoice"]
        self.assertEqual(saved["status"], "entered")
        paid = self.post("paid_json", {}, pk=saved["id"]).json()["invoice"]
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(self.client.get(reverse("invoices:history_json", args=[saved["id"]])).json()["events"][0]["kind"],
                         "Marked paid")

    def test_refused_save_returns_409_with_remarks(self):
        response = self.post("save_json", dict(self.form(), finish=True))
        self.assertEqual(response.status_code, 409)
        self.assertEqual([r["code"] for r in response.json()["remarks"]], ["A18"])
        self.assertEqual(Invoice.objects.count(), 0)

    def test_stale_version_is_409(self):
        saved = self.post("save_json", self.form()).json()["invoice"]
        self.post("save_json", dict(self.form(transport="10"), id=saved["id"], version=saved["version"]))
        response = self.post("save_json", dict(self.form(), id=saved["id"], version=saved["version"]))
        self.assertEqual(response.status_code, 409)

    def test_cancel_needs_a_reason_and_discard_only_drafts(self):
        saved = self.post("save_json", self.form()).json()["invoice"]
        self.assertEqual(self.post("cancel_json", {"reason": "x"}, pk=saved["id"]).status_code, 400)
        self.assertEqual(self.post("discard_json", {}, pk=saved["id"]).json()["invoice"]["status"], "cancelled")
        self.assertEqual(InvoiceEvent.objects.filter(invoice_id=saved["id"]).count(), 2)

    def test_page_opens_a_saved_bill_with_its_groups(self):
        saved = self.post("save_json", self.form()).json()["invoice"]
        response = self.client.get(reverse("invoices:invoice", args=[saved["id"]]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(saved["groups"], [{"challan": "ch-1", "houses": ["hh-1", "hh-2"]}])
        self.assertContains(response, 'nonce="')
        self.assertNotContains(response, " onclick=")


class RequestEndpointTests(ApiCase):
    def setUp(self):
        super().setUp()
        self.saved = self.post("save_json", self.form()).json()["invoice"]
        self.data = make_user("anita", "Data")
        self.data.groups.add(Group.objects.get_or_create(name=str(self.city))[0])
        self.data.user_permissions.add(Permission.objects.get(codename="can_view_mastersheet"))

    def ask(self):
        return self.post("request_json", {"id": self.saved["id"], "house": "hh-1", "what": "quantity",
                                          "material": self.bricks.id, "asked_value": "200", "note": "Challan says 200"})

    def test_accounts_ask_and_see_it_on_their_page(self):
        response = self.ask()
        self.assertEqual(response.json()["request"]["current"], "230")
        self.assertContains(self.client.get(reverse("invoices:requests")), "Quantity wrong")

    def test_preview_lists_the_houses_with_open_requests(self):
        self.ask()
        preview = self.post("preview_json", dict(self.form(), id=self.saved["id"])).json()
        self.assertEqual(preview["asked"], ["hh-1"])

    def test_requests_page_withdraws_and_accepts(self):
        from invoices.models import ChangeRequest
        change_id = self.ask().json()["request"]["id"]
        self.assertContains(self.client.get(reverse("invoices:requests")), "Withdraw")
        self.client.post(reverse("invoices:request_action", args=[change_id, "withdraw"]), {"reason": "Mistake"})
        self.assertEqual(ChangeRequest.objects.get(pk=change_id).status, "withdrawn")
        second = self.ask().json()["request"]["id"]
        ChangeRequest.objects.filter(pk=second).update(status="rejected")
        self.assertContains(self.client.get(reverse("invoices:requests")), "Accept AVNI as it is")
        self.client.post(reverse("invoices:request_action", args=[second, "accept"]))
        self.assertEqual(ChangeRequest.objects.get(pk=second).status, "done")

    def test_request_on_an_unsaved_bill_is_400(self):
        self.assertEqual(self.post("request_json", {"house": "hh-1", "what": "quantity"}).status_code, 400)

    def test_data_team_sees_the_tab_and_answers(self):
        change_id = self.ask().json()["request"]["id"]
        self.client.force_login(self.data)
        page = self.client.get(reverse("verification:tasks") + "?tab=accounts")
        self.assertContains(page, "Change requests from Accounts")
        self.assertContains(page, "415")
        response = self.client.post(reverse("invoices:answer_request", args=[change_id]), {"action": "corrected", "note": "Done"})
        self.assertEqual(response.status_code, 302)
        from invoices.models import ChangeRequest
        self.assertEqual(ChangeRequest.objects.get(pk=change_id).status, "corrected")

    def test_accounts_cannot_answer(self):
        change_id = self.ask().json()["request"]["id"]
        self.assertEqual(self.client.post(reverse("invoices:answer_request", args=[change_id]),
                                          {"action": "corrected"}).status_code, 403)

    def test_withdraw_endpoint(self):
        change_id = self.ask().json()["request"]["id"]
        response = self.post("request_action_json", {"reason": "Asked by mistake"}, pk=change_id, action="withdraw")
        self.assertEqual(response.json()["request"]["status"], "Withdrawn")

    def test_close_command_runs(self):
        out = StringIO()
        call_command("close_change_requests", stdout=out)
        self.assertIn("Change requests closed: 0", out.getvalue())
