"""Permission matrix for data verification after the superuser change: superusers see everything, decide nothing
unless they are in the level's group."""

from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.urls import reverse

from verification.management.commands.seed_verification import seed
from verification.models import (
    AGREEMENT, CHALLAN, CHALLAN_HOUSE, EXCEPTION_CATEGORIES, MONITORING, VERIFIED, Event, Gap, MonitoringLink,
    Step,
)
from verification.tests import qa_support
from verification.tests.support import DAY, make_city, make_slum, monitoring_visit

CATEGORY = EXCEPTION_CATEGORIES[0][0]
REASON = "Seen on the phone call, photo lost"


class Perm(qa_support.Base):
    def setUp(self):
        super().setUp()
        self.boss = self.user("boss", superuser=True)
        self.sdata = self.user("sdata", "Data", superuser=True)
        self.sacc = self.user("sacc", "Account", superuser=True)
        self.sboth = self.user("sboth", "Data", "Account", superuser=True)
        self.reader = self.user("reader", "Thane")
        self.thane, self.thane_slum = self.city, self.slum
        self.pune = make_city("Pune")
        self.pune_slum = make_slum(self.pune, name="Far Nagar", code="FN1")
        seed()
        self.city, self.slum = self.pune, self.pune_slum
        self.household("hh-77", "77", "Rekha Kale")
        self.toilet("hh-77", p1=DAY(2026, 12, 5), p2=DAY(2026, 12, 9))
        self.challan("ch-9", "900", houses=("hh-77",))
        self.city, self.slum = self.thane, self.thane_slum
        self.refresh()
        self.client.logout()

    # helpers
    def seen(self, item):
        return [finding["code"] for finding in item.findings]

    def state(self):
        from verification.models import Item
        return sorted(Item.objects.values_list("id", "status", "step_order", "exception"))

    def events(self):
        return Event.objects.exclude(kind__in=("collected", "changed", "sent_again", "withdrawn")).count()

    def users(self):
        return {"boss": self.boss, "sdata": self.sdata, "sacc": self.sacc, "data": self.data,
                "accounts": self.accounts, "reader": self.reader}

    def gap(self, kind="no_photo", house="42", phase="p1", slum=None):
        slum = slum or self.thane_slum
        return Gap.objects.create(kind=kind, slum=slum, city=slum.electoral_ward.administrative_ward.city,
                                  household_number=house, phase=phase,
                                  household_uuid="hh-" + house)

    def pass_level_one(self, user=None):
        self.as_user(user or self.data)
        for item in (self.item(CHALLAN, "ch-1"), self.item(CHALLAN_HOUSE, "ch-1")):
            response = self.decide(item, seen=self.seen(item))
            self.assertEqual(response.status_code, 200, self.json_of(response))
        self.assertEqual(self.item(CHALLAN, "ch-1").step_order, 2)


