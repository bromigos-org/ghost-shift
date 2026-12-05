-- The job catalog (docs/sessions.md, "Schedules and the calendar"): each
-- company's scheduled jobs as the tick publishes them (`schedule.*` events
-- in the job's standing session, anchor `schedule:<id>`), and the runs the
-- catalog has seen, for the calendar, the crew and the Command Center.
--
-- A projection like the session snapshot: rebuilt from the events, and the
-- events from the control repository's files and ledgers. Metadata only:
-- never a job's prompt, never what a run read or wrote.
--
-- Same rules as 001: every table carries tenant_id and the same row-level
-- policy, and sessions_app may not delete.

CREATE TABLE schedule (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id            text NOT NULL CHECK (id ~ '^[a-z0-9][a-z0-9-]{0,62}$'),
    session_id    text NOT NULL,
    -- What the tick said of the job last (the event's payload, with the
    -- store's own `cron`): title, when, timezone, kind, ghost, tools,
    -- may_file, model tier, enabled, next and last run.
    definition    jsonb NOT NULL,
    digest        text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    enabled       boolean NOT NULL DEFAULT true,
    next_run      timestamptz,
    last_run      jsonb,
    registered_at timestamptz NOT NULL,
    updated_at    timestamptz NOT NULL,
    removed_at    timestamptz,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, session_id),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);

-- One row per run the catalog saw (a job's `last_run`, as each tick said
-- it): when it started and what became of it. `seq` is the event that last
-- changed it, so a person's read place in the job's session says whether
-- they have seen it.
CREATE TABLE schedule_run (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    schedule_id text NOT NULL,
    at          timestamptz NOT NULL,
    result      text NOT NULL CHECK (result IN ('running', 'filed', 'failed', 'missed', 'nothing')),
    words       text CHECK (length(words) <= 200),
    url         text CHECK (length(url) <= 600),
    digest_url  text CHECK (length(digest_url) <= 600),
    tickets     int CHECK (tickets BETWEEN 0 AND 50),
    seq         bigint NOT NULL CHECK (seq >= 1),
    updated_at  timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, schedule_id, at),
    FOREIGN KEY (tenant_id, schedule_id) REFERENCES schedule (tenant_id, id)
);
CREATE INDEX schedule_run_at ON schedule_run (tenant_id, at);

ALTER TABLE schedule ENABLE ROW LEVEL SECURITY;
ALTER TABLE schedule_run ENABLE ROW LEVEL SECURITY;
CREATE POLICY schedule_own ON schedule TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY schedule_run_own ON schedule_run TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON schedule, schedule_run FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON schedule, schedule_run TO sessions_app;
