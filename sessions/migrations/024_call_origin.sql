-- Where work came from (docs/sessions.md, "Where work came from";
-- docs/meetings.md, "Where this came from"): work a founders' call asked for
-- has the origin `call` and the reference of the call and the line of its
-- record, `meeting/<YYYY-MM-DD>/L0123`. Only the reference: the call's words
-- stay in the business's tracker.
--
-- Numbered 024: main has 020 and 022; 021 and 023 are held by open changes.
-- Additive: the origin list only gains `call` (it keeps every value 016
-- named, `connections` and `wakes` included), and the column is nullable.
-- Same rules as 001: the row-level policy on work already covers it, and
-- sessions_app may not delete.

ALTER TABLE work DROP CONSTRAINT work_origin_check;
ALTER TABLE work ADD CONSTRAINT work_origin_check
    CHECK (origin IN ('owner', 'lead', 'plane', 'schedule', 'machine', 'interactive', 'vector', 'tracker', 'calendar', 'accounts', 'release',
                      'connections', 'wakes', 'call'));
ALTER TABLE work ADD COLUMN origin_ref text CHECK (origin_ref ~ '^meeting/20[0-9]{2}-[0-9]{2}-[0-9]{2}/L[0-9]{4,6}$');
ALTER TABLE work ADD CONSTRAINT work_origin_ref_is_a_call CHECK (origin_ref IS NULL OR origin = 'call');
CREATE INDEX work_origin_ref ON work (tenant_id, origin_ref text_pattern_ops) WHERE origin_ref IS NOT NULL;
