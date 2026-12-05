-- Stop, pause and resume as orders (docs/sessions.md, "Orders"): an owner's
-- order on a ghost's work, kept as a choice (the tick carries out its part
-- the way it carries out every choice: the start label, the pause line),
-- and carried out in the run itself when one is working (`run_state`: the
-- run's part is pending until the run says what it did, `run_line`).
-- `live`: whether a run of the work was working when the order was given,
-- which decides the words the person was shown.

ALTER TABLE choice DROP CONSTRAINT choice_kind_check;
ALTER TABLE choice ADD CONSTRAINT choice_kind_check
    CHECK (kind IN ('retry', 'retry_narrow', 'handoff', 'drop', 'accept', 'decline', 'run_again', 'pause_job', 'resume_job', 'stop', 'pause', 'resume'));
ALTER TABLE choice ADD COLUMN live boolean;
ALTER TABLE choice ADD COLUMN run_state text CHECK (run_state IN ('pending', 'done', 'superseded'));
ALTER TABLE choice ADD COLUMN run_line text CHECK (length(run_line) <= 300);
ALTER TABLE choice ADD COLUMN run_at timestamptz;
CREATE INDEX choice_run_pending ON choice (tenant_id, session_id, created_at) WHERE run_state = 'pending';
