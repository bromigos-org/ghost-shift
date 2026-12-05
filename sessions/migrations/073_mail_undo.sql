-- The mailbox in the store (docs/sessions.md, "The mailbox"; mail slice 3; migration 073). The
-- account broker writes what the lead's mail keeper did, as the relay writer, in
-- each mailbox's own standing session `mail:<account>` (kind and origin `mail`,
-- which the kinds and origins lists already hold since 065): `mail.triaged`
-- (counts of one pass), `mail.acted` (one act, its id, its reverse and why in the
-- keeper's fixed words) and `mail.corrected` (the founder moved a message himself).
-- The session is the company's owners' alone. Never a subject, a body, a name
-- or an address: ids, codes and counts.
--
-- Here: an owner's Undo of one act, kept until the broker runs the act's
-- reverse and says how it went (`done` or `refused`). One request an act.
-- Additive: one table.
CREATE TABLE mail_undo (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id            text NOT NULL CHECK (id ~ '^mud_[0-9a-f]{24}$'),
    act_id        text NOT NULL CHECK (act_id ~ '^a[0-9a-f]{16}$'),
    account       text NOT NULL CHECK (account ~ '^[a-z][a-z0-9-]{0,30}$'),
    requested_by  text NOT NULL CHECK (length(requested_by) BETWEEN 1 AND 255),
    requested_at  timestamptz NOT NULL,
    result        text CHECK (result IN ('done', 'refused')),
    why           text CHECK (length(why) BETWEEN 1 AND 200),
    done_at       timestamptz,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, act_id)
);
CREATE INDEX mail_undo_pending ON mail_undo (tenant_id, requested_at) WHERE result IS NULL;
ALTER TABLE mail_undo ENABLE ROW LEVEL SECURITY;
CREATE POLICY mail_undo_own ON mail_undo TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON mail_undo FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON mail_undo TO sessions_app;
