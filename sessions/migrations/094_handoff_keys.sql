-- The machines that may hand a live ghost session to a company's fleet
-- (docs/sessions.md, "The machines that may hand off"; lead/handoff.py): each
-- one's public ed25519 key, which an owner of the company registered from
-- that machine, signed in to their own Bromigos account (`ghost setup
-- bromigos`, `ghost handoff key --register`). Public keys only: the private
-- key never leaves its machine. The company's lead reads the live ones beside
-- those pinned in its settings. A removed key keeps its row, so when it was
-- trusted can still be told; registering it again is a person's new act.

CREATE TABLE handoff_key (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    key         text NOT NULL CHECK (key ~ '^ed25519:[A-Za-z0-9+/]{43}=$'),
    name        text NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
    added_by    text NOT NULL CHECK (length(added_by) BETWEEN 1 AND 255),
    added_at    timestamptz NOT NULL,
    removed_by  text CHECK (removed_by IS NULL OR length(removed_by) BETWEEN 1 AND 255),
    removed_at  timestamptz,
    CHECK ((removed_at IS NULL) = (removed_by IS NULL)),
    PRIMARY KEY (tenant_id, key)
);

ALTER TABLE handoff_key ENABLE ROW LEVEL SECURITY;
CREATE POLICY handoff_key_own ON handoff_key TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON handoff_key FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON handoff_key TO sessions_app;
