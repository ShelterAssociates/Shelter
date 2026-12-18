"""The filter menu: one ordered list of every filter a preset offers, edited in the admin."""

from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from avni import filter_menu, map_filters
from avni.models import (
    AvniFilterMenuItem,
    AvniFilterPreset,
    AvniFilterPresetItem,
    AvniFilterPresetScope,
    AvniFollowUpRule,
    AvniMapFilter,
    AvniRuleFilter,
    AvniRuleFilterRow,
    AvniStageFilter,
)
from avni.tests.support import make_city, make_slum
from avni.tests.test_filter_rules import make_question
from avni.tests.test_map_filters import make_date_question, make_form, make_mapping

WATER = "enc:Household:Water"
DAILY = "penc:Household:Sanitation program:Daily Reporting"


class MenuSetup(TestCase):
    def setUp(self):
        self.city = make_city()
        self.slum = make_slum(self.city)
        self.preset = AvniFilterPreset.objects.create(name="Shelter default", version=2)
        AvniFilterPresetScope.objects.create(preset=self.preset)

        household = make_form("Household form", form_type="IndividualProfile", uuid="f-rhs")
        make_mapping(household)
        self.occupancy = make_question(household, "Type of structure occupancy_1", "c-occupancy",
                                       answers=["Occupied house", "Shop"])
        self.function = make_question(household, "Functioning of the structure", "c-function")

        self.water = AvniFilterPresetItem.objects.create(
            preset=self.preset, is_required=True, order=1,
            mapping=make_mapping(make_form("Water Encounter form", uuid="f-water"), encounter_type="Water"))
        daily_form = make_form("Household Level Daily Reporting", form_type="ProgramEncounter", uuid="f-daily")
        self.agreement = make_date_question(daily_form, "Date of agreement", "c-agreement")
        self.daily = AvniFilterPresetItem.objects.create(
            preset=self.preset, label="Toilet (old form)", order=2,
            mapping=make_mapping(daily_form, program="Sanitation program", encounter_type="Daily Reporting"))
        AvniStageFilter.objects.create(item=self.daily, label="Agreement done", order=0, question=self.agreement)

    def keys(self):
        return [key for key, _ in filter_menu.candidates(self.preset)]

    def menu(self):
        return map_filters.payload(self.slum).get("menu")


class CandidateTests(MenuSetup):
    def test_every_filter_the_preset_offers_is_listed_in_the_order_the_app_used(self):
        pre = AvniFilterPresetItem.objects.create(
            preset=self.preset, label="OHOT impact pre/post", show_as_filter=False, order=3,
            mapping=make_mapping(make_form("Pre", form_type="ProgramEncounter", uuid="f-pre"),
                                 program="Sanitation program", encounter_type="OHOT Pre"))
        post = AvniFilterPresetItem.objects.create(
            preset=self.preset, show_as_filter=False, order=4,
            mapping=make_mapping(make_form("Post", form_type="ProgramEncounter", uuid="f-post"),
                                 program="Sanitation program", encounter_type="OHOT Post"))
        pre.pairs_with = post
        pre.save()
        rule = AvniFollowUpRule.objects.create(
            item=self.daily, label="Toilet follow-up", question=self.function, positive_answers=["Yes"])
        self.preset.occupancy_question = self.occupancy
        self.preset.occupied_answers = ["Occupied house"]
        self.preset.save()
        custom = AvniRuleFilter.objects.create(preset=self.preset, label="Stuck toilets")
        AvniMapFilter.objects.create(question=self.function, order=20)
        AvniMapFilter.objects.create(question=self.occupancy, order=10)
        self.assertEqual(self.keys(), [
            "duplicates",
            "form:" + WATER,
            "form:" + DAILY,
            "stage:" + DAILY,
            "pair:{}".format(pre.id),
            "followup:{}".format(rule.id),
            "required",
            "anomaly",
            "filledby:" + WATER,
            "rule:{}".format(custom.id),
            "concept:c-occupancy",
            "concept:c-function",
        ])

    def test_each_is_described_for_the_admin(self):
        described = dict(filter_menu.candidates(self.preset))
        self.assertEqual(described["duplicates"], "Duplicates")
        self.assertEqual(described["form:" + DAILY], "Form: Toilet (old form)")
        self.assertEqual(described["stage:" + DAILY], "Stage: Toilet (old form)")
        self.assertEqual(described["required"], "Required forms")
        self.assertEqual(described["filledby:" + WATER], "Filled by: Water")

    def test_what_is_switched_off_is_not_listed(self):
        self.preset.offer_filled_by = False
        self.preset.save()
        self.water.show_as_filter = False
        self.water.save()
        AvniRuleFilter.objects.create(preset=self.preset, label="Draft", is_active=False)
        question = AvniMapFilter.objects.create(question=self.function, is_active=False)
        keys = self.keys()
        self.assertNotIn("form:" + WATER, keys)
        self.assertNotIn("filledby:" + WATER, keys)
        self.assertNotIn("concept:" + question.concept_uuid, keys)
        self.assertFalse([key for key in keys if key.startswith("rule:")])
        # Still counted for completeness, so "Required forms" stays.
        self.assertIn("required", keys)


