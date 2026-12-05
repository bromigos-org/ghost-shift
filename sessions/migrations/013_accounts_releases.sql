-- The model accounts' usage and what each project shipped (docs/sessions.md,
-- "Accounts and releases"): each has a standing session per company, kind
-- `accounts` (anchor `accounts:<engine>`) and kind `release` (anchor
-- `release:<repository number>`), whose events the statistics read. No new
-- table: the reads take the events through the index of migration 010.
--
-- Additive: the two constraints below only gain values. `calendar` is the
-- business calendar's kind and origin (migration 012); it is listed here too
-- so the two migrations agree whichever way they are applied.
ALTER TABLE session DROP CONSTRAINT session_kind_check;
ALTER TABLE session ADD CONSTRAINT session_kind_check
    CHECK (kind IN ('fleet_task', 'schedule', 'review', 'machine_job', 'interactive', 'assistant', 'tracker', 'calendar', 'accounts', 'release'));
ALTER TABLE work DROP CONSTRAINT work_origin_check;
ALTER TABLE work ADD CONSTRAINT work_origin_check
    CHECK (origin IN ('owner', 'lead', 'plane', 'schedule', 'machine', 'interactive', 'vector', 'tracker', 'calendar', 'accounts', 'release'));
