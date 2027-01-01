-- A founder's morning brief, kept for that founder alone (docs/sessions.md,
-- "The founder's brief"). The company's lead posts it through
-- the writers' port (`POST /v1/briefs`); the store keeps it for the one owner
-- the company's configuration designates (`brief_to`), and only that person
-- reads it back, in their own signed-in inbox. Never another owner, a member,
-- a viewer, a service reader or another company: there is no event, notice or
-- page of it, so nothing else carries its counts or links.
--
-- One brief a company a day. Its counts and its run and Page links are kept
-- as posted; the store deletes a brief after the company's sensitive_days.
-- Its key stays behind (founder_brief_key, below), without the brief's words,
-- so a retry after that is refused instead of keeping the text again.

CREATE TABLE founder_brief (
    tenant_id      text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id             text NOT NULL CHECK (id ~ '^brf_[0-9a-f]{32}$'),
    brief_key      text NOT NULL CHECK (brief_key ~ '^[0-9a-f]{32}$'),
    recipient_sub  text NOT NULL CHECK (length(recipient_sub) BETWEEN 1 AND 255),
    day            date NOT NULL,
    title          text NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
    counts         jsonb NOT NULL CHECK (jsonb_typeof(counts) = 'array'),
    links          jsonb NOT NULL CHECK (jsonb_typeof(links) = 'array'),
    lines          jsonb NOT NULL CHECK (jsonb_typeof(lines) = 'array'),
    digest         text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    writer         text NOT NULL CHECK (length(writer) BETWEEN 1 AND 100),
    created_at     timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, brief_key),
    UNIQUE (tenant_id, day)
);
CREATE INDEX founder_brief_recipient ON founder_brief (tenant_id, recipient_sub, day DESC);
CREATE INDEX founder_brief_created ON founder_brief (tenant_id, created_at);

ALTER TABLE founder_brief ENABLE ROW LEVEL SECURITY;
CREATE POLICY founder_brief_own ON founder_brief TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON founder_brief FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON founder_brief TO sessions_app;

-- Every key a brief was posted under, for whom, and the digest of its body:
-- written with the brief and never deleted with it, so the lead's retry of a
-- brief the clock has deleted is refused (`brief_expired`, or
-- `recipient_changed` when the company designates another founder now), never
-- stored again or acknowledged as delivered. No counts, links or lines.
CREATE TABLE founder_brief_key (
    tenant_id      text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    brief_key      text NOT NULL CHECK (brief_key ~ '^[0-9a-f]{32}$'),
    brief_id       text NOT NULL CHECK (brief_id ~ '^brf_[0-9a-f]{32}$'),
    recipient_sub  text NOT NULL CHECK (length(recipient_sub) BETWEEN 1 AND 255),
    digest         text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    created_at     timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, brief_key)
);

ALTER TABLE founder_brief_key ENABLE ROW LEVEL SECURITY;
CREATE POLICY founder_brief_key_own ON founder_brief_key TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON founder_brief_key FROM PUBLIC;
GRANT SELECT, INSERT ON founder_brief_key TO sessions_app;
