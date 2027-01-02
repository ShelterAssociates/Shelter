"""A house goes on a bill only after its challan, its agreement and its monitoring visit are verified at every level."""

import datetime

from django.contrib.auth.models import Group
from django.core import mail as mail_box
from django.urls import reverse
from django.utils import timezone

from invoices import bills, desk, mail, requests
from invoices.models import CheckRequest, Invoice
from invoices.tests.support import DAY, NOW, make_user
from invoices.tests.test_api import ApiCase
from invoices.tests.test_checks import TODAY
from mastersheet.models import ToiletConstruction
from survey.models import Record
from verification.management.commands.seed_verification import seed
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, MONITORING, CitySetting, Event, Item, Step
from verification.services import agreements, decide


class CheckedCase(ApiCase):
    """Challans pass the data team, Accounts 1 and Accounts 2; everything else the data team alone."""

    monitoring_done = False

    def setUp(self):
        super().setUp()
        seed()
        account = Group.objects.get(name="Account")
        Step.objects.filter(kind=CHALLAN, order=2).update(name="Accounts 1")
        Step.objects.create(kind=CHALLAN, order=3, name="Accounts 2", group=account)
        city = Group.objects.get(name=str(self.city))
        self.data, self.second = make_user("data-person", "Data"), make_user("accounts-two", "Account")
        for person in (self.data, self.second):
            person.groups.add(city)

    def paper_of(self, kind, house="hh-2", record="ch-1"):
        return Item.objects.get(kind=kind, **({"household_uuid": house} if kind == AGREEMENT else
                                              {"record_uuid": record} if kind == CHALLAN else
                                              {"record_uuid": record, "household_uuid": house}))

    def wait(self, kind, status="waiting", order=1, **which):
        paper = self.paper_of(kind, **which)
        Item.objects.filter(pk=paper.pk).update(status=status, step_order=order)
        return paper

    def draft(self, invoice=None, **fields):
        return bills.build(self.form(**fields), self.accounts, invoice, today=TODAY)

    def said(self, code, kind="stop", **fields):
        return [remark.text for remark in self.draft(**fields)["remarks"] if remark.code == code and remark.kind == kind]

    def group(self, challan="ch-1", vendor=None):
        found = self.get("ready_json", city=self.city.id, vendor=(vendor or self.vendor).id).json()["groups"]
        return [group for group in found if group["challan"]["uuid"] == challan][0]

    def enter(self, invoice=None, finish=True, **fields):
        form = self.form(**fields)
        if invoice is not None:
            form["version"] = Invoice.objects.get(pk=invoice.pk).version
        form["bill_total"] = str(bills.build(form, self.accounts, invoice, today=TODAY)["figures"].system_total)
        return bills.save(form, self.accounts, invoice, finish=finish, today=TODAY)[0]

    def refused(self, *args, **fields):
        with self.assertRaises(bills.Refused) as caught:
            self.enter(*args, **fields)
        return caught.exception


