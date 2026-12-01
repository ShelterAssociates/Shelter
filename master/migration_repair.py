"""Bring django_migrations in line with a database whose tables were built under other migration names.

A copy of the database can carry tables and columns that its django_migrations table does not record (they came in
under other migration names, or from a restored dump), and `migrate` then refuses to run ("applied before its
dependency") or fails creating what already exists. `check` walks every unrecorded migration in plan order and looks
at each operation in the database itself:

- present: its change is already there (table, column, index, column type/length/null, removed column gone)
- missing: not there; `repair(apply=True)` runs just that operation through the schema editor, the same SQL
  `migrate` would run
- unchecked: data steps (RunPython, RunSQL) and constraints the database cannot be asked about; their migration is
  recorded only with `trust_unchecked=True`

A migration is recorded as applied once all its operations are present (or run). Column types are compared without
int/bigint differences, so an `id` widened to BigAutoField by a migration stays integer instead of rewriting every
foreign key on a large table.
"""

import re

from django.db import connection, transaction
from django.db.migrations import operations as ops
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.db.migrations.state import ProjectState

PRESENT, MISSING, UNCHECKED = "present", "missing", "unchecked"
NO_DATABASE_EFFECT = (
    ops.AlterModelOptions, ops.AlterModelManagers,
)
NOT_CHECKABLE = (
    ops.RunPython, ops.RunSQL, ops.AlterUniqueTogether, ops.AlterIndexTogether, ops.AlterOrderWithRespectTo,
)
INTEGER_TYPES = {"integer", "bigint", "smallint"}


