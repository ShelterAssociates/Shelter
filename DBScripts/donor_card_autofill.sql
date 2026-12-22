-- Donor card: history, cards attached to sponsors, figures from the records (three new tables), and which figure can
-- fill each line (a new `rule` column on three lists). For databases where `manage.py migrate` cannot run.
-- PostgreSQL 9.3-safe. Safe to run more than once. Nothing that exists is changed or removed, and the code that is
-- live before the deploy keeps working after it, so run it BEFORE deploying the code.
--
--   psql -v ON_ERROR_STOP=1 -h localhost -U shelter -d <database> -f DBScripts/donor_card_autofill.sql

BEGIN;

-- The new tables point at the users table, which has to be locked for a moment. If something holds it, this stops after
-- five seconds with nothing changed, instead of making every request of the site wait. Then run it again.
SET LOCAL lock_timeout = '5s';

DO $$
DECLARE
    list text;
BEGIN
    FOREACH list IN ARRAY ARRAY['reports_deliverable', 'reports_workprogressparameter', 'reports_beneficiaryindicator'] LOOP
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                       WHERE table_schema = current_schema() AND table_name = list AND column_name = 'rule') THEN
            EXECUTE format('ALTER TABLE %I ADD COLUMN rule varchar(20) NOT NULL DEFAULT ''''', list);
        END IF;
    END LOOP;
END
$$;

-- The history keeps plain ids of the project, month and user, without foreign keys: its lines outlive those rows.
CREATE TABLE IF NOT EXISTS reports_donorcardevent (
    id bigserial PRIMARY KEY,
    project_report_id bigint,
    monthly_report_id bigint,
    version integer CHECK (version >= 0),
    kind varchar(10) NOT NULL,
    source varchar(10) NOT NULL,
    field varchar(60) NOT NULL,
    label varchar(500) NOT NULL,
    before text NOT NULL,
    after text NOT NULL,
    reason varchar(255) NOT NULL,
    user_id integer,
    who varchar(150) NOT NULL,
    at timestamp with time zone NOT NULL
);

CREATE TABLE IF NOT EXISTS reports_sponsorcard (
    id bigserial PRIMARY KEY,
    attached_at timestamp with time zone NOT NULL,
    attached_by_id integer NOT NULL
        REFERENCES auth_user (id) DEFERRABLE INITIALLY DEFERRED,
    monthly_report_id bigint NOT NULL UNIQUE
        REFERENCES reports_sponsorprojectmonthlyreportdetails (id) DEFERRABLE INITIALLY DEFERRED,
    sponsor_id integer NOT NULL
        REFERENCES sponsor_sponsor (id) DEFERRABLE INITIALLY DEFERRED,
    version_id bigint NOT NULL
        REFERENCES reports_sponsorprojectmonthlyreportversion (id) DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE IF NOT EXISTS reports_monthlyfigure (
    id bigserial PRIMARY KEY,
    line varchar(40) NOT NULL,
    rule varchar(20) NOT NULL,
    records text NOT NULL,
    read_at timestamp with time zone NOT NULL,
    is_checked boolean NOT NULL,
    checked_at timestamp with time zone,
    checked_values text NOT NULL,
    reason varchar(255) NOT NULL,
    checked_by_id integer
        REFERENCES auth_user (id) DEFERRABLE INITIALLY DEFERRED,
    monthly_report_id bigint NOT NULL
        REFERENCES reports_sponsorprojectmonthlyreportdetails (id) DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT reports_figure_month_line UNIQUE (monthly_report_id, line)
);

DO $$
DECLARE
    wanted text[];
BEGIN
    FOREACH wanted SLICE 1 IN ARRAY ARRAY[
        ['reports_event_month_kind', 'reports_donorcardevent', 'monthly_report_id, kind'],
        ['reports_event_project', 'reports_donorcardevent', 'project_report_id'],
        ['reports_sponsorcard_sponsor', 'reports_sponsorcard', 'sponsor_id'],
        ['reports_sponsorcard_version', 'reports_sponsorcard', 'version_id'],
        ['reports_sponsorcard_attached_by', 'reports_sponsorcard', 'attached_by_id'],
        ['reports_figure_checked_by', 'reports_monthlyfigure', 'checked_by_id']
    ] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_indexes WHERE schemaname = current_schema() AND indexname = wanted[1]) THEN
            EXECUTE format('CREATE INDEX %I ON %I (%s)', wanted[1], wanted[2], wanted[3]);
        END IF;
    END LOOP;
END
$$;

COMMIT;
