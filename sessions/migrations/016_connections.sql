-- A business's connections (docs/sessions.md, "Connections";
-- docs/connections.md): the account broker's catalogue of everything the
-- agents can be connected to, and how each stands (connected as whom, since
-- when, what it may do, last use, "needs signing in again"), never a value.
-- The broker sends the whole list every two minutes as one
-- `connections.synced` event in the company's standing session
-- `connections:lab` (kind `connections`); the store keeps the latest list
-- here for GET /v1/connections.
--
-- A projection like the calendar's: rebuilt from the events. Additive: the
-- two constraints below only gain values. They also name `wakes`, the kind
-- and origin migration 020 adds, so that whichever of the two is applied
-- second keeps the other's. Same rules as 001: tenant_id on
-- every row, the same row-level policy, sessions_app may not delete.

ALTER TABLE session DROP CONSTRAINT session_kind_check;
ALTER TABLE session ADD CONSTRAINT session_kind_check
    CHECK (kind IN ('fleet_task', 'schedule', 'review', 'machine_job', 'interactive', 'assistant', 'tracker', 'calendar', 'accounts', 'release',
                    'connections', 'wakes'));
ALTER TABLE work DROP CONSTRAINT work_origin_check;
ALTER TABLE work ADD CONSTRAINT work_origin_check
    CHECK (origin IN ('owner', 'lead', 'plane', 'schedule', 'machine', 'interactive', 'vector', 'tracker', 'calendar', 'accounts', 'release',
                      'connections', 'wakes'));

CREATE TABLE connection_feed (
    tenant_id  text PRIMARY KEY REFERENCES tenant (id) ON DELETE CASCADE,
    session_id text NOT NULL,
    entries    jsonb NOT NULL CHECK (jsonb_typeof(entries) = 'array' AND jsonb_array_length(entries) <= 60),
    digest     text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    seq        bigint NOT NULL CHECK (seq >= 1),
    pass       text CHECK (length(pass) <= 40),
    synced_at  timestamptz NOT NULL,
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);

ALTER TABLE connection_feed ENABLE ROW LEVEL SECURITY;
CREATE POLICY connection_feed_own ON connection_feed TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON connection_feed FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON connection_feed TO sessions_app;
