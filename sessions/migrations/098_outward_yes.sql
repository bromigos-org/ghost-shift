-- Standing approvals (docs/sessions.md, "A yes that lasts"; docs/security.md,
-- "A yes for what goes outside"; migration 098). The owner, 15
-- December 2026: only the broker records approvals for what goes outside the
-- company, for one action, one task, or until he takes it back.
--
-- outward_yes: one row per yes. Which act of the company (`what`: act:publish,
-- google:share, mail:send) and whose: `holder` is a ticket (`task`, its
-- session's anchor, for at most 30 days), a scheduled job, a ghost by its cast
-- id, the mail keeper, or, only when an owner chose it apart, everyone in the
-- lab. The request it answered (none when an owner gave it directly), who gave
-- it and when, who took it back, and how often it let something through. A yes
-- for one action is the request's own answer and never a row here.
--
-- outward_want: who goes outside, with a yes or without, as the broker says it
-- of each action: the act in plain words, how often, and why it is asked every
-- time when it is. So a job's own card can say it needs one.
--
-- Never an argument, an address or a word of what was sent. Additive: two tables.
CREATE TABLE outward_yes (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id            text NOT NULL CHECK (id ~ '^yes_[0-9a-f]{24}$'),
    what          text NOT NULL CHECK (what ~ '^(act|google|mail):[a-z][a-z0-9_]{0,63}$'),
    holder        text NOT NULL CHECK (holder ~ '^(ticket|mail|everyone|schedule:[a-z0-9][a-z0-9-]{0,62}|ghost:[a-z0-9][a-z0-9_-]{0,62})$'),
    task          text CHECK (length(task) BETWEEN 1 AND 300),
    request_id    text,
    given_by      text NOT NULL CHECK (length(given_by) BETWEEN 1 AND 255),
    given_at      timestamptz NOT NULL,
    expires_at    timestamptz,
    revoked_by    text CHECK (length(revoked_by) BETWEEN 1 AND 255),
    revoked_at    timestamptz,
    uses          integer NOT NULL DEFAULT 0 CHECK (uses >= 0),
    last_used_at  timestamptz,
    last_used_by  text CHECK (length(last_used_by) BETWEEN 1 AND 80),
    PRIMARY KEY (tenant_id, id),
    CHECK ((holder = 'ticket') = (task IS NOT NULL)),
    CHECK ((task IS NULL) = (expires_at IS NULL)),
    CHECK ((revoked_by IS NULL) = (revoked_at IS NULL))
);
CREATE INDEX outward_yes_live ON outward_yes (tenant_id, what) WHERE revoked_at IS NULL;
ALTER TABLE outward_yes ENABLE ROW LEVEL SECURITY;
CREATE POLICY outward_yes_own ON outward_yes TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON outward_yes FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON outward_yes TO sessions_app;

CREATE TABLE outward_want (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    what          text NOT NULL CHECK (what ~ '^(act|google|mail):[a-z][a-z0-9_]{0,63}$'),
    used_by       text NOT NULL CHECK (used_by ~ '^(mail|ghost|schedule:[a-z0-9][a-z0-9-]{0,62}|ghost:[a-z0-9][a-z0-9_-]{0,62})$'),
    says          text NOT NULL CHECK (length(says) BETWEEN 1 AND 200),
    asks          text NOT NULL DEFAULT '' CHECK (asks IN ('', 'money', 'deletion', 'secret', 'each', 'older')),
    times         integer NOT NULL DEFAULT 0,
    refused       integer NOT NULL DEFAULT 0,
    last_at       timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, what, used_by)
);
ALTER TABLE outward_want ENABLE ROW LEVEL SECURITY;
CREATE POLICY outward_want_own ON outward_want TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON outward_want FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON outward_want TO sessions_app;
