from unittest.mock import Mock, patch

from django.contrib.admin.sites import site
from django.test import RequestFactory, TestCase
from django.urls import reverse

from invoices import bills, switch
from invoices.models import (BOTH, NEW_ONLY, OFF, TRIAL, BillEntrySwitch, ChangeRequest, CitySetting, CitySettingChange,
                             DeletedTrialBill, Invoice, InvoiceEvent, InvoiceHouse)
from invoices.tests.seed_support import OldBills
from invoices.tests.support import make_city, make_user
from invoices.tests.test_dashboard import TODAY, DashboardCase
from mastersheet.models import Invoice as OldInvoice


def set_switch(mode):
    BillEntrySwitch.objects.update_or_create(pk=1, defaults={"mode": mode})


class ModeTests(DashboardCase):
    def test_no_switch_row_means_trial(self):
        BillEntrySwitch.objects.all().delete()
        self.assertEqual(switch.mode_for(self.city), TRIAL)

    def test_the_city_override_wins_and_blank_follows_the_switch(self):
        set_switch(NEW_ONLY)
        setting, made = CitySetting.objects.update_or_create(city=self.city, defaults={"stage": None})
        self.assertEqual(switch.mode_for(self.city), NEW_ONLY)
        setting.stage = TRIAL
        setting.save()
        self.assertEqual(switch.mode_for(self.city), TRIAL)

    def test_switch_changes_are_logged(self):
        BillEntrySwitch.objects.get().change(self.admin, NEW_ONLY)
        self.assertEqual(list(CitySettingChange.objects.values_list("city", "field", "before", "after")),
                         [(None, "switch", str(BOTH), str(NEW_ONLY))])

    def test_banner_only_when_the_page_cannot_be_used_as_usual(self):
        set_switch(TRIAL)
        self.assertEqual(switch.banner(self.city), "")
        set_switch(BOTH)
        self.assertEqual(switch.banner(self.city), "")
        set_switch(NEW_ONLY)
        self.assertIn("old screen is read-only for Navi Mumbai", switch.banner(self.city))


class SaveModeTests(DashboardCase):
    def test_new_page_off_refuses_to_save(self):
        set_switch(OFF)
        with self.assertRaises(bills.Refused) as refused:
            bills.save(self.form(), self.accounts, today=TODAY)
        self.assertIn("entered in the old screen", refused.exception.message)
        self.assertFalse(Invoice.objects.exists())

    def test_trial_mode_saves_trial_bills_with_no_active_houses(self):
        set_switch(TRIAL)
        invoice = self.enter()
        self.assertTrue(invoice.is_practice)
        self.assertFalse(InvoiceHouse.objects.filter(line__invoice=invoice, is_active=True).exists())

    def test_a_trial_bill_stays_trial_when_the_switch_moves_on(self):
        set_switch(TRIAL)
        invoice = self.enter()
        set_switch(BOTH)
        saved, remarks = bills.save(self.form(version=invoice.version, transport="10", bill_total=str(invoice.bill_total + 10)),
                                    self.accounts, invoice, finish=True, today=TODAY)
        self.assertTrue(saved.is_practice)

    def test_a_real_bill_stays_real_when_the_switch_goes_back_to_trial(self):
        invoice = self.enter()
        set_switch(TRIAL)
        saved, remarks = bills.save(self.form(version=invoice.version, transport="10", bill_total=str(invoice.bill_total + 10)),
                                    self.accounts, invoice, finish=True, today=TODAY)
        self.assertFalse(saved.is_practice)
        self.assertTrue(InvoiceHouse.objects.filter(line__invoice=saved, is_active=True).exists())


