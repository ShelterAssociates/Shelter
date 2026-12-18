"""Custom map filters: the conditions an admin writes, and what the app is sent for them."""

from django.core.exceptions import ValidationError
from django.test import TestCase

from avni import filter_rules, map_filters
from avni.filter_rules import RuleError, compile_rule
from avni.models import (
    AvniFilterPreset,
    AvniFilterPresetItem,
    AvniFilterPresetScope,
    AvniFollowUpRule,
    AvniFormQuestion,
    AvniRuleFilter,
    AvniRuleFilterRow,
    AvniStageFilter,
)
from avni.tests.support import make_city, make_slum
from avni.tests.test_map_filters import make_date_question, make_form, make_mapping

DAILY_ID = "penc:Household:Sanitation program:Daily Reporting"
FOLLOW_UP_ID = "penc:Family Member:Menstrual hygiene:Menstrual hygiene Follow-up"


def make_question(form, concept_name, concept_uuid, data_type="Coded", answers=None, parent_uuid="", question_name=None):
    return AvniFormQuestion.objects.create(
        form=form, uuid="{}-{}-el".format(form.uuid, concept_uuid), question_name=question_name or concept_name,
        concept_name=concept_name, concept_uuid=concept_uuid, data_type=data_type, parent_uuid=parent_uuid,
        answers=answers if answers is not None else (["Yes", "No"] if data_type == "Coded" else None),
    )


class RuleSetup(TestCase):
    def setUp(self):
        self.city = make_city()
        self.slum = make_slum(self.city)
        self.preset = AvniFilterPreset.objects.create(name="Shelter default", version=2)
        AvniFilterPresetScope.objects.create(preset=self.preset)

        household = make_form("Household form", form_type="IndividualProfile", uuid="f-rhs")
        make_mapping(household)
        make_question(household, "Type of structure occupancy_1", "c-occupancy",
                      answers=["Occupied house", "Locked house", "Shop"])
        make_question(household, "Number of household members", "c-members", data_type="Numeric")
        make_question(household, "Name of the owner", "c-owner", data_type="Text")

        sanitation = make_form("Sanitation encounter form", uuid="f-sanitation")
        self.sanitation = AvniFilterPresetItem.objects.create(
            preset=self.preset, mapping=make_mapping(sanitation, encounter_type="Sanitation"), order=1)
        make_question(sanitation, "Do you have a toilet at home?", "c-toilet")

        daily = make_form("Household Level Daily Reporting", form_type="ProgramEncounter", uuid="f-daily")
        self.agreement = make_date_question(daily, "Date of agreement", "c-agreement")
        self.daily = AvniFilterPresetItem.objects.create(
            preset=self.preset, label="Toilet (old form)", anchor_question=self.agreement, order=2,
            mapping=make_mapping(daily, program="Sanitation program", encounter_type="Daily Reporting"))
        make_question(daily, "Whether toilet is Completed?", "c-completed")
        AvniStageFilter.objects.create(item=self.daily, label="Agreement done", order=0, question=self.agreement)
        AvniStageFilter.objects.create(
            item=self.daily, label="Toilet complete", order=60,
            question=make_date_question(daily, "Date on which toilet construction is complete", "c-complete"))
        AvniStageFilter.objects.create(
            item=self.daily, label="Agreement cancelled", kind="cancelled", order=90,
            question=make_date_question(daily, "Date on which agreement is cancelled", "c-cancel"))

        follow_form = make_form("Menstrual hygiene Follow-up Encounter", form_type="ProgramEncounter", uuid="f-follow")
        used_cup = make_question(follow_form, "Did you use cup in the previous menstruation?", "c-used-cup")
        self.follow_up_item = AvniFilterPresetItem.objects.create(
            preset=self.preset, rollup="member", order=3,
            mapping=make_mapping(follow_form, subject_type="Family Member", program="Menstrual hygiene",
                                 encounter_type="Menstrual hygiene Follow-up"))
        self.cup_rule = AvniFollowUpRule.objects.create(
            item=self.follow_up_item, label="Cup follow-up", question=used_cup, positive_answers=["Yes"],
            stop_label="Take cup back", done_label="Done - using cup")

        # A form the preset does not carry: the phone never reads its visits.
        water = make_form("Water Encounter form", uuid="f-water")
        make_mapping(water, encounter_type="Water")
        make_question(water, "Do you have individual water connection at home?", "c-water")

    def compile(self, text):
        return compile_rule(text, self.preset)

    def one(self, text):
        conditions = self.compile(text)
        self.assertEqual(len(conditions), 1)
        return conditions[0]

    def error(self, text):
        with self.assertRaises(RuleError) as caught:
            self.compile(text)
        return str(caught.exception)


