-- A tracker project's display name (docs/sessions.md, "The tracker"): a Plane
-- project's name or a Linear team's, as the project's last `tracker.synced`
-- said it, so a screen names the project and not only its key. One empty
-- column, no data change: a project no pass has named since reads null.
ALTER TABLE tracker_project ADD COLUMN name text CHECK (length(name) <= 80);