class AgreementFirstTests(CheckedCase):
    def test_a_house_waits_for_its_agreement(self):
        self.wait(AGREEMENT)
        self.assertEqual(self.said("A38"), ["House 416: its agreement is not verified yet: waiting for the data team"])
        group = self.group()
        self.assertEqual(group["state"], "waiting")
        self.assertIn({"text": "Agreement of 1 house: waiting for the data team", "who": "Ask the data team to check it first",
                       "team": "data"}, group["blocks"])
        self.assertEqual([(paper["kind"], paper["ask"]) for paper in group["papers"]], [("agreement", True)])

    def test_it_is_not_asked_when_the_city_says_so(self):
        self.wait(AGREEMENT)
        CitySetting.objects.filter(city=self.city).update(bill_needs_agreement=False)
        self.assertEqual(self.said("A38"), [])
        self.assertEqual(self.group()["state"], "ready")

    def test_a_sent_back_agreement_waits_for_the_field_team(self):
        self.wait(AGREEMENT, "rejected")
        self.assertEqual(self.said("A38"), ["House 416: its agreement is not verified yet: sent back to the field team"])
        self.assertEqual([paper["ask"] for paper in self.group()["papers"]], [True])

    def test_an_agreement_passed_with_an_exception_is_enough(self):
        Item.objects.filter(kind=AGREEMENT).update(exception=True)
        self.assertEqual(self.group()["state"], "ready")

    def test_a_cancelled_agreement_stays_a5(self):
        self.wait(AGREEMENT)
        self.answer(Record.objects.get(external_id="tr-hh-2"), "Date on which agreement is cancelled", day=DAY(2026, 12, 8))
        self.assertEqual((len(self.said("A5")), self.said("A38")), (1, []))

    def test_an_agreement_outside_verification_is_not_asked_for(self):
        self.household("hh-9", "490")
        self.tracking("hh-9", p1_day=DAY(2026, 11, 20), uuid="tr-9")
        self.challan("ch-9", "190", ["hh-9"], day=DAY(2026, 11, 20))
        self.assertEqual(self.said("A38", groups=[{"challan": "ch-9"}]), [])

    def test_an_agreement_in_scope_that_is_not_there_yet_waits(self):
        Item.objects.filter(kind=AGREEMENT, household_uuid="hh-2").delete()
        self.assertEqual(self.said("A38"), ["House 416: its agreement is not verified yet: not in data verification yet"])

    def test_a_written_off_house_is_not_held(self):
        self.wait(AGREEMENT)
        ToiletConstruction.objects.create(slum=self.slum, household_number="416", status="7", written_off_uuid="tr-hh-2",
                                          phase_one_material_date=DAY(2026, 12, 5))
        self.assertEqual(self.said("A38"), [])

    def test_the_bill_and_the_level_that_needs_agreements_name_the_same_houses(self):
        paper, challan = self.paper_of(AGREEMENT), self.paper_of(CHALLAN)
        Item.objects.filter(pk=self.paper_of(CHALLAN_HOUSE).pk).update(household_number="416")

        def same(*houses):
            held = [remark.where["number"] for remark in self.draft()["remarks"] if remark.code == "A38"]
            self.assertEqual((held, agreements.unverified_on_challan(challan)), (list(houses), list(houses)))

        same()
        for status in ("waiting", "sent_again", "changed", "rejected", "withdrawn"):
            Item.objects.filter(pk=paper.pk).update(status=status)
            same("416")
        ToiletConstruction.objects.create(slum=self.slum, household_number="416", status="7", written_off_uuid="tr-hh-2",
                                          phase_one_material_date=DAY(2026, 12, 5))
        same()
        ToiletConstruction.objects.all().delete()
        same("416")
        self.answer(Record.objects.get(external_id="tr-hh-2"), "Date on which agreement is cancelled", day=DAY(2026, 12, 8))
        Item.objects.filter(pk=paper.pk).update(status="waiting", facts={"is_cancelled": True})
        same()

    def test_only_houses_the_vendor_is_billed_for_are_asked(self):
        self.wait(AGREEMENT)
        self.assertEqual(self.group("ch-2", self.navkar)["state"], "ready")     # challan 124 lists only house 415

    def test_a_trial_bill_is_held_too(self):
        from invoices.tests.test_switch import set_switch
        from invoices.models import TRIAL

        set_switch(TRIAL)
        self.wait(AGREEMENT)
        self.assertIn("A38", [remark.code for remark in self.refused().remarks])


