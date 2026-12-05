-- Slice 2a (docs/sessions.md, "Requests" and "People"): reserved requests and
-- their answers, each person's seen cursors, presence and notification
-- preferences, and the notices the store builds from them. First-hand state
-- that is not in any ledger: answers, cursors and preferences cannot be
-- rebuilt, so the lead keeps a second copy of every resolution
-- (docs/lead.md) and the database is dumped nightly.
--
-- Same rules as 001: every table carries tenant_id and the same row-level
-- policy, and sessions_app may not delete. Retention deletes (notices after
-- 30 days, presence that ran out) run as the owner, in the store's clock.

ALTER TABLE tenant ADD COLUMN next_request bigint NOT NULL DEFAULT 1 CHECK (next_request >= 1);

CREATE TABLE request (
    tenant_id      text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id             text NOT NULL CHECK (id ~ '^req_[0-9a-hjkmnp-tv-z]{26}$'),
    short_id       bigint NOT NULL CHECK (short_id >= 1),
    session_id     text NOT NULL,
    attempt_id     text,
    requester      jsonb NOT NULL,
    source_adapter text NOT NULL,
    version        int NOT NULL DEFAULT 1 CHECK (version >= 1),
    category       text NOT NULL CHECK (category IN ('direction', 'clarify', 'priority', 'design',
                                                     'money', 'arming', 'funds', 'legal', 'secret', 'send_as_person')),
    question       text NOT NULL CHECK (length(question) BETWEEN 1 AND 200),
    -- Class sensitive: cleared by the clock after the tenant's sensitive_days.
    detail         text CHECK (length(detail) <= 1000),
    scope          text CHECK (length(scope) <= 200),
    cost           jsonb,
    audience       jsonb,
    options        jsonb NOT NULL,
    recommendation text,
    why            text CHECK (length(why) <= 300),
    eligible       jsonb NOT NULL,
    expires_at     timestamptz NOT NULL,
    continue_work  boolean NOT NULL DEFAULT false,
    state          text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'answered', 'expired', 'withdrawn')),
    resolution     jsonb,
    resolution_sig text,
    opened_seq     bigint NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, short_id),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id),
    -- A reserved request is the owner's alone, and has no option that
    -- approves it: the store refuses one before it gets here, and the
    -- database holds the same line.
    CHECK (category NOT IN ('money', 'arming', 'funds', 'legal', 'secret', 'send_as_person')
           OR (eligible = '{"roles": ["owner"], "subs": []}'::jsonb
               AND NOT jsonb_path_exists(options, '$[*] ? (@.kind == "choose")'))),
    CHECK ((state = 'answered') = (resolution IS NOT NULL AND resolution_sig IS NOT NULL))
);
CREATE INDEX request_open ON request (tenant_id, state, expires_at);
CREATE INDEX request_session ON request (tenant_id, session_id, created_at);

-- A client's 128-bit nonce for one answer: a retry after a timeout gets the
-- first receipt back.
CREATE TABLE answer_key (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    request_id text NOT NULL,
    answer_key text NOT NULL CHECK (answer_key ~ '^[0-9a-f]{32}$'),
    sub        text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, request_id, answer_key),
    FOREIGN KEY (tenant_id, request_id) REFERENCES request (tenant_id, id)
);

-- How far a person has read a session. Only ever moves forward. Personal
-- state: never an event, and it never changes a job's state.
CREATE TABLE reader_cursor (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    sub        text NOT NULL CHECK (length(sub) BETWEEN 1 AND 128),
    session_id text NOT NULL,
    seen_seq   bigint NOT NULL CHECK (seen_seq >= 0),
    seen_at    timestamptz NOT NULL DEFAULT now(),
    device     text CHECK (length(device) <= 64),
    PRIMARY KEY (tenant_id, sub, session_id),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);

-- Where a person is looking right now (two minutes at a time), per device.
-- Not logged.
CREATE TABLE presence (
    tenant_id    text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    sub          text NOT NULL CHECK (length(sub) BETWEEN 1 AND 128),
    device       text NOT NULL CHECK (length(device) BETWEEN 1 AND 64),
    surface      text NOT NULL CHECK (surface IN ('phone', 'watch', 'desktop', 'tui', 'cli')),
    active_until timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, sub, device)
);

