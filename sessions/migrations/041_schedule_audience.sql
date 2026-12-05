-- A scheduled job's output for owners only (docs/schedules.md, "Owners
-- only"; the related change). Two parts, both additive; same rules as 001. Rewrites
-- no shared list.
--
-- 1. Who may see a session: `members` (every session until now, and the
--    default) or `owners`. An owners-only job's standing session
--    (`schedule:<id>`) is `owners`: the store sets it from the job's record
--    the tick sends, and every read of a session (the list, one session, its
--    events and stream, the change streams, the Command Center, the
--    calendar, the crew, the Schedules screen) leaves it out for anyone who
--    is not an owner of the company, as it does a page for owners.
--
-- 2. An owners-only job's digest. Its issue in the control repository holds
--    a stub with no numbers ("owners only: open it in the app"); its text is
--    here, one row per run, written by the account broker's relay from the
--    run's own job and read by the company's owners alone.

ALTER TABLE session ADD COLUMN audience text NOT NULL DEFAULT 'members' CHECK (audience IN ('members', 'owners'));

CREATE TABLE schedule_digest (
    tenant_id    text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    schedule_id  text NOT NULL,
    run_id       bigint NOT NULL CHECK (run_id >= 1),
    run_attempt  int NOT NULL CHECK (run_attempt BETWEEN 1 AND 100),
    title        text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
    body         text NOT NULL CHECK (length(body) BETWEEN 1 AND 65536),
    digest_url   text CHECK (length(digest_url) <= 600),
    written_at   timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, schedule_id, run_id, run_attempt),
    FOREIGN KEY (tenant_id, schedule_id) REFERENCES schedule (tenant_id, id)
);
CREATE INDEX schedule_digest_newest ON schedule_digest (tenant_id, schedule_id, written_at DESC);

ALTER TABLE schedule_digest ENABLE ROW LEVEL SECURITY;
CREATE POLICY schedule_digest_own ON schedule_digest TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON schedule_digest FROM PUBLIC;
GRANT SELECT, INSERT ON schedule_digest TO sessions_app;
