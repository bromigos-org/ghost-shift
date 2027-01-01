-- What a tick on the lab forge hands its session store's run (agents
-- docs/sessions.md, "What the forge's tick hands over"): the plan's part the
-- store's events are made from, and the whole status feed, gzipped. On
-- GitHub this is the tick run's artifact `sessions-input`, kept a day. On
-- the forge every job of the repository can read every other run's
-- artifacts, so it lives here in the lab. A hand-over, not a record: rows
-- older than a day are removed at the next keep. Which side and which run
-- wrote a row is the broker's word, from the run's identity; the forge's
-- run numbers start at 1, GitHub's are their own.

CREATE TABLE tick_input (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    side       text NOT NULL CHECK (side IN ('github', 'forge')),
    run        bigint NOT NULL CHECK (run > 0),
    attempt    integer NOT NULL CHECK (attempt > 0),
    sha256     text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    body       bytea NOT NULL CHECK (octet_length(body) BETWEEN 1 AND 3145728),
    kept_at    timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, side, run)
);
CREATE INDEX tick_input_kept ON tick_input (tenant_id, kept_at);

ALTER TABLE tick_input ENABLE ROW LEVEL SECURITY;
CREATE POLICY tick_input_own ON tick_input TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON tick_input FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON tick_input TO sessions_app;
