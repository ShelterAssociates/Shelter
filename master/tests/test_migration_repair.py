from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.test import TestCase, override_settings

from master.migration_repair import repair

REAL_MIGRATIONS = {}


def recorded():
    return set(MigrationRecorder(connection).applied_migrations())


def record_all_except(skip):
    """Record every migration file as applied except `skip`, as a copy built under other names would look."""
    loader = MigrationLoader(connection, ignore_no_migrations=True)
    recorder = MigrationRecorder(connection)
    recorder.ensure_schema()
    recorder.migration_qs.all().delete()
    for key in loader.graph.nodes:
        if key not in skip:
            recorder.record_applied(*key)


def column(table, name):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT character_maximum_length FROM information_schema.columns WHERE table_name = %s AND column_name = %s",
            [table, name],
        )
        row = cursor.fetchone()
    return row


def nothing_left():
    loader = MigrationLoader(connection, ignore_no_migrations=True)
    loader.check_consistent_history(connection)
    return [key for key in loader.graph.nodes if key not in loader.applied_migrations]


@override_settings(MIGRATION_MODULES=REAL_MIGRATIONS)
class RepairMigrationsTests(TestCase):
    def quiet(self, **kwargs):
        return repair(out=lambda line: None, **kwargs)

    def test_records_what_is_there_and_fixes_out_of_order_history(self):
        # notification.0001 recorded before its dependency master.0025: what made `migrate` refuse locally.
        record_all_except({("master", "0025_auto_20260906_1436"), ("component", "0016_metadata_show_zoom_list")})
        with self.assertRaises(Exception):
            MigrationLoader(connection).check_consistent_history(connection)
        summary = self.quiet(apply=True)
        self.assertIn("component.0016_metadata_show_zoom_list", summary["recorded"])
        self.assertEqual(nothing_left(), [])

    def test_runs_only_the_missing_steps(self):
        record_all_except({("master", "0025_auto_20260906_1436"), ("component", "0016_metadata_show_zoom_list")})
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE master_city ALTER COLUMN border_color TYPE varchar(10)")
            cursor.execute("ALTER TABLE component_metadata DROP COLUMN show_zoom_list")
        summary = self.quiet(apply=True)
        self.assertEqual(sorted(summary["ran"]), ["component.0016_metadata_show_zoom_list", "master.0025_auto_20260906_1436"])
        self.assertEqual(column("master_city", "border_color"), (18,))
        self.assertIsNotNone(column("component_metadata", "show_zoom_list"))
        self.assertEqual(nothing_left(), [])

    def test_dry_run_changes_nothing(self):
        record_all_except({("component", "0016_metadata_show_zoom_list")})
        before = recorded()
        summary = self.quiet(apply=False)
        self.assertEqual(summary["recorded"], ["component.0016_metadata_show_zoom_list"])
        self.assertEqual(recorded(), before)

    def test_data_steps_wait_unless_trusted(self):
        data_step = ("survey", "0003_slum_versions_and_sync_settings")
        record_all_except({data_step})
        summary = self.quiet(apply=True)
        self.assertIn("survey.0003_slum_versions_and_sync_settings (unchecked steps)", summary["waiting"])
        self.assertNotIn(data_step, recorded())
        self.quiet(apply=True, trust_unchecked=True)
        self.assertIn(data_step, recorded())
