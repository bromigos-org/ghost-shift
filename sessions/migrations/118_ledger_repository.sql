-- Which control repository a ledger line is of (agents docs/sessions.md, "The store as the ledgers' record").
--
-- A company has one control repository, whose runs, budgets and verdicts its engine counts. Its lab may have another whose
-- runs write here too: a trial of the engine beside the real one. `writer_repo` names that other repository. Null is the
-- company's own, as every row until now is. The account broker says it, from the identity token it verified, never the
-- line's own text. A read gives the company's own lines alone unless the broker asks for another repository's, so no reader
-- of the one counts a line of the other.
--
-- Only a run on the lab's forge can be another repository's: on GitHub the broker takes no repository but the company's.
--
-- `ledger_line.writer_workflow` also takes the files that write on the forge, where a run's last job is a run of its own:
-- one by one, and of the forge's runs alone. Rewrites the check of migration 109: a later one that rewrites it keeps every
-- value here.
--
-- A column with no default rewrites no row, and a check that is NOT VALID reads none (each only allows more, or holds what
-- is null in every row before it), so the lines are held for a moment only. `ledger_line` stays append-only.
--
-- the store before this one: it names no `writer_repo`, so its rows have null there, and the new check of `writer_workflow` takes every value the old one took.

ALTER TABLE ledger_line ADD COLUMN writer_repo text;
ALTER TABLE ledger_line ADD CONSTRAINT ledger_line_writer_repo_check
    CHECK (writer_repo IS NULL OR (writer_place = 'forge' AND writer_repo ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$')) NOT VALID;
ALTER TABLE ledger_line DROP CONSTRAINT ledger_line_writer_workflow_check;
ALTER TABLE ledger_line ADD CONSTRAINT ledger_line_writer_workflow_check
    CHECK (writer_workflow IN ('tick.yml', 'sessions-tick.yml', 'work.yml', 'review.yml', 'schedule.yml', 'desk.yml', 'desk-finish.yml')
           OR (writer_place = 'forge' AND writer_workflow IN ('work-finish.yml', 'review-report.yml', 'schedule-file.yml', 'schedule-report.yml'))) NOT VALID;
