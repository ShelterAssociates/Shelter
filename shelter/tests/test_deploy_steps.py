"""deploy/deploy_steps.json, deploy/deploy_menu.py and deploy/run_seeds.py: what a deploy asks and runs."""

import importlib.util
import io
import json
import os
from unittest import mock

from django.conf import settings
from django.core.management import get_commands, load_command_class
from django.test import SimpleTestCase

DEPLOY = os.path.join(settings.BASE_DIR, "deploy")


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(DEPLOY, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


menu = load("deploy_menu")
run_seeds = load("run_seeds")


class StepsFileTests(SimpleTestCase):
    def setUp(self):
        self.seeds = json.load(open(os.path.join(DEPLOY, "deploy_steps.json")))["seeds"]

    def test_every_seed_has_a_unique_safe_id_a_label_and_a_note(self):
        ids = [seed["id"] for seed in self.seeds]
        self.assertEqual(len(ids), len(set(ids)))
        for seed in self.seeds:
            self.assertRegex(seed["id"], menu.ID_PATTERN)
            self.assertTrue(seed["label"].strip(), seed["id"])
            self.assertTrue(seed["when"].strip(), seed["id"])

    def test_every_seed_is_a_real_command_with_flags_it_accepts(self):
        commands = get_commands()
        for seed in self.seeds:
            name, flags = seed["args"][0], seed["args"][1:]
            self.assertIn(name, commands, seed["id"])
            command = load_command_class(commands[name], name)
            parser = command.create_parser("manage.py", name)
            parser.parse_args(flags)  # exits (SystemExit) on a flag the command does not know

    def test_the_menu_seed_is_listed(self):
        self.assertIn(["seed_map_filters", "--menu-only"], [seed["args"] for seed in self.seeds])


def scripted(*answers):
    """An input function answering with these lines, then end of input."""
    lines = iter(answers)

    def ask(prompt):
        try:
            return next(lines)
        except StopIteration:
            raise EOFError

    return ask


class PickTests(SimpleTestCase):
    OPTIONS = [("avni", "avni"), ("survey", "survey"), ("master", "master")]

    def pick(self, *answers, **kwargs):
        out = io.StringIO()
        chosen = menu.pick("Apps to migrate", self.OPTIONS, ask=scripted(*answers), say=out.write, **kwargs)
        return chosen, out.getvalue()

    def test_numbers_are_picked_in_the_order_typed(self):
        self.assertEqual(self.pick("2", "1", "yes")[0], ["survey", "avni"])

    def test_a_number_typed_again_is_taken_off(self):
        self.assertEqual(self.pick("2", "1", "2", "yes")[0], ["avni"])

    def test_several_numbers_on_one_line(self):
        self.assertEqual(self.pick("3, 1", "yes")[0], ["master", "avni"])

    def test_a_wrong_entry_is_explained_and_asked_again(self):
        chosen, said = self.pick("9", "abc", "1", "yes")
        self.assertEqual(chosen, ["avni"])
        self.assertIn("No number 9", said)
        self.assertIn("abc", said)

    def test_none_clears_and_yes_with_nothing_picks_nothing(self):
        self.assertEqual(self.pick("1", "2", "none", "yes")[0], [])
        self.assertEqual(self.pick("yes")[0], [])

    def test_suggested_options_are_marked(self):
        said = self.pick("yes", marks={"avni": "suggested: its models changed"})[1]
        self.assertIn("1) avni", said)
        self.assertIn("suggested: its models changed", said)

    def test_end_of_input_cancels(self):
        with self.assertRaises(menu.Cancelled):
            self.pick("1")


class BlockedAppTests(SimpleTestCase):
    OPTIONS = PickTests.OPTIONS

    def test_a_blocked_app_cannot_be_picked_and_says_why(self):
        out = io.StringIO()
        chosen = menu.pick("Apps to migrate", self.OPTIONS, ask=scripted("1", "2", "yes"), say=out.write,
                           blocked={"avni": "schema is changed by hand"})
        self.assertEqual(chosen, ["survey"])
        self.assertIn("schema is changed by hand", out.getvalue())
        self.assertIn("cannot be picked", out.getvalue())

    def test_the_steps_file_blocks_reports_and_design_studio(self):
        blocked = json.load(open(os.path.join(DEPLOY, "deploy_steps.json")))["apps_not_to_migrate"]
        self.assertIn("donor_report_card.sql", blocked["reports"])
        self.assertIn("switch_from_plates", blocked["design_studio"])

    def test_a_blocked_app_is_never_suggested(self):
        out = io.StringIO()
        result = menu.choose(apps=["avni", "reports"], seeds=ChooseTests.SEEDS, suggested_apps=["avni", "reports"],
                             new_seeds=[], ask=scripted("yes", "yes", "yes"), say=out.write,
                             blocked_apps={"reports": "hand-run SQL"})
        self.assertEqual(result["apps"], [])
        said = out.getvalue()
        self.assertNotIn("suggested app not picked: reports", said)
        self.assertIn("reports has model changes; it is migrated by hand: hand-run SQL", said)


class SuggestionTests(SimpleTestCase):
    def test_apps_whose_models_changed(self):
        changed = ["avni/models.py", "survey/models/answers.py", "avni/admin.py", "component/views.py",
                   "master/migrations/0001_initial.py"]
        self.assertEqual(menu.apps_with_model_changes(changed, ["avni", "component", "master", "survey"]),
                         ["avni", "survey"])

    def test_seeds_production_does_not_have_yet(self):
        current = [{"id": "map-filter-menu"}, {"id": "notification-config"}]
        self.assertEqual(menu.new_seed_ids(current, json.dumps({"seeds": [{"id": "notification-config"}]})),
                         ["map-filter-menu"])
        self.assertEqual(menu.new_seed_ids(current, None), ["map-filter-menu", "notification-config"])
        self.assertEqual(menu.new_seed_ids(current, "not json"), ["map-filter-menu", "notification-config"])


class ChooseTests(SimpleTestCase):
    SEEDS = [{"id": "map-filter-menu", "label": "Menu", "when": "Every deploy", "args": ["seed_map_filters", "--menu-only"]},
             {"id": "notification-config", "label": "Contacts", "when": "New purpose", "args": ["seed_notification_config"]}]

    def choose(self, *answers):
        out = io.StringIO()
        result = menu.choose(apps=["avni", "survey"], seeds=self.SEEDS, suggested_apps=["avni"],
                             new_seeds=["map-filter-menu"], ask=scripted(*answers), say=out.write)
        return result, out.getvalue()

    def test_apps_then_seeds_then_a_final_yes(self):
        result, said = self.choose("1", "yes", "1", "yes", "yes")
        self.assertEqual(result, {"apps": ["avni"], "seeds": ["map-filter-menu"]})
        self.assertIn("NEW", said)
        self.assertIn("makemigrations avni, then migrate avni", said)

    def test_anything_but_yes_at_the_end_stops_the_deploy(self):
        with self.assertRaises(menu.Cancelled):
            self.choose("yes", "yes", "no")

    def test_a_suggested_app_or_new_seed_left_out_is_pointed_out_before_the_final_yes(self):
        said = self.choose("yes", "yes", "yes")[1]
        self.assertIn("not picked: avni", said)
        self.assertIn("not picked: map-filter-menu", said)


class RunSeedsTests(SimpleTestCase):
    SEEDS = ChooseTests.SEEDS

    def run_ids(self, ids, results):
        calls = []

        def fake_call(command, **kwargs):
            calls.append(command)
            return results.pop(0)

        out = io.StringIO()
        with mock.patch.object(run_seeds.subprocess, "call", side_effect=fake_call):
            status = run_seeds.run(ids, self.SEEDS, say=out.write)
        return status, calls, out.getvalue()

    def test_seeds_run_in_the_order_given_through_manage_py(self):
        status, calls, said = self.run_ids(["notification-config", "map-filter-menu"], [0, 0])
        self.assertEqual(status, 0)
        self.assertEqual([call[2:] for call in calls], [["seed_notification_config"], ["seed_map_filters", "--menu-only"]])
        self.assertTrue(all(call[1] == "manage.py" for call in calls))
        self.assertIn("done", said)

    def test_a_failing_seed_is_reported_and_the_rest_still_run(self):
        status, calls, said = self.run_ids(["map-filter-menu", "notification-config"], [1, 0])
        self.assertEqual(status, 1)
        self.assertEqual(len(calls), 2)
        self.assertIn("FAILED", said)

    def test_an_unknown_id_runs_nothing_for_it(self):
        status, calls, said = self.run_ids(["rm-rf", "map-filter-menu"], [0])
        self.assertEqual(status, 1)
        self.assertEqual(len(calls), 1)
        self.assertIn("rm-rf", said)
