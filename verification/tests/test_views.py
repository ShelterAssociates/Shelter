"""Pages and JSON: who gets in, the flow from the list to a decision, the photo guard."""

import io
import json
import re
import subprocess
from unittest import mock

import requests
from django.contrib.auth.models import Group, User
from django.core.cache import caches
from django.test import override_settings
from django.urls import reverse

import datetime

from survey.models import Record
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, REJECTED, SENT_AGAIN, VERIFIED, WAITING, Gap
from verification.services import decide, facts, photos, steps
from verification.tests.support import DAY, NOW, Case, monitoring_visit


class ViewCase(Case):
    def setUp(self):
        super().setUp()
        self.household()
        self.toilet(p1=DAY(2026, 12, 5), p2=DAY(2026, 12, 9))
        self.challan()
        monitoring_visit(self)
        self.refresh()
        self.client.force_login(self.data)

    def post(self, name, body, *args):
        return self.client.post(reverse("verification:" + name, args=args), json.dumps(body), content_type="application/json")

    def get_json(self, name, *args, **query):
        response = self.client.get(reverse("verification:" + name, args=args), query)
        return response, json.loads(response.content.decode("utf-8"))

    def decide(self, item, action="verify", **extra):
        body = dict(action=action, fingerprint=item.fingerprint, step_order=item.step_order, **extra)
        return self.post("decide_json", body, item.pk)