class Database(object):
    """What the database has, read once."""

    def __init__(self):
        with connection.cursor() as cursor:
            self.tables = set(connection.introspection.table_names(cursor))
            cursor.execute(
                "SELECT table_name, column_name, data_type, character_maximum_length, is_nullable "
                "FROM information_schema.columns WHERE table_schema = current_schema()"
            )
            self.columns = {(r[0], r[1]): (r[2], r[3], r[4] == "YES") for r in cursor.fetchall()}
            cursor.execute("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
            self.indexes = {r[0] for r in cursor.fetchall()}

    def refresh(self):
        self.__init__()


def column_matches(db, table, field):
    """The column exists with the field's type, length and null setting (int/bigint treated as one)."""
    found = db.columns.get((table, field.column))
    if found is None:
        return False
    data_type, length, nullable = found
    wanted = (field.db_type(connection) or "").lower()
    base = re.sub(r"\(.*", "", wanted).strip()
    if base.startswith("varchar"):
        size = re.search(r"\((\d+)\)", wanted)
        if data_type != "character varying" or (size and length != int(size.group(1))):
            return False
    elif base in ("serial", "bigserial", "smallserial", "integer", "bigint", "smallint"):
        if data_type not in INTEGER_TYPES:
            return False
    elif base == "text" and data_type != "text":
        return False
    return field.primary_key or nullable == bool(field.null)


def model(state, app_label, name):
    return state.apps.get_model(app_label, name)


def operation_status(op, app_label, before, after, db):
    """(status, detail) of one migration operation against the database."""
    if isinstance(op, NO_DATABASE_EFFECT):
        return PRESENT, "no database change"
    if isinstance(op, ops.SeparateDatabaseAndState):
        statuses = [operation_status(inner, app_label, before, after, db) for inner in op.database_operations]
        worst = MISSING if any(s == MISSING for s, _ in statuses) else UNCHECKED if any(s == UNCHECKED for s, _ in statuses) else PRESENT
        return worst, "; ".join(d for _, d in statuses)
    if isinstance(op, NOT_CHECKABLE):
        return UNCHECKED, type(op).__name__
    if isinstance(op, ops.CreateModel):
        m = model(after, app_label, op.name)
        table = m._meta.db_table
        if table not in db.tables:
            return MISSING, "table {} not there".format(table)
        absent = [f.column for f in m._meta.local_concrete_fields if (table, f.column) not in db.columns]
        return (MISSING, "table {} lacks {}".format(table, ", ".join(absent))) if absent else (PRESENT, "table {}".format(table))
    if isinstance(op, ops.DeleteModel):
        table = model(before, app_label, op.name)._meta.db_table
        return (PRESENT, "table {} gone".format(table)) if table not in db.tables else (MISSING, "table {} still there".format(table))
    if isinstance(op, (ops.AddField, ops.AlterField, ops.RemoveField, ops.RenameField)):
        state = before if isinstance(op, ops.RemoveField) else after
        m = model(state, app_label, op.model_name)
        table = m._meta.db_table
        name = op.new_name if isinstance(op, ops.RenameField) else op.name
        field = m._meta.get_field(name)
        if field.many_to_many:
            through = field.remote_field.through._meta.db_table
            if isinstance(op, ops.RemoveField):
                return (PRESENT, "{} gone".format(through)) if through not in db.tables else (MISSING, "{} still there".format(through))
            return (PRESENT, through) if through in db.tables else (MISSING, "{} not there".format(through))
        if isinstance(op, ops.RemoveField):
            there = (table, field.column) in db.columns
            return (MISSING, "{}.{} still there".format(table, field.column)) if there else (PRESENT, "{}.{} gone".format(table, field.column))
        if isinstance(op, ops.AlterField):
            if column_matches(db, table, field):
                return PRESENT, "{}.{}".format(table, field.column)
            return MISSING, "{}.{} differs ({})".format(table, field.column, db.columns.get((table, field.column)))
        return (PRESENT, "{}.{}".format(table, field.column)) if (table, field.column) in db.columns else (MISSING, "{}.{} not there".format(table, field.column))
    if isinstance(op, (ops.RenameModel, ops.AlterModelTable)):
        name = op.new_name if isinstance(op, ops.RenameModel) else op.name
        table = model(after, app_label, name)._meta.db_table
        return (PRESENT, "table {}".format(table)) if table in db.tables else (MISSING, "table {} not there".format(table))
    if isinstance(op, ops.AddIndex):
        return (PRESENT, op.index.name) if op.index.name in db.indexes else (MISSING, "index {} not there".format(op.index.name))
    if isinstance(op, ops.RemoveIndex):
        return (PRESENT, "{} gone".format(op.name)) if op.name not in db.indexes else (MISSING, "index {} still there".format(op.name))
    return UNCHECKED, type(op).__name__


def plan():
    """Every migration in apply order, with whether it is recorded."""
    executor = MigrationExecutor(connection)
    targets = executor.loader.graph.leaf_nodes()
    applied = executor.loader.applied_migrations
    full = executor.migration_plan(targets, clean_start=True)
    return executor, [(migration, (migration.app_label, migration.name) in applied) for migration, backwards in full]


def repair(apply=False, trust_unchecked=False, apps=None, out=print):
    """Record what is already in the database and, with `apply`, run the missing operations. Returns the report."""
    executor, steps = plan()
    db = Database()
    recorder = MigrationRecorder(connection)
    state = ProjectState(real_apps=list(executor.loader.unmigrated_apps))
    summary = {"recorded": [], "ran": [], "waiting": []}
    done = set(executor.loader.applied_migrations)
    for migration, recorded in steps:
        key = "{}.{}".format(migration.app_label, migration.name)
        parents = {p.key for p in executor.loader.graph.node_map[(migration.app_label, migration.name)].parents}
        if recorded:
            state = migration.mutate_state(state, preserve=False)
            continue
        if apps and migration.app_label not in apps:
            for op in migration.operations:
                after = state.clone()
                op.state_forwards(migration.app_label, after)
                state = after
            summary["waiting"].append(key + " (other app)")
            continue
        rows, plan_ops = [], []
        for op in migration.operations:
            after = state.clone()
            op.state_forwards(migration.app_label, after)
            status, detail = operation_status(op, migration.app_label, state, after, db)
            rows.append((op, status, detail))
            plan_ops.append((op, status, state, after))
            state = after
        missing = [r for r in rows if r[1] == MISSING]
        unchecked = [r for r in rows if r[1] == UNCHECKED]
        out("{} — {}".format(key, "in the database" if not missing and not unchecked else
                             "{} missing, {} unchecked".format(len(missing), len(unchecked))))
        for op, status, detail in rows:
            if status != PRESENT:
                out("    {:9} {}: {}".format(status, type(op).__name__, detail))
        blocked = sorted("{}.{}".format(*p) for p in parents - done)
        if blocked:
            out("    waits for " + ", ".join(blocked))
            summary["waiting"].append(key + " (waits for an earlier migration)")
            continue
        if unchecked and not trust_unchecked:
            summary["waiting"].append(key + " (unchecked steps)")
            if apply:
                out("    not recorded: check the steps above by hand, then run again with --trust-unchecked")
            continue
        if not apply:
            summary["ran" if missing else "recorded"].append(key)
            done.add((migration.app_label, migration.name))
            continue
        with transaction.atomic():
            if missing:
                with connection.schema_editor(atomic=False) as editor:
                    for op, status, before, after in plan_ops:
                        if status == MISSING:
                            op.database_forwards(migration.app_label, editor, before, after)
                db.refresh()
            recorder.record_applied(migration.app_label, migration.name)
        summary["ran" if missing else "recorded"].append(key)
        done.add((migration.app_label, migration.name))
    return summary