class AnswerConditionTests(RuleSetup):
    def test_a_coded_answer_is_matched_by_name(self):
        self.assertEqual(self.one('"Do you have a toilet at home?" is "No"'), {
            "type": "answer", "concept_uuid": "c-toilet", "concept_name": "Do you have a toilet at home?",
            "op": "in", "answers": ["No"],
        })

    def test_several_answers_may_be_listed(self):
        condition = self.one('"Type of structure occupancy_1" is one of "Locked house", "Shop"')
        self.assertEqual((condition["op"], condition["answers"]), ("in", ["Locked house", "Shop"]))

    def test_is_not_excludes_the_answers(self):
        condition = self.one('"Do you have a toilet at home?" is not "Yes"')
        self.assertEqual((condition["op"], condition["answers"]), ("not_in", ["Yes"]))
        condition = self.one('"Type of structure occupancy_1" is not one of "Locked house", "Shop"')
        self.assertEqual((condition["op"], condition["answers"]), ("not_in", ["Locked house", "Shop"]))

    def test_answered_and_not_answered(self):
        self.assertEqual(self.one('"Do you have a toilet at home?" is answered')["op"], "answered")
        self.assertEqual(self.one('"Do you have a toilet at home?" is not answered')["op"], "unanswered")

    def test_the_answer_is_spelled_the_way_avni_spells_it(self):
        self.assertEqual(self.one('"do you have a toilet at home?" IS "no"')["answers"], ["No"])

    def test_an_answer_the_question_does_not_have_is_refused_with_the_ones_it_has(self):
        message = self.error('"Do you have a toilet at home?" is "Maybe"')
        self.assertIn('"Maybe"', message)
        self.assertIn("Yes, No", message)

    def test_an_unknown_question_is_refused(self):
        self.assertIn("No question", self.error('"Is the moon out?" is "Yes"'))

    def test_a_question_whose_form_is_not_in_the_preset_is_refused(self):
        message = self.error('"Do you have individual water connection at home?" is "Yes"')
        self.assertIn("Water Encounter form", message)
        self.assertIn("preset", message)

    def test_a_registration_question_of_a_subject_type_the_preset_has_no_household_form_for_is_refused(self):
        dses = make_form("DSES registration", form_type="IndividualProfile", uuid="f-dses")
        from avni.tests.test_map_filters import make_mapping as mapping
        mapping(dses, subject_type="Detailed Socio Economic Survey")
        make_question(dses, "Plot area", "c-plot")
        self.assertIn("preset does not carry", self.error('"Plot area" is "Yes"'))

    def test_a_question_asked_of_members_is_refused(self):
        self.assertIn("member", self.error('"Did you use cup in the previous menstruation?" is "Yes"'))

    def test_a_question_inside_a_question_group_is_refused(self):
        form = self.sanitation.mapping.form
        make_question(form, "Current place of defecation", "c-defecation", parent_uuid="group-1")
        self.assertIn("question group", self.error('"Current place of defecation" is "Yes"'))

    def test_two_different_questions_with_one_name_are_refused(self):
        form = self.sanitation.mapping.form
        make_question(form, "Toilet status", "c-status-1")
        make_question(self.daily.mapping.form, "Toilet status", "c-status-2")
        self.assertIn("2 different questions", self.error('"Toilet status" is "Yes"'))

    def test_a_question_may_be_named_as_the_team_sees_it(self):
        form = self.sanitation.mapping.form
        make_question(form, "Toilet in use (concept)", "c-in-use", question_name="Is the toilet in use?")
        self.assertEqual(self.one('"Is the toilet in use?" is "Yes"')["concept_uuid"], "c-in-use")

    def test_spacing_inside_a_name_does_not_matter(self):
        form = self.sanitation.mapping.form
        make_question(form, "Whether toilet is in use ?", "c-in-use")
        self.assertEqual(self.one('"Whether  toilet is in use?" is "Yes"')["concept_name"], "Whether toilet is in use ?")

    def test_a_near_miss_is_answered_with_the_names_that_are_close(self):
        message = self.error('"Do you have toilet at home" is "Yes"')
        self.assertIn("Did you mean", message)
        self.assertIn("Do you have a toilet at home?", message)

    def test_an_answer_is_matched_whatever_its_spacing(self):
        make_question(self.sanitation.mapping.form, "Toilet kind", "c-kind", answers=["Individual home + shop"])
        self.assertEqual(self.one('"Toilet kind" is "individual home+shop"')["answers"], ["Individual home + shop"])

    def test_a_question_whose_answer_cannot_be_compared_is_offered_answered_only(self):
        make_question(self.sanitation.mapping.form, "Photo of toilet", "c-photo", data_type="Image")
        self.assertEqual(self.one('"Photo of toilet" is answered')["op"], "answered")
        self.assertIn("is answered", self.error('"Photo of toilet" is "x.jpg"'))

    def test_text_is_compared_as_written(self):
        condition = self.one('"Name of the owner" is "Asha"')
        self.assertEqual((condition["type"], condition["op"], condition["answers"]), ("answer", "in", ["Asha"]))


