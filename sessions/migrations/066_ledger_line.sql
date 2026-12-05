-- The engine's ledgers in the store (agents docs/sessions.md, "The ledgers in
-- the store"; the related change). Slice 1: the `Runs` ledger. Each line is kept as the
-- control repository's issue comment has it, which stays as a readable mirror
-- for a transition: the comment's text whole (`body`, the hidden marker and its
-- note row, so every reader of today's lines reads these the same way), its
-- marker's fields (`fields`: the marker's `key=value` pairs, as the line wrote
-- them), who wrote it there and when, and which run brought it here (the
-- broker stamps `writer_workflow` and `writer_run` from the identity token it
-- verified, never from the body).
--
-- Append-only: the store's role may read and insert, never change or delete.
-- A line is one key (`gh-<comment id>` while the mirror is the source, so the
-- copy and the backfill are the same idempotent write). The planner still
-- holds every line to the run check (its `run` must be a run of the expected
-- workflow on the default branch); the store does not decide that.
--
-- `ledger_check`: each comparison of the store's lines with the mirror's (the
-- session store's run, every run), so "the lines match for a week" is a
-- question the store answers, and with its `watermark` (the newest comment id
-- the mirror had) the last complete copy a reader can take lines up to.

CREATE TABLE ledger_line (
    tenant_id        text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    ledger           text NOT NULL CHECK (ledger IN ('runs')),
    line_key         text NOT NULL CHECK (line_key ~ '^gh-[1-9][0-9]{0,19}$'),
    seq              bigint GENERATED ALWAYS AS IDENTITY,
    month            text NOT NULL CHECK (month ~ '^20[0-9]{2}-(0[1-9]|1[0-2])$'),
    marker           text NOT NULL CHECK (marker ~ '^agent-[a-z][a-z-]{0,38}$'),
    fields           jsonb NOT NULL,
    kind             text CHECK (kind IS NULL OR kind ~ '^[a-z_]{1,20}$'),
    repo             text CHECK (repo IS NULL OR repo ~ '^[A-Za-z0-9._-]{1,100}$'),
    issue            bigint CHECK (issue IS NULL OR issue BETWEEN 0 AND 999999999),
    run_id           bigint CHECK (run_id IS NULL OR run_id BETWEEN 0 AND 999999999999999),
    body             text NOT NULL CHECK (octet_length(body) BETWEEN 1 AND 65536),
    body_sha256      text NOT NULL CHECK (body_sha256 ~ '^[0-9a-f]{64}$'),
    author           text NOT NULL CHECK (author ~ '^[A-Za-z0-9][A-Za-z0-9-]{0,38}(\[bot\])?$'),
    written_at       timestamptz NOT NULL,
    mirror_issue     integer CHECK (mirror_issue IS NULL OR mirror_issue BETWEEN 1 AND 999999999),
    writer_workflow  text NOT NULL CHECK (writer_workflow IN ('tick.yml', 'sessions-tick.yml')),
    writer_run       bigint NOT NULL CHECK (writer_run BETWEEN 1 AND 999999999999999999),
    kept_at          timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, ledger, line_key)
);
CREATE UNIQUE INDEX ledger_line_seq ON ledger_line (tenant_id, seq);
CREATE INDEX ledger_line_month ON ledger_line (tenant_id, ledger, month, seq);
CREATE INDEX ledger_line_item ON ledger_line (tenant_id, ledger, repo, issue);

CREATE TABLE ledger_check (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    ledger      text NOT NULL CHECK (ledger IN ('runs')),
    checked_at  timestamptz NOT NULL,
    months      text[] NOT NULL,
    mirror      integer NOT NULL CHECK (mirror >= 0),
    held        integer NOT NULL CHECK (held >= 0),
    missing     integer NOT NULL CHECK (missing >= 0),
    sent        integer NOT NULL CHECK (sent >= 0),
    failed      integer NOT NULL CHECK (failed >= 0),
    extra       integer NOT NULL CHECK (extra >= 0),
    differs     integer NOT NULL CHECK (differs >= 0),
    -- The newest comment id the mirror had at this comparison: with no line
    -- failed, the store holds every line up to it (a reader takes the rest,
    -- the mirror's tail after it, from GitHub).
    watermark   bigint NOT NULL CHECK (watermark >= 0),
    writer_run  bigint NOT NULL CHECK (writer_run BETWEEN 1 AND 999999999999999999),
    PRIMARY KEY (tenant_id, ledger, checked_at, writer_run)
);

ALTER TABLE ledger_line ENABLE ROW LEVEL SECURITY;
CREATE POLICY ledger_line_own ON ledger_line TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON ledger_line FROM PUBLIC;
GRANT SELECT, INSERT ON ledger_line TO sessions_app;

ALTER TABLE ledger_check ENABLE ROW LEVEL SECURITY;
CREATE POLICY ledger_check_own ON ledger_check TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON ledger_check FROM PUBLIC;
GRANT SELECT, INSERT ON ledger_check TO sessions_app;
