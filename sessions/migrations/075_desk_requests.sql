-- Starting and stopping VECTOR's desk from the app (docs/desk.md, "Start and stop
-- from the app"; sessions/deskrequests.py; migration 075). An owner's request, its
-- record signed with the store's key over its own context, kept until the account
-- broker carries it out (it dispatches the desk workflow, or tells the running desk
-- to end its call) and says how it went. One open request a company at a time; a
-- request nobody carried out lapses after ten minutes.
-- Additive: one table.
CREATE TABLE desk_request (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id          text NOT NULL CHECK (id ~ '^dsr_[0-9a-f]{24}$'),
    key         text NOT NULL CHECK (key ~ '^[0-9a-f]{32}$'),
    action      text NOT NULL CHECK (action IN ('start', 'stop')),
    given_by    text NOT NULL CHECK (length(given_by) BETWEEN 1 AND 255),
    given_at    timestamptz NOT NULL,
    call_date   text CHECK (call_date ~ '^20[0-9]{2}-[0-9]{2}-[0-9]{2}$'),
    record      jsonb NOT NULL,
    sig         text NOT NULL CHECK (sig ~ '^ed25519:'),
    state       text NOT NULL CHECK (state IN ('queued', 'carried', 'done', 'refused')),
    line        text CHECK (length(line) BETWEEN 1 AND 200),
    updated_at  timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, key)
);
CREATE INDEX desk_request_open ON desk_request (tenant_id, given_at) WHERE state IN ('queued', 'carried');
ALTER TABLE desk_request ENABLE ROW LEVEL SECURITY;
CREATE POLICY desk_request_own ON desk_request TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON desk_request FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON desk_request TO sessions_app;
