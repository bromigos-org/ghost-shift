CREATE TABLE owner_coordination (
    tenant_id text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    command_key text NOT NULL CHECK (command_key ~ '^[0-9a-f]{64}$'),
    owner_sub text NOT NULL,
    writer_name text NOT NULL,
    digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    source_ref text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('note', 'steer')),
    message_text text NOT NULL CHECK (length(message_text) BETWEEN 1 AND 2000),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, command_key)
);
ALTER TABLE owner_coordination ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_coordination_own ON owner_coordination TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON owner_coordination FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON owner_coordination TO sessions_app;

CREATE TABLE owner_coordination_target (
    tenant_id text NOT NULL,
    command_key text NOT NULL,
    session_id text NOT NULL,
    short_id text NOT NULL,
    receipt jsonb,
    PRIMARY KEY (tenant_id, command_key, session_id),
    FOREIGN KEY (tenant_id, command_key) REFERENCES owner_coordination (tenant_id, command_key) ON DELETE CASCADE
);
CREATE INDEX owner_coordination_pending ON owner_coordination_target (tenant_id, command_key) WHERE receipt IS NULL;
ALTER TABLE owner_coordination_target ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_coordination_target_own ON owner_coordination_target TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON owner_coordination_target FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON owner_coordination_target TO sessions_app;