CREATE TABLE notify_pref (
    tenant_id              text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    sub                    text NOT NULL CHECK (length(sub) BETWEEN 1 AND 128),
    quiet                  jsonb,
    lock_screen            text NOT NULL DEFAULT 'count' CHECK (lock_screen IN ('count')),
    completions            text NOT NULL DEFAULT 'notify' CHECK (completions IN ('notify', 'digest', 'off')),
    critical_through_quiet boolean NOT NULL DEFAULT false,
    digest_at              text CHECK (digest_at ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'),
    updated_at             timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, sub)
);

-- What a person's devices are told. notice_seq is one sequence across
-- tenants, so a person's follower keeps one cursor for all their companies.
CREATE SEQUENCE notice_seq AS bigint MINVALUE 1;
CREATE TABLE notice (
    tenant_id    text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    notice_seq   bigint NOT NULL DEFAULT nextval('notice_seq'),
    sub          text NOT NULL CHECK (length(sub) BETWEEN 1 AND 128),
    collapse_key text NOT NULL CHECK (length(collapse_key) <= 200),
    session_id   text,
    request_id   text,
    action       text NOT NULL CHECK (action IN ('show', 'update', 'retract')),
    priority     text NOT NULL CHECK (priority IN ('request', 'asked_result', 'failure', 'digest')),
    deliver      text NOT NULL CHECK (deliver IN ('banner', 'card', 'held')),
    hold_until   timestamptz,
    because      text NOT NULL CHECK (length(because) <= 160),
    open_path    text NOT NULL CHECK (length(open_path) <= 200),
    lock_text    text NOT NULL CHECK (lock_text = 'A shift needs you'),
    source_seq   bigint NOT NULL,
    released     boolean NOT NULL DEFAULT false,
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, notice_seq)
);
CREATE INDEX notice_sub ON notice (tenant_id, sub, notice_seq);
CREATE INDEX notice_held ON notice (tenant_id, deliver, hold_until) WHERE deliver = 'held' AND NOT released;
CREATE INDEX notice_collapse ON notice (tenant_id, sub, collapse_key, notice_seq DESC);

-- How far the notifier has read each tenant's log.
CREATE TABLE notice_cursor (
    tenant_id       text PRIMARY KEY REFERENCES tenant (id) ON DELETE CASCADE,
    last_tenant_seq bigint NOT NULL DEFAULT 0 CHECK (last_tenant_seq >= 0)
);
-- A tenant that was already here starts from now: no notices for history.
INSERT INTO notice_cursor (tenant_id, last_tenant_seq) SELECT id, last_tenant_seq FROM tenant;

ALTER TABLE request ENABLE ROW LEVEL SECURITY;
ALTER TABLE answer_key ENABLE ROW LEVEL SECURITY;
ALTER TABLE reader_cursor ENABLE ROW LEVEL SECURITY;
ALTER TABLE presence ENABLE ROW LEVEL SECURITY;
ALTER TABLE notify_pref ENABLE ROW LEVEL SECURITY;
ALTER TABLE notice ENABLE ROW LEVEL SECURITY;
ALTER TABLE notice_cursor ENABLE ROW LEVEL SECURITY;

CREATE POLICY request_own ON request TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY answer_key_own ON answer_key TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY reader_cursor_own ON reader_cursor TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY presence_own ON presence TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY notify_pref_own ON notify_pref TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY notice_own ON notice TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY notice_cursor_own ON notice_cursor TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON request, answer_key, reader_cursor, presence, notify_pref, notice, notice_cursor FROM PUBLIC;
REVOKE ALL ON SEQUENCE notice_seq FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON request TO sessions_app;
GRANT SELECT, INSERT ON answer_key TO sessions_app;
GRANT SELECT, INSERT, UPDATE ON reader_cursor, presence, notify_pref, notice_cursor TO sessions_app;
GRANT SELECT, INSERT, UPDATE ON notice TO sessions_app;
GRANT USAGE ON SEQUENCE notice_seq TO sessions_app;
