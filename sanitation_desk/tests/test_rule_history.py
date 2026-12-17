"""The form rules are kept by date, and the desk says when a rule it copied has changed in AVNI."""

from datetime import datetime, timezone

from django.test import TestCase

from avni.models import AvniForm
from sanitation_desk.models import FormRuleSnapshot
from sanitation_desk.services import rule_history

DAY1 = datetime(2026, 12, 17, 1, 0, tzinfo=timezone.utc)
DAY2 = datetime(2026, 12, 18, 1, 0, tzinfo=timezone.utc)


def definition(date_rule="RULE A", save_rule="SAVE A", page_rule=""):
    return {
        "validationRule": save_rule, "decisionRule": "",
        "formElementGroups": [{
            "uuid": "g1", "name": "Delivery details", "rule": page_rule,
            "formElements": [
                {"uuid": "e1", "name": "Delivery date", "rule": date_rule, "concept": {"name": "Delivery date"}},
                {"uuid": "e2", "name": "Comments", "rule": None, "concept": {"name": "Comments"}},
                {"uuid": "e3", "name": "Old question", "rule": "GONE", "voided": True, "concept": {"name": "Old"}},
            ],
        }],
    }


class SnapshotTests(TestCase):
    def setUp(self):
        self.form = AvniForm.objects.create(uuid="form-1", name="Register", form_type="IndividualProfile",
                                            definition=definition())

    def test_every_rule_of_a_form_is_stored_once(self):
        self.assertEqual(rule_history.snapshot(DAY1), {"new": 2, "seen": 0})
        places = set(FormRuleSnapshot.objects.values_list("place", flat=True))
        self.assertEqual(places, {"form:validationRule", "question:e1"})

    def test_an_unchanged_rule_adds_no_row_and_moves_last_seen(self):
        rule_history.snapshot(DAY1)
        self.assertEqual(rule_history.snapshot(DAY2), {"new": 0, "seen": 2})
        row = FormRuleSnapshot.objects.get(place="question:e1")
        self.assertEqual((row.first_seen, row.last_seen), (DAY1, DAY2))

    def test_a_changed_rule_gets_a_new_row_and_the_old_one_keeps_its_dates(self):
        rule_history.snapshot(DAY1)
        self.form.definition = definition(date_rule="RULE B")
        self.form.save()
        self.assertEqual(rule_history.snapshot(DAY2), {"new": 1, "seen": 1})
        old, new = FormRuleSnapshot.objects.filter(place="question:e1").order_by("first_seen")
        self.assertEqual((old.rule_text, old.last_seen), ("RULE A", DAY1))
        self.assertEqual((new.rule_text, new.first_seen, new.label), ("RULE B", DAY2, "Delivery date"))

    def test_current_gives_the_rule_in_force_for_each_place(self):
        rule_history.snapshot(DAY1)
        self.form.definition = definition(date_rule="RULE B")
        self.form.save()
        rule_history.snapshot(DAY2)
        self.assertEqual({row.place: row.rule_text for row in rule_history.current("form-1")},
                         {"form:validationRule": "SAVE A", "question:e1": "RULE B"})

    def test_inactive_forms_and_forms_without_a_definition_are_skipped(self):
        AvniForm.objects.create(uuid="form-2", name="Empty", form_type="Encounter")
        AvniForm.objects.create(uuid="form-3", name="Old", form_type="Encounter", is_active=False, definition=definition())
        self.assertEqual(rule_history.snapshot(DAY1)["new"], 2)


class NoticeTests(TestCase):
    def setUp(self):
        self.form = AvniForm.objects.create(uuid="form-1", name="Register", form_type="IndividualProfile",
                                            definition=definition())
        self.ported = {"form-1": {"question:e1": rule_history.fingerprint("RULE A")}}

    def test_no_notice_while_the_copied_rule_is_unchanged(self):
        rule_history.snapshot(DAY1)
        self.assertEqual(rule_history.notice("form-1", self.ported), "")

    def test_no_notice_before_the_first_snapshot(self):
        self.assertEqual(rule_history.notice("form-1", self.ported), "")

    def test_a_changed_rule_is_named_with_the_day_it_was_first_seen(self):
        rule_history.snapshot(DAY1)
        self.form.definition = definition(date_rule="RULE B")
        self.form.save()
        rule_history.snapshot(DAY2)
        notice = rule_history.notice("form-1", self.ported)
        self.assertIn("Delivery date", notice)
        self.assertIn("18-12-2026", notice)
        self.assertIn("may be out of date", notice)