class NumberAndDateConditionTests(RuleSetup):
    def test_number_comparisons(self):
        cases = (("is more than 5", "gt"), ("is at least 5", "gte"), ("is less than 5", "lt"),
                 ("is at most 5", "lte"), ("is 5", "eq"), ("> 5", "gt"), (">= 5", "gte"),
                 ("< 5", "lt"), ("<= 5", "lte"), ("= 5", "eq"))
        for words, op in cases:
            condition = self.one('"Number of household members" {}'.format(words))
            self.assertEqual((condition["type"], condition["op"], condition["value"]), ("number", op, 5), words)

    def test_a_number_may_have_decimals(self):
        self.assertEqual(self.one('"Number of household members" is more than 2.5')["value"], 2.5)

    def test_a_number_comparison_on_a_coded_question_is_refused(self):
        self.assertIn("not a number", self.error('"Do you have a toilet at home?" is more than 5'))

    def test_date_comparisons(self):
        self.assertEqual(self.one('"Date of agreement" is before 2026-04-01'), {
            "type": "date", "concept_uuid": "c-agreement", "concept_name": "Date of agreement",
            "op": "before", "value": "2026-04-01",
        })
        self.assertEqual(self.one('"Date of agreement" is after 01-04-2026')["value"], "2026-04-01")
        within = self.one('"Date of agreement" is in the last 30 days')
        self.assertEqual((within["op"], within["value"]), ("within_days", 30))
        older = self.one('"Date of agreement" is more than 30 days ago')
        self.assertEqual((older["op"], older["value"]), ("older_days", 30))

    def test_zero_days_is_refused(self):
        self.assertIn("at least 1", self.error('"Date of agreement" is in the last 0 days'))
        self.assertIn("at least 1", self.error('form "Sanitation" filled more than 0 days ago'))

    def test_a_date_question_can_be_checked_for_an_answer(self):
        self.assertEqual(self.one('"Date of agreement" is not answered')["op"], "unanswered")

    def test_a_date_comparison_on_a_coded_question_is_refused(self):
        self.assertIn("not a date", self.error('"Do you have a toilet at home?" is before 2026-04-01'))

    def test_a_four_digit_year_is_read_as_the_year(self):
        self.assertEqual(self.one('"Date of agreement" is before 0031-01-01')["value"], "0031-01-01")

    def test_a_date_that_does_not_exist_is_refused(self):
        self.assertIn("date", self.error('"Date of agreement" is before 2026-02-31'))


