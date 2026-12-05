-- The company's goals on the store (docs/sessions.md, "Goals";
-- scripts/agentlib/goalsfeed.py): the tick sends the objectives of the
-- control repository's goals.md as `goals.synced` into the company's
-- standing goals session (anchor `goals:company`), which needs a session
-- kind and a work origin of its own, `goals`. No table: the lines read takes
-- the latest event. Never listed as work.
--
-- Every kind and origin an earlier file added is kept ('line' and 'emoji'
-- included), so this file is right whatever order it is applied in.

ALTER TABLE session DROP CONSTRAINT session_kind_check;
ALTER TABLE session ADD CONSTRAINT session_kind_check
    CHECK (kind IN ('fleet_task', 'schedule', 'review', 'machine_job', 'interactive', 'assistant', 'tracker', 'calendar', 'accounts', 'release',
                    'connections', 'wakes', 'call', 'keeper', 'pages', 'line', 'emoji', 'goals'));
ALTER TABLE work DROP CONSTRAINT work_origin_check;
ALTER TABLE work ADD CONSTRAINT work_origin_check
    CHECK (origin IN ('owner', 'lead', 'plane', 'schedule', 'machine', 'interactive', 'vector', 'tracker', 'calendar', 'accounts', 'release',
                      'connections', 'wakes', 'call', 'keeper', 'pages', 'line', 'emoji', 'goals'));
