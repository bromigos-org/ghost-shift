-- A session's live transcript (docs/sessions.md, "Transcripts"): what a
-- ghost's run does, line by line, as it happens, kept per session.
--
-- Not events: a run says hundreds of lines a minute, and the event log
-- feeds the notifier, the statistics and the change cursor, none of which
-- wants them. A line is display data, like everything here: nothing
-- decides by it.
--
-- `n` is gapless per session (the store assigns it under the session's
-- transcript row lock). `key` makes a resend the same line: the run's own
-- number (`<run>/<k>`) for a line the run sent, the store's word for one it
-- wrote itself (`trimmed`). Text is scrubbed in the sandbox and again here
-- before it is kept, and emptied by the clock after the tenant's
-- `transcript_days` (the row stays, marked `expired`: sessions_app does not
-- delete). Same row-level policy as every table.

CREATE TABLE transcript_line (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    session_id  text NOT NULL,
    n           bigint NOT NULL CHECK (n >= 1),
    key         text NOT NULL CHECK (length(key) BETWEEN 1 AND 80),
    run         text CHECK (run ~ '^[0-9]{1,15}\.[0-9]{1,4}$'),
    at          timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    kind        text NOT NULL CHECK (kind IN ('say', 'run', 'output', 'edit', 'read', 'tool', 'note', 'reply', 'order', 'wheel', 'system', 'trimmed')),
    tool        text CHECK (length(tool) <= 64),
    path        text CHECK (length(path) <= 300),
    ref         text CHECK (ref ~ '^t[0-9]{1,7}$'),
    cut         integer CHECK (cut >= 0),
    error       boolean,
    text        text CHECK (length(text) <= 8000),
    bytes       integer NOT NULL CHECK (bytes >= 0),
    expired     boolean NOT NULL DEFAULT false,
    PRIMARY KEY (tenant_id, session_id, n),
    UNIQUE (tenant_id, session_id, key),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);
CREATE INDEX transcript_line_at ON transcript_line (tenant_id, at) WHERE NOT expired;

-- One row per session with a transcript: the last line, how much is kept,
-- whether it reached its limit, and which run is talking now.
CREATE TABLE transcript_state (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    session_id text NOT NULL,
    last_n     bigint NOT NULL DEFAULT 0 CHECK (last_n >= 0),
    bytes      bigint NOT NULL DEFAULT 0 CHECK (bytes >= 0),
    trimmed_at timestamptz,
    last_at    timestamptz,
    live_run   text CHECK (live_run ~ '^[0-9]{1,15}\.[0-9]{1,4}$'),
    PRIMARY KEY (tenant_id, session_id),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);

ALTER TABLE transcript_line ENABLE ROW LEVEL SECURITY;
ALTER TABLE transcript_state ENABLE ROW LEVEL SECURITY;
CREATE POLICY transcript_line_own ON transcript_line TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY transcript_state_own ON transcript_state TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON transcript_line, transcript_state FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON transcript_line, transcript_state TO sessions_app;
