-- How a ticket on the lab forge read, each time the broker was told (docs/sessions.md, "How a ticket read before").
--
-- `forge_text` (112) has digests alone. When a text changed while the broker was away, somebody has to say whether the
-- ticket still asks for the same, and for that the words before are needed: the forge gives only today's. So the words
-- of a ticket's or pull request's own text, never a comment's, are kept by the digest `forge_text` names them by, the
-- newest few of each. Whoever asks names the digest, so a later text is never taken for the one before.
-- Class sensitive: a row goes after the tenant's sensitive_days.

CREATE TABLE forge_words (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    repo        text NOT NULL CHECK (repo ~ '^[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$'),
    number      bigint NOT NULL CHECK (number BETWEEN 1 AND 999999999),
    digest      text NOT NULL CHECK (digest ~ '^[0-9a-f]{32}$'),
    at          timestamptz NOT NULL,
    body        text NOT NULL CHECK (length(body) <= 65536),
    PRIMARY KEY (tenant_id, repo, number, digest)
);
CREATE INDEX forge_words_age ON forge_words (tenant_id, at);

ALTER TABLE forge_words ENABLE ROW LEVEL SECURITY;
CREATE POLICY forge_words_own ON forge_words TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON forge_words FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON forge_words TO sessions_app;