class SyncMenuTests(MenuSetup):
    def test_the_first_fill_lists_everything_ten_apart(self):
        added = filter_menu.sync_menu(self.preset)
        rows = list(AvniFilterMenuItem.objects.filter(preset=self.preset).order_by("order"))
        self.assertEqual(added, len(rows))
        self.assertEqual([row.key for row in rows], self.keys())
        self.assertEqual([row.order for row in rows], [10.0 * (index + 1) for index in range(len(rows))])
        self.assertEqual(rows[1].description, "Form: Water")
        self.assertTrue(all(row.is_active and row.label == "" and row.heading == "" for row in rows))

    def test_filling_again_only_adds_what_is_new_at_the_end(self):
        filter_menu.sync_menu(self.preset)
        first = AvniFilterMenuItem.objects.get(preset=self.preset, key="duplicates")
        first.order, first.label, first.is_active = 500, "Same house twice", False
        first.save()
        AvniMapFilter.objects.create(question=self.function)
        # Saving it already added its line; take that away to see the fill itself put it back.
        AvniFilterMenuItem.objects.filter(preset=self.preset, key="concept:c-function").delete()
        self.assertEqual(filter_menu.sync_menu(self.preset), 1)
        first.refresh_from_db()
        self.assertEqual((first.order, first.label, first.is_active), (500, "Same house twice", False))
        newest = AvniFilterMenuItem.objects.get(preset=self.preset, key="concept:c-function")
        self.assertEqual(newest.order, 510)
        self.assertEqual(filter_menu.sync_menu(self.preset), 0)

    def test_a_renamed_filter_is_described_afresh(self):
        filter_menu.sync_menu(self.preset)
        self.daily.label = "Toilet work"
        self.daily.save()
        filter_menu.sync_menu(self.preset)
        self.assertEqual(AvniFilterMenuItem.objects.get(preset=self.preset, key="form:" + DAILY).description,
                         "Form: Toilet work")

    def test_a_menu_that_exists_takes_in_a_new_filter_as_it_is_saved(self):
        filter_menu.sync_menu(self.preset)
        AvniMapFilter.objects.create(question=self.function)
        custom = AvniRuleFilter.objects.create(preset=self.preset, label="Stuck toilets")
        keys = set(AvniFilterMenuItem.objects.filter(preset=self.preset).values_list("key", flat=True))
        self.assertIn("concept:c-function", keys)
        self.assertIn("rule:{}".format(custom.id), keys)

    def test_a_preset_without_a_menu_is_not_given_one_by_a_save(self):
        AvniMapFilter.objects.create(question=self.function)
        self.assertFalse(AvniFilterMenuItem.objects.exists())

    def test_a_line_added_meanwhile_by_another_save_is_not_an_error(self):
        from unittest import mock

        from django.db import IntegrityError

        real_create = AvniFilterMenuItem.objects.create

        def raced(**fields):
            # Another request committed this line first, so this insert collides on (preset, key).
            if fields["key"] == "duplicates":
                raise IntegrityError("duplicate key value violates unique constraint")
            return real_create(**fields)

        with mock.patch.object(AvniFilterMenuItem.objects, "create", side_effect=raced):
            added = filter_menu.sync_menu(self.preset)
        keys = set(AvniFilterMenuItem.objects.filter(preset=self.preset).values_list("key", flat=True))
        self.assertEqual(keys, set(self.keys()) - {"duplicates"})
        self.assertEqual(added, len(keys))

    def test_a_save_still_works_when_the_menu_table_is_missing(self):
        from unittest import mock

        from django.db import ProgrammingError

        with mock.patch.object(filter_menu, "sync_existing_menus", side_effect=ProgrammingError("no such table")):
            AvniMapFilter.objects.create(question=self.function)
        self.assertTrue(AvniMapFilter.objects.filter(concept_uuid="c-function").exists())
        self.assertEqual(AvniMapFilter.objects.count(), 1)  # the transaction is still usable

    def test_rows_whose_filter_is_gone_are_named(self):
        filter_menu.sync_menu(self.preset)
        AvniFilterMenuItem.objects.create(preset=self.preset, key="rule:999", description="Custom: Old", order=5)
        self.assertEqual(filter_menu.stale_keys(self.preset), {"rule:999"})


