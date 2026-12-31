-- Created and last updated dates on seven reports tables, for databases where `manage.py migrate` cannot run for reports.
-- PostgreSQL 9.3-safe. Safe to run more than once. Rows that are there already keep empty dates ("Not recorded"),
-- and the code that is live before the deploy keeps working after it, so run it BEFORE deploying the code.
--
--   psql -v ON_ERROR_STOP=1 -h localhost -U shelter -d <database> -f DBScripts/reports_dates.sql

BEGIN;

-- If something holds one of the tables, this stops after five seconds with nothing changed. Then run it again.
SET LOCAL lock_timeout = '5s';

DO $$
DECLARE
    dated text;
    moment text;
BEGIN
    FOREACH dated IN ARRAY ARRAY[
        'reports_deliverable', 'reports_workprogressparameter', 'reports_beneficiaryindicator',
        'reports_sponsorprojectdeliverable', 'reports_sponsorprojectmonthlyworkprogress',
        'reports_sponsorprojectmonthlybeneficiaryvalue', 'reports_sponsorprojectmonthlydeliverableachievement'
    ] LOOP
        FOREACH moment IN ARRAY ARRAY['created_on', 'updated_on'] LOOP
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                           WHERE table_schema = current_schema() AND table_name = dated AND column_name = moment) THEN
                EXECUTE format('ALTER TABLE %I ADD COLUMN %I timestamp with time zone NULL', dated, moment);
            END IF;
        END LOOP;
    END LOOP;
END
$$;

COMMIT;