class MakeRealTests(DashboardCase):
    def trial(self, **fields):
        set_switch(TRIAL)
        invoice = self.enter(**fields)
        set_switch(BOTH)
        return invoice

    def test_refused_while_the_old_screen_is_the_real_one(self):
        invoice = self.trial()
        set_switch(TRIAL)
        with self.assertRaises(bills.Refused) as refused:
            bills.make_real(invoice, self.accounts, today=TODAY)
        self.assertIn("stays a trial bill", refused.exception.message)
        self.assertTrue(Invoice.objects.get(pk=invoice.pk).is_practice)

    def test_a_real_bill_cannot_be_made_real_again(self):
        invoice = self.enter()
        with self.assertRaises(bills.Refused):
            bills.make_real(invoice, self.accounts, today=TODAY)

    def test_made_real_the_houses_hold_and_the_history_says_so(self):
        invoice = self.trial()
        made, remarks = bills.make_real(invoice, self.accounts, today=TODAY)
        self.assertFalse(made.is_practice)
        self.assertEqual(made.status, "entered")
        self.assertTrue(InvoiceHouse.objects.filter(line__invoice=made, is_active=True).exists())
        self.assertEqual(made.events.order_by("-id").first().kind, "made_real")
        draft = bills.build(self.form(bill_number="SK/999"), self.accounts, today=TODAY)
        self.assertIn("A1", [remark.code for remark in draft["remarks"]])
        self.assertFalse(draft["lines"])

    def test_refused_when_the_same_bill_is_already_real(self):
        invoice = self.trial()
        self.enter()
        with self.assertRaises(bills.Refused) as refused:
            bills.make_real(invoice, self.accounts, today=TODAY)
        codes = {remark.code for remark in refused.exception.remarks}
        self.assertTrue({"A20", "A1"} & codes)
        self.assertTrue(Invoice.objects.get(pk=invoice.pk).is_practice)

    def test_refused_when_a_house_was_billed_meanwhile(self):
        invoice = self.trial(bill_number="T/1")
        self.enter()
        with self.assertRaises(bills.Refused) as refused:
            bills.make_real(invoice, self.accounts, today=TODAY)
        self.assertIn("A1", [remark.code for remark in refused.exception.remarks])
        self.assertTrue(Invoice.objects.get(pk=invoice.pk).is_practice)

    def test_api_and_another_citys_accountant(self):
        invoice = self.trial()
        other = make_user("thane-accounts", "Account")
        from django.contrib.auth.models import Group
        other.groups.add(Group.objects.get_or_create(name=str(make_city("Thane")))[0])
        self.client.force_login(other)
        url = reverse("invoices:real_json", args=[invoice.pk])
        self.assertEqual(self.client.post(url, "{}", content_type="application/json").status_code, 403)
        self.client.force_login(self.accounts)
        response = self.client.post(url, "{}", content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()["invoice"]["is_practice"])


class DeleteTrialTests(DashboardCase):
    def test_a_trial_bill_goes_and_one_line_stays(self):
        set_switch(TRIAL)
        invoice = self.enter()
        request = ChangeRequest.objects.create(slum=self.slum, household_number="415", household_uuid="hh-1", invoice=invoice,
                                               what="other", note="check", asked_by=self.accounts)
        bills.delete_trial(invoice, self.accounts)
        self.assertFalse(Invoice.objects.filter(pk=invoice.pk).exists())
        self.assertFalse(InvoiceEvent.objects.filter(invoice_id=invoice.pk).exists())
        kept = DeletedTrialBill.objects.get()
        self.assertEqual((kept.bill_number, kept.houses, kept.user), ("SK/412", 2, self.accounts))
        request.refresh_from_db()
        self.assertIsNone(request.invoice)

    def test_a_real_bill_cannot_be_deleted(self):
        invoice = self.enter()
        with self.assertRaises(bills.Refused):
            bills.delete_trial(invoice, self.accounts)
        self.assertTrue(Invoice.objects.filter(pk=invoice.pk).exists())

    def test_all_trial_bills_of_a_city_by_an_administrator_only(self):
        set_switch(TRIAL)
        self.enter()
        self.enter(vendor=self.navkar, groups=[{"challan": "ch-2"}], bill_number="SK/413")
        set_switch(BOTH)
        real = self.enter(bill_number="SK/414")
        with self.assertRaises(bills.Refused):
            bills.delete_all_trial(self.city, self.accounts)
        self.client.force_login(self.admin)
        response = self.client.post(reverse("invoices:delete_trials"), {"city": self.city.id})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(list(Invoice.objects.values_list("pk", flat=True)), [real.pk])
        self.assertEqual(DeletedTrialBill.objects.count(), 2)

    def test_bill_page_shows_the_trial_buttons(self):
        set_switch(TRIAL)
        invoice = self.enter()
        self.client.force_login(self.accounts)
        page = self.client.get(reverse("invoices:invoice", args=[invoice.pk]))
        self.assertContains(page, 'id="inv-delete"')
        self.assertContains(page, "Bill SK/412, trial")
        self.assertNotContains(page, "Trial: the old screen is the real one")
        self.assertContains(page, 'id="inv-real"')


class CopyJobTests(DashboardCase):
    def test_copy_runs_when_only_the_switch_says_trial(self):
        CitySetting.objects.all().delete()
        set_switch(TRIAL)
        self.assertTrue(switch.any_city_in((1, 2)))
        set_switch(NEW_ONLY)
        self.assertFalse(switch.any_city_in((1, 2)))