class MenuPayloadTests(MenuSetup):
    def test_no_menu_rows_sends_no_menu_so_the_app_keeps_its_own_order(self):
        self.assertIsNone(self.menu())

    def test_the_menu_travels_in_its_order_with_labels_headings_and_what_is_hidden(self):
        filter_menu.sync_menu(self.preset)
        rows = {row.key: row for row in AvniFilterMenuItem.objects.filter(preset=self.preset)}
        stage = rows["stage:" + DAILY]
        stage.order, stage.heading, stage.label = 1, "Toilets", "Toilet progress"
        stage.save()
        hidden = rows["duplicates"]
        hidden.is_active = False
        hidden.save()
        menu = self.menu()
        self.assertEqual(menu[0], {"key": "stage:" + DAILY, "label": "Toilet progress", "heading": "Toilets", "show": True})
        self.assertIn({"key": "duplicates", "label": "", "heading": "", "show": False}, menu)
        self.assertEqual(len(menu), len(rows))


class CopyPresetTests(MenuSetup):
    def test_a_copy_carries_follow_ups_custom_filters_and_the_menu_pointing_at_its_own_rows(self):
        rule = AvniFollowUpRule.objects.create(
            item=self.daily, label="Toilet follow-up", question=self.function, positive_answers=["Yes"],
            starts_with=self.water)
        custom = AvniRuleFilter.objects.create(preset=self.preset, label="Stuck toilets")
        AvniRuleFilterRow.objects.create(rule_filter=custom, label="Stuck", when='form "Water" is filled', order=1)
        filter_menu.sync_menu(self.preset)
        heading = AvniFilterMenuItem.objects.get(preset=self.preset, key="rule:{}".format(custom.id))
        heading.heading, heading.order = "Toilets", 3
        heading.save()

        copy = filter_menu.copy_preset(self.preset)

        self.assertEqual((copy.name, copy.version, copy.is_active), ("Shelter default", 3, False))
        self.assertEqual(copy.items.count(), 2)
        new_rule = AvniFollowUpRule.objects.get(item__preset=copy)
        self.assertNotEqual(new_rule.id, rule.id)
        self.assertEqual(new_rule.starts_with.preset_id, copy.id)
        new_custom = copy.rule_filters.get()
        self.assertEqual(new_custom.rows.get().when, 'form "Water" is filled')
        keys = list(AvniFilterMenuItem.objects.filter(preset=copy).order_by("order").values_list("key", flat=True))
        self.assertEqual(sorted(keys), sorted(key for key, _ in filter_menu.candidates(copy)))
        moved = AvniFilterMenuItem.objects.get(preset=copy, key="rule:{}".format(new_custom.id))
        self.assertEqual((moved.heading, moved.order), ("Toilets", 3))
        # The original is untouched.
        self.assertEqual(AvniFilterMenuItem.objects.filter(preset=self.preset).count(), len(keys))


class ArrangeMenuTests(MenuSetup):
    def test_a_line_the_layout_does_not_name_keeps_its_heading(self):
        filter_menu.sync_menu(self.preset)
        custom = AvniRuleFilter.objects.create(preset=self.preset, label="Stuck toilets")
        line = AvniFilterMenuItem.objects.get(preset=self.preset, key="rule:{}".format(custom.id))
        line.heading = "Toilets"
        line.save()
        filter_menu.arrange_menu(self.preset, [("Checks", ["duplicates"])])
        line.refresh_from_db()
        self.assertEqual(line.heading, "Toilets")
        self.assertEqual(AvniFilterMenuItem.objects.get(preset=self.preset, key="duplicates").order, 10)


class SyncMenuCommandTests(MenuSetup):
    def test_a_version_without_a_name_is_refused(self):
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            call_command("sync_filter_menu", "--preset-version", "2", stdout=StringIO())

    def test_the_command_fills_the_menu_of_the_preset_it_is_given(self):
        out = StringIO()
        call_command("sync_filter_menu", "--name", "Shelter default", stdout=out)
        self.assertEqual(AvniFilterMenuItem.objects.filter(preset=self.preset).count(), len(self.keys()))
        self.assertIn("Shelter default v2", out.getvalue())
