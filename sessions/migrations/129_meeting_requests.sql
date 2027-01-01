-- A founder's new meeting from the app (docs/google.md, "A new meeting from the
-- app"; sessions/meetingrequests.py). `meeting_request`: an owner's ask for a
-- meeting on their own Google calendar, or for the free times there, its record
-- signed with the store's key over its own context, kept until the account
-- broker carries it out and says how it went. `meeting_lab`: what the company's
-- broker last said it can do (the connected accounts' addresses, VECTOR's seat,
-- whether the company lets the lab write to people outside), so the app never
-- offers what the lab can't carry out.
-- Additive: two tables, nothing existing changed.
CREATE TABLE meeting_request (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id          text NOT NULL CHECK (id ~ '^mtr_[0-9a-f]{24}$'),
    key         text NOT NULL CHECK (key ~ '^[0-9a-f]{32}$'),
    kind        text NOT NULL CHECK (kind IN ('meeting', 'times')),
    given_by    text NOT NULL CHECK (length(given_by) BETWEEN 1 AND 255),
    given_at    timestamptz NOT NULL,
    digest      text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    record      jsonb NOT NULL,
    sig         text NOT NULL CHECK (sig ~ '^ed25519:'),
    state       text NOT NULL CHECK (state IN ('queued', 'carried', 'done', 'refused')),
    line        text CHECK (length(line) BETWEEN 1 AND 200),
    result      jsonb,
    updated_at  timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, key)
);
CREATE INDEX meeting_request_given ON meeting_request (tenant_id, given_at);
ALTER TABLE meeting_request ENABLE ROW LEVEL SECURITY;
CREATE POLICY meeting_request_own ON meeting_request TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON meeting_request FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON meeting_request TO sessions_app;

CREATE TABLE meeting_lab (
    tenant_id   text PRIMARY KEY REFERENCES tenant (id) ON DELETE CASCADE,
    facts       jsonb NOT NULL,
    heard_at    timestamptz NOT NULL
);
ALTER TABLE meeting_lab ENABLE ROW LEVEL SECURITY;
CREATE POLICY meeting_lab_own ON meeting_lab TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON meeting_lab FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON meeting_lab TO sessions_app;
