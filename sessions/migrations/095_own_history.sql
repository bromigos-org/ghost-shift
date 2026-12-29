-- A person's own sessions' full history (docs/sessions.md, "Your own
-- sessions' history"): what their ghost sends so a session carries on on
-- another of their computers. The words are in object storage, compressed, in
-- parts; here is only whose they are and where. Not tied to `session`: a
-- session kept here need not be on any screen, and no other person's read
-- finds it. Same rules as 001.
CREATE TABLE own_history (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    session_id text NOT NULL,
    sub        text NOT NULL CHECK (length(sub) BETWEEN 1 AND 128),
    anchor     text NOT NULL CHECK (length(anchor) <= 160),
    label      text CHECK (length(label) <= 160),
    turns      bigint NOT NULL DEFAULT 0 CHECK (turns >= 0),
    bytes      bigint NOT NULL DEFAULT 0 CHECK (bytes >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, session_id)
);
CREATE INDEX own_history_sub ON own_history (tenant_id, sub, updated_at DESC);

CREATE TABLE own_history_part (
    tenant_id  text NOT NULL,
    session_id text NOT NULL,
    stream     text NOT NULL CHECK (stream ~ '^(main|sub-[A-Za-z0-9][A-Za-z0-9_-]{0,90})$'),
    epoch      integer NOT NULL CHECK (epoch >= 1),
    part       integer NOT NULL CHECK (part >= 1),
    sha256     text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    kept_sha   text NOT NULL CHECK (kept_sha ~ '^[0-9a-f]{64}$'),
    object     text NOT NULL CHECK (length(object) <= 300),
    bytes      integer NOT NULL CHECK (bytes > 0),
    raw_bytes  integer NOT NULL CHECK (raw_bytes > 0),
    first_turn bigint NOT NULL CHECK (first_turn >= 0),
    turns      integer NOT NULL CHECK (turns >= 0),
    at         timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, session_id, stream, part),
    FOREIGN KEY (tenant_id, session_id) REFERENCES own_history (tenant_id, session_id) ON DELETE CASCADE
);

ALTER TABLE own_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE own_history_part ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_history_own ON own_history TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY own_history_part_own ON own_history_part TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON own_history, own_history_part FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON own_history, own_history_part TO sessions_app;
