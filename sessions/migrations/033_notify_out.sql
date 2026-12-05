-- The founders' notices out to Slack or Discord (docs/sessions.md, "Out to
-- Slack or Discord"; sessions/outbound.py).
--
-- Two new kinds of notice: an agent tagged a person (`tag.made`), and the
-- lead answered a card for its owners, which they can undo. Each founder's
-- `outbound` setting (what reaches their channel, how often). The outbox:
-- messages the company's account broker takes and posts, made only of the
-- store's own lines and links. And how far the outbox has read the notices.
--
-- Additive: the priority list only gains two words, the column is
-- nullable (off), and the tables are new. Same rules as 002: each row
-- under its tenant's row-level policy, and sessions_app may not delete.

ALTER TABLE notice DROP CONSTRAINT notice_priority_check;
ALTER TABLE notice ADD CONSTRAINT notice_priority_check
    CHECK (priority IN ('request', 'asked_result', 'failure', 'digest', 'tag', 'lead_decided'));

ALTER TABLE notify_pref ADD COLUMN outbound jsonb;

CREATE SEQUENCE notify_out_seq AS bigint MINVALUE 1;
CREATE TABLE notify_out (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    out_id      bigint NOT NULL DEFAULT nextval('notify_out_seq'),
    sub         text NOT NULL CHECK (length(sub) BETWEEN 1 AND 128),
    kind        text NOT NULL CHECK (kind IN ('now', 'hourly', 'digest')),
    due_at      timestamptz NOT NULL,
    items       jsonb NOT NULL,
    state       text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'taken', 'sent', 'failed')),
    attempts    integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    taken_at    timestamptz,
    sent_at     timestamptz,
    error       text CHECK (length(error) <= 60),
    slot        timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, out_id),
    UNIQUE (tenant_id, sub, slot)
);
CREATE INDEX notify_out_due ON notify_out (tenant_id, state, due_at);

CREATE TABLE notify_out_cursor (
    tenant_id       text PRIMARY KEY REFERENCES tenant (id) ON DELETE CASCADE,
    last_notice_seq bigint NOT NULL DEFAULT 0 CHECK (last_notice_seq >= 0),
    last_digest_at  timestamptz
);

ALTER TABLE notify_out ENABLE ROW LEVEL SECURITY;
ALTER TABLE notify_out_cursor ENABLE ROW LEVEL SECURITY;
CREATE POLICY notify_out_own ON notify_out TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY notify_out_cursor_own ON notify_out_cursor TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON notify_out, notify_out_cursor FROM PUBLIC;
REVOKE ALL ON SEQUENCE notify_out_seq FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON notify_out, notify_out_cursor TO sessions_app;
GRANT USAGE ON SEQUENCE notify_out_seq TO sessions_app;
