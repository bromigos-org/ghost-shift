-- A founders' call, as events (docs/sessions.md, "Where work came from";
-- sessions/calls.py): each call's standing session `call:<YYYY-MM-DD>`, kind
-- `call`, where the relay writes what was said in it and where each ask
-- stands (`call.item`) and the pages made in it (`call.page.made`,
-- `call.page.updated`). Metadata only: the call's words stay in the tracker
-- or Meet, a page's content in company storage.
--
-- Numbered 025: main has 020, 021, 022 and 024; 023 is held by an open
-- change. Additive: the kind list only gains `call`, keeping every value
-- 016 named (`wakes` included); the origin list already has `call` (024).
-- The events are ordinary events, under 001's row-level policy.

ALTER TABLE session DROP CONSTRAINT session_kind_check;
ALTER TABLE session ADD CONSTRAINT session_kind_check
    CHECK (kind IN ('fleet_task', 'schedule', 'review', 'machine_job', 'interactive', 'assistant', 'tracker', 'calendar', 'accounts', 'release',
                    'connections', 'wakes', 'call'));
CREATE INDEX event_call_items ON event (tenant_id, session_id, type, seq) WHERE type IN ('call.item', 'call.page.made', 'call.page.updated');
