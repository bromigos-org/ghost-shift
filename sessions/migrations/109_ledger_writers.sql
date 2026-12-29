-- The store as the ledgers' record (agents docs/sessions.md, "The store as the ledgers' record").
--
-- Until now only the tick wrote ledger lines here itself (direct lines, `st-`), and only as a shadow of its comments;
-- every other line was a copy of a comment the session store's run brought. The machine ledgers' other writers (a
-- work, review or schedule run's writer jobs, the desk's) write their lines here first, through the account broker's
-- write route, which takes only a job in the `agents-write` environment and stamps its workflow and run.
--
-- `ledger_line.writer_workflow` also takes those workflows. Rewrites the check of migration 066 (which took the tick
-- and the session store's run): a later migration that rewrites it keeps every value here.
--
-- `ledger_source`: where each stretch of a ledger's lines is written (agents scripts/agentlib/ledgersource.py): one
-- row per interval the tick opened, `github` (comments, copied here), `dual` (here first, then a comment that names its
-- line) or `store` (here alone), from when it was opened until the next row of the same ledger. Append-only: the store's
-- role may read and insert, never change or delete, so the intervals a line was read by are never rewritten. A ledger
-- with no row is all `github`. Only a machine ledger may leave `github`: the store refuses any other (the engine's
-- list, `MACHINE_LEDGERS` in sessions.py, held equal to the engine's by its tests).

ALTER TABLE ledger_line DROP CONSTRAINT ledger_line_writer_workflow_check;
ALTER TABLE ledger_line ADD CONSTRAINT ledger_line_writer_workflow_check
    CHECK (writer_workflow IN ('tick.yml', 'sessions-tick.yml', 'work.yml', 'review.yml', 'schedule.yml', 'desk.yml', 'desk-finish.yml'));

CREATE TABLE ledger_source (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    ledger      text NOT NULL CHECK (ledger ~ '^[a-z][a-z0-9_]{0,39}$'),
    seq         bigint GENERATED ALWAYS AS IDENTITY,
    source      text NOT NULL CHECK (source IN ('github', 'dual', 'store')),
    from_at     timestamptz NOT NULL,
    writer_run  bigint NOT NULL CHECK (writer_run BETWEEN 1 AND 999999999999999999),
    PRIMARY KEY (tenant_id, ledger, seq)
);
CREATE UNIQUE INDEX ledger_source_from ON ledger_source (tenant_id, ledger, from_at);

ALTER TABLE ledger_source ENABLE ROW LEVEL SECURITY;
CREATE POLICY ledger_source_own ON ledger_source TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON ledger_source FROM PUBLIC;
GRANT SELECT, INSERT ON ledger_source TO sessions_app;
