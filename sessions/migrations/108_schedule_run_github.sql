-- A scheduled run's GitHub run id (docs/sessions.md, "One run by its GitHub
-- run id"): read from the run's own link (`url`, the catalog's
-- `last_run.url`, `https://<server>/<org>/<repo>/actions/runs/<id>`), kept
-- beside the run and indexed, so the store finds every record of a run by
-- it, however old: each attempt GitHub made of it (a re-run starts again,
-- so its record has its own `at` and the earlier attempt's record stays,
-- superseded) and runs older than the Schedules screen's window.
--
-- A stored generated column: every writer of `schedule_run` keeps it right
-- by itself, the rows already held get it now, and a link that is not a
-- GitHub run's gives NULL. Additive; nothing reads it but schedboard.py.

ALTER TABLE schedule_run ADD COLUMN github_run bigint
    GENERATED ALWAYS AS (substring(url FROM '/actions/runs/([1-9][0-9]{0,17})(?:[/?#]|$)')::bigint) STORED;
CREATE INDEX schedule_run_github ON schedule_run (tenant_id, schedule_id, github_run) WHERE github_run IS NOT NULL;