class ReadTests(Perm):
    def test_every_page_and_tab_opens_for_every_user_type(self):
        for name, person in self.users().items():
            self.as_user(person)
            for page in ("workbench", "tasks", "overview", "missing"):
                self.assertEqual(self.client.get(reverse("verification:" + page)).status_code, 200, (name, page))
            for tab in ("mine", "sent_back", "done", "exceptions", "gaps", "all", "accounts"):
                self.assertEqual(self.client.get(reverse("verification:tasks"), {"tab": tab}).status_code, 200, (name, tab))
            self.assertEqual(self.client.get(reverse("verification:missing"), {"view": "check"}).status_code, 200, name)
            self.assertEqual(self.client.get(reverse("verification:slum", args=[self.thane_slum.id])).status_code, 200, name)
            self.assertEqual(self.client.get(reverse("verification:household", args=[self.thane_slum.id, "42"])).status_code,
                             200, name)
            self.assertEqual(self.client.get(reverse("verification:city_report", args=[self.thane.id])).status_code, 200, name)
            self.assertEqual(self.client.get(reverse("verification:visits_json", args=[self.thane_slum.id])).status_code, 200,
                             name)
            for tab in (CHALLAN, AGREEMENT, MONITORING, "factsheet"):
                response, _ = self.get_json("queue_json", tab=tab, status="all")
                self.assertEqual(response.status_code, 200, (name, tab))
            item = self.item(CHALLAN, "ch-1")
            self.assertEqual(self.client.get(reverse("verification:item_json", args=[item.pk])).status_code, 200, name)
            self.assertEqual(self.client.get(reverse("verification:direct_check_json", args=[item.pk])).status_code, 200,
                             name)
            response, data = self.get_json("records_json", uuids="ch-1")
            self.assertEqual((response.status_code, list(data["records"])), (200, ["ch-1"]), name)

    def test_superuser_in_no_group_lists_every_row_of_every_city(self):
        self.as_user(self.data)
        thane_rows = {tab: [row["label"] for row in self.rows(tab=tab, status="all")] for tab in (CHALLAN, AGREEMENT, MONITORING)}
        self.as_user(self.boss)
        boss_rows = {tab: [row["label"] for row in self.rows(tab=tab, status="all")] for tab in (CHALLAN, AGREEMENT, MONITORING)}
        for tab, labels in thane_rows.items():
            self.assertTrue(set(labels) <= set(boss_rows[tab]), tab)
        self.assertIn("Challan 900", boss_rows[CHALLAN], "Pune too")
        self.assertNotIn("Challan 900", thane_rows[CHALLAN])
        self.assertEqual(self.client.get(reverse("verification:household", args=[self.pune_slum.id, "77"])).status_code, 200)
        self.assertEqual({city["name"] for city in self.client.get(reverse("verification:workbench")).context["cities"]},
                         {"Thane", "Pune"})

    def test_superuser_in_no_group_waits_for_nothing(self):
        self.as_user(self.boss)
        self.assertEqual(self.tabs(), {"challan": 0, "agreement": 0, "monitoring": 0, "factsheet": 0})
        self.assertEqual(self.rows(), [], "default list 'Waiting for me' is empty")
        self.assertGreater(len(self.rows(status="open")), 0, "'Waiting for anyone' lists them")
        self.assertEqual(self.client.get(reverse("verification:tasks"), {"tab": "mine"}).context["rows"], [])

    def test_data_and_accounts_lists_unchanged(self):
        self.as_user(self.data)
        self.assertEqual(self.tabs()["challan"], 1)
        self.assertEqual([row["label"] for row in self.rows()], ["Challan 351"], "Thane only")
        self.as_user(self.accounts)
        self.assertEqual(self.tabs()["challan"], 0)
        self.pass_level_one()
        self.as_user(self.accounts)
        self.assertEqual([row["label"] for row in self.rows()], ["Challan 351"])

    def test_superuser_in_data_lists_data_work_in_every_city(self):
        self.as_user(self.sdata)
        self.assertEqual(sorted(row["label"] for row in self.rows()), ["Challan 351", "Challan 900"])

    def test_superuser_in_account_lists_after_data_team(self):
        self.as_user(self.sacc)
        self.assertEqual(self.tabs()["challan"], 0)
        self.pass_level_one()
        self.as_user(self.sacc)
        self.assertEqual([row["label"] for row in self.rows()], ["Challan 351"])