class FormStageAndFollowUpConditionTests(RuleSetup):
    def test_a_form_is_named_by_its_label_on_the_map(self):
        self.assertEqual(self.one('form "Toilet (old form)" is filled'),
                         {"type": "form", "form_id": DAILY_ID, "op": "filled"})
        self.assertEqual(self.one('form "toilet (old form)" is not filled')["op"], "not_filled")

    def test_a_form_may_be_named_by_its_avni_names(self):
        self.assertEqual(self.one('form "Daily Reporting" is filled')["form_id"], DAILY_ID)
        self.assertEqual(self.one('form "Household Level Daily Reporting" is filled')["form_id"], DAILY_ID)
        self.assertEqual(self.one('form "Sanitation" is filled')["form_id"], "enc:Household:Sanitation")

    def test_a_form_outside_the_preset_is_refused_with_the_ones_it_has(self):
        message = self.error('form "Water" is filled')
        self.assertIn("Toilet (old form)", message)
        self.assertIn("Sanitation", message)

    def test_when_a_form_was_filled(self):
        self.assertEqual(self.one('form "Sanitation" filled before 2026-04-01'),
                         {"type": "form_date", "form_id": "enc:Household:Sanitation", "op": "before", "value": "2026-04-01"})
        self.assertEqual(self.one('form "Sanitation" filled more than 90 days ago')["op"], "older_days")
        self.assertEqual(self.one('form "Sanitation" filled in the last 7 days')["value"], 7)

    def test_a_stage_is_named_by_its_label(self):
        self.assertEqual(self.one('stage of "Toilet (old form)" is "Agreement done"'),
                         {"type": "stage", "form_id": DAILY_ID, "op": "in", "stages": ["Agreement done"]})
        reached = self.one('stage of "Toilet (old form)" has reached "toilet complete"')
        self.assertEqual((reached["op"], reached["stages"]), ("reached", ["Toilet complete"]))
        self.assertEqual(self.one('stage of "Toilet (old form)" has not reached "Toilet complete"')["op"], "not_reached")
        self.assertEqual(self.one('stage of "Toilet (old form)" is one of "Agreement done", "Agreement cancelled"')["stages"],
                         ["Agreement done", "Agreement cancelled"])

    def test_a_stage_the_form_does_not_have_is_refused_with_the_ones_it_has(self):
        message = self.error('stage of "Toilet (old form)" is "Roof on"')
        self.assertIn("Agreement done, Toilet complete, Agreement cancelled", message)

    def test_a_form_without_stages_is_refused(self):
        self.assertIn("no stages", self.error('stage of "Sanitation" is "Agreement done"'))

    def test_a_follow_up_is_named_by_its_label_and_state(self):
        self.assertEqual(self.one('follow-up "Cup follow-up" is "Take cup back"'), {
            "type": "follow_up", "rule_id": "followup:{}".format(self.cup_rule.id), "op": "in", "states": ["Take cup back"],
        })
        states = self.one('follow-up "Cup follow-up" is one of "Follow-up due", "follow-up overdue"')["states"]
        self.assertEqual(states, ["Follow-up due", "Follow-up overdue"])
        self.assertEqual(self.one('follow up "cup follow-up" is not "Done - using cup"')["op"], "not_in")

    def test_a_state_the_follow_up_does_not_have_is_refused_with_the_ones_it_has(self):
        message = self.error('follow-up "Cup follow-up" is "Lost"')
        self.assertIn("Take cup back", message)
        self.assertIn("Follow-up overdue", message)


class RuleTextTests(RuleSetup):
    def test_every_line_is_a_condition_and_all_must_hold(self):
        conditions = self.compile(
            'form "Toilet (old form)" is filled\n'
            'and "Whether toilet is Completed?" is not "Yes"\n'
            '\n'
            '# stuck for a month\n'
            'AND "Date of agreement" is more than 30 days ago\n')
        self.assertEqual([condition["type"] for condition in conditions], ["form", "answer", "date"])

    def test_no_conditions_matches_every_house(self):
        self.assertEqual(self.compile(""), [])
        self.assertEqual(self.compile("  \n# everything else\n"), [])

    def test_curly_quotes_pasted_from_a_document_are_read_as_quotes(self):
        self.assertEqual(self.one("\u201cDo you have a toilet at home?\u201d is \u201cNo\u201d")["answers"], ["No"])

    def test_a_line_that_cannot_be_read_names_its_line_number(self):
        message = self.error('form "Sanitation" is filled\n"Do you have a toilet at home?" maybe "No"')
        self.assertIn("Line 2", message)

    def test_an_at_sign_outside_quotes_is_refused_not_a_crash(self):
        self.assertIn("Line 1", self.error('form @ is filled'))
        self.assertIn("Line 1", self.error('"Do you have a toilet at home?" is @'))

    def test_empty_quotes_are_refused(self):
        self.assertIn("Empty quotes", self.error('form "" is filled'))
        self.assertIn("Empty quotes", self.error('"Do you have a toilet at home?" is ""'))

    def test_a_double_prime_in_an_answer_is_not_a_quote(self):
        make_question(self.sanitation.mapping.form, "Pipe size", "c-pipe", answers=[u"4\u2033"])
        self.assertEqual(self.one(u'"Pipe size" is "4\u2033"')["answers"], [u"4\u2033"])

    def test_a_quote_left_open_is_refused(self):
        self.assertIn("Line 1", self.error('"Do you have a toilet at home? is "No"'))


