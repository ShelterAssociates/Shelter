"""The admin screens for the filter menu and the custom filters."""

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from avni import filter_menu
from avni.models import AvniFilterMenuItem, AvniRuleFilter
from avni.tests.test_filter_rules import RuleSetup


class FilterAdminTests(RuleSetup):
    def setUp(self):
        super(FilterAdminTests, self).setUp()
        User.objects.create_superuser("office", "office@example.org", "a-long-test-password")
        self.client.login(username="office", password="a-long-test-password")

    def rows(self, *rows):
        data = {"rows-TOTAL_FORMS": len(rows), "rows-INITIAL_FORMS": 0, "rows-MIN_NUM_FORMS": 0, "rows-MAX_NUM_FORMS": 1000}
        for index, (label, when) in enumerate(rows):
            data.update({"rows-{}-label".format(index): label, "rows-{}-when".format(index): when,
                         "rows-{}-color".format(index): "#C0392B", "rows-{}-order".format(index): index})
        return data

    def add(self, *rows):
        data = {"preset": self.preset.id, "label": "Stuck toilets", "is_active": "on", "notes": ""}
        data.update(self.rows(*rows))
        return self.client.post(reverse("admin:avni_avnirulefilter_add"), data)

    def test_the_add_screen_explains_how_to_write_conditions(self):
        response = self.client.get(reverse("admin:avni_avnirulefilter_add"))
        self.assertContains(response, "one condition per line")
        self.assertContains(response, "has reached")

    def test_a_new_filter_is_saved_with_its_rows(self):
        response = self.add(("Stuck", 'form "Toilet (old form)" is filled\n"Date of agreement" is more than 30 days ago'),
                            ("Everything else", ""))
        self.assertEqual(response.status_code, 302)
        saved = AvniRuleFilter.objects.get()
        self.assertEqual([row.label for row in saved.rows.all()], ["Stuck", "Everything else"])

    def test_a_condition_that_cannot_be_read_is_shown_and_nothing_is_saved(self):
        response = self.add(("Stuck", '"Is the moon out?" is "Yes"'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No question is called")
        self.assertFalse(AvniRuleFilter.objects.exists())

    def test_a_mistake_in_a_row_of_an_existing_filter_is_shown_once_and_the_row_is_kept_as_it_was(self):
        self.add(("Stuck", 'form "Toilet (old form)" is filled'))
        saved = AvniRuleFilter.objects.get()
        row = saved.rows.get()
        data = {"preset": self.preset.id, "label": "Stuck toilets", "is_active": "on", "notes": "",
                "rows-TOTAL_FORMS": 1, "rows-INITIAL_FORMS": 1, "rows-MIN_NUM_FORMS": 0, "rows-MAX_NUM_FORMS": 1000,
                "rows-0-id": row.id, "rows-0-rule_filter": saved.id, "rows-0-label": "Stuck", "rows-0-color": "#C0392B",
                "rows-0-order": 0, "rows-0-when": 'form "Toilet (old form)" is half filled'}
        response = self.client.post(reverse("admin:avni_avnirulefilter_change", args=[saved.id]), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "After a form write", count=1)
        row.refresh_from_db()
        self.assertEqual(row.when, 'form "Toilet (old form)" is filled')

    def test_the_list_says_whether_each_filter_reaches_the_phones(self):
        self.add(("Stuck", 'form "Toilet (old form)" is filled'))
        AvniRuleFilter.objects.create(preset=self.preset, label="Empty")
        response = self.client.get(reverse("admin:avni_avnirulefilter_changelist"))
        self.assertContains(response, "Sent to phones")
        self.assertContains(response, "NOT sent: It has no legend rows yet.")

    def test_the_list_says_when_the_preset_itself_reaches_no_phone(self):
        self.add(("Stuck", 'form "Toilet (old form)" is filled'))
        self.preset.is_active = False
        self.preset.save()
        response = self.client.get(reverse("admin:avni_avnirulefilter_changelist"))
        self.assertContains(response, "its preset is switched off")
        self.preset.is_active = True
        self.preset.save()
        self.preset.scopes.all().delete()
        response = self.client.get(reverse("admin:avni_avnirulefilter_changelist"))
        self.assertContains(response, "its preset is not given to any city or slum")

    def test_the_menu_list_is_edited_in_place(self):
        filter_menu.sync_menu(self.preset)
        response = self.client.get(reverse("admin:avni_avnifiltermenuitem_changelist"))
        self.assertContains(response, "Form: Toilet (old form)")
        self.assertContains(response, 'name="form-0-order"')
        self.assertContains(response, 'name="form-0-heading"')

    def test_the_menu_admin_keeps_no_state_between_requests(self):
        from django.contrib import admin as django_admin

        filter_menu.sync_menu(self.preset)
        menu_admin = django_admin.site._registry[AvniFilterMenuItem]
        line = AvniFilterMenuItem.objects.get(preset=self.preset, key="duplicates")
        # Called without a list request first, as a second thread could find it.
        self.assertTrue(menu_admin.exists(line))
        self.client.get(reverse("admin:avni_avnifiltermenuitem_changelist"))
        self.assertFalse(hasattr(menu_admin, "_current_keys"))
        from avni.admin import CURRENT_KEYS
        self.assertIsNone(getattr(CURRENT_KEYS, "by_preset", None))

    def test_menu_lines_are_not_added_by_hand(self):
        self.assertEqual(self.client.get(reverse("admin:avni_avnifiltermenuitem_add")).status_code, 403)

    def test_the_preset_action_fills_the_menu(self):
        response = self.client.post(reverse("admin:avni_avnifilterpreset_changelist"), {
            "action": "fill_filter_menu", "_selected_action": [self.preset.id]}, follow=True)
        self.assertContains(response, "line(s) added to its filter menu")
        self.assertTrue(AvniFilterMenuItem.objects.filter(preset=self.preset, key="duplicates").exists())

    def test_the_preset_action_copies_a_preset_with_its_menu(self):
        filter_menu.sync_menu(self.preset)
        self.client.post(reverse("admin:avni_avnifilterpreset_changelist"), {
            "action": "copy_as_next_version", "_selected_action": [self.preset.id]})
        copy = self.preset.__class__.objects.get(version=3)
        self.assertFalse(copy.is_active)
        self.assertEqual(copy.menu_items.count(), self.preset.menu_items.count())
