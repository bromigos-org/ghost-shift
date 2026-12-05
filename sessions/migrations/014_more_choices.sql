-- More choices a card offers (docs/sessions.md, "Choices"): accept or decline
-- a proposal in the tracker's intake, run a scheduled job now, pause or
-- resume it. A choice now names what it is about (`target`: the item's ref,
-- or the job's id), and one choice at a time is per thing, not per session
-- (a tracker's project and a job each have one session for many things).
-- Same rules as 001.

ALTER TABLE choice DROP CONSTRAINT choice_kind_check;
ALTER TABLE choice ADD CONSTRAINT choice_kind_check
    CHECK (kind IN ('retry', 'retry_narrow', 'handoff', 'drop', 'accept', 'decline', 'run_again', 'pause_job', 'resume_job'));
ALTER TABLE choice ADD COLUMN target text CHECK (target ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$');
DROP INDEX choice_one_queued;
CREATE UNIQUE INDEX choice_one_queued ON choice (tenant_id, session_id, (coalesce(target, ''))) WHERE state = 'queued';