class FlagTests(Perm):
    EXPECT_ACCEPT = {"boss": False, "reader": False, "sdata": True, "sacc": False, "data": True, "accounts": False}
    EXPECT_LEVEL = {"boss": False, "reader": False, "sdata": True, "sacc": True, "data": True, "accounts": True}
    EXPECT_LINK = {"boss": False, "reader": False, "sdata": True, "sacc": False, "data": True, "accounts": False}

    def test_page_flags(self):
        for name, person in self.users().items():
            self.as_user(person)
            workbench = self.client.get(reverse("verification:workbench"))
            self.assertEqual(workbench.context["can_decide"], self.EXPECT_ACCEPT[name], name)
            self.assertEqual(workbench.context["holds_a_level"], self.EXPECT_LEVEL[name], name)
            self.assertIn('data-default-status="{}"'.format("todo" if self.EXPECT_LEVEL[name] else "open"),
                          workbench.content.decode("utf-8"), name)
            missing = self.client.get(reverse("verification:missing"))
            self.assertEqual(missing.context["can_accept"], self.EXPECT_ACCEPT[name], name)
            house = self.client.get(reverse("verification:household", args=[self.thane_slum.id, "42"]))
            self.assertEqual(house.context["can_link"], self.EXPECT_LINK[name], name)

    def item_can(self, item):
        data = self.item_data(item)
        found = [data["item"]["can"]]
        for house in data["houses"]:
            for key in ("line", "agreement", "factsheet"):
                if house.get(key):
                    found.append(house[key]["can"])
            found += [visit["can"] for visit in house["monitoring"]]
        return found

    def test_superuser_in_no_group_gets_no_can_flag_anywhere(self):
        self.as_user(self.boss)
        for item in (self.item(CHALLAN, "ch-1"), self.item(AGREEMENT, None, "hh-42"), self.item(MONITORING), self.item(CHALLAN, "ch-9")):
            for can in self.item_can(item):
                self.assertEqual((can["decide"], can["exception"], can["reopen"]), (False, False, False), item.label)
        self.pass_level_one()
        self.as_user(self.boss)
        for can in self.item_can(self.item(CHALLAN, "ch-1")):
            self.assertFalse(can["decide"] or can["exception"] or can["reopen"])
        rows = self.client.get(reverse("verification:tasks"), {"tab": "all"}).context["rows"]
        self.assertTrue(rows)
        _, records = self.get_json("records_json", uuids="ch-1,ch-9")
        for row in records["records"].values():
            self.assertFalse(row["can"]["decide"] or row["can"]["exception"] or row["can"]["reopen"])

    def test_superuser_in_data_flags(self):
        self.as_user(self.sdata)
        self.assertTrue(self.item_data(self.item(CHALLAN, "ch-1"))["item"]["can"]["decide"])
        self.assertTrue(self.item_data(self.item(CHALLAN, "ch-9"))["item"]["can"]["decide"], "Pune too")
        self.pass_level_one()
        self.as_user(self.sdata)
        can = self.item_data(self.item(CHALLAN, "ch-1"))["item"]["can"]
        self.assertFalse(can["decide"])
        self.assertIn("waiting for", can["why"].lower())

    def test_superuser_in_account_flags(self):
        self.as_user(self.sacc)
        self.assertFalse(self.item_data(self.item(CHALLAN, "ch-1"))["item"]["can"]["decide"])
        self.assertFalse(self.item_data(self.item(AGREEMENT, None, "hh-42"))["item"]["can"]["decide"])
        self.pass_level_one()
        self.as_user(self.sacc)
        self.assertTrue(self.item_data(self.item(CHALLAN, "ch-1"))["item"]["can"]["decide"])
        self.assertEqual(self.json_of(self.client.get(reverse("verification:direct_check_json",
                                                              args=[self.item(CHALLAN, "ch-1").pk])))["blockers"], [])

    def test_superuser_in_no_group_html_offers_no_action(self):
        self.gap()
        self.gap(kind="no_factsheet", phase="")
        self.as_user(self.boss)
        pages = {
            "household": reverse("verification:household", args=[self.thane_slum.id, "42"]),
            "tasks gaps": reverse("verification:tasks") + "?tab=gaps",
            "tasks mine": reverse("verification:tasks") + "?tab=mine",
            "tasks all": reverse("verification:tasks") + "?tab=all",
            "slum": reverse("verification:slum", args=[self.thane_slum.id]),
            "missing": reverse("verification:missing"),
            "missing check": reverse("verification:missing") + "?view=check",
        }
        for name, url in pages.items():
            html = self.client.get(url).content.decode("utf-8")
            for needle in ("data-vf-gap=", "data-vf-link", "data-vf-unlink", 'name="gap"', "ph-btn--primary\" data-vf-review"):
                if (name, needle) == ("missing", 'name="gap"'):
                    continue        # ticks are for a note to the team; accepting is still not offered
                self.assertNotIn(needle, html, (name, needle))
            self.assertNotIn("Accept ticked as exceptions", html, name)
        direct = self.json_of(self.client.get(reverse("verification:direct_check_json", args=[self.item(CHALLAN, "ch-1").pk])))
        self.assertEqual(direct["blockers"][0]["text"], "Waiting for the data team.")

    def test_account_users_are_not_offered_gap_buttons(self):
        """Accepting a missing paper is the data team's first level: no button for Account users, and the server refuses."""
        gap = self.gap()
        for person in (self.sacc, self.accounts):
            self.as_user(person)
            html = self.client.get(reverse("verification:tasks"), {"tab": "gaps"}).content.decode("utf-8")
            offered = 'data-vf-gap="{}"'.format(gap.pk) in html
            response = self.post("gap_accept_json", {"category": CATEGORY, "reason": REASON}, gap.pk)
            self.assertEqual((offered, response.status_code), (False, 403), person.username)


