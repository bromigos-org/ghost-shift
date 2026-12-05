-- The Schedules screen (docs/sessions.md, "The Schedules screen"): what a
-- run's record adds beyond its result (what started it, the model that wrote
-- it, how long it took, the step that failed), and the hours in which each
-- company's tick was heard, so an expected run that never happened can say
-- "the system was off" rather than guess.
--
-- Same rules as 001: tenant_id on every row, the same row-level policy,
-- sessions_app may not delete.

ALTER TABLE schedule_run ADD COLUMN detail jsonb;

-- One row per company and hour in which its tick sent the job catalog
-- (every tick does, every ten minutes, whether anything changed or not).
CREATE TABLE tick_heard (
    tenant_id text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    hour      timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, hour)
);

ALTER TABLE tick_heard ENABLE ROW LEVEL SECURITY;
CREATE POLICY tick_heard_own ON tick_heard TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON tick_heard FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON tick_heard TO sessions_app;
