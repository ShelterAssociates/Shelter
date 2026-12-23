"""DBScripts/donor_card_autofill.sql gives a database what the models expect, and can be run again."""

import os

from django.conf import settings
from django.db import connection
from django.test import TestCase

from reports.models import (
    BeneficiaryIndicator, Deliverable, DonorCardEvent, MonthlyFigure, SponsorCard, WorkProgressParameter,
)
from reports.tests.support import make_month

NEW_TABLES = (DonorCardEvent, SponsorCard, MonthlyFigure)
LISTS = (Deliverable, WorkProgressParameter, BeneficiaryIndicator)
SCRIPT = os.path.join(settings.BASE_DIR, "DBScripts", "donor_card_autofill.sql")


def columns(table):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name, data_type, character_maximum_length, is_nullable FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = %s", [table])
        kinds = {"bigint": "integer"}  # ids are bigint on production and integer in a database made from the models
        return {(name, kinds.get(kind, kind), length, nullable) for name, kind, length, nullable in cursor.fetchall()}


class ScriptTests(TestCase):
    def run_script(self):
        # The test runs inside a transaction of its own, so the script's own BEGIN and COMMIT are left out.
        with open(SCRIPT) as handle:
            text = handle.read().replace("BEGIN;\n\n--", "--").replace("\nCOMMIT;\n", "\n")
        self.assertNotIn("COMMIT", text)
        with connection.cursor() as cursor:
            cursor.execute(text)

    def test_run_twice_it_makes_what_the_models_expect_and_keeps_the_rows(self):
        expected = {model: columns(model._meta.db_table) for model in NEW_TABLES + LISTS}
        month = make_month()
        with connection.cursor() as cursor:
            for model in NEW_TABLES:
                cursor.execute("DROP TABLE %s CASCADE" % model._meta.db_table)
            for model in LISTS:
                cursor.execute("ALTER TABLE %s DROP COLUMN rule" % model._meta.db_table)

        self.run_script()
        user = month.project_report.sponsor_project.created_by
        version = month.versions.create(number=1, snapshot={}, created_by=user)
        DonorCardEvent.objects.create(project_report=month.project_report, monthly_report=month, kind="number", user=user)
        SponsorCard.objects.create(monthly_report=month, version=version, attached_by=user,
                                   sponsor=month.project_report.sponsor_project.sponsor)
        MonthlyFigure.objects.create(monthly_report=month, line="work:1", rule="completed", records={"cells": {"a": 1}})
        self.run_script()

        for model, wanted in expected.items():
            self.assertEqual(columns(model._meta.db_table), wanted, model.__name__)
        self.assertEqual([model.objects.count() for model in NEW_TABLES], [1, 1, 1])
        self.assertEqual(MonthlyFigure.objects.get().records, {"cells": {"a": 1}})
        self.assertEqual(Deliverable.objects.get().rule, "")

    def test_the_script_uses_nothing_newer_than_postgresql_93(self):
        with open(SCRIPT) as handle:
            text = handle.read().upper()
        for newer in ("ON CONFLICT", "ADD COLUMN IF NOT EXISTS", "CREATE INDEX IF NOT EXISTS", "JSONB", "GENERATED"):
            self.assertNotIn(newer, text)
