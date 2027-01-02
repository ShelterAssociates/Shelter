from django.contrib.auth.models import Group

from invoices import bills, requests
from invoices.models import ChangeRequest, ChangeRequestEvent, CheckRequest
from invoices.tests.bill_support import BillCase
from invoices.tests.support import DAY, make_user
from survey.models import Answer
from verification.management.commands.seed_verification import seed
from verification.models import Item

TODAY = DAY(2026, 12, 12)


class RequestCase(BillCase):
    def setUp(self):
        super().setUp()
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.city))[0])
        self.data = make_user("anita", "Data")
        self.data.groups.add(Group.objects.get_or_create(name=str(self.city))[0])
        self.bill = bills.save(self.form(), self.accounts, today=TODAY)[0]

    def ask(self, **fields):
        values = {"house": "hh-1", "what": "quantity", "material": self.bricks.id, "asked_value": "200",
                  "note": "Challan says 200 bricks"}
        values.update(fields)
        return requests.ask_change(self.accounts, self.bill, values)


class ChangeRequestTests(RequestCase):
    def test_asking_records_the_current_value_and_links_the_house(self):
        request = self.ask()
        self.assertEqual((request.status, request.current_value, request.household_number, request.house.material),
                         ("open", "230", "415", self.bricks))
        self.assertEqual(ChangeRequestEvent.objects.get(request=request).kind, "asked")

    def test_asking_needs_a_note_or_a_value_and_a_known_house(self):
        with self.assertRaises(bills.Refused):
            self.ask(asked_value="", note="")
        with self.assertRaises(bills.Refused):
            self.ask(house="hh-9")
        with self.assertRaises(bills.Refused):
            self.ask(what="colour")

    def test_data_team_marks_corrected_then_the_sync_closes_it(self):
        request = self.ask()
        requests.answer(self.data, request, "corrected", "Changed in AVNI")
        Answer.objects.filter(record__external_id="tr-hh-1", question__name="Number of bricks given").update(value_number=200)
        closed = requests.close_after_sync()
        request.refresh_from_db()
        self.assertEqual((closed, request.status), (1, "done"))

    def test_still_wrong_after_the_sync_goes_back_to_the_data_team(self):
        request = self.ask()
        requests.answer(self.data, request, "corrected", "Changed in AVNI")
        requests.close_after_sync()
        request.refresh_from_db()
        self.assertEqual(request.status, "open")
        self.assertIn("AVNI still shows 230", request.events.order_by("-id").first().comment)

    def test_reject_needs_a_reason_and_releases_the_hold(self):
        request = self.ask()
        with self.assertRaises(bills.Refused):
            requests.answer(self.data, request, "reject", "no")
        requests.answer(self.data, request, "reject", "The paper challan says 230 bricks")
        request.refresh_from_db()
        self.assertEqual((request.status, request.answered_by), ("rejected", self.data))
        self.assertNotIn("A13", [r.code for r in bills.build(self.form(version=self.bill.version), self.accounts,
                                                             self.bill, TODAY)["remarks"]])

    def test_only_the_data_team_answers(self):
        request = self.ask()
        with self.assertRaises(bills.Refused) as refused:
            requests.answer(self.accounts, request, "corrected", "Changed")
        self.assertEqual(refused.exception.status, 403)

    def test_accounts_withdraw_or_accept_avni(self):
        request = self.ask()
        requests.withdraw(self.accounts, request, "Asked by mistake")
        request.refresh_from_db()
        self.assertEqual(request.status, "withdrawn")
        other = self.ask(house="hh-2")
        requests.answer(self.data, other, "reject", "AVNI is right, 200 bricks")
        requests.accept_avni(self.accounts, other)
        other.refresh_from_db()
        self.assertEqual(other.status, "done")

    def test_open_for_lists_the_users_cities_only(self):
        self.ask()
        self.assertEqual(len(requests.open_for(self.data)), 1)
        self.assertEqual(len(requests.open_for(make_user("pune", "Data"))), 0)


class CheckRequestTests(RequestCase):
    def test_one_open_check_per_paper_and_closed_when_decided(self):
        seed()
        item = Item.objects.filter(kind="agreement", household_uuid="hh-2").get()
        Item.objects.filter(pk=item.pk).update(status="waiting")
        first = requests.ask_check(self.accounts, item.id, self.bill)
        self.assertEqual(requests.ask_check(self.accounts, item.id, self.bill).pk, first.pk)
        Item.objects.filter(pk=item.pk).update(status="verified")
        requests.close_checks()
        first.refresh_from_db()
        self.assertIsNotNone(first.closed_on)

    def test_check_of_another_city_is_refused(self):
        item = Item.objects.filter(kind="agreement").first()
        with self.assertRaises(bills.Refused):
            requests.ask_check(make_user("pune-acc", "Account"), item.id, None)
        self.assertEqual(CheckRequest.objects.count(), 0)
        self.assertEqual(ChangeRequest.objects.count(), 0)
