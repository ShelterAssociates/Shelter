"""Old write-offs are frozen: a toilet row with status "7" and no `written_off_uuid` is never changed or deleted.

A write-off that comes from AVNI carries the uuid of its entry and can be changed and undone. Every write-off from
before that has none. Two layers keep those as they are:

- each writer leaves them out (`.exclude(frozen_q())`, `is_frozen(row)`) and tells the person or the run summary;
- a trigger on the table refuses what a writer forgets (`install_lock`), put on after every `migrate` (mastersheet/apps.py)
  and by hand with `manage.py writeoff_lock`. An UPDATE changes nothing and warns, so a sync or a transaction goes on;
  a DELETE fails.

The SQL runs on PostgreSQL 9.3 (production). The trigger's WHEN is always true: it only ties the trigger to the column, so
that dropping the column (a deploy of older code) drops the lock too and toilet rows can still be saved. INSERT is free, so
a database copy can be restored.
"""

from django.db import transaction
from django.db.models import Q

WRITTEN_OFF = "7"
TABLE = "mastersheet_toiletconstruction"
COLUMN = "written_off_uuid"
LOCK = "mastersheet_writeoff_lock"      # the trigger and its function

FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION {lock}() RETURNS trigger LANGUAGE plpgsql AS $lock$
DECLARE
    was_frozen boolean := COALESCE(OLD.status, '') = '{status}' AND COALESCE(OLD.{column}, '') = '';
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF was_frozen THEN
            RAISE EXCEPTION 'Toilet record % is an old write-off and cannot be deleted', OLD.id
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN OLD;
    END IF;
    IF NEW IS NOT DISTINCT FROM OLD THEN
        RETURN NEW;
    END IF;
    IF was_frozen THEN
        RAISE WARNING 'Toilet record % is an old write-off: left as it is', OLD.id;
        RETURN OLD;
    END IF;
    IF COALESCE(NEW.status, '') = '{status}' AND COALESCE(NEW.{column}, '') = '' THEN
        RAISE WARNING 'Toilet record % cannot become a write-off without its AVNI entry: left as it is', OLD.id;
        RETURN OLD;
    END IF;
    RETURN NEW;
END
$lock$
""".format(lock=LOCK, status=WRITTEN_OFF, column=COLUMN)


class FrozenWriteOff(Exception):
    """The action would change or remove old write-offs. The message is for the person who started it."""


def is_frozen(row):
    return str(row.status) == WRITTEN_OFF and not row.written_off_uuid


def frozen_q():
    return Q(status=WRITTEN_OFF) & (Q(written_off_uuid__isnull=True) | Q(written_off_uuid=""))


def frozen_in(slum_ids):
    """How many old write-offs these slums hold."""
    from mastersheet.models import ToiletConstruction

    return ToiletConstruction.objects.filter(frozen_q(), slum_id__in=slum_ids).count()


def stop_if_written_off(slum_id, action):
    """Raise FrozenWriteOff when the slum holds old write-offs; `action` completes "... cannot be <action>"."""
    count = frozen_in([slum_id])
    if count:
        raise FrozenWriteOff("Slum {} holds {} old written-off house(s). They are never changed or removed, so the slum "
                             "cannot be {}. Nothing was changed.".format(slum_id, count, action))


class KeepsWriteOffsAdmin(object):
    """Admin mixin: a delete that would take old write-offs along is refused with their number."""

    slum_path = None        # the way from a toilet row to this admin's model

    def get_deleted_objects(self, objs, request):
        from mastersheet.models import ToiletConstruction

        to_delete, model_count, perms_needed, protected = super().get_deleted_objects(objs, request)
        count = ToiletConstruction.objects.filter(frozen_q(), **{self.slum_path + "__in": [obj.pk for obj in objs]}).count()
        if count:       # anything in `protected` stops the delete; the page would show missing permissions instead of it
            perms_needed = set()
            protected = list(protected) + ["{} old written-off house(s): never changed or deleted".format(count)]
        return to_delete, model_count, perms_needed, protected


# -- the database lock -----------------------------------------------------------------

def has_column(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid WHERE c.relname = %s "
                       "AND pg_table_is_visible(c.oid) AND a.attname = %s AND NOT a.attisdropped", [TABLE, COLUMN])
        return cursor.fetchone() is not None


def lock_installed(connection):
    """Whether the trigger is there and switched on."""
    if connection.vendor != "postgresql":
        return False
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid WHERE c.relname = %s "
                       "AND pg_table_is_visible(c.oid) AND t.tgname = %s AND t.tgenabled IN ('O', 'A') AND t.tgqual IS NOT NULL", [TABLE, LOCK])
        return cursor.fetchone() is not None


def install_lock(connection):
    """Put the lock on, or bring it up to date. Returns False, doing nothing, before the column exists or on another database."""
    if connection.vendor != "postgresql" or not has_column(connection):
        return False
    with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
        cursor.execute(FUNCTION_SQL)
        if not lock_installed(connection):      # missing, or switched off by hand
            cursor.execute("DROP TRIGGER IF EXISTS {} ON {}".format(LOCK, TABLE))
            cursor.execute("CREATE TRIGGER {0} BEFORE UPDATE OR DELETE ON {1} FOR EACH ROW "
                           "WHEN (OLD.{2} IS NULL OR OLD.{2} IS NOT NULL) EXECUTE PROCEDURE {0}()".format(LOCK, TABLE, COLUMN))
    return True


def remove_lock(connection):
    if connection.vendor != "postgresql":
        return
    with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
        cursor.execute("DROP TRIGGER IF EXISTS {} ON {}".format(LOCK, TABLE))
        cursor.execute("DROP FUNCTION IF EXISTS {}()".format(LOCK))


def lock_after_migrate(sender, using, **kwargs):
    from django.db import connections

    install_lock(connections[using])