class TypedPostTests(CheckedCase):
    """The page never offers them, so these are typed by hand."""

    def test_nothing_unchecked_is_saved_not_even_as_a_draft(self):
        for kind in (CHALLAN, CHALLAN_HOUSE, AGREEMENT):
            paper = self.wait(kind)
            for finish in (True, False):
                answer = self.post("save_json", dict(self.form(bill_total="1"), finish=finish))
                self.assertEqual(answer.status_code, 409, (kind, finish))
            Item.objects.filter(pk=paper.pk).update(status="verified")
        self.assertFalse(Invoice.objects.exists())
        self.assertEqual(self.post("save_json", dict(self.form(), finish=False)).status_code, 200)

    def test_a_draft_that_waits_again_can_still_be_saved_but_not_entered(self):
        draft = self.enter(finish=False)
        self.wait(CHALLAN, "changed")
        draft = self.enter(draft, finish=False)
        self.assertEqual(draft.status, "draft")
        self.assertIn("A3", [remark.code for remark in self.refused(draft).remarks])

    def test_an_entered_bill_is_still_corrected_and_paid(self):
        bill = self.enter()
        self.wait(AGREEMENT, "changed")
        found = {remark.code: remark for remark in self.draft(bill, version=bill.version)["remarks"]}
        self.assertEqual(found["A38"].kind, "remark")
        bill = self.enter(bill)
        bills.mark_paid(bill, self.accounts)
        self.assertEqual(Invoice.objects.get().status, "paid")

    def test_nothing_unchecked_is_added_to_an_entered_bill(self):
        self.household("hh-5", "500")
        self.tracking("hh-5", p1_day=DAY(2026, 12, 6), uuid="tr-5")
        self.challan("ch-5", "125", ["hh-5"], day=DAY(2026, 12, 6))
        self.verified_house("hh-5", "500", "ch-5")
        self.paper("challan", "ch-5")
        bill, both = self.enter(), [{"challan": "ch-1"}, {"challan": "ch-5"}]
        self.wait(AGREEMENT, house="hh-5")
        self.assertIn("A38", [remark.code for remark in self.refused(bill, groups=both).remarks if remark.kind == "stop"])
        self.paper_of(AGREEMENT, "hh-5")
        Item.objects.filter(kind=AGREEMENT).update(status="verified")
        self.assertEqual(self.enter(bill, groups=both).status, "entered")


class WhoChecksTests(CheckedCase):
    def check(self, person):
        self.client.force_login(person)
        group = self.group()
        return group["can_check"], group["waits_at"], group["check_why"]

    def press(self, person):
        paper = self.paper_of(CHALLAN)
        self.client.force_login(person)
        return self.client.post(reverse("verification:verify_direct_json", args=[paper.pk]), '{"fingerprint": "f", "seen": []}',
                                content_type="application/json")

    def test_check_now_only_at_ones_own_level(self):
        self.wait(CHALLAN)
        self.assertEqual(self.check(self.accounts), (False, "Waiting for the data team", ""))
        self.assertEqual(self.check(self.admin), (False, "Waiting for the data team", ""))
        self.assertEqual(self.press(self.accounts).status_code, 403)
        self.wait(CHALLAN, order=2)
        self.assertEqual(self.check(self.accounts), (True, "Waiting for Accounts 1", ""))

    def test_after_accounts_1_it_waits_for_accounts_2_and_a_second_person(self):
        self.wait(CHALLAN, order=2)
        answer = self.press(self.accounts).json()
        self.assertEqual((answer["done"], answer["waiting_for"]), (False, "Accounts 2"))
        can_check, waits_at, why = self.check(self.accounts)
        self.assertEqual((can_check, waits_at), (False, "Waiting for Accounts 2"))
        self.assertIn("second person", why)
        self.assertEqual(self.check(self.second), (True, "Waiting for Accounts 2", ""))
        self.assertTrue(self.press(self.second).json()["done"])
        self.assertEqual(self.group()["state"], "ready")

    def test_people_chosen_for_a_level_are_the_only_ones(self):
        Step.objects.get(kind=CHALLAN, order=2).people.add(self.second)
        self.wait(CHALLAN, order=2)
        self.assertEqual([self.check(person)[0] for person in (self.accounts, self.second)], [False, True])

    def test_the_lines_say_who_acts(self):
        self.wait(CHALLAN, order=2)
        self.assertEqual(self.group()["blocks"][0], {"text": "Challan: waiting for Accounts 1", "who": "Check now", "team": "you"})
        self.wait(CHALLAN, order=3)
        Event.objects.create(item=self.paper_of(CHALLAN), kind="verified", step_order=2, step_name="Accounts 1", user=self.accounts,
                             fingerprint="f", facts={})
        self.assertEqual(self.group()["blocks"][0], {"text": "Challan: waiting for Accounts 2",
                                                     "who": "Accounts 2 checks it in Data verification", "team": "data"})

    def test_a_house_on_a_sent_back_challan_waits_for_the_challan(self):
        self.wait(CHALLAN, "rejected")
        self.wait(CHALLAN_HOUSE)
        texts = [block["text"] for block in self.group()["blocks"]]
        self.assertEqual(texts, ["Challan: sent back to the field team",
                                 "1 house line on the challan: checked again when the challan comes again"])


