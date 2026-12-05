-- The card keeper (docs/sessions.md, "The card keeper"): its verdicts are
-- `keeper.verdict` events, in a card's own session or in the company's
-- standing session `keeper:cards` (kind and origin `keeper`) for a tracker
-- card. No new table: the reads take the events through the index of
-- migration 010. A parked card is a session in the lane `not_yet` (a
-- snapshot value, no constraint).
--
-- Numbered 026: main has 001 to 025 without 011.
-- Additive: the two constraints below only gain a value (they keep every value
-- main allows: 016's `wakes`, 024's origin `call` and 025's kind `call`).
ALTER TABLE session DROP CONSTRAINT session_kind_check;
ALTER TABLE session ADD CONSTRAINT session_kind_check
    CHECK (kind IN ('fleet_task', 'schedule', 'review', 'machine_job', 'interactive', 'assistant', 'tracker', 'calendar', 'accounts', 'release',
                    'connections', 'wakes', 'call', 'keeper'));
ALTER TABLE work DROP CONSTRAINT work_origin_check;
ALTER TABLE work ADD CONSTRAINT work_origin_check
    CHECK (origin IN ('owner', 'lead', 'plane', 'schedule', 'machine', 'interactive', 'vector', 'tracker', 'calendar', 'accounts', 'release',
                      'connections', 'wakes', 'call', 'keeper'));
