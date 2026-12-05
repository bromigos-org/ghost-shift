-- The event bus (docs/events.md): one `event.received` per thing that
-- happened at an outside source, in the company's standing session
-- `events:<source>` (kind and origin `events`, never listed as work), from
-- the account broker's relay follower. No table: the events are the record,
-- and their idempotency key (`events/<source>/<delivery>`) is the dedupe.
--
-- Additive: the two constraints only gain `events`. They also name `emoji`
-- and `goals`, which migrations 057 and 058 add, so that whichever of these
-- is applied last keeps the others' values; 057 and 058 must name `events`
-- for the same reason (docs/migrations.md).

ALTER TABLE session DROP CONSTRAINT session_kind_check;
ALTER TABLE session ADD CONSTRAINT session_kind_check
    CHECK (kind IN ('fleet_task', 'schedule', 'review', 'machine_job', 'interactive', 'assistant', 'tracker', 'calendar', 'accounts', 'release',
                    'connections', 'wakes', 'call', 'keeper', 'pages', 'line', 'emoji', 'goals', 'events'));
ALTER TABLE work DROP CONSTRAINT work_origin_check;
ALTER TABLE work ADD CONSTRAINT work_origin_check
    CHECK (origin IN ('owner', 'lead', 'plane', 'schedule', 'machine', 'interactive', 'vector', 'tracker', 'calendar', 'accounts', 'release',
                      'connections', 'wakes', 'call', 'keeper', 'pages', 'line', 'emoji', 'goals', 'events'));