class AskTests(CheckedCase):
    SENT_BACK = timezone.make_aware(datetime.datetime(2026, 12, 30, 9, 0))

    def ask(self, paper, status=200, **fields):
        answer = self.post("check_request_json", dict({"item": paper.pk}, **fields))
        self.assertEqual(answer.status_code, status, answer.content)
        return answer.json()

    def rows(self):
        """{words: (sent back on, asked on, asked by)} of what the page offers to ask the data team."""
        return {row["text"]: (row["sent_back"], row["asked_on"], row["asked_by"]) for row in self.group()["asks"]}

    def send_back(self, kind, **which):
        paper = self.wait(kind, "rejected", **which)
        Item.objects.filter(pk=paper.pk).update(rejected_on=self.SENT_BACK)
        return paper

    def visited(self, house, status, uuid="v-1"):
        Item.objects.filter(kind=AGREEMENT, household_uuid=house).update(info={"phases": {"p1": "2026-12-05"}})
        Item.objects.filter(record_uuid="ch-1").update(phase="p1")
        return Item.objects.create(kind=MONITORING, slum=self.slum, city=self.city, record_uuid=uuid, household_uuid=house,
                                   status=status, fingerprint="f", rejected_on=self.SENT_BACK if status == "rejected" else None,
                                   facts={"day": "2026-12-06", "phases": ["p1"]}) if status else None

    def test_every_paper_is_named_with_its_houses(self):
        self.wait(CHALLAN)
        self.wait(CHALLAN_HOUSE)
        self.wait(CHALLAN_HOUSE, house="hh-1")
        self.wait(AGREEMENT, house="hh-1")
        self.send_back(AGREEMENT)
        self.assertEqual(self.rows(), {
            "verify the challan": ("", "", ""), "verify the houses on the challan: houses 415, 416": ("", "", ""),
            "verify the agreement: house 415": ("", "", ""), "verify the agreement: house 416": ("30-Dec-2026", "", "")})

    def test_monitoring_is_named_by_what_is_missing(self):
        for status, words, sent_back in (("waiting", "check the Phase 1 monitoring visit: house 416", ""),
                                         ("rejected", "check the Phase 1 monitoring visit: house 416", "30-Dec-2026"),
                                         (None, "link the Phase 1 monitoring visit: house 416", "")):
            Item.objects.filter(kind=MONITORING).delete()
            self.visited("hh-2", status)
            self.assertEqual(self.rows(), {words: (sent_back, "", "")}, status)

    def test_a_sent_back_paper_is_asked_for_and_stays_open_until_it_is_verified(self):
        paper = self.send_back(AGREEMENT)
        self.ask(paper, note="The vendor comes on Monday")
        for status in ("rejected", "sent_again"):
            Item.objects.filter(pk=paper.pk).update(status=status)
            self.assertEqual(len(requests.open_checks_for(self.admin)), 1, status)
        self.client.force_login(self.admin)
        page = self.client.get("/verification/tasks/", {"tab": "accounts", "cycle": "custom"})
        for wanted in ('data-vf-review="', "verification/verify.js", 'name="from"', ">Show<"):
            self.assertContains(page, wanted)
        decide.verify(self.data, paper.pk, "f", 1)
        self.assertEqual(requests.open_checks_for(self.admin), [])

    def test_a_cancelled_agreement_is_not_asked_for_any_more(self):
        paper = self.send_back(AGREEMENT)
        self.ask(paper)
        Item.objects.filter(pk=paper.pk).update(facts={"is_cancelled": True})
        self.assertEqual(requests.open_checks_for(self.admin), [])

    def test_a_sent_back_visit_keeps_its_request_open(self):
        visit = self.visited("hh-2", "rejected")
        self.ask(self.paper_of(CHALLAN_HOUSE), kind="monitoring")
        self.assertEqual(len(requests.open_checks_for(self.admin)), 1)
        self.assertTrue(Event.objects.filter(item=visit, kind="note").exists(), "the visit itself says it was asked for")
        Item.objects.filter(pk=visit.pk).update(status="verified")
        self.assertEqual(requests.open_checks_for(self.admin), [])

    def test_a_challan_accounts_sent_back_is_the_data_teams_again(self):
        self.ask(self.send_back(CHALLAN, order=2))
        self.assertEqual(len(requests.open_checks_for(self.admin)), 1)

    def test_a_level_before_accounts_is_asked_whatever_its_name_or_team(self):
        """The Levels page can rename the first level or give it to another team."""
        paper = self.wait(CHALLAN)
        level = Step.objects.get(kind=CHALLAN, order=1)
        for name, team in (("Field data check", "Data"), ("Field check", "Mobilisers")):
            Step.objects.filter(pk=level.pk).update(name=name, group=Group.objects.get_or_create(name=team)[0])
            self.assertIn("Ask {} to check it first".format(name), [block["who"] for block in self.group()["blocks"]])
            requests.ask_check(self.accounts, paper.pk, None)
            requests.close_checks()
            self.assertEqual(CheckRequest.objects.filter(item=paper, closed_on=None).count(), 1)
        Item.objects.filter(pk=paper.pk).update(step_order=2)
        self.assertEqual(self.group()["blocks"][0]["who"], "Check now")
        requests.close_checks()
        self.assertFalse(CheckRequest.objects.filter(item=paper, closed_on=None).exists())

    def test_closed_when_the_data_team_is_done_though_accounts_still_check(self):
        paper = self.wait(CHALLAN)
        self.ask(paper)
        self.assertEqual(len(requests.open_checks_for(self.admin)), 1)
        decide.verify(self.data, paper.pk, "f", 1)
        self.assertEqual(requests.open_checks_for(self.admin), [])
        self.assertEqual(self.rows(), {})

    def test_several_papers_in_one_go(self):
        papers = [self.wait(CHALLAN), self.wait(CHALLAN_HOUSE), self.send_back(AGREEMENT)]
        done = self.wait(AGREEMENT, "verified", house="hh-1")
        sent = [{"item": paper.pk, "kind": "paper"} for paper in papers + [done]]
        answer = self.post("check_request_json", {"papers": sent, "note": "The vendor comes on Monday"}).json()
        self.assertEqual((answer["asked"], CheckRequest.objects.count()), (3, 3), "the verified one is left out")
        self.post("check_request_json", {"papers": sent})
        self.assertEqual(CheckRequest.objects.count(), 3, "never a second open request")
        name = self.accounts.get_full_name() or self.accounts.username
        today = timezone.localdate().strftime("%d-%b-%Y")
        self.assertEqual({row[1:] for row in self.rows().values()}, {(today, name)})

    def test_what_cannot_be_read_is_refused(self):
        paper = self.wait(CHALLAN)
        for papers in ([], "x", [5], [{"item": "x"}], [{"item": paper.pk, "kind": "note"}], [{"item": paper.pk}] * 501):
            self.assertEqual(self.post("check_request_json", {"papers": papers}).status_code, 400, papers)
        self.assertFalse(CheckRequest.objects.exists())

    def test_the_data_team_sees_who_asked_when_and_the_note(self):
        paper = self.send_back(AGREEMENT)
        self.ask(paper, note="The vendor comes on Monday")
        event = Event.objects.get(item=paper, kind="note")
        self.assertEqual((event.comment, event.user), ("Accounts asked the data team to verify the agreement.\n"
                                                       "Note: The vendor comes on Monday", self.accounts))
        check = requests.open_checks_for(self.admin)[0]
        self.assertEqual((check.note, check.asked_on, check.sent_back), ("The vendor comes on Monday", event.created_on, self.SENT_BACK))
        self.client.force_login(self.admin)
        for page in (reverse("verification:tasks") + "?tab=accounts", reverse("invoices:requests")):
            shown = self.client.get(page).content.decode()
            self.assertIn("The vendor comes on Monday", shown, page)
            self.assertIn("sent back to the field team on 30-Dec-2026", shown, page)
        self.assertEqual(mail_box.outbox, [])

    def test_asked_without_a_note(self):
        self.ask(self.wait(CHALLAN))
        self.assertEqual(requests.open_checks_for(self.admin)[0].note, "")

    def test_what_waits_for_accounts_is_not_asked_but_takes_a_note(self):
        paper = self.wait(CHALLAN, order=3)
        self.assertEqual(self.rows(), {})
        self.assertIn("does not wait for the data team", self.ask(paper, 409)["error"])
        self.assertIsNone(self.ask(paper, kind="note", note="Please check before Friday")["check"])
        self.assertFalse(CheckRequest.objects.exists())
        self.assertEqual(Event.objects.get(item=paper).comment, "Please check before Friday")
        self.ask(paper, 400, kind="note", note="  ")
        self.ask(paper, 400, kind="note", note="x" * 1001)

    def test_another_city_cannot_ask_or_note(self):
        paper = self.wait(CHALLAN)
        self.client.force_login(make_user("other-city", "Account"))
        self.ask(paper, 403, kind="note", note="Please check")
        self.assertEqual(self.post("check_request_json", {"papers": [{"item": paper.pk}]}).status_code, 403)
        self.assertFalse(Event.objects.exists() or CheckRequest.objects.exists())


