-- The control repository's completed workflow runs, kept once per attempt (agents
-- docs/sessions.md, "Runs kept once"): what the run check reads of a run (its
-- workflow file, branch, trigger, times, name and conclusion) and, for the
-- work and review runs, what the doctor reads of their jobs (names, labels,
-- runner, times, conclusions). A completed attempt never changes, so neither
-- is ever rewritten: the store's role reads and inserts only. A re-run (the
-- same run id, a new run_attempt, a new conclusion and updated_at) is a new
-- row, and a read takes each run's newest attempt. Written by the
-- session store's run through the broker's relay, from GitHub's run list (100
-- a call, each run once); read by the tick's fetch step and a run's `ledgers`
-- job, so that no reader asks GitHub about a run the store holds.

CREATE TABLE run_record (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    repo        text NOT NULL CHECK (repo ~ '^[A-Za-z0-9._-]{1,100}$'),
    run_id      bigint NOT NULL CHECK (run_id > 0),
    run_attempt integer NOT NULL CHECK (run_attempt >= 1),
    updated_at  timestamptz NOT NULL,
    seq         bigint GENERATED ALWAYS AS IDENTITY,
    record      jsonb NOT NULL,
    created_at  timestamptz NOT NULL,
    kept_at     timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, repo, run_id, run_attempt, updated_at)
);
CREATE INDEX run_record_created ON run_record (tenant_id, repo, created_at);
CREATE INDEX run_record_run ON run_record (tenant_id, repo, run_id, run_attempt DESC, updated_at DESC);

CREATE TABLE run_jobs (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    repo        text NOT NULL CHECK (repo ~ '^[A-Za-z0-9._-]{1,100}$'),
    run_id      bigint NOT NULL CHECK (run_id > 0),
    run_attempt integer NOT NULL CHECK (run_attempt >= 1),
    jobs        jsonb NOT NULL,
    kept_at     timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, repo, run_id, run_attempt)
);

ALTER TABLE run_record ENABLE ROW LEVEL SECURITY;
CREATE POLICY run_record_own ON run_record TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON run_record FROM PUBLIC;
GRANT SELECT, INSERT ON run_record TO sessions_app;

ALTER TABLE run_jobs ENABLE ROW LEVEL SECURITY;
CREATE POLICY run_jobs_own ON run_jobs TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON run_jobs FROM PUBLIC;
GRANT SELECT, INSERT ON run_jobs TO sessions_app;
