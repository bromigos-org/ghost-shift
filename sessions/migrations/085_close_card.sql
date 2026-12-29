-- Closing a card (docs/sessions.md, "Closing a card"): an owner, or the
-- coordinator's seat, closes a ghost's ticket or a tracker item as done or
-- not planned, with a one-line reason. Kept on the choice table like any
-- other choice (the reason on the row, never in an event) and carried out by
-- the tick. Same rules as 001.

-- The list keeps every kind before it (migration 023): a kind it left out
-- would be refused from here on.
ALTER TABLE choice DROP CONSTRAINT choice_kind_check;
ALTER TABLE choice ADD CONSTRAINT choice_kind_check
    CHECK (kind IN ('retry', 'retry_narrow', 'handoff', 'drop', 'accept', 'decline', 'run_again', 'pause_job', 'resume_job',
                    'stop', 'pause', 'resume', 'edit_job', 'duplicate_job', 'remove_job', 'add_job', 'close_done', 'close_not_planned'));
