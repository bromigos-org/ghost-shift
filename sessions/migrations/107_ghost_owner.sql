-- The owner's own ghost asks for a builder (docs/sessions.md, "From the owner's ghost"). The owner decided on
-- 21 December 2026 that the ghost he is signed in to on his own computer coordinates as he does: its Lead's
-- builder calls, signed by ghost's own code with that computer's key, are his asks, with no step of his.
--
-- `ghost_owner_key`: one row per company and machine key that `ghost login` registered for the signed-in
-- account (an owner, in person). Public keys only; a removed key keeps its row, so when it was trusted can
-- still be told. `generation` is new at each registration: an ask keeps the one it was made under, and the
-- host's take refuses it under any other. `ghost_owner_use`: each signed call's id (`jti`), used once, and
-- the ask it made; kept an hour, then deleted.
--
-- `builder.by`, `builder_ask.by` and `builder_ask.via` also take `ghost-owner`.
CREATE TABLE ghost_owner_key (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    key           text NOT NULL CHECK (key ~ '^ed25519:[A-Za-z0-9+/]{43}=$'),
    sub           text NOT NULL CHECK (length(sub) BETWEEN 1 AND 255),
    name          text NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
    generation    text NOT NULL CHECK (generation ~ '^[A-Za-z0-9_-]{22}$'),
    added_at      timestamptz NOT NULL,
    used_at       timestamptz,
    removed_by    text CHECK (removed_by IS NULL OR length(removed_by) BETWEEN 1 AND 255),
    removed_at    timestamptz,
    CHECK ((removed_at IS NULL) = (removed_by IS NULL)),
    PRIMARY KEY (tenant_id, key)
);
CREATE INDEX ghost_owner_key_sub ON ghost_owner_key (tenant_id, sub) WHERE removed_at IS NULL;
ALTER TABLE ghost_owner_key ENABLE ROW LEVEL SECURITY;
CREATE POLICY ghost_owner_key_own ON ghost_owner_key TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON ghost_owner_key FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON ghost_owner_key TO sessions_app;

CREATE TABLE ghost_owner_use (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    jti        text NOT NULL CHECK (jti ~ '^[A-Za-z0-9_-]{16,64}$'),
    used_at    timestamptz NOT NULL,
    ask_id     text NOT NULL CHECK (ask_id ~ '^bda_[0-9a-hjkmnp-tv-z]{26}$'),
    op         text NOT NULL CHECK (op IN ('start', 'steer', 'stop', 'queue_pr')),
    PRIMARY KEY (tenant_id, jti)
);
CREATE INDEX ghost_owner_use_at ON ghost_owner_use (tenant_id, used_at);
ALTER TABLE ghost_owner_use ENABLE ROW LEVEL SECURITY;
CREATE POLICY ghost_owner_use_own ON ghost_owner_use TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON ghost_owner_use FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON ghost_owner_use TO sessions_app;

ALTER TABLE builder DROP CONSTRAINT builder_by_check;
ALTER TABLE builder ADD CONSTRAINT builder_by_check CHECK (by IN ('vector', 'lead', 'doctor', 'owner', 'ghost-owner'));
ALTER TABLE builder_ask DROP CONSTRAINT builder_ask_by_check;
ALTER TABLE builder_ask ADD CONSTRAINT builder_ask_by_check CHECK (by IN ('vector', 'lead', 'doctor', 'owner', 'ghost-owner'));
ALTER TABLE builder_ask DROP CONSTRAINT builder_ask_via_check;
ALTER TABLE builder_ask ADD CONSTRAINT builder_ask_via_check CHECK (via IN ('brodec-dm', 'vector-verified', 'ghost-owner'));
