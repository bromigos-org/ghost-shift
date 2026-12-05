-- Each notice channel's delivery health, kept beside the outbox (agents
-- docs/sessions.md, "Out to Slack or Discord"), so a broker restart starts
-- from the same count: a row turns "not delivering" after three failures in
-- a row, and the next good send clears it. Written from the broker's result
-- (`channels`), read back with every take.
CREATE TABLE notify_channel (
    tenant_id    text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    connection   text NOT NULL CHECK (connection ~ '^notify_(slack|discord)(_[a-z0-9][a-z0-9_]{0,30})?$'),
    failures     integer NOT NULL DEFAULT 0 CHECK (failures >= 0),
    last_ok      timestamptz,
    last_refused timestamptz,
    why          text CHECK (why ~ '^[a-z0-9_]{1,40}$'),
    PRIMARY KEY (tenant_id, connection)
);

ALTER TABLE notify_channel ENABLE ROW LEVEL SECURITY;
CREATE POLICY notify_channel_own ON notify_channel TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON notify_channel FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON notify_channel TO sessions_app;