class SuperuserNoGroupWriteTests(Perm):
    def assert_nothing_changed(self, before, events):
        self.assertEqual(self.state(), before)
        self.assertEqual(self.events(), events)

    def test_decide_every_action_every_kind(self):
        self.as_user(self.boss)
        before, events = self.state(), self.events()
        for item in (self.item(CHALLAN, "ch-1"), self.item(CHALLAN_HOUSE, "ch-1"), self.item(AGREEMENT, None, "hh-42"), self.item(MONITORING),
                     self.item(CHALLAN, "ch-9")):
            for action, extra in (("verify", {"seen": self.seen(item)}), ("exception", {"category": CATEGORY, "comment": REASON}),
                                  ("reject", {"points": [], "comment": "Photo is blank, take it again"})):
                response = self.decide(item, action, **extra)
                self.assertEqual(response.status_code, 403, (item.label, action, self.json_of(response)))
        self.assert_nothing_changed(before, events)

    def test_decide_at_the_accounts_level(self):
        self.pass_level_one()
        self.as_user(self.boss)
        before, events = self.state(), self.events()
        item = self.item(CHALLAN, "ch-1")
        for action, extra in (("verify", {"seen": self.seen(item)}), ("exception", {"category": CATEGORY, "comment": REASON}),
                              ("reject", {"points": [], "comment": "Photo is blank, take it again"})):
            self.assertEqual(self.decide(item, action, **extra).status_code, 403, action)
        self.assertEqual(self.post("verify_direct_json", {"fingerprint": item.fingerprint, "seen": self.seen(item)},
                                   item.pk).status_code, 403)
        self.assert_nothing_changed(before, events)

    def test_verify_many(self):
        self.as_user(self.boss)
        before, events = self.state(), self.events()
        data = self.verify_many(self.item(CHALLAN, "ch-1"), self.item(CHALLAN_HOUSE, "ch-1"), self.item(AGREEMENT, None, "hh-42"),
                                self.item(CHALLAN, "ch-9"))
        self.assertTrue(all(row["error"] for row in data["results"]), data)
        self.assert_nothing_changed(before, events)

    def test_verify_direct(self):
        self.as_user(self.boss)
        before, events = self.state(), self.events()
        for uuid in ("ch-1", "ch-9"):
            item = self.item(CHALLAN, uuid)
            response = self.post("verify_direct_json", {"fingerprint": item.fingerprint, "seen": self.seen(item)}, item.pk)
            self.assertEqual(response.status_code, 403, uuid)
        self.assert_nothing_changed(before, events)

    def test_reopen(self):
        self.as_user(self.data)
        agreement = self.item(AGREEMENT, None, "hh-42")
        self.assertEqual(self.decide(agreement, seen=self.seen(agreement)).status_code, 200)
        self.as_user(self.boss)
        before, events = self.state(), self.events()
        response = self.post("reopen_json", {"reason": "Checking the amounts again"}, agreement.pk)
        self.assertEqual(response.status_code, 403)
        self.assert_nothing_changed(before, events)

    def test_note(self):
        """A note is not a decision: anyone who sees the paper may add one."""
        self.as_user(self.boss)
        response = self.post("note_json", {"text": "Looked at this"}, self.item(CHALLAN, "ch-1").pk)
        self.assertEqual(response.status_code, 200)

    def test_gap_accept_single_and_bulk(self):
        gaps = [self.gap(), self.gap(kind="no_factsheet", phase=""), self.gap(kind="no_monitoring", phase="p1"),
                self.gap(house="77", slum=self.pune_slum)]
        self.as_user(self.boss)
        for gap in gaps:
            response = self.post("gap_accept_json", {"category": CATEGORY, "reason": REASON}, gap.pk)
            self.assertEqual(response.status_code, 403, gap.kind)
        response = self.client.post(reverse("verification:missing_accept"),
                                    {"gap": [gap.pk for gap in gaps], "category": CATEGORY, "reason": REASON})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Gap.objects.filter(pk__in=[gap.pk for gap in gaps], closed_on=None).count(), 4)

    def test_link_and_unlink(self):
        visit = monitoring_visit(self, uuid="mon-extra", phases=("1st phase",))
        self.refresh()
        self.as_user(self.boss)
        body = {"household": "hh-42", "visit": visit.external_id, "phases": ["p2"], "comment": "Phase 2 was seen too"}
        self.assertEqual(self.post("link_json", body, self.thane_slum.id).status_code, 403)
        self.assertFalse(MonitoringLink.objects.exists())
        self.as_user(self.data)
        self.assertEqual(self.post("link_json", body, self.thane_slum.id).status_code, 200)
        link = MonitoringLink.objects.get()
        self.as_user(self.boss)
        self.assertEqual(self.post("unlink_json", {"reason": "Linked by mistake"}, link.pk).status_code, 403)
        link.refresh_from_db()
        self.assertIsNone(link.removed_on)

    def test_refresh_is_allowed(self):
        """Re-reading the synced copy is not a decision."""
        self.as_user(self.boss)
        response = self.post("refresh_json", {"slum": self.thane_slum.id})
        self.assertEqual(response.status_code, 200)


