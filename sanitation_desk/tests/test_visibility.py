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

    def test_looser_operators_and_escaped_quotes_are_never_read_as_hidden(self):
        self.assertIsNone(shown("has('Material given so far','Phase 2') && z ? false : true"))
        self.assertIsNone(shown("has('Material given so far','Phase 2') && y, true"))
        self.assertIsNone(shown("flag ? true : other && has('Material given so far','Phase 2')"))
        self.assertIs(shown("has('Reason','Don\\'t know')", {"Reason": "Don't know"}), True)


HELPERS = """
  const isDefined = (c) => cond().when.valueInEncounter(c).defined.matches();
  const has = (c, a) => cond().when.valueInEncounter(c).containsAnswerConceptName(a).matches();
"""
SHOW = "statusBuilder.show().whenItem(has('A','x')).is.truthy;"


class RuleTextTests(SimpleTestCase):
    """A rule is followed only when its one show line surely decides; anything else counts as shown (finding I3)."""

    def condition(self, body, helpers=HELPERS):
        return visibility.condition_of("'use strict';\n({params, imports}) => {" + helpers + body + "\n  return statusBuilder.build();\n};")

    def test_the_plain_form_of_the_rule_is_read(self):
        self.assertEqual(self.condition("  " + SHOW), "has('A','x')")
        self.assertEqual(self.condition("  // it's only shown for x\n  " + SHOW), "has('A','x')")

    def test_anything_that_could_decide_differently_is_not(self):
        self.assertEqual(self.condition("  // " + SHOW + "\n  statusBuilder.show().whenItem(true).is.truthy;"), "true")
        for body in ("  " + SHOW + "\n  statusBuilder.show().whenItem(has('B','y')).is.truthy;",
                     "  " + SHOW.replace(".truthy;", ".truthy.or.whenItem(true).is.truthy;"),
                     "  if (late) { " + SHOW + " }", "  if (late) " + SHOW,
                     "  if (early) return statusBuilder.build();\n  " + SHOW,
                     "  " + SHOW + "\n  const s = statusBuilder.build(); s.visibility = true; return s;",
                     "  /* " + SHOW + " */"):
            self.assertIsNone(self.condition(body), body)

    def test_the_master_update_wrapper_around_a_rule_is_seen_through(self):
        inner = "({params, imports}) => {" + HELPERS + "  " + SHOW + "\n  return statusBuilder.build();\n}"
        outer = "({params, imports}) => {\n  const original = (\n" + inner + "\n  );\n  const result = original({params, imports});\n  return result;\n};"
        self.assertEqual(visibility.condition_of(outer), "has('A','x')")
        self.assertIsNone(visibility.condition_of(outer.replace("const original", "if (early) return null;\n  const original")))

    def test_the_old_date_wrapper_around_the_master_update_wrapper_is_seen_through(self):
        # As tools/gen-old-date-flag.mjs writes it (2026-12-28): the whole earlier rule, unchanged, inside `const original = (...)`.
        inner = "({params, imports}) => {" + HELPERS + "  " + SHOW + "\n  return statusBuilder.build();\n}"
        master = "({params, imports}) => {\n  // 2026-12-11 MasterUpdate(sanitation) wrapper\n  const original = (\n" + inner + \
            "\n  );\n  const result = original({params, imports});\n  return result;\n}"
        def old_date(rule):
            return ("'use strict';\n({params, imports}) => {\n  // Old-date flag (2026-12-28) (tools/gen-old-date-flag.mjs): while "
                    "\"Old-date limits lifted until\" is today or later, this rule sees the entry\n  const original = (\n" + rule + "\n  );\n"
                    "  let on = false;\n  try {\n    const until = params.entity.getObservationValue(\"Old-date limits lifted until\");\n"
                    "    on = !!until;\n  } catch (e) { on = false; }\n  if (!on) return original({params, imports});\n"
                    "  const result = original({params: Object.assign({}, params, {entity: seen}), imports});\n  return result;\n};")
        self.assertEqual(visibility.condition_of(old_date(master)), "has('A','x')")
        self.assertEqual(visibility.condition_of(old_date(inner)), "has('A','x')")
        self.assertIsNone(visibility.condition_of(old_date(master.replace("const original", "if (early) return null;\n  const original"))))
        # a show line that is not inside the innermost rule is not the original's
        self.assertIsNone(visibility.condition_of(old_date(master).replace("  let on = false;", "  " + SHOW + "\n  let on = false;")))

    def test_a_helper_that_means_something_else_is_not_followed(self):
        self.assertIsNone(self.condition("  " + SHOW, helpers="\n  const has = (c, a) => !cond().when.valueInEncounter(c).containsAnswerConceptName(a).matches();\n"))


def rule(expression):
    return "'use strict';\n({params, imports}) => {" + HELPERS + "  statusBuilder.show().whenItem(" + expression + ").is.truthy;\n  return statusBuilder.build();\n};"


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

    def test_hidden_is_judged_on_what_the_entry_holds_after_the_removals_too(self):
        for group in self.form.definition["formElementGroups"]:
            for element in group["formElements"]:
                if element["concept"]["name"] == "Phase 1 items given":
                    element["rule"] = rule("!isDefined('Construction status')")
        self.form.save()
        plan = self.plan({"clear": ["Construction status", "Phase 1 items given"]})
        self.assertIn("Phase 1 items given is mandatory while the app shows it: it can be changed, not removed.", plan.errors)

    def test_setting_an_answer_the_app_hides_is_said(self):
        plan = self.plan({"set": {"Date on which door is given": "2026-11-20"}})
        texts = [warning["text"] for warning in plan.warnings if warning["code"] == "H2"]
        self.assertEqual(texts, ["Date on which door is given is not shown in the app for this entry, so the field team will not see it."])
