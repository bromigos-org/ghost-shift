-- The panel revisions for this version and the input to a successful rebuild.
-- Old versions get their revisions from the existing declaration history.
ALTER TABLE page_version ADD COLUMN panel_revisions jsonb;
ALTER TABLE page_version ADD COLUMN rebuild_input jsonb;
