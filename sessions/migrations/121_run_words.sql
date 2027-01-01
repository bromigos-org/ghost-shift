-- What a ghost's run may read of earlier runs, and who may read it (docs/sessions.md,
-- "What a run may read of earlier runs").
--
--   run_words         one row per attempt of a run (GitHub can run one run again, and
--                     retries share a session, so neither names it alone):
--                       may_read    it may be given an earlier run's lines
--                       readable    its own lines may be given to another run
--                       read_lines  an earlier run's lines are in it
--                       power       it holds a site sign-in, a lab login or an opened file
--                     Both of the first two are given when its grant is made or never, and
--                     once cleared they stay cleared. The first reason is kept, from a
--                     fixed list.
--   run_words_ticket  one row per ticket: did any attempt read lines, and did any hold a
--                     power? They never meet on a ticket either.
--
--   message.from_run  the run and attempt that wrote a note, because retries share a
--                     session and may differ in these words. Null for people and before.
--
-- The checks below are the rule itself, so no code path can write a row against it.
-- Two new tables and one empty column, no data change. A run from before has no row,
-- which is a no.

CREATE TABLE run_words (
    tenant_id        text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    run              bigint NOT NULL CHECK (run > 0),
    attempt          integer NOT NULL CHECK (attempt BETWEEN 1 AND 1000),
    session_id       text NOT NULL,
    repo             text NOT NULL CHECK (repo ~ '^[a-z0-9._-]{1,100}$'),
    ticket           integer NOT NULL CHECK (ticket > 0),
    may_read         boolean NOT NULL,
    readable         boolean NOT NULL,
    read_lines       boolean NOT NULL DEFAULT false,
    power            boolean NOT NULL DEFAULT false,
    may_read_closed  text CHECK (may_read_closed ~ '^[a-z_]{1,20}$'),
    readable_closed  text CHECK (readable_closed ~ '^[a-z_]{1,20}$'),
    opened_at        timestamptz NOT NULL,
    changed_at       timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, run, attempt),
    CHECK (NOT (power AND (read_lines OR may_read OR readable))),
    CHECK (NOT (read_lines AND readable)),
    CHECK (may_read = (may_read_closed IS NULL)),
    CHECK (readable = (readable_closed IS NULL))
);
CREATE INDEX run_words_ticket_runs ON run_words (tenant_id, repo, ticket, opened_at);
CREATE INDEX run_words_opened ON run_words (tenant_id, opened_at);
CREATE INDEX run_words_session ON run_words (tenant_id, session_id);

CREATE TABLE run_words_ticket (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    repo        text NOT NULL CHECK (repo ~ '^[a-z0-9._-]{1,100}$'),
    ticket      integer NOT NULL CHECK (ticket > 0),
    read_lines  boolean NOT NULL DEFAULT false,
    power       boolean NOT NULL DEFAULT false,
    PRIMARY KEY (tenant_id, repo, ticket),
    CHECK (NOT (read_lines AND power))
);

ALTER TABLE message ADD COLUMN from_run text CHECK (from_run ~ '^[0-9]{1,18}\.[0-9]{1,3}$');

ALTER TABLE run_words ENABLE ROW LEVEL SECURITY;
CREATE POLICY run_words_own ON run_words TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
ALTER TABLE run_words_ticket ENABLE ROW LEVEL SECURITY;
CREATE POLICY run_words_ticket_own ON run_words_ticket TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON run_words, run_words_ticket FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON run_words, run_words_ticket TO sessions_app;
