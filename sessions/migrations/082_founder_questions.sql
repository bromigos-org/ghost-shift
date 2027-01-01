-- 082: founder questions (docs/lead.md, "Questions for the founders").
-- When a tracker item (Plane or Linear) waits on a founder, the lead asks one question about it
-- in Needs you. Three columns on a request, no data change:
--   multi           the options are not exclusive: an answer may choose several (`choices`)
--   ticket          the tracker item it is about: {tracker, item, ref, url, title}; the lead's alone
--   brief_shown_at  when a question left unanswered for three days was shown in the founders' brief,
--                   so it is shown there once
ALTER TABLE request ADD COLUMN multi boolean NOT NULL DEFAULT false;
ALTER TABLE request ADD COLUMN ticket jsonb
    CHECK (ticket IS NULL OR (jsonb_typeof(ticket) = 'object' AND ticket->>'tracker' IN ('plane', 'linear')));
ALTER TABLE request ADD COLUMN brief_shown_at timestamptz;
CREATE INDEX request_founder_open ON request (tenant_id, created_at) WHERE ticket IS NOT NULL AND state = 'open';