class SuperuserDataTests(Perm):
    def test_does_data_levels_only(self):
        self.pass_level_one(self.sdata)
        self.as_user(self.sdata)
        item = self.item(CHALLAN, "ch-1")
        self.assertEqual(self.decide(item, seen=self.seen(item)).status_code, 403)
        self.assertEqual(self.post("verify_direct_json", {"fingerprint": item.fingerprint, "seen": self.seen(item)},
                                   item.pk).status_code, 403)
        for paper in (self.item(AGREEMENT, None, "hh-42"), self.item(MONITORING)):
            self.assertEqual(self.decide(paper, seen=self.seen(paper)).status_code, 200, paper.label)

    def test_accepts_gaps_and_links(self):
        gap = self.gap()
        self.as_user(self.sdata)
        self.assertEqual(self.post("gap_accept_json", {"category": CATEGORY, "reason": REASON}, gap.pk).status_code, 200)
        visit = monitoring_visit(self, uuid="mon-extra", phases=("1st phase",))
        self.refresh()
        body = {"household": "hh-42", "visit": visit.external_id, "phases": ["p2"], "comment": "Phase 2 was seen too"}
        self.assertEqual(self.post("link_json", body, self.thane_slum.id).status_code, 200)
        link = MonitoringLink.objects.get()
        self.assertEqual(self.post("unlink_json", {"reason": "Linked by mistake"}, link.pk).status_code, 200)

    def test_reopen_a_challan_accounts_verified(self):
        self.pass_level_one()
        self.as_user(self.accounts)
        item = self.item(CHALLAN, "ch-1")
        self.assertEqual(self.decide(item, seen=self.seen(item)).status_code, 200)
        self.as_user(self.sdata)
        self.assertEqual(self.post("reopen_json", {"reason": "Checking the amounts again"}, item.pk).status_code, 200)

    def test_acts_in_a_city_of_no_group(self):
        """city_ids is None for a superuser: a superuser in Data with no city group decides in every city."""
        self.as_user(self.sdata)
        item = self.item(CHALLAN, "ch-9")
        response = self.decide(item, seen=self.seen(item))
        self.assertEqual(response.status_code, 200)

    def test_plain_data_user_of_thane_cannot_act_in_pune(self):
        self.as_user(self.data)
        item = self.item(CHALLAN, "ch-9")
        self.assertEqual(self.decide(item, seen=self.seen(item)).status_code, 404)


