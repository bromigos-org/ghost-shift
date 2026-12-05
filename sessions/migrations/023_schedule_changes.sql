-- Changes to a scheduled job from the Schedules screen (docs/sessions.md,
-- "The Schedules screen", "Acting"): change when it runs, its model or
-- whether an unchanged run is skipped; duplicate it; remove it. Each is an
-- owner's choice, kept on the choice table like a pause or a run now, with
-- what it changes from and to (`detail`), and carried out by the tick as a
-- small pull request to the control repository, whose address comes back
-- with the outcome (`url`). Same rules as 001.

-- The list keeps every kind before it, including the orders on a ghost's
-- work (`stop`, `pause`, `resume`, migration 020): a kind it
-- left out would be refused from here on.
ALTER TABLE choice DROP CONSTRAINT choice_kind_check;
ALTER TABLE choice ADD CONSTRAINT choice_kind_check
    CHECK (kind IN ('retry', 'retry_narrow', 'handoff', 'drop', 'accept', 'decline', 'run_again', 'pause_job', 'resume_job',
                    'stop', 'pause', 'resume', 'edit_job', 'duplicate_job', 'remove_job', 'add_job'));
ALTER TABLE choice ADD COLUMN detail jsonb;
ALTER TABLE choice ADD COLUMN url text CHECK (url ~ '^https://[!-~]+$' AND length(url) <= 608);
