-- The ticket text a ghost was given, for the lead's basis (agents
-- docs/sessions.md, "The ticket a ghost was given"; the coordinator's
-- option b, 2026-12-02): the issue's title and body as the run's prompt
-- had them, and its contract when the round carried one. Sent once per run
-- by the run's own session grant before any model process exists; a second
-- for the same run is refused. Class sensitive: never in an event (that has
-- the run, the size and the hash), emptied by the clock after the tenant's
-- sensitive_days. Read by the company's owners and members, and by its lead
-- with an open question of that session.

CREATE TABLE ticket_text (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    session_id  text NOT NULL,
    run_id      bigint NOT NULL CHECK (run_id >= 1),
    title       text CHECK (length(title) <= 500),
    body        text CHECK (length(body) <= 31000),
    contract    text CHECK (length(contract) <= 4000),
    sha256      text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    created_at  timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, session_id, run_id),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);
CREATE INDEX ticket_text_age ON ticket_text (tenant_id, created_at);

ALTER TABLE ticket_text ENABLE ROW LEVEL SECURITY;
CREATE POLICY ticket_text_own ON ticket_text TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON ticket_text FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON ticket_text TO sessions_app;
