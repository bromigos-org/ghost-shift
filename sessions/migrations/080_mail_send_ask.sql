-- The mailbox's send asks (docs/sessions.md, "The mailbox"; docs/mail.md,
-- "Sending"; migration 080). When a founder's send switch for a
-- mailbox is `ask` (or `auto` and no rule of his held), the mail keeper's
-- request to send one of its own drafts waits for the founder's tap: the
-- account broker writes it as `mail.asked` in the mailbox's own session
-- `mail:<account>` (owners only), by its ask id, the draft's and the thread's
-- ids, reply or follow-up and how many recipients. Never an address.
--
-- Here: an owner's answer, `send` or `not_now`, kept until the broker carries
-- it out (only if the founder's switch still allows a send) and says how it
-- went (`done` or `refused`). One answer an ask. Additive: one table.
CREATE TABLE mail_send_ask (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id            text NOT NULL CHECK (id ~ '^msa_[0-9a-f]{24}$'),
    ask_id        text NOT NULL CHECK (ask_id ~ '^k[0-9a-f]{16}$'),
    account       text NOT NULL CHECK (account ~ '^[a-z][a-z0-9-]{0,30}$'),
    choice        text NOT NULL CHECK (choice IN ('send', 'not_now')),
    decided_by    text NOT NULL CHECK (length(decided_by) BETWEEN 1 AND 255),
    decided_at    timestamptz NOT NULL,
    result        text CHECK (result IN ('done', 'refused')),
    why           text CHECK (length(why) BETWEEN 1 AND 200),
    done_at       timestamptz,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, ask_id)
);
CREATE INDEX mail_send_ask_pending ON mail_send_ask (tenant_id, decided_at) WHERE result IS NULL;
ALTER TABLE mail_send_ask ENABLE ROW LEVEL SECURITY;
CREATE POLICY mail_send_ask_own ON mail_send_ask TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON mail_send_ask FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON mail_send_ask TO sessions_app;
