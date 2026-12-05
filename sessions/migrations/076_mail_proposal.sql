-- The mailbox's filter proposals (docs/sessions.md, "The mailbox"; mail slice 8;
-- migration 076). The mail keeper offers a founder a filter for one sender before
-- its evidence would make the filter by itself ("Make this a filter?"): the
-- account broker writes the offer as `mail.proposed` in the mailbox's own
-- session `mail:<account>` (owners only), by its proposal id, the thread it came
-- from, the category, the `Ghosts/` label and whether it archives. Never a
-- sender's address: the keeper reads it again from that thread, by code.
--
-- Here: an owner's answer, `make` or `not_now`, kept until the broker takes it
-- and says how it went (`done` or `refused`). One answer a proposal.
-- Additive: one table.
CREATE TABLE mail_proposal (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id            text NOT NULL CHECK (id ~ '^mpr_[0-9a-f]{24}$'),
    proposal_id   text NOT NULL CHECK (proposal_id ~ '^p[0-9a-f]{16}$'),
    account       text NOT NULL CHECK (account ~ '^[a-z][a-z0-9-]{0,30}$'),
    choice        text NOT NULL CHECK (choice IN ('make', 'not_now')),
    decided_by    text NOT NULL CHECK (length(decided_by) BETWEEN 1 AND 255),
    decided_at    timestamptz NOT NULL,
    result        text CHECK (result IN ('done', 'refused')),
    why           text CHECK (length(why) BETWEEN 1 AND 200),
    done_at       timestamptz,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, proposal_id)
);
CREATE INDEX mail_proposal_pending ON mail_proposal (tenant_id, decided_at) WHERE result IS NULL;
ALTER TABLE mail_proposal ENABLE ROW LEVEL SECURITY;
CREATE POLICY mail_proposal_own ON mail_proposal TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON mail_proposal FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON mail_proposal TO sessions_app;
