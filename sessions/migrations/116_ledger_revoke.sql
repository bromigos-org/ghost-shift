-- A ledger line taken back (agents docs/sessions.md, "The store as the ledgers' record").
--
-- The ledgers a person could end a line of by editing its comment on GitHub (an approval, a grant, a scope) are to be
-- kept here, where no line can be edited. What replaces the edit is a revocation: one row that names the line, who took
-- it back, why and when. The line stays; no reader takes it any more. Nothing brings it back: only a new line, which the
-- revocation does not name. One a line: a second is the first.
--
-- `by_kind`: a founder, or VECTOR's seat, each by its own sign-in to this store; the lead, by its own token at the
-- account broker; the shift doctor's filing job; or `history`, the session store's run, for a comment it found edited
-- on GitHub (what ended the line there). `by_who` says which one: a sign-in, or the run.
--
-- Append-only: the store's role may read and insert, never change or delete, as for the lines.
--
-- `ledger_check.edits`: the months whose every comment this comparison read from GitHub with its edit time, each edited
-- one taken back above. A reader takes a copied line of such a ledger for unedited only in those months.

CREATE TABLE ledger_revoke (
    tenant_id    text NOT NULL,
    ledger       text NOT NULL,
    line_key     text NOT NULL,
    seq          bigint GENERATED ALWAYS AS IDENTITY,
    by_kind      text NOT NULL CHECK (by_kind IN ('founder', 'vector', 'lead', 'doctor', 'history')),
    by_who       text NOT NULL CHECK (length(by_who) BETWEEN 1 AND 255),
    why          text NOT NULL CHECK (length(why) BETWEEN 1 AND 300),
    revoked_at   timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, ledger, line_key),
    FOREIGN KEY (tenant_id, ledger, line_key) REFERENCES ledger_line (tenant_id, ledger, line_key) ON DELETE CASCADE
);
CREATE INDEX ledger_revoke_when ON ledger_revoke (tenant_id, by_kind, revoked_at);

ALTER TABLE ledger_revoke ENABLE ROW LEVEL SECURITY;
CREATE POLICY ledger_revoke_own ON ledger_revoke TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON ledger_revoke FROM PUBLIC;
GRANT SELECT, INSERT ON ledger_revoke TO sessions_app;

ALTER TABLE ledger_check ADD COLUMN edits text[];