class AccessTests(ViewCase):
    PAGES = ("workbench", "tasks", "overview")

    def test_anonymous_is_sent_to_the_login_page(self):
        self.client.logout()
        for name in self.PAGES:
            self.assertEqual(self.client.get(reverse("verification:" + name)).status_code, 302, name)
        self.assertEqual(self.client.get(reverse("verification:queue_json")).status_code, 401, "JSON says so, never a login page")

    def test_a_user_without_the_mastersheet_permission_is_refused(self):
        self.client.force_login(User.objects.create_user("plain", password="pw"))
        self.assertEqual(self.client.get(reverse("verification:workbench")).status_code, 403)
        response = self.client.get(reverse("verification:queue_json"))
        self.assertEqual((response.status_code, response["Content-Type"]), (403, "application/json"))

    def test_every_page_opens_for_the_data_team(self):
        for name in self.PAGES:
            self.assertEqual(self.client.get(reverse("verification:" + name)).status_code, 200, name)
        for tab in ("mine", "sent_back", "done", "exceptions", "gaps", "all"):
            self.assertEqual(self.client.get(reverse("verification:tasks"), {"tab": tab}).status_code, 200, tab)
        self.assertEqual(self.client.get(reverse("verification:slum", args=[self.slum.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse("verification:household", args=[self.slum.id, "42"])).status_code, 200)

    def test_another_city_sees_nothing_of_this_one(self):
        self.client.force_login(self.user("pune", "Data", "Pune"))
        _, data = self.get_json("queue_json", status="all")
        self.assertEqual(data["rows"], [])
        self.assertEqual(self.client.get(reverse("verification:item_json", args=[self.item(CHALLAN).pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("verification:slum", args=[self.slum.id])).status_code, 404)
        self.assertEqual(self.client.get(reverse("verification:household", args=[self.slum.id, "42"])).status_code, 404)
        self.assertEqual(self.decide(self.item(CHALLAN)).status_code, 404)

    def test_pages_carry_the_nonce_and_no_inline_handlers(self):
        for url in (reverse("verification:workbench"), reverse("verification:household", args=[self.slum.id, "42"])):
            html = self.client.get(url).content.decode("utf-8")
            self.assertIsNone(re.search(r"\son(click|change|submit|input|load)=", html))
            for tag in re.findall(r"<script\b[^>]*>", html):
                self.assertTrue("nonce=" in tag or "src=" in tag or 'type="application/json"' in tag, tag)

    def test_a_post_without_the_csrf_token_is_refused(self):
        strict = self.client_class(enforce_csrf_checks=True)
        strict.force_login(self.data)
        item = self.item(AGREEMENT)
        response = strict.post(reverse("verification:decide_json", args=[item.pk]), "{}", content_type="application/json")
        self.assertEqual(response.status_code, 403)


class VerifyTogetherTests(ViewCase):
    def body(self, *items, **extra):
        return {"items": [dict(id=item.pk, fingerprint=item.fingerprint, step_order=item.step_order, seen=[]) for item in items], **extra}

    def test_a_challan_its_house_and_the_agreement_in_one_click(self):
        items = [self.item(kind) for kind in (CHALLAN, CHALLAN_HOUSE, AGREEMENT)]
        data = json.loads(self.post("verify_json", self.body(*items)).content.decode("utf-8"))
        self.assertEqual([row["error"] for row in data["results"]], ["", "", ""])
        self.assertEqual((self.item(AGREEMENT).status, self.item(CHALLAN_HOUSE).status, self.item(CHALLAN).step_order), (VERIFIED, VERIFIED, 2))
        for item in items:
            self.assertEqual(item.events.filter(kind="verified", user=self.data).count(), 1, "each paper has its own line of history")

    def test_one_that_is_refused_does_not_hold_back_the_others(self):
        self.challan("ch-2", number="008,003")
        self.refresh()
        odd, agreement = self.item(CHALLAN, "ch-2"), self.item(AGREEMENT)
        data = json.loads(self.post("verify_json", self.body(odd, agreement)).content.decode("utf-8"))
        self.assertIn("more than one challan number", data["results"][0]["error"])
        self.assertEqual((self.item(CHALLAN, "ch-2").status, self.item(AGREEMENT).status), ("waiting", VERIFIED))

    def test_an_empty_or_foreign_list_is_refused(self):
        self.assertEqual(self.post("verify_json", {"items": []}).status_code, 400)
        self.assertEqual(self.post("verify_json", {"items": "x"}).status_code, 400)
        self.client.force_login(self.user("pune", "Data", "Pune"))
        data = json.loads(self.post("verify_json", self.body(self.item(AGREEMENT))).content.decode("utf-8"))
        self.assertIn("outside your cities", data["results"][0]["error"])
        self.assertEqual(self.item(AGREEMENT).status, "waiting")

    def test_the_token_on_the_page_is_accepted(self):
        strict = self.client_class(enforce_csrf_checks=True)
        strict.force_login(self.data)
        html = strict.get(reverse("verification:workbench")).content.decode("utf-8")
        token = re.search(r'data-token="([^"]+)"', html).group(1)
        url, body = reverse("verification:verify_json"), json.dumps(self.body(self.item(AGREEMENT)))
        self.assertEqual(strict.post(url, body, content_type="application/json").status_code, 403)
        self.assertEqual(strict.post(url, body, content_type="application/json", HTTP_X_CSRFTOKEN=token).status_code, 200)


class QueueTests(ViewCase):
    def test_the_challan_list_counts_what_waits_for_me(self):
        _, data = self.get_json("queue_json")
        self.assertEqual(data["tabs"], {"challan": 1, "agreement": 1, "monitoring": 1, "factsheet": 0})
        row = data["rows"][0]
        self.assertEqual((row["label"], row["todo"], row["houses"], row["day"]), ("Challan 351", 2, 1, "05-12-2026"),
                         "the challan and its house; the agreement waits in its own tab")

    def test_once_the_challan_and_its_houses_are_verified_it_leaves_my_count(self):
        self.decide(self.item(CHALLAN_HOUSE))
        self.decide(self.item(CHALLAN))
        self.assertEqual(self.get_json("queue_json")[1]["tabs"]["challan"], 0)
        self.assertEqual(self.get_json("queue_json", tab="agreement")[1]["tabs"]["agreement"], 1)

    def test_a_sent_back_challan_leaves_the_list_and_its_houses_wait_for_it(self):
        self.decide(self.item(CHALLAN), "reject", points=["CH7"])
        self.assertEqual(self.get_json("queue_json")[1]["tabs"]["challan"], 0)
        response = self.decide(self.item(CHALLAN_HOUSE))
        self.assertEqual((response.status_code, self.item(CHALLAN_HOUSE).status), (403, WAITING))
        self.assertIn("challan was sent back", json.loads(response.content.decode("utf-8"))["error"])
        _, data = self.get_json("item_json", self.item(CHALLAN).pk)
        self.assertTrue(data["houses"][0]["line"]["held"])

    def test_a_challan_uploaded_again_comes_back_as_a_re_check(self):
        self.decide(self.item(CHALLAN), "reject", points=["CH7"], comment="Nothing can be read")
        paper = Record.objects.get(external_id="ch-1")
        self.replace(paper, facts.CHALLAN_PHOTO, "https://s3.ap-south-1.amazonaws.com/media/new.jpg")
        self.refresh(NOW + datetime.timedelta(days=1))
        self.assertEqual(self.item(CHALLAN).status, SENT_AGAIN)
        _, data = self.get_json("queue_json", status="recheck")
        self.assertEqual((data["rows"][0]["label"], data["rows"][0]["recheck"], data["rows"][0]["todo"]), ("Challan 351", True, 2))
        _, data = self.get_json("item_json", self.item(CHALLAN).pk)
        again = data["item"]["recheck"]
        self.assertEqual((data["item"]["status_name"], again["by"], again["wrong"], again["comment"]),
                         ("Re-check", "data", ["Blank photo"], "Nothing can be read"))
        self.assertEqual(again["changes"][0]["field"], "Photos")
        self.assertFalse(again["same_photo"])

    def test_an_administrator_in_the_data_group_works_through_the_data_level_only(self):
        anita = self.user("anita", "Data", "Thane", superuser=True)
        self.client.force_login(anita)
        self.decide(self.item(CHALLAN_HOUSE))
        self.decide(self.item(CHALLAN))
        self.assertEqual(self.get_json("queue_json")[1]["tabs"]["challan"], 0, "waits for Accounts now, not for her")
        self.assertTrue(self.get_json("item_json", self.item(CHALLAN).pk)[1]["item"]["can"]["decide"] is False)

    def test_an_administrator_in_no_group_works_through_no_level(self):
        boss = self.user("boss", superuser=True)
        self.client.force_login(boss)
        self.assertEqual(self.get_json("queue_json")[1]["tabs"]["challan"], 0)
        self.decide(self.item(CHALLAN))
        self.assertEqual(self.item(CHALLAN).step_order, 1, "not their level, nothing decided")
        self.assertEqual(steps.my_steps(boss), set())

    def test_accounts_see_the_challan_only_after_the_data_team(self):
        self.client.force_login(self.accounts)
        self.assertEqual(self.get_json("queue_json")[1]["rows"], [])
        self.client.force_login(self.data)
        self.decide(self.item(CHALLAN))
        self.client.force_login(self.accounts)
        self.assertEqual(self.get_json("queue_json")[1]["rows"][0]["todo"], 1)

    def test_search_and_status(self):
        self.assertEqual(self.get_json("queue_json", q="999")[1]["rows"], [])
        self.assertEqual(len(self.get_json("queue_json", q="351", status="all")[1]["rows"]), 1)
        self.assertEqual(self.get_json("queue_json", status="verified")[1]["rows"], [])

    def test_the_data_team_sees_what_it_checked_waiting_for_accounts(self):
        rows = lambda status: [row["label"] for row in self.get_json("queue_json", status=status)[1]["rows"]]
        self.assertEqual((rows("unchecked"), rows("next_level")), (["Challan 351"], []))
        self.decide(self.item(CHALLAN))
        self.assertEqual((rows("unchecked"), rows("next_level")), ([], ["Challan 351"]))

    def test_the_agreement_tab(self):
        _, data = self.get_json("queue_json", tab="agreement")
        self.assertEqual((data["rows"][0]["label"], data["rows"][0]["house"]), ("Agreement, house 42", "42"))


class TaskListTests(ViewCase):
    def page(self, **query):
        return self.client.get(reverse("verification:tasks"), query).content.decode("utf-8")

    def test_a_challan_and_its_houses_share_one_row(self):
        html = self.page(tab="mine")
        self.assertEqual(html.count("<strong>Challan 351</strong>"), 1)
        self.assertIn("House 42", html)
        self.assertNotIn("House 42 on challan 351", html)
        self.assertIn("House 42 on challan 351", self.page(tab="mine", one="1"))

    def test_the_history_joins_what_was_decided_together(self):
        self.client.post(reverse("verification:verify_json"), json.dumps({"items": [
            dict(id=item.pk, fingerprint=item.fingerprint, step_order=item.step_order, seen=[])
            for item in (self.item(CHALLAN), self.item(CHALLAN_HOUSE))]}), content_type="application/json")
        html = self.page(tab="done")
        self.assertEqual(html.count(">Challan 351</button>"), 1)
        self.assertIn("House 42", html)
        one = self.page(tab="done", one="1")
        self.assertEqual(one.count(">Challan 351</button>"), 1)
        self.assertIn(">House 42 on challan 351</button>", one, "one line each names the house")


class BundleTests(ViewCase):
    def test_a_challan_comes_with_its_households_and_their_agreements(self):
        _, data = self.get_json("item_json", self.item(CHALLAN).pk)
        self.assertEqual(data["item"]["level"], {"name": "Data team", "position": 1, "of": 2})
        self.assertTrue(data["item"]["can"]["decide"])
        self.assertEqual(data["item"]["history"][0]["kind"], "arrived")
        self.assertEqual(len(data["item"]["points"]), 8)
        house = data["houses"][0]
        self.assertEqual((house["number"], house["head"], house["ready"]), ("42", "Sunita Pawar", False))
        self.assertEqual(house["line"]["kind"], CHALLAN_HOUSE)
        self.assertEqual(house["line"]["photos"][0]["q"], "Challan photo")
        self.assertEqual(len(house["agreement"]["photos"]), 2)

    def test_the_whole_flow_from_the_list_to_verified(self):
        self.assertEqual(self.decide(self.item(CHALLAN_HOUSE)).status_code, 200)
        self.assertEqual(self.decide(self.item(AGREEMENT), comment="Clear").status_code, 200)
        response = self.decide(self.item(CHALLAN))
        self.assertEqual(json.loads(response.content.decode("utf-8"))["item"]["level"]["name"], "Accounts")
        self.client.force_login(self.accounts)
        self.assertEqual(self.decide(self.item(CHALLAN)).status_code, 200)
        self.assertEqual({self.item(kind).status for kind in (CHALLAN, CHALLAN_HOUSE, AGREEMENT)}, {VERIFIED})

    def test_reject_then_the_item_says_who_and_why(self):
        response = self.decide(self.item(CHALLAN), "reject", points=["CH1"], comment="The photo is too dark to read")
        item = json.loads(response.content.decode("utf-8"))["item"]
        self.assertEqual((item["status"], item["can"]["decide"]), (REJECTED, False))
        self.assertEqual(item["history"][0]["wrong"], ["Photo is blurred, dark or cut off"])

    def test_a_stale_page_gets_409_with_the_item_as_it_stands(self):
        item = self.item(AGREEMENT)
        self.decide(item)
        response = self.decide(item)
        data = json.loads(response.content.decode("utf-8"))
        self.assertEqual((response.status_code, data["item"]["status"]), (409, VERIFIED))

    def test_bad_input_is_answered_plainly(self):
        item = self.item(AGREEMENT)
        self.assertEqual(self.decide(item, "nonsense").status_code, 400)
        self.assertEqual(self.post("decide_json", {"action": "verify", "fingerprint": item.fingerprint, "step_order": "x"}, item.pk).status_code, 409)
        self.assertEqual(self.decide(item, "reject", comment="short").status_code, 400)

    def test_exception_note_and_reopen(self):
        item = self.item(AGREEMENT)
        response = self.decide(item, "exception", category="paper_lost", comment="The agreement was lost in the flood")
        self.assertTrue(json.loads(response.content.decode("utf-8"))["item"]["exception"])
        self.assertEqual(self.post("note_json", {"text": "Asked the team leader"}, item.pk).status_code, 200)
        self.assertEqual(self.post("reopen_json", {"reason": "short"}, item.pk).status_code, 400)
        self.assertEqual(self.post("reopen_json", {"reason": "Looking at this once more"}, item.pk).status_code, 200)

    def test_accepting_a_gap(self):
        gap = Gap.objects.get(kind="no_challan", phase="p2")
        self.assertEqual(self.post("gap_accept_json", {"category": "", "reason": "x"}, gap.pk).status_code, 400)
        response = self.post("gap_accept_json", {"category": "no_challan_given", "reason": "Vendor gave no paper"}, gap.pk)
        self.assertEqual(json.loads(response.content.decode("utf-8"))["gap"]["closed_as"], "excepted")
        self.assertEqual(self.post("gap_accept_json", {"category": "other", "reason": "Vendor gave no paper"}, gap.pk).status_code, 409)

    def test_a_reader_can_look_but_not_decide(self):
        self.client.force_login(self.user("reader", "Thane"))
        _, data = self.get_json("item_json", self.item(CHALLAN).pk)
        self.assertFalse(data["item"]["can"]["decide"])
        self.assertEqual(self.decide(self.item(CHALLAN)).status_code, 403)

    def test_history_downloads_as_csv(self):
        self.decide(self.item(AGREEMENT), comment="Clear")
        response = self.client.get(reverse("verification:tasks"), {"tab": "all", "format": "csv"})
        self.assertEqual(response["Content-Type"], "text/csv")
        self.assertIn("Agreement, house 42", response.content.decode("utf-8"))

    def test_the_slum_register_shows_each_phase(self):
        html = self.client.get(reverse("verification:slum", args=[self.slum.id])).content.decode("utf-8")
        self.assertIn("Material given, no challan", html)
        response = self.client.get(reverse("verification:slum", args=[self.slum.id]), {"format": "csv"})
        self.assertIn("42,Waiting", response.content.decode("utf-8"))

    def test_refresh_reads_the_copy_again_for_one_slum(self):
        self.challan("ch-9", number="359")
        response = self.post("refresh_json", {"slum": self.slum.id})
        self.assertEqual(json.loads(response.content.decode("utf-8"))["counts"]["arrived"], 2)
        self.assertEqual(self.post("refresh_json", {"slum": "x"}).status_code, 404)


@override_settings(VERIFICATION_PHOTO_CALLS_PER_MINUTE=2)
class PhotoTests(ViewCase):
    def setUp(self):
        super().setUp()
        caches["mastersheet"].clear()
        self.challan_item = self.item(CHALLAN)
        self.url = self.challan_item.facts["photos"][0]["url"]

    def photo(self, item, url):
        with mock.patch("verification.services.photos.media.sign_urls", side_effect=lambda urls: {u: u + "?signed" for u in urls}):
            return self.get_json("photo_json", item=item.pk, u=url)

    def test_a_photo_of_the_item_is_signed(self):
        response, data = self.photo(self.challan_item, self.url)
        self.assertEqual((response.status_code, data["url"]), (200, self.url + "?signed"))

    def test_the_household_line_may_show_the_challan_photo(self):
        self.assertEqual(self.photo(self.item(CHALLAN_HOUSE), self.url)[0].status_code, 200)

    def test_a_photo_of_another_item_is_refused(self):
        self.assertEqual(self.photo(self.item(AGREEMENT), self.url)[0].status_code, 403)

    def test_a_url_that_is_not_avni_media_is_never_signed(self):
        item = self.challan_item
        item.facts["photos"][0]["url"] = "https://evil.example/x.jpg"
        item.save()
        self.assertEqual(self.photo(item, "https://evil.example/x.jpg")[0].status_code, 502)
        self.assertFalse(photos.HOST.match("https://evil.example/s3.amazonaws.com/x.jpg"))

    def test_a_rejected_photo_stays_viewable_after_it_is_replaced(self):
        self.decide(self.challan_item, "reject", comment="The photo is too dark to read")
        item = self.item(CHALLAN)
        item.facts["photos"][0]["url"] = "https://s3.ap-south-1.amazonaws.com/media/new.jpg"
        item.save()
        self.assertEqual(self.photo(item, self.url)[0].status_code, 200)

    def test_avni_being_down_is_a_photo_without_a_link(self):
        from avni.client import AvniError

        down = (requests.exceptions.ConnectionError("no route"), AvniError(401, "x", "Cognito login failed"),
                subprocess.TimeoutExpired("node", 60), ValueError("not JSON"), KeyError("poolId"))
        for error in down:
            caches["mastersheet"].clear()
            with mock.patch("avni.media.get_token", side_effect=error):
                response, data = self.get_json("photo_json", item=self.challan_item.pk, u=self.url)
            self.assertEqual((response.status_code, data["error"]), (502, "AVNI gave no link for this photo. Try again."), error)

    def test_the_calls_a_minute_are_capped(self):
        self.photo(self.challan_item, self.url)
        self.photo(self.challan_item, self.url)
        self.assertEqual(self.photo(self.challan_item, self.url)[0].status_code, 429)

    def test_another_city_cannot_ask_for_a_photo(self):
        self.client.force_login(self.user("pune", "Data", "Pune"))
        response = self.client.get(reverse("verification:photo_json"), {"item": self.challan_item.pk, "u": self.url})
        self.assertEqual(response.status_code, 404)


class ErrorAndReportTests(ViewCase):
    def test_a_signed_out_json_call_gets_401_as_json(self):
        self.client.logout()
        response = self.client.get(reverse("verification:queue_json"))
        self.assertEqual((response.status_code, response["Content-Type"]), (401, "application/json"))

    def test_an_unexpected_error_is_a_plain_json_message(self):
        with mock.patch("verification.views.queue.build", side_effect=ValueError("secret detail")):
            response = self.client.get(reverse("verification:queue_json"))
        data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("secret", data["error"])

    def test_an_unknown_item_is_404_as_json(self):
        response = self.client.get(reverse("verification:item_json", args=[999999]))
        self.assertEqual((response.status_code, response["Content-Type"]), (404, "application/json"))

    def test_a_server_fault_on_one_paper_does_not_stop_the_rest(self):
        items = [self.item(AGREEMENT), self.item(CHALLAN_HOUSE)]
        body = {"items": [dict(id=i.pk, fingerprint=i.fingerprint, step_order=i.step_order) for i in items]}
        real = __import__("verification.services.decide", fromlist=["verify"]).verify
        calls = []

        def flaky(user, pk, *rest, **extra):
            calls.append(pk)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return real(user, pk, *rest, **extra)
        with mock.patch("verification.views.decide.verify", side_effect=flaky):
            data = json.loads(self.post("verify_json", body).content.decode("utf-8"))
        self.assertIn("something went wrong", data["results"][0]["error"])
        self.assertEqual((data["results"][1]["error"], self.item(CHALLAN_HOUSE).status), ("", VERIFIED))

    def test_a_level_holder_without_the_mastersheet_permission_gets_in(self):
        checker = User.objects.create_user("checker", password="pw")
        checker.groups.add(*Group.objects.filter(name__in=("Account", "Thane")))
        self.client.force_login(checker)
        self.assertEqual(self.client.get(reverse("verification:workbench")).status_code, 200)

    def test_the_city_report_has_every_sheet_and_no_formula(self):
        decide.reject(self.data, self.item(AGREEMENT).pk, self.item(AGREEMENT).fingerprint, 1, comment="=HYPERLINK(\"x\") is wrong")
        response = self.client.get(reverse("verification:city_report", args=[self.city.id]))
        from openpyxl import load_workbook
        book = load_workbook(io.BytesIO(response.content))
        self.assertEqual(book.sheetnames, ["Households", "Papers", "History", "Missing", "Donor allocations"])
        comments = [row[8] for row in book["History"].iter_rows(min_row=2, values_only=True)]
        self.assertTrue(comments[0].startswith("'="))
        self.client.force_login(self.user("pune", "Data", "Pune"))
        self.assertEqual(self.client.get(reverse("verification:city_report", args=[self.city.id])).status_code, 404)

    def test_the_history_csv_cannot_start_a_formula(self):
        decide.note(self.data, self.item(AGREEMENT).pk, "@SUM(1,2)")
        response = self.client.get(reverse("verification:tasks"), {"tab": "all", "format": "csv"})
        self.assertIn("'@SUM", response.content.decode("utf-8"))