class OldScreenTests(TestCase):
    def setUp(self):
        self.old = OldBills()
        self.pune = make_city("Pune")
        self.admin = make_user("admin", superuser=True)
        self.bill = OldInvoice.objects.filter(vendor=self.old.navkar).first()
        self.model_admin = site._registry[OldInvoice]
        self.request = RequestFactory().get("/")
        self.request.user = self.admin

    def test_open_in_every_mode_but_new_only(self):
        for mode in (OFF, TRIAL, BOTH):
            set_switch(mode)
            self.assertTrue(self.model_admin.has_change_permission(self.request, self.bill), mode)
            self.assertTrue(self.model_admin.has_add_permission(self.request), mode)

    def save_in_admin(self):
        form = Mock(instance=self.bill)
        formset = Mock()
        formset.save.return_value = []
        with patch("django.contrib.admin.ModelAdmin.save_related"), patch("invoices.copying.transaction.on_commit", lambda run: run()):
            self.model_admin.save_related(self.request, form, [formset], True)

    def test_a_saved_old_bill_is_copied_at_once_and_alone(self):
        set_switch(TRIAL)
        self.save_in_admin()
        self.assertEqual(list(Invoice.objects.values_list("old_id", "source")), [(self.bill.pk, "copied")])
        self.assertTrue(InvoiceHouse.objects.filter(line__invoice__old_id=self.bill.pk, is_active=True).exists())

    def test_a_copy_that_fails_does_not_stop_the_old_screen(self):
        set_switch(TRIAL)
        with patch("invoices.copying.copy_all", side_effect=RuntimeError("x")), self.assertLogs("invoices.copying", "ERROR"):
            self.save_in_admin()
        set_switch(OFF)
        self.save_in_admin()
        self.assertFalse(Invoice.objects.exists())

    def test_new_only_city_is_read_only(self):
        set_switch(BOTH)
        CitySetting.objects.update_or_create(city=self.old.city, defaults={"stage": NEW_ONLY})
        self.assertFalse(self.model_admin.has_change_permission(self.request, self.bill))
        self.assertFalse(self.model_admin.has_delete_permission(self.request, self.bill))
        self.assertTrue(self.model_admin.has_add_permission(self.request))
        vendors = self.model_admin.formfield_for_foreignkey(OldInvoice._meta.get_field("vendor"), self.request).queryset
        self.assertNotIn(self.old.navkar, vendors)
        self.client.force_login(self.admin)
        url = reverse("admin:mastersheet_invoice_change", args=[self.bill.pk])
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "can be looked up but not changed")
        self.assertEqual(self.client.post(url, {"vendor": self.old.navkar.pk}).status_code, 403)

    def test_every_city_new_only_removes_add(self):
        set_switch(NEW_ONLY)
        self.assertFalse(self.model_admin.has_add_permission(self.request))
        CitySetting.objects.create(city=self.pune, stage=BOTH)
        self.assertTrue(self.model_admin.has_add_permission(self.request))
        self.assertFalse(self.model_admin.has_change_permission(self.request, self.bill))


class TrialWordTests(DashboardCase):
    def test_all_bills_says_trial(self):
        set_switch(TRIAL)
        self.enter()
        self.client.force_login(self.admin)
        page = self.client.get(reverse("invoices:bills"), {"city": self.city.id, "status": "practice"})
        self.assertContains(page, ">Trial</span>")
        self.assertContains(page, "Delete all 1 trial bill")
        self.assertNotContains(page, "Practice")


class ReviewFixTests(DashboardCase):
    def test_make_real_refuses_when_a_house_would_drop_out(self):
        set_switch(TRIAL)
        invoice = self.enter()
        set_switch(BOTH)
        from invoices.models import AvniVendorName
        AvniVendorName.objects.filter(vendor=self.vendor).update(vendor=self.navkar)
        with self.assertRaises(bills.Refused) as refused:
            bills.make_real(invoice, self.accounts, today=TODAY)
        self.assertTrue(any("would be left out" in remark.text for remark in refused.exception.remarks))
        self.assertTrue(Invoice.objects.get(pk=invoice.pk).is_practice)

    def test_the_daily_job_keeps_trial_drafts(self):
        import datetime as dt
        from django.utils import timezone
        from invoices import jobs
        set_switch(TRIAL)
        draft, remarks = bills.save(self.form(), self.accounts, today=TODAY)
        Invoice.objects.filter(pk=draft.pk).update(modified_on=timezone.now() - dt.timedelta(days=30))
        self.assertEqual(jobs.release_drafts(timezone.now()), [])
        self.assertEqual(Invoice.objects.get(pk=draft.pk).status, "draft")

    def test_deleting_a_deleted_bill_says_so(self):
        set_switch(TRIAL)
        invoice = self.enter()
        bills.delete_trial(invoice, self.accounts)
        with self.assertRaises(bills.Refused) as refused:
            bills.delete_trial(invoice, self.accounts)
        self.assertEqual(refused.exception.status, 404)


class OldScreenBulkTests(TestCase):
    def test_no_bulk_delete_while_a_city_is_new_only(self):
        old = OldBills()
        admin = make_user("admin", superuser=True)
        request = RequestFactory().get("/")
        request.user = admin
        model_admin = site._registry[OldInvoice]
        set_switch(BOTH)
        self.assertIn("delete_selected", model_admin.get_actions(request))
        CitySetting.objects.update_or_create(city=old.city, defaults={"stage": NEW_ONLY})
        self.assertNotIn("delete_selected", model_admin.get_actions(request))
        before = OldInvoice.objects.count()
        model_admin.delete_queryset(request, OldInvoice.objects.all())
        self.assertEqual(OldInvoice.objects.count(), before)
