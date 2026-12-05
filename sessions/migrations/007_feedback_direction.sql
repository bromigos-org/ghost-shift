-- The owner's feedback and direction (docs/sessions.md, "Feedback" and
-- "Direction"), and a job VECTOR drafted, shown on the request that asks the
-- owner's yes.
--
-- First-hand state, like answers: the owner's words cannot be rebuilt from
-- any ledger. The comment and the text are class sensitive: kept on these
-- rows only (never in an event), read by owners and by the company's own
-- lead, and cleared by the store's clock after the tenant's sensitive_days.
-- Same rules as 001: tenant_id on every row, the same row-level policy, and
-- sessions_app may not delete.

-- A thumbs up or down, with an optional comment, on a session, a scheduled
-- job or a ghost. It changes nothing by itself: the lead reads it and, when
-- it repeats, drafts a change for the owner's yes.
CREATE TABLE feedback (
    tenant_id    text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id           text NOT NULL CHECK (id ~ '^fbk_[0-9a-hjkmnp-tv-z]{26}$'),
    sub          text NOT NULL CHECK (length(sub) BETWEEN 1 AND 128),
    feedback_key text NOT NULL CHECK (feedback_key ~ '^[0-9a-f]{32}$'),
    target_kind  text NOT NULL CHECK (target_kind IN ('session', 'schedule', 'ghost')),
    target       text NOT NULL CHECK (length(target) BETWEEN 1 AND 64),
    session_id   text NOT NULL,
    seq          bigint NOT NULL CHECK (seq >= 1),
    tenant_seq   bigint NOT NULL CHECK (tenant_seq >= 1),
    rating       text CHECK (rating IN ('up', 'down')),
    -- Class sensitive: the owner's own words, at most 500 characters.
    comment      text CHECK (length(comment) <= 500),
    surface      text,
    created_at   timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, sub, feedback_key),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);
CREATE INDEX feedback_target ON feedback (tenant_id, target_kind, target, created_at);
CREATE INDEX feedback_seq ON feedback (tenant_id, tenant_seq);

-- What the owner told VECTOR from the direction bar. The store signs a
-- receipt of it; the company's lead picks it up and reads it as it reads a
-- message in the owner's private chat (provenance owner_direction).
CREATE TABLE direction (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id            text NOT NULL CHECK (id ~ '^dir_[0-9a-hjkmnp-tv-z]{26}$'),
    sub           text NOT NULL CHECK (length(sub) BETWEEN 1 AND 128),
    direction_key text NOT NULL CHECK (direction_key ~ '^[0-9a-f]{32}$'),
    -- Class sensitive: the owner's own words.
    text          text CHECK (length(text) <= 2000),
    text_sha256   text NOT NULL CHECK (text_sha256 ~ '^[0-9a-f]{64}$'),
    surface       text,
    voice         boolean NOT NULL DEFAULT false,
    receipt       jsonb NOT NULL,
    sig           text NOT NULL,
    session_id    text NOT NULL,
    seq           bigint NOT NULL CHECK (seq >= 1),
    tenant_seq    bigint NOT NULL CHECK (tenant_seq >= 1),
    state         text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'read', 'answered')),
    outcome       text,
    line          text CHECK (length(line) <= 600),
    request_id    text,
    created_at    timestamptz NOT NULL,
    updated_at    timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, sub, direction_key),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);
CREATE INDEX direction_seq ON direction (tenant_id, tenant_seq);

-- A job VECTOR drafted (the lead's `schedule` kind): the preview the owner's
-- card shows (when, what it reads, may write, model tier, the pull request).
-- Metadata only, as the job catalog's; set by the lead's request.opened.
ALTER TABLE request ADD COLUMN schedule jsonb;

ALTER TABLE feedback ENABLE ROW LEVEL SECURITY;
ALTER TABLE direction ENABLE ROW LEVEL SECURITY;
CREATE POLICY feedback_own ON feedback TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY direction_own ON direction TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON feedback, direction FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON feedback, direction TO sessions_app;
