-- VECTOR's builders (docs/sessions.md, "VECTOR's builders"; sessions/builders.py).
--
-- A builder is a session a builder host (bromigOS `bromigos builders host`)
-- runs for one card: engine or lab work no ghost may do. VECTOR's seat, an
-- owner, the lead or the shift doctor asks for one; the host takes the ask,
-- starts it (a ghost session or a shell job in a worktree of its own), follows
-- it, opens its pull request as the builders' account, and on `queue_pr` puts
-- that pull request into review and the merge queue. The store executes
-- nothing: it keeps the builder and what was asked of the host until the host
-- says how it went.
--
-- `builder`: one row a builder, at most one open (not ended) per card.
-- `builder_ask`: start, steer, stop and queue_pr, one row each, keyed by its
-- asker's key; the words of a start or a steer are kept only until the host
-- answered (class sensitive, never in an event).
--
-- Additive: two tables, the same row-level policy as every table, no delete grant.
CREATE TABLE builder (
    tenant_id      text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id             text NOT NULL CHECK (id ~ '^bld_[0-9a-hjkmnp-tv-z]{26}$'),
    card           text NOT NULL CHECK (length(card) BETWEEN 1 AND 160),
    card_title     text CHECK (length(card_title) <= 300),
    card_url       text CHECK (length(card_url) <= 300),
    card_session   text,
    kind           text NOT NULL CHECK (kind IN ('engine', 'lab')),
    repo           text CHECK (length(repo) <= 100),
    state          text NOT NULL CHECK (state IN ('asked', 'starting', 'working', 'needs_you', 'idle', 'pr_open', 'queued', 'merged', 'stopped',
                                                  'failed', 'done')),
    line           text CHECK (length(line) <= 300),
    host           text CHECK (length(host) <= 64),
    runner         text CHECK (runner IN ('ghost', 'shell')),
    ghost_session  text CHECK (length(ghost_session) <= 80),
    branch         text CHECK (length(branch) <= 200),
    pr             text CHECK (length(pr) <= 160),
    session_id     text NOT NULL,
    by             text NOT NULL CHECK (by IN ('vector', 'lead', 'doctor', 'owner')),
    asked_by       text CHECK (length(asked_by) <= 255),
    asked_at       timestamptz NOT NULL,
    started_at     timestamptz,
    queued_at      timestamptz,
    updated_at     timestamptz NOT NULL,
    ended_at       timestamptz,
    PRIMARY KEY (tenant_id, id)
);
-- One session per card: a second start while one is open is refused.
CREATE UNIQUE INDEX builder_one_open ON builder (tenant_id, card) WHERE ended_at IS NULL;
CREATE INDEX builder_updated ON builder (tenant_id, updated_at DESC);
ALTER TABLE builder ENABLE ROW LEVEL SECURITY;
CREATE POLICY builder_own ON builder TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON builder FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON builder TO sessions_app;

CREATE TABLE builder_ask (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id          text NOT NULL CHECK (id ~ '^bda_[0-9a-hjkmnp-tv-z]{26}$'),
    key_hash    text NOT NULL CHECK (key_hash ~ '^[0-9a-f]{64}$'),
    builder_id  text,
    op          text NOT NULL CHECK (op IN ('start', 'steer', 'stop', 'queue_pr')),
    text        text CHECK (length(text) <= 4000),
    why         text CHECK (length(why) <= 300),
    pr          text CHECK (length(pr) <= 160),
    by          text NOT NULL CHECK (by IN ('vector', 'lead', 'doctor', 'owner')),
    asked_by    text CHECK (length(asked_by) <= 255),
    asked_at    timestamptz NOT NULL,
    state       text NOT NULL CHECK (state IN ('pending', 'taken', 'done', 'refused', 'failed')),
    taken_at    timestamptz,
    taken_by    text CHECK (length(taken_by) <= 64),
    line        text CHECK (length(line) <= 300),
    done_at     timestamptz,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, key_hash)
);
CREATE INDEX builder_ask_pending ON builder_ask (tenant_id, asked_at) WHERE state IN ('pending', 'taken');
CREATE INDEX builder_ask_builder ON builder_ask (tenant_id, builder_id, asked_at DESC);
ALTER TABLE builder_ask ENABLE ROW LEVEL SECURITY;
CREATE POLICY builder_ask_own ON builder_ask TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON builder_ask FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON builder_ask TO sessions_app;
