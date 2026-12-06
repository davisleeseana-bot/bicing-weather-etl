-- 001: TimescaleDB extension, local time zone, and the table that records which migrations ran.
CREATE EXTENSION IF NOT EXISTS timescaledb;

-- Show timestamps in Barcelona local time to every client (dashboard, psql, DBeaver)
DO $$
BEGIN
    EXECUTE format('ALTER DATABASE %I SET timezone TO %L', current_database(), 'Europe/Madrid');
END $$;

-- One row per pipeline stage run, for lineage (which run loaded what)
CREATE TABLE IF NOT EXISTS etl_run_log (
    run_id            text        NOT NULL,
    stage             text        NOT NULL,
    pipeline_version  text        NOT NULL,
    table_name        text        NOT NULL,
    rows_loaded       bigint      NOT NULL,
    finished_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, stage, table_name)
);