class SuperuserAccountTests(Perm):
    def test_does_the_account_level_only(self):
        self.as_user(self.sacc)
        for item in (self.item(CHALLAN, "ch-1"), self.item(CHALLAN_HOUSE, "ch-1"), self.item(AGREEMENT, None, "hh-42"), self.item(MONITORING)):
            self.assertEqual(self.decide(item, seen=self.seen(item)).status_code, 403, item.label)
        gap = self.gap()
        self.assertEqual(self.post("gap_accept_json", {"category": CATEGORY, "reason": REASON}, gap.pk).status_code, 403)
        self.pass_level_one()
        self.as_user(self.sacc)
        item = self.item(CHALLAN, "ch-1")
        self.assertEqual(self.decide(item, seen=self.seen(item)).status_code, 200)
        self.assertEqual(self.item(CHALLAN, "ch-1").status, VERIFIED)

    def test_exception_at_the_account_level(self):
        self.pass_level_one()
        self.as_user(self.sacc)
        item = self.item(CHALLAN, "ch-1")
        self.assertEqual(self.decide(item, "exception", category=CATEGORY, comment=REASON).status_code, 200)

    def test_exception_switched_off_is_refused_for_a_superuser_too(self):
        Step.objects.filter(kind=CHALLAN, order=2).update(allow_exception=False)
        self.pass_level_one()
        self.as_user(self.sacc)
        item = self.item(CHALLAN, "ch-1")
        self.assertFalse(self.item_data(item)["item"]["can"]["exception"])
        self.assertEqual(self.decide(item, "exception", category=CATEGORY, comment=REASON).status_code, 403)

    def test_verify_direct(self):
        """Check now is a decision at the Accounts level: refused until the data team has checked the challan."""
        self.as_user(self.sacc)
        item = self.item(CHALLAN, "ch-1")
        response = self.post("verify_direct_json", {"fingerprint": item.fingerprint, "seen": self.seen(item)}, item.pk)
        self.assertEqual((response.status_code, self.json_of(response)["error"]), (403, "Waiting for the data team."))
        self.pass_level_one()
        self.as_user(self.sacc)
        response = self.post("verify_direct_json", {"fingerprint": item.fingerprint, "seen": self.seen(item)}, item.pk)
        self.assertEqual(response.status_code, 200, self.json_of(response))
        self.assertEqual((self.json_of(response)["done"], self.json_of(response)["waiting_for"]), (True, ""))
        self.assertEqual(self.item(CHALLAN, "ch-1").status, VERIFIED)

    def test_verify_direct_in_any_city(self):
        item = self.item(CHALLAN, "ch-9")
        self.as_user(self.sdata)
        self.assertEqual(self.decide(item, seen=self.seen(item)).status_code, 200)
        self.as_user(self.sacc)
        response = self.post("verify_direct_json", {"fingerprint": item.fingerprint, "seen": self.seen(item)}, item.pk)
        self.assertEqual(response.status_code, 200)

    def test_plain_accounts_of_thane_cannot_direct_verify_pune(self):
        self.as_user(self.accounts)
        item = self.item(CHALLAN, "ch-9")
        response = self.post("verify_direct_json", {"fingerprint": item.fingerprint, "seen": self.seen(item)}, item.pk)
        self.assertEqual(response.status_code, 404)


