"""seed_map_filters: the curated version 2 preset and the chosen answer filters."""

from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from avni import map_filters
from avni.management.commands.seed_map_filters import FORMS, MAP_FILTERS, MENU_LAYOUT, PAIRS, STAGE_QUESTIONS
from avni.models import (
    AvniFilterPreset,
    AvniFilterPresetItem,
    AvniFilterPresetScope,
    AvniFollowUpRule,
    AvniFormQuestion,
    AvniMapFilter,
)
from avni.tests.support import make_city, make_slum
from avni.tests.test_map_filters import make_date_question, make_form, make_mapping

SANITATION = "Sanitation program"
DAILY_ID = "penc:Household:Sanitation program:Daily Reporting"
TRACKING_ID = "penc:Household:Sanitation program:Toilet Material & Construction Tracking"
PRE_ID = "penc:Household:Sanitation program:OHOT Pre Impact Assessment"
POST_ID = "penc:Household:Sanitation program:OHOT Post Impact Assessment"


def make_coded_question(form, concept_name, concept_uuid, parent_uuid=""):
    return AvniFormQuestion.objects.create(
        form=form, uuid=concept_uuid + "-el", question_name=concept_name, concept_name=concept_name,
        concept_uuid=concept_uuid, data_type="Coded", parent_uuid=parent_uuid, answers=["Yes", "No"],
    )