class RuleFilterModelTests(RuleSetup):
    def test_a_row_with_a_bad_condition_does_not_validate(self):
        rule_filter = AvniRuleFilter.objects.create(preset=self.preset, label="Stuck toilets")
        row = AvniRuleFilterRow(rule_filter=rule_filter, label="Stuck", when='"Is the moon out?" is "Yes"')
        with self.assertRaises(ValidationError) as caught:
            row.full_clean()
        self.assertIn("when", caught.exception.message_dict)

    def test_a_row_with_good_conditions_validates(self):
        rule_filter = AvniRuleFilter.objects.create(preset=self.preset, label="Stuck toilets")
        AvniRuleFilterRow(rule_filter=rule_filter, label="Stuck", when='form "Sanitation" is filled').full_clean()


class RuleFilterPayloadTests(RuleSetup):
    def rule_filter(self, label="Stuck toilets", **extra):
        return AvniRuleFilter.objects.create(preset=self.preset, label=label, **extra)

    def sent(self):
        return map_filters.payload(self.slum)["rule_filters"]

    def test_no_custom_filter_sends_an_empty_list(self):
        self.assertEqual(self.sent(), [])

    def test_a_filter_travels_with_its_rows_in_order(self):
        rule_filter = self.rule_filter()
        AvniRuleFilterRow.objects.create(rule_filter=rule_filter, label="Everything else", color="#999999", order=9)
        AvniRuleFilterRow.objects.create(
            rule_filter=rule_filter, label="Stuck", color="#C0392B", order=1,
            when='form "Toilet (old form)" is filled\n"Date of agreement" is more than 30 days ago')
        sent = self.sent()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["id"], "rule:{}".format(rule_filter.id))
        self.assertEqual(sent[0]["label"], "Stuck toilets")
        self.assertEqual([row["label"] for row in sent[0]["rows"]], ["Stuck", "Everything else"])
        self.assertEqual(sent[0]["rows"][0]["color"], "#C0392B")
        self.assertEqual([condition["type"] for condition in sent[0]["rows"][0]["all"]], ["form", "date"])
        self.assertEqual(sent[0]["rows"][1]["all"], [])

    def test_a_switched_off_filter_is_not_sent(self):
        rule_filter = self.rule_filter(is_active=False)
        AvniRuleFilterRow.objects.create(rule_filter=rule_filter, label="Any")
        self.assertEqual(self.sent(), [])

    def test_a_filter_without_rows_is_not_sent(self):
        self.rule_filter()
        self.assertEqual(self.sent(), [])

    def test_a_filter_whose_rule_no_longer_reads_is_left_out_whole(self):
        good = self.rule_filter(label="Good")
        AvniRuleFilterRow.objects.create(rule_filter=good, label="Has form", when='form "Sanitation" is filled')
        broken = self.rule_filter(label="Broken")
        AvniRuleFilterRow.objects.create(rule_filter=broken, label="Fine", when='form "Sanitation" is filled')
        AvniRuleFilterRow.objects.create(
            rule_filter=broken, label="Stale", when='stage of "Toilet (old form)" is "Agreement done"')
        AvniStageFilter.objects.filter(label="Agreement done").update(label="Agreement signed")
        self.assertEqual([entry["label"] for entry in self.sent()], ["Good"])

    def test_the_payload_still_goes_out_when_the_custom_filters_cannot_be_read_at_all(self):
        from unittest import mock

        from django.db import ProgrammingError

        with mock.patch.object(filter_rules, "rule_filters_of", side_effect=ProgrammingError("no such table")), \
                mock.patch.object(map_filters.filter_menu, "menu_of", side_effect=ProgrammingError("no such table")):
            block = map_filters.payload(self.slum)
        self.assertEqual(len(block["forms"]), 3)
        self.assertNotIn("rule_filters", block)
        self.assertNotIn("menu", block)

    def test_problems_are_reported_for_the_admin(self):
        broken = self.rule_filter(label="Broken")
        AvniRuleFilterRow.objects.create(rule_filter=broken, label="Stale", when='form "Gone" is filled')
        self.assertIn("Stale", filter_rules.problems_of(broken)[0])
        self.assertEqual(filter_rules.problems_of(self.rule_filter(label="Empty")), ["It has no legend rows yet."])
