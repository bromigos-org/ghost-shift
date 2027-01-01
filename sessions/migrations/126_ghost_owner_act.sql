-- The owner's own ghost acts as them beyond builders (docs/sessions.md, "The owner's ghost acts as them"):
-- it stops, pauses or resumes a ghost's work, says "this first" of a ticket, and carries their own words to the
-- lead, each with one signature of its computer's key (`ghost_owner_key`, migration 107). Off unless the
-- company's configuration says `ghost_owner_acts: true`.
--
-- `ghost_owner_act`: one row per signed act, used once (`jti`): who, which act on what, the ghost session, the
-- turn and the computer it came from, and what the store answered (`answer`, an HTTP status; null while it is
-- carried out). It is the record of what was done in a person's name by their ghost. Never the signature, and of
-- the words only their sha256. Kept 90 days.
CREATE TABLE ghost_owner_act (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    jti        text NOT NULL CHECK (jti ~ '^[A-Za-z0-9_-]{16,64}$'),
    sub        text NOT NULL CHECK (length(sub) BETWEEN 1 AND 255),
    op         text NOT NULL CHECK (op IN ('order', 'first', 'say')),
    act_key    text NOT NULL CHECK (act_key ~ '^[0-9a-f]{32}$'),
    target     text NOT NULL CHECK (length(target) BETWEEN 1 AND 80),
    word       text NOT NULL CHECK (word IN ('stop', 'pause', 'resume', 'this-first', 'say')),
    text_sha256 text NOT NULL CHECK (text_sha256 ~ '^[0-9a-f]{64}$'),
    session    text NOT NULL CHECK (length(session) BETWEEN 1 AND 80),
    turn       text NOT NULL CHECK (length(turn) BETWEEN 1 AND 80),
    machine    text NOT NULL CHECK (machine ~ '^ed25519:[A-Za-z0-9+/]{43}=$'),
    acted_at   timestamptz NOT NULL,
    answer     smallint CHECK (answer BETWEEN 200 AND 599),
    PRIMARY KEY (tenant_id, jti)
);
CREATE INDEX ghost_owner_act_at ON ghost_owner_act (tenant_id, sub, acted_at);
ALTER TABLE ghost_owner_act ENABLE ROW LEVEL SECURITY;
CREATE POLICY ghost_owner_act_own ON ghost_owner_act TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON ghost_owner_act FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON ghost_owner_act TO sessions_app;
