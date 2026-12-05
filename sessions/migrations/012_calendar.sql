-- The business's own calendar (docs/sessions.md, "The business's calendar";
-- docs/google.md, "On the surfaces"): the events of the Google calendars a
-- business marked shareable, as time, title and kind (`call` when it has a
-- Meet link, else `meeting`), for the calendar on every screen. The tick
-- sends the whole list every tick as one `calendar.synced` event in the
-- company's standing calendar session (anchor `calendar:google`, kind
-- `calendar`); the store keeps the latest list here.
--
-- A projection like the tracker's: rebuilt from the events, and the events
-- from the business's calendar. Never an attendee, a description, a link or
-- a private event. Same rules as 001: tenant_id on every row, the same
-- row-level policy, sessions_app may not delete.

ALTER TABLE session DROP CONSTRAINT session_kind_check;
ALTER TABLE session ADD CONSTRAINT session_kind_check
    CHECK (kind IN ('fleet_task', 'schedule', 'review', 'machine_job', 'interactive', 'assistant', 'tracker', 'calendar'));
ALTER TABLE work DROP CONSTRAINT work_origin_check;
ALTER TABLE work ADD CONSTRAINT work_origin_check
    CHECK (origin IN ('owner', 'lead', 'plane', 'schedule', 'machine', 'interactive', 'vector', 'tracker', 'calendar'));

CREATE TABLE calendar_feed (
    tenant_id  text PRIMARY KEY REFERENCES tenant (id) ON DELETE CASCADE,
    session_id text NOT NULL,
    events     jsonb NOT NULL CHECK (jsonb_typeof(events) = 'array' AND jsonb_array_length(events) <= 200),
    timezone   text CHECK (length(timezone) <= 64),
    digest     text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    seq        bigint NOT NULL CHECK (seq >= 1),
    pass       text CHECK (length(pass) <= 40),
    synced_at  timestamptz NOT NULL,
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);

ALTER TABLE calendar_feed ENABLE ROW LEVEL SECURITY;
CREATE POLICY calendar_feed_own ON calendar_feed TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON calendar_feed FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON calendar_feed TO sessions_app;
