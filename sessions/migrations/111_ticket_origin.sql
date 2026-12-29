-- Who wrote a ticket before its repository moved to the lab forge (docs/sessions.md, "Tickets from before a move").
--
-- An open ticket is opened again on the forge when its repository moves there, by the engine's own account, comments
-- and all. The engine starts work on whose word it is: the author, who gave a label and when, who wrote a comment. All
-- of it would be the engine's own word now, so what GitHub said of each is kept here, once, before anything reads the
-- ticket. No text: digests, logins, numbers and times.
--
--   * one row a ticket or pull request, by its number on the forge, `origin` in the shape ticketorigin.py checks. One
--     that changed on GitHub after its row was kept is opened again anew: the last row says which of the two counts;
--   * one last row a repository (`number` 0, `kind` end) with how many there are and the digest of them all. Without
--     it a reader takes none of the repository's tickets, and with it no other row is taken.
--
-- Append-only: the store's role may read and insert, never change or delete.

CREATE TABLE ticket_origin (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    repo          text NOT NULL CHECK (repo ~ '^[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$'),
    number        bigint NOT NULL CHECK (number BETWEEN 0 AND 999999999),
    kind          text NOT NULL CHECK (kind IN ('issue', 'pull', 'end')),
    old           bigint CHECK (old BETWEEN 1 AND 99999),
    origin        jsonb NOT NULL CHECK (jsonb_typeof(origin) = 'object'),
    kept_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, repo, number),
    CHECK ((kind = 'end') = (number = 0)),
    CHECK ((kind = 'end') = (old IS NULL))
);

ALTER TABLE ticket_origin ENABLE ROW LEVEL SECURITY;
CREATE POLICY ticket_origin_own ON ticket_origin TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON ticket_origin FROM PUBLIC;
GRANT SELECT, INSERT ON ticket_origin TO sessions_app;
