"""Which questions the app hides for an entry, read from the form's own stored rules."""

from django.test import SimpleTestCase, TestCase

from sanitation_desk.services import entries, tracking_plan, visibility
from sanitation_desk.tests import support

VALUES = {"Material given so far": ["Phase 1"], "Construction status": "Under construction", "Choose City ?": "Pune",
          "Date on which toilet construction has started": "2026-11-12"}


def shown(expression, values=VALUES):
    return visibility.evaluate(expression, values)


class ExpressionTests(SimpleTestCase):
    def test_has_and_is_defined(self):
        self.assertIs(shown("has('Material given so far','Phase 1')"), True)
        self.assertIs(shown("has('Material given so far','Phase 2')"), False)
        self.assertIs(shown("has('Construction status','Under construction')"), True)
        self.assertIs(shown("isDefined('Choose City ?')"), True)
        self.assertIs(shown("isDefined('Date of agreement')"), False)

    def test_and_or_not_and_brackets(self):
        self.assertIs(shown("has('Material given so far','Phase 1') && has('Phase 1 items given',\"Bricks\")"), False)
        self.assertIs(shown("(has('Construction status','Under construction') || has('Construction status','Toilet completed'))"), True)
        self.assertIs(shown("has('Construction status','Toilet completed') && !!dt(\"Date on which toilet construction has started\")"), False)
        self.assertIs(shown("has('Construction status','Under construction') && !!dt(\"Date on which toilet construction has started\")"), True)
        self.assertIs(shown("(has('Material given so far','Phase 2') || (anyMaterial() && !has('Material given so far','Septic tank')))"), True)

    def test_the_city_and_plain_true(self):
        self.assertIs(shown("city() === 'Pune' && has('Material given so far','Phase 1')"), True)
        self.assertIs(shown("city() === 'Thane' && has('Material given so far','Phase 1')"), False)
        self.assertIs(shown("true"), True)

    def test_what_it_cannot_read_is_unknown_never_guessed(self):
        self.assertIsNone(shown("has('Material given so far','Phase 1') && allowed.length > 0"))
        self.assertIs(shown("has('Material given so far','Phase 2') && allowed.length > 0"), False)
        self.assertIsNone(shown("!ownSandCity && has('Material given so far','Phase 1')"))
        self.assertIsNone(shown("showCondition"))
        self.assertIsNone(shown("has('Material given so far'"))
        self.assertIsNone(shown("eval('1')"))


def rule(expression):
    return "'use strict';\n({params, imports}) => {\n  statusBuilder.show().whenItem(" + expression + ").is.truthy;\n  return statusBuilder.build();\n};"


class HiddenTests(TestCase):
    def setUp(self):
        self.form = support.make_tracking_form()
        rules = {
            "Phase 1 delivery date (latest)": "has('Material given so far','Phase 1')",
            "Phase 1 items given": "has('Material given so far','Phase 1')",
            "Date on which door is given": "has('Material given so far','Phase 3 (door)')",
            "Phase 1 vendors": "has('Material given so far','Phase 1') && allowed.length > 0",
        }
        for group in self.form.definition["formElementGroups"]:
            for element in group["formElements"]:
                if element["concept"]["name"] in rules:
                    element["rule"] = rule(rules[element["concept"]["name"]])
        self.form.save()
        self.profile = entries.PROFILES["tracking"]

    def plan(self, wanted, fetched=None):
        context = {"form": self.form, "household_number": "0578", "profile": self.profile}
        return tracking_plan.build(fetched or support.tracking_entry(), wanted, context)

    def test_hidden_questions_come_from_the_stored_rules(self):
        hidden = visibility.hidden(self.profile, self.form, {"Material given so far": ["Phase 1"]})
        self.assertEqual(hidden, {"Date on which door is given"})
        self.assertEqual(visibility.hidden(self.profile, self.form, {"Material given so far": []}),
                         {"Date on which door is given", "Phase 1 delivery date (latest)", "Phase 1 items given", "Phase 1 vendors"})
        # with Phase 1 ticked, the vendors rule also depends on something this reader cannot tell: it counts as shown
        self.assertNotIn("Phase 1 vendors", hidden)

    def test_a_mandatory_answer_the_app_still_shows_cannot_be_removed(self):
        plan = self.plan({"clear": ["Phase 1 delivery date (latest)"]})
        self.assertEqual(plan.errors, ["Phase 1 delivery date (latest) is mandatory while the app shows it: it can be changed, not removed."])

    def test_a_mandatory_answer_the_app_hides_after_the_change_can_be_removed(self):
        plan = self.plan({"set": {"Material given so far": ["Phase 2"]}, "clear": ["Phase 1 delivery date (latest)"]})
        self.assertEqual(plan.errors, [])
        self.assertIsNone(plan.changes["Phase 1 delivery date (latest)"])
        self.assertIn("H1", [warning["code"] for warning in plan.warnings])

    def test_a_mandatory_answer_whose_rule_cannot_be_read_stays_protected(self):
        plan = self.plan({"clear": ["Phase 1 vendors"]})       # Phase 1 is ticked; the rest of its rule cannot be read
        self.assertIn("Phase 1 vendors is mandatory while the app shows it", plan.errors[0])

    def test_setting_an_answer_the_app_hides_is_said(self):
        plan = self.plan({"set": {"Date on which door is given": "2026-11-20"}})
        texts = [warning["text"] for warning in plan.warnings if warning["code"] == "H2"]
        self.assertEqual(texts, ["Date on which door is given is not shown in the app for this entry, so the field team will not see it."])