class SeedMapFiltersTests(TestCase):
    def setUp(self):
        self.city = make_city()
        self.slum = make_slum(self.city)
        household = make_form("Household form", form_type="IndividualProfile", uuid="f-rhs")
        make_mapping(household)
        make_coded_question(household, "Functioning of the structure", "c-function")
        make_coded_question(household, "Type of structure occupancy_1", "c-occupancy")
        make_mapping(make_form("Water Encounter form", uuid="f-water"), encounter_type="Water")
        sanitation = make_form("Sanitation encounter form", uuid="f-sanitation")
        make_mapping(sanitation, encounter_type="Sanitation")
        make_coded_question(sanitation, "Do you have a toilet at home?", "c-toilet")
        make_coded_question(sanitation, "Current place of defecation", "c-defecation", parent_uuid="group-1")
        make_mapping(make_form("Covid Survey Encounter", uuid="f-covid"),
                     subject_type="Family Member", encounter_type="Covid Survey")

        daily = make_form("Household Level Daily Reporting", form_type="ProgramEncounter", uuid="f-daily")
        make_mapping(daily, program=SANITATION, encounter_type="Daily Reporting")
        for name, uuid in (("Date of agreement", "c-agreement"),
                           ("Date on which bricks are given", "c-bricks"),
                           ("Date on which cement is given", "c-cement"),
                           ("Date on which Tiles are given", "c-tiles"),
                           ("Date on which toilet construction is complete", "c-complete"),
                           ("Date on which agreement is cancelled", "c-cancel")):
            make_date_question(daily, name, uuid)

        tracking = make_form("Toilet Material & Construction Tracking", form_type="ProgramEncounter", uuid="f-track")
        make_mapping(tracking, program=SANITATION, encounter_type="Toilet Material & Construction Tracking")
        # The same AVNI concept sits on both forms, so the concept uuids repeat; the element uuids do not.
        for name, uuid in (("Date of agreement", "c-agreement"),
                           ("Phase 1 delivery date (latest)", "c-phase1"),
                           ("Date on which toilet construction is complete", "c-complete"),
                           ("Date on which agreement is cancelled", "c-cancel")):
            AvniFormQuestion.objects.create(
                form=tracking, uuid=uuid + "-track", question_name=name, concept_name=name,
                concept_uuid=uuid, data_type="Date")
        make_coded_question(tracking, "Construction status", "c-status")

        make_mapping(make_form("OHOT Pre Impact Assessment Encounter", form_type="ProgramEncounter", uuid="f-pre"),
                     program=SANITATION, encounter_type="OHOT Pre Impact Assessment")
        make_mapping(make_form("OHOT Post Impact Assessment Encounter", form_type="ProgramEncounter", uuid="f-post"),
                     program=SANITATION, encounter_type="OHOT Post Impact Assessment")

    def add_menstrual_hygiene_forms(self):
        enrol = make_form("Menstrual hygiene Enrolment", form_type="ProgramEnrolment", uuid="f-mhm")
        make_mapping(enrol, subject_type="Family Member", program="Menstrual hygiene")
        make_date_question(enrol, "Date of menstrual cup giving", "c-cup-date")
        visit = make_form("Menstrual hygiene Follow-up Encounter", form_type="ProgramEncounter", uuid="f-fu")
        make_mapping(visit, subject_type="Family Member", program="Menstrual hygiene",
                     encounter_type="Menstrual hygiene Follow-up")
        make_coded_question(visit, "Did you use cup in the previous menstruation?", "c-used")

    def seed(self, *args):
        out = StringIO()
        call_command("seed_map_filters", *args, stdout=out)
        return out.getvalue()

    def preset(self):
        return AvniFilterPreset.objects.get(name="Shelter default", version=2)

    def item(self, filter_id):
        return next(item for item in self.preset().items.all() if item.filter_id == filter_id)

    def stage_labels(self, filter_id):
        return [stage.label for stage in self.item(filter_id).stages.order_by("order", "id")]

    # -- forms ---------------------------------------------------------------

    def test_only_the_curated_forms_are_added(self):
        self.seed()
        ids = {item.filter_id for item in self.preset().items.all()}
        self.assertIn("enc:Household:Water", ids)
        self.assertIn(TRACKING_ID, ids)
        self.assertNotIn("enc:Family Member:Covid Survey", ids)
        self.assertNotIn("reg:Household", ids)

    def test_the_four_household_surveys_count_for_completeness(self):
        self.seed()
        self.assertTrue(self.item("enc:Household:Water").is_required)
        self.assertTrue(self.item("enc:Household:Sanitation").is_required)
        self.assertFalse(self.item(DAILY_ID).is_required)

    def test_a_curated_form_missing_from_the_cache_is_reported_and_skipped(self):
        output = self.seed()
        self.assertIn("Household / Waste", output)
        self.assertNotIn("enc:Household:Waste", {item.filter_id for item in self.preset().items.all()})

    # -- toilet stages -------------------------------------------------------

    def test_the_old_and_the_new_toilet_form_each_get_their_own_stages(self):
        self.seed()
        self.assertEqual(self.item(DAILY_ID).display_label, "Toilet (old form)")
        self.assertEqual(self.item(TRACKING_ID).display_label, "Toilet (new form)")
        self.assertEqual(
            self.stage_labels(TRACKING_ID),
            ["Agreement done", "Phase 1 material", "Toilet complete", "Agreement cancelled"])
        phase_one = self.item(TRACKING_ID).stages.get(label="Phase 1 material")
        self.assertEqual(phase_one.question.concept_name, "Phase 1 delivery date (latest)")
        self.assertEqual(phase_one.question.form.name, "Toilet Material & Construction Tracking")

    def test_a_phase_of_the_old_form_is_reached_by_any_of_its_material_dates(self):
        self.seed()
        phase_one = self.item(DAILY_ID).stages.filter(label="Phase 1 material")
        self.assertEqual(
            sorted(stage.question.concept_name for stage in phase_one),
            ["Date on which bricks are given", "Date on which cement is given"])
        phase_two = self.item(DAILY_ID).stages.filter(label="Phase 2 material")
        self.assertEqual([stage.question.concept_name for stage in phase_two], ["Date on which Tiles are given"])

    def test_stages_reach_the_app_in_construction_order_with_cancelled_marked(self):
        self.seed("--global-scope")
        stages = [stage for stage in map_filters.payload(self.slum)["stages"] if stage["form_id"] == DAILY_ID]
        self.assertEqual(
            [stage["label"] for stage in stages],
            ["Agreement done", "Phase 1 material", "Phase 1 material", "Phase 2 material", "Toilet complete",
             "Agreement cancelled"])
        self.assertEqual(stages[-1]["kind"], "cancelled")
        self.assertEqual({stage["kind"] for stage in stages[:-1]}, {"progress"})

    # -- pre / post ----------------------------------------------------------

    def test_a_pre_and_post_form_become_one_filter_instead_of_three_rows(self):
        self.seed("--global-scope")
        pre, post = self.item(PRE_ID), self.item(POST_ID)
        self.assertEqual(pre.pairs_with, post)
        self.assertFalse(pre.show_as_filter)
        self.assertFalse(post.show_as_filter)
        pairs = map_filters.payload(self.slum)["pairs"]
        self.assertEqual([pair["label"] for pair in pairs], ["OHOT impact pre/post"])

    # -- filled by -----------------------------------------------------------

    def test_the_seeded_preset_does_not_offer_filled_by_rows(self):
        self.seed("--global-scope")
        self.assertEqual(map_filters.payload(self.slum)["filled_by"], {"enabled": False})

    # -- answer filters ------------------------------------------------------

    def test_answer_filters_are_left_alone_until_they_are_asked_for(self):
        # Map filters are not tied to a preset: creating them would change every phone at its next sync.
        output = self.seed()
        self.assertFalse(AvniMapFilter.objects.exists())
        self.assertIn("--with-answer-filters", output)

    def test_the_chosen_questions_become_map_filters_in_the_listed_order(self):
        self.seed("--with-answer-filters")
        names = list(AvniMapFilter.objects.filter(is_active=True).order_by("order").values_list("concept_name", flat=True))
        self.assertEqual(names, ["Functioning of the structure", "Type of structure occupancy_1",
                                 "Do you have a toilet at home?", "Construction status"])

    def test_a_question_inside_a_question_group_is_not_offered(self):
        output = self.seed("--with-answer-filters")
        self.assertFalse(AvniMapFilter.objects.filter(concept_name="Current place of defecation").exists())
        self.assertIn("Current place of defecation", output)

    def test_a_map_filter_an_admin_switched_off_stays_off(self):
        self.seed("--with-answer-filters")
        AvniMapFilter.objects.filter(concept_name="Construction status").update(is_active=False)
        self.seed("--with-answer-filters")
        self.assertFalse(AvniMapFilter.objects.get(concept_name="Construction status").is_active)

    # -- follow-ups ----------------------------------------------------------

    def test_the_cup_rule_is_two_uses_to_finish_and_three_refusals_to_take_it_back(self):
        self.add_menstrual_hygiene_forms()
        self.seed()
        rule = AvniFollowUpRule.objects.get()
        self.assertEqual(rule.item.filter_id, "penc:Family Member:Menstrual hygiene:Menstrual hygiene Follow-up")
        self.assertEqual(rule.question.concept_name, "Did you use cup in the previous menstruation?")
        self.assertEqual((rule.positive_answers, rule.done_after, rule.stop_after), (["Yes"], 2, 3))
        self.assertEqual(rule.starts_with.filter_id, "enrol:Family Member:Menstrual hygiene")

    def test_the_cup_rule_is_left_out_when_its_form_is_not_cached(self):
        self.seed()
        self.assertFalse(AvniFollowUpRule.objects.exists())

    def test_the_cup_rule_is_not_duplicated_by_a_re_run(self):
        self.add_menstrual_hygiene_forms()
        self.seed()
        self.seed()
        self.assertEqual(AvniFollowUpRule.objects.count(), 1)

    # -- safe to re-run ------------------------------------------------------

    def test_running_twice_adds_nothing(self):
        self.seed("--global-scope", "--with-answer-filters")
        before = (AvniFilterPresetItem.objects.count(), AvniMapFilter.objects.count(),
                  self.item(DAILY_ID).stages.count(), AvniFilterPresetScope.objects.count())
        self.seed("--global-scope", "--with-answer-filters")
        after = (AvniFilterPresetItem.objects.count(), AvniMapFilter.objects.count(),
                 self.item(DAILY_ID).stages.count(), AvniFilterPresetScope.objects.count())
        self.assertEqual(before, after)

    def test_a_label_an_admin_changed_survives_a_re_run(self):
        self.seed()
        AvniFilterPresetItem.objects.filter(id=self.item(DAILY_ID).id).update(label="Daily reporting")
        self.seed()
        self.assertEqual(self.item(DAILY_ID).label, "Daily reporting")

    def test_dry_run_writes_nothing(self):
        output = self.seed("--dry-run", "--with-answer-filters")
        self.assertIn("DRY RUN", output)
        self.assertFalse(AvniFilterPreset.objects.exists())
        self.assertFalse(AvniMapFilter.objects.exists())

    # -- taking over from version 1 ------------------------------------------

    def test_the_older_version_is_left_as_it_was(self):
        old = AvniFilterPreset.objects.create(name="Shelter default", version=1)
        covid = AvniFilterPresetItem.objects.create(
            preset=old, mapping=make_mapping(make_form("Old form", uuid="f-old"), encounter_type="Old"))
        self.seed()
        self.assertEqual(list(old.items.all()), [covid])

    def test_without_a_scope_the_new_version_is_not_sent_to_phones(self):
        old = AvniFilterPreset.objects.create(name="Shelter default", version=1)
        AvniFilterPresetScope.objects.create(preset=old)
        output = self.seed()
        self.assertEqual(map_filters.resolve_preset(self.slum), old)
        self.assertIn("no scope", output)

    def test_a_global_scope_makes_the_new_version_take_over(self):
        old = AvniFilterPreset.objects.create(name="Shelter default", version=1)
        AvniFilterPresetScope.objects.create(preset=old)
        self.seed("--global-scope")
        self.assertEqual(map_filters.resolve_preset(self.slum), self.preset())

    # -- the filter menu -----------------------------------------------------

    def menu(self):
        return list(self.preset().menu_items.order_by("order"))

    def test_the_seeded_preset_gets_one_menu_line_per_filter(self):
        from avni import filter_menu

        output = self.seed("--global-scope", "--with-answer-filters")
        keys = [line.key for line in self.menu()]
        self.assertEqual(sorted(keys), sorted(key for key, _ in filter_menu.candidates(self.preset())))
        self.assertEqual([line["key"] for line in map_filters.payload(self.slum)["menu"]], keys)
        self.assertIn("filter menu: {} line(s) added".format(len(keys)), output)

    def test_the_menu_starts_in_the_order_the_team_chose_under_its_headings(self):
        self.seed("--with-answer-filters")
        lines = self.menu()
        headings = []
        for line in lines:
            if not headings or headings[-1] != line.heading:
                headings.append(line.heading)
        chosen = [heading for heading, _ in MENU_LAYOUT]
        self.assertEqual(chosen, [
            "Structure", "Toilet construction", "Work to do", "Menstrual hygiene and impact", "Toilet at home",
            "Water, electricity and waste", "Surveys filled", "Housing programme and other"])
        # Every heading is one unbroken run, in that order, and no line is left without one.
        self.assertEqual(headings, [heading for heading in chosen if heading in headings])
        toilets = [line.key for line in lines if line.heading == "Toilet construction"]
        self.assertEqual(toilets[:4], ["stage:" + TRACKING_ID, "stage:" + DAILY_ID, "form:" + TRACKING_ID, "form:" + DAILY_ID])
        self.assertEqual([line.order for line in lines], [10.0 * (index + 1) for index in range(len(lines))])

    def test_the_layout_places_every_curated_filter_exactly_once(self):
        placed = [entry for _, entries in MENU_LAYOUT for entry in entries]
        self.assertEqual(len(placed), len(set(placed)))
        self.assertEqual(sorted(name for kind, name in placed if kind == "question"), sorted(MAP_FILTERS))
        self.assertEqual({key for kind, key in placed if kind == "form"},
                         {key for key, extra in FORMS if extra.get("show", True)})
        self.assertEqual({key for kind, key in placed if kind == "stage"}, set(STAGE_QUESTIONS))
        self.assertEqual({key for kind, key in placed if kind == "pair"}, {pre for pre, _ in PAIRS})

    def test_a_filter_the_layout_does_not_name_goes_last(self):
        AvniMapFilter.objects.create(
            question=AvniFormQuestion.objects.filter(concept_name="Current place of defecation").first())
        AvniFormQuestion.objects.create(
            form=AvniFormQuestion.objects.first().form, uuid="extra-el", question_name="Extra", concept_name="Extra",
            concept_uuid="c-extra", data_type="Coded", answers=["Yes"])
        AvniMapFilter.objects.create(question=AvniFormQuestion.objects.get(concept_uuid="c-extra"))
        self.seed("--with-answer-filters")
        self.assertEqual((self.menu()[-1].key, self.menu()[-1].heading), ("concept:c-extra", ""))

    def test_arrange_menu_puts_an_existing_menu_back_in_that_order_keeping_names_and_hidden_lines(self):
        self.seed("--with-answer-filters")
        before = [(line.key, line.heading) for line in self.menu()]
        line = self.preset().menu_items.get(key="duplicates")
        line.order, line.label, line.heading, line.is_active = 1, "Same house twice", "Mine", False
        line.save()
        self.seed("--arrange-menu")
        self.assertEqual([(line.key, line.heading) for line in self.menu()], before)
        line.refresh_from_db()
        self.assertEqual((line.label, line.is_active), ("Same house twice", False))

    def test_a_menu_an_admin_arranged_survives_a_re_run(self):
        self.seed("--with-answer-filters")
        line = self.preset().menu_items.get(key="duplicates")
        line.order, line.label, line.heading, line.is_active = 900, "Same house twice", "Checks", False
        line.save()
        count = self.preset().menu_items.count()
        output = self.seed("--with-answer-filters")
        line.refresh_from_db()
        self.assertEqual((line.order, line.label, line.heading, line.is_active), (900, "Same house twice", "Checks", False))
        self.assertEqual(self.preset().menu_items.count(), count)
        self.assertIn("filter menu: 0 line(s) added", output)

    # -- menu only (run by deploy/post_deploy.sh after every deploy) ----------

    def test_menu_only_fills_the_menu_in_the_teams_order_and_changes_nothing_else(self):
        self.seed("--with-answer-filters")
        preset = self.preset()
        preset.menu_items.all().delete()
        water = self.item("enc:Household:Water")
        water.delete()
        AvniMapFilter.objects.filter(concept_name="Current place of defecation").delete()
        before = (preset.items.count(), AvniMapFilter.objects.count(), preset.scopes.count())
        output = self.seed("--menu-only")
        self.assertEqual((preset.items.count(), AvniMapFilter.objects.count(), preset.scopes.count()), before)
        lines = self.menu()
        self.assertEqual(lines[0].heading, "Structure")
        self.assertIn("arranged", output)

    def test_menu_only_on_an_arranged_menu_only_adds_what_is_new(self):
        self.seed("--with-answer-filters")
        line = self.preset().menu_items.get(key="duplicates")
        line.order, line.heading = 1, "Mine"
        line.save()
        self.preset().menu_items.filter(key="anomaly").delete()
        output = self.seed("--menu-only")
        line.refresh_from_db()
        self.assertEqual((line.order, line.heading), (1, "Mine"))
        self.assertTrue(self.preset().menu_items.filter(key="anomaly").exists())
        self.assertIn("1 line(s) added", output)

    def test_menu_only_without_the_preset_does_nothing_and_does_not_fail(self):
        output = self.seed("--menu-only")
        self.assertFalse(AvniFilterPreset.objects.exists())
        self.assertIn("nothing to do", output)

    def test_menu_only_does_not_need_the_form_cache(self):
        self.seed("--with-answer-filters")
        from avni.models import AvniFormMapping
        AvniFormMapping.objects.update(is_active=False)
        self.assertIn("filter menu", self.seed("--menu-only"))