class BothGroupsTests(Perm):
    def test_superuser_in_both_cannot_pass_two_levels(self):
        self.pass_level_one(self.sboth)
        self.as_user(self.sboth)
        item = self.item(CHALLAN, "ch-1")
        response = self.decide(item, seen=self.seen(item))
        self.assertEqual(response.status_code, 403)
        self.assertIn("second person", self.json_of(response)["error"])

    def test_superuser_in_both_direct_after_passing_level_one(self):
        """A person who passed level 1 cannot then pass the challan directly for Accounts: a second person must."""
        self.pass_level_one(self.sboth)
        self.as_user(self.sboth)
        item = self.item(CHALLAN, "ch-1")
        response = self.post("verify_direct_json", {"fingerprint": item.fingerprint, "seen": self.seen(item)}, item.pk)
        self.assertEqual(response.status_code, 403)
        self.assertIn("second person", self.json_of(response)["error"])

    def test_plain_user_in_both_direct_after_passing_level_one(self):
        both = self.user("both", "Data", "Account", "Thane")
        self.pass_level_one(both)
        self.as_user(both)
        item = self.item(CHALLAN, "ch-1")
        response = self.post("verify_direct_json", {"fingerprint": item.fingerprint, "seen": self.seen(item)}, item.pk)
        self.assertEqual(response.status_code, 403)
        self.assertNotEqual(self.item(CHALLAN, "ch-1").status, VERIFIED)


class ReaderTests(Perm):
    def test_reader_writes_nothing(self):
        gap = self.gap()
        self.as_user(self.reader)
        before = self.state()
        for item in (self.item(CHALLAN, "ch-1"), self.item(AGREEMENT, None, "hh-42")):
            self.assertEqual(self.decide(item, seen=self.seen(item)).status_code, 403)
        item = self.item(CHALLAN, "ch-1")
        self.assertEqual(self.post("verify_direct_json", {"fingerprint": item.fingerprint}, item.pk).status_code, 403)
        self.assertEqual(self.post("gap_accept_json", {"category": CATEGORY, "reason": REASON}, gap.pk).status_code, 403)
        self.assertEqual(self.state(), before)


class MonitoringRuleTests(Perm):
    def test_seed_and_default_off(self):
        self.assertFalse(Step.objects.filter(needs_monitoring=True).exists())

    def test_level_switched_on_refuses_and_off_lets_through(self):
        self.pass_level_one()
        item = self.item(CHALLAN, "ch-1")
        self.as_user(self.accounts)
        Step.objects.filter(kind=CHALLAN, order=2).update(needs_monitoring=True)
        with mock.patch("verification.services.monitoring.unmonitored_on_challan", return_value=["42"]):
            self.assertEqual(self.decide(item, seen=self.seen(item)).status_code, 400)
            response = self.post("verify_direct_json", {"fingerprint": item.fingerprint, "seen": self.seen(item)}, item.pk)
            self.assertEqual(response.status_code, 400)
            blockers = self.json_of(self.client.get(reverse("verification:direct_check_json", args=[item.pk])))["blockers"]
            self.assertTrue(any("monitoring" in row["text"] for row in blockers))
            Step.objects.filter(kind=CHALLAN, order=2).update(needs_monitoring=False)
            self.assertEqual(self.json_of(self.client.get(reverse("verification:direct_check_json", args=[item.pk])))["blockers"], [])
            self.assertEqual(self.decide(item, seen=self.seen(item)).status_code, 200)

    def test_level_one_switched_on_refuses_data_team(self):
        Step.objects.filter(kind=CHALLAN, order=1).update(needs_monitoring=True)
        item = self.item(CHALLAN, "ch-1")
        self.as_user(self.data)
        with mock.patch("verification.services.monitoring.unmonitored_on_challan", return_value=["42"]):
            self.assertEqual(self.decide(item, seen=self.seen(item)).status_code, 400)

    def test_the_deploy_step_switches_off_challan_levels_only(self):
        Step.objects.filter(kind=CHALLAN).update(needs_monitoring=True)
        Step.objects.filter(kind=AGREEMENT).update(needs_monitoring=True)
        call_command("seed_verification", "--no-monitoring-gate", stdout=StringIO())
        self.assertFalse(Step.objects.filter(kind=CHALLAN, needs_monitoring=True).exists())
        self.assertTrue(Step.objects.filter(kind=AGREEMENT, needs_monitoring=True).exists(), "other kinds left alone")
