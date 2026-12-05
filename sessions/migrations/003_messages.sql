-- Slice 2b, part one (docs/sessions.md, "Your own sessions" and "Messages"):
-- owners' devices register their coding sessions (Claude Code, Codex, Herdr
-- panes, brodecd jobs), each session gets a mailbox, and sessions of one
-- company send each other notes. First-hand state that is not in any
-- ledger, like 002's.
--
-- Same rules as 001 and 002: every table carries tenant_id and the same
-- row-level policy, and sessions_app may not delete. Nothing here executes:
-- a note is information, never an instruction and never an approval, and it
-- reaches a session only between its turns, as text (never as keystrokes).

-- Who opened a session from a device (the `device` writer, docs/sessions.md
-- section "Your own sessions"): the first account to open an anchor owns
-- it, and no other may append to it.
ALTER TABLE session ADD COLUMN opened_by text CHECK (opened_by IS NULL OR length(opened_by) BETWEEN 1 AND 128);
ALTER TABLE tenant ADD COLUMN next_message bigint NOT NULL DEFAULT 1 CHECK (next_message >= 1);

-- The generation of a pane on a machine: it goes up each time a new engine
-- session registers there, so a note bound to an older one is never put
-- into the new session.
CREATE TABLE endpoint_gen (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    machine_id text NOT NULL CHECK (length(machine_id) BETWEEN 1 AND 64),
    pane_id    text NOT NULL CHECK (length(pane_id) BETWEEN 1 AND 64),
    generation bigint NOT NULL CHECK (generation >= 1),
    PRIMARY KEY (tenant_id, machine_id, pane_id)
);

CREATE TABLE registration (
    tenant_id      text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    session_id     text NOT NULL,
    registered_by  text NOT NULL CHECK (length(registered_by) BETWEEN 1 AND 128),
    engine         text NOT NULL CHECK (engine IN ('claude', 'codex')),
    engine_session text NOT NULL CHECK (engine_session ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'),
    adapter        text NOT NULL CHECK (adapter IN ('herdr', 'claude', 'codex', 'brodecd')),
    machine_id     text NOT NULL CHECK (length(machine_id) BETWEEN 1 AND 64),
    pane_id        text NOT NULL CHECK (length(pane_id) BETWEEN 1 AND 64),
    generation     bigint NOT NULL CHECK (generation >= 1),
    state          text NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'superseded')),
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, session_id),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);
-- One live engine session per pane.
CREATE UNIQUE INDEX registration_one_per_pane ON registration (tenant_id, machine_id, pane_id) WHERE state = 'active';

-- Whether a session takes notes, and from whom. No row: the default by kind
-- (off for an interactive session, on for the others).
CREATE TABLE mailbox (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    session_id text NOT NULL,
    accept     text NOT NULL CHECK (accept IN ('off', 'preview', 'on')),
    from_kinds jsonb NOT NULL,
    updated_by text NOT NULL CHECK (length(updated_by) BETWEEN 1 AND 128),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, session_id),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);

CREATE TABLE message (
    tenant_id        text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id               text NOT NULL CHECK (id ~ '^msg_[0-9a-hjkmnp-tv-z]{26}$'),
    number           bigint NOT NULL CHECK (number >= 1),
    from_session     text,
    from_actor       jsonb NOT NULL,
    to_session       text NOT NULL,
    kind             text NOT NULL CHECK (kind IN ('note', 'ask')),
    -- Class sensitive: emptied by the clock after the tenant's sensitive_days.
    text             text NOT NULL CHECK (length(text) <= 2000),
    refs             jsonb NOT NULL DEFAULT '[]'::jsonb,
    reply_to         text,
    thread_root      text NOT NULL,
    hop              int NOT NULL CHECK (hop BETWEEN 1 AND 3),
    pair_key         text NOT NULL,
    expires_at       timestamptz NOT NULL,
    bound_generation bigint,
    digest           text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    state            text NOT NULL CHECK (state IN ('queued', 'delivered', 'read', 'answered', 'held', 'expired', 'stale_pane', 'refused',
                                                    'declined', 'withdrawn')),
    reason           text CHECK (length(reason) <= 40),
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, number),
    FOREIGN KEY (tenant_id, to_session) REFERENCES session (tenant_id, id),
    FOREIGN KEY (tenant_id, from_session) REFERENCES session (tenant_id, id),
    CHECK (from_session IS NULL OR from_session <> to_session)
);
CREATE INDEX message_to ON message (tenant_id, to_session, state, number);
CREATE INDEX message_pair ON message (tenant_id, pair_key, created_at);
CREATE INDEX message_thread ON message (tenant_id, thread_root);
CREATE INDEX message_open ON message (tenant_id, state, expires_at) WHERE state IN ('queued', 'held');

-- An answered request keeps its resolution, its version and its options
-- for ever (an immutable record of what the ghost was told), and no longer
-- changes in any other way either.
CREATE FUNCTION request_settled_unchanged() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.state <> 'open' AND (NEW.resolution IS DISTINCT FROM OLD.resolution OR NEW.resolution_sig IS DISTINCT FROM OLD.resolution_sig
            OR NEW.version <> OLD.version OR NEW.options <> OLD.options OR NEW.question <> OLD.question OR NEW.category <> OLD.category
            OR NEW.state <> OLD.state OR NEW.eligible <> OLD.eligible) THEN
        RAISE EXCEPTION 'a settled request does not change' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER request_settled_unchanged BEFORE UPDATE ON request FOR EACH ROW EXECUTE FUNCTION request_settled_unchanged();

ALTER TABLE endpoint_gen ENABLE ROW LEVEL SECURITY;
ALTER TABLE registration ENABLE ROW LEVEL SECURITY;
ALTER TABLE mailbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE message ENABLE ROW LEVEL SECURITY;

CREATE POLICY endpoint_gen_own ON endpoint_gen TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY registration_own ON registration TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY mailbox_own ON mailbox TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY message_own ON message TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON endpoint_gen, registration, mailbox, message FROM PUBLIC;
REVOKE ALL ON FUNCTION request_settled_unchanged() FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON endpoint_gen, registration, mailbox, message TO sessions_app;
