-- Donor report card editor: what reports migration 0011_donor_card does, for databases where
-- `manage.py migrate` cannot run. PostgreSQL 9.3-safe. Safe to run more than once.
--
--   psql -h localhost -U shelter -d <database> -f DBScripts/donor_report_card.sql

BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = 'reports_sponsorprojectreportdetails' AND column_name = 'card_settings') THEN
        ALTER TABLE reports_sponsorprojectreportdetails ADD COLUMN card_settings text NOT NULL DEFAULT '{}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = 'reports_sponsorprojectmonthlyreportdetails' AND column_name = 'card_settings') THEN
        ALTER TABLE reports_sponsorprojectmonthlyreportdetails ADD COLUMN card_settings text NOT NULL DEFAULT '{}';
    END IF;
END
$$;

CREATE TABLE IF NOT EXISTS reports_sponsorprojectmonthlyreportversion (
    id bigserial PRIMARY KEY,
    number integer NOT NULL CHECK (number >= 0),
    snapshot text NOT NULL,
    note varchar(255) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    created_by_id integer NOT NULL
        REFERENCES auth_user (id) DEFERRABLE INITIALLY DEFERRED,
    monthly_report_id bigint NOT NULL
        REFERENCES reports_sponsorprojectmonthlyreportdetails (id) DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT reports_month_version_number UNIQUE (monthly_report_id, number)
);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'reports_month_version_created_by') THEN
        CREATE INDEX reports_month_version_created_by ON reports_sponsorprojectmonthlyreportversion (created_by_id);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'reports_month_version_monthly_report') THEN
        CREATE INDEX reports_month_version_monthly_report ON reports_sponsorprojectmonthlyreportversion (monthly_report_id);
    END IF;
END
$$;

-- Record the migrations as applied (0010 only changes id columns that are already bigint).
INSERT INTO django_migrations (app, name, applied)
SELECT 'reports', '0010_auto_20260911_1548', now()
WHERE NOT EXISTS (SELECT 1 FROM django_migrations WHERE app = 'reports' AND name = '0010_auto_20260911_1548');

INSERT INTO django_migrations (app, name, applied)
SELECT 'reports', '0011_donor_card', now()
WHERE NOT EXISTS (SELECT 1 FROM django_migrations WHERE app = 'reports' AND name = '0011_donor_card');

COMMIT;