class WalkTests(CheckedCase):
    """House 500 on challan 125, from nothing checked to billed: every place says the same at every point."""

    def setUp(self):
        super().setUp()
        self.household("hh-5", "500")
        self.tracking("hh-5", p1_day=DAY(2026, 12, 6), uuid="tr-5")
        self.challan("ch-5", "125", ["hh-5"], day=DAY(2026, 12, 6))
        self.paper("challan", "ch-5", status="waiting")
        self.paper("challan_house", "ch-5", "hh-5", number="500", status="waiting")
        self.paper("agreement", "hh-5", "hh-5", number="500", status="waiting")
        Item.objects.filter(household_uuid="hh-5", kind=AGREEMENT).update(info={"phases": {"p1": "2026-12-06"}})
        Item.objects.filter(record_uuid="ch-5").update(phase="p1")

    def everywhere(self, codes):
        """The bill, its list of challans, the vendor card, the to-bill list and the accounts mail all hold the house for `codes`."""
        ready = not codes
        group = self.group("ch-5")
        self.assertEqual(group["state"], "ready" if ready else "waiting")
        today = datetime.date.today()
        card = [card for card in desk.build_cards(self.city, today) if card["vendor"] == self.vendor][0]
        self.assertEqual((card["houses_ready"], card["challans_ready"], card["checks_waiting"]), (3, 2, 0) if ready else (2, 1, 1))
        held = [one for one in card["groups"] if one["challan"]["uuid"] == "ch-5"][0]
        self.assertEqual(sorted(held["waiting_codes"]), sorted(codes))
        listed = [row["group"] for row in self.get("to_bill", city=self.city.id, cycle="").context["groups"]]
        self.assertEqual([one["state"] for one in listed if one["challan"]["uuid"] == "ch-5"], [group["state"]])
        rows = [row for row in mail.pending(self.city, today, NOW)[0] if row[4] == "125"]
        self.assertEqual(len(rows), len(codes), rows)
        stops = [remark.code for remark in self.draft(groups=[{"challan": "ch-5"}])["remarks"] if remark.kind == "stop"]
        self.assertEqual(sorted(code for code in stops if code in ("A3", "A4", "A31", "A38")), sorted(codes))
        if not ready:
            self.refused(groups=[{"challan": "ch-5"}])

    def test_one_house_from_start_to_bill(self):
        challan, line = self.paper_of(CHALLAN, record="ch-5"), self.paper_of(CHALLAN_HOUSE, "hh-5", "ch-5")
        self.everywhere(["A3", "A4", "A31", "A38"])
        for paper in self.group("ch-5")["papers"]:
            requests.ask_check(self.accounts, paper["id"], None, paper["asks"])
        self.assertEqual(len(requests.open_checks_for(self.admin)), 4)
        decide.verify(self.data, challan.pk, "f", 1)
        decide.verify(self.data, line.pk, "f", 1)
        self.everywhere(["A3", "A31", "A38"])
        decide.verify_direct(self.accounts, challan.pk, "f")
        self.everywhere(["A3", "A31", "A38"])
        decide.verify_direct(self.second, challan.pk, "f")
        self.everywhere(["A31", "A38"])
        decide.verify(self.data, self.paper_of(AGREEMENT, "hh-5").pk, "f", 1)
        self.everywhere(["A31"])
        visit = Item.objects.create(kind=MONITORING, slum=self.slum, city=self.city, record_uuid="v-5", household_uuid="hh-5",
                                    status="waiting", fingerprint="f", facts={"day": "2026-12-07", "phases": ["p1"]})
        self.everywhere(["A31"])
        self.assertEqual(len(requests.open_checks_for(self.admin)), 1, "the visit is there, and not checked")
        self.assertIn("Monitoring visit of 1 house is not checked yet", [block["text"] for block in self.group("ch-5")["blocks"]])
        decide.verify(self.data, visit.pk, "f", 1)
        self.everywhere([])
        self.assertEqual(requests.open_checks_for(self.admin), [])
        self.assertEqual(self.enter(groups=[{"challan": "ch-5"}]).status, "entered")

    def test_a_changed_rule_of_the_city_shows_at_once(self):
        day = datetime.date.today()
        before = desk.stamp(self.city, day)
        setting = CitySetting.objects.get(city=self.city)
        setting.bill_needs_agreement = False
        setting.save()
        self.assertNotEqual(desk.stamp(self.city, day), before)


class TypedRequestTests(CheckedCase):
    def test_a_house_cannot_be_drafted_without_its_challan(self):
        answer = self.post("save_json", dict(self.form(groups=[{"slum": self.slum.id, "phase": "p1", "houses": ["hh-2"]}]), finish=False))
        self.assertEqual(answer.status_code, 409)
        self.assertFalse(Invoice.objects.exists())

    def test_an_accepted_missing_visit_refreshes_the_cards(self):
        from verification.models import Gap

        before = desk.stamp(self.city, TODAY)
        Gap.objects.create(slum=self.slum, city=self.city, kind="no_monitoring", household_uuid="hh-2", closed_on=timezone.now(), closed_as="excepted")
        self.assertNotEqual(desk.stamp(self.city, TODAY), before)
