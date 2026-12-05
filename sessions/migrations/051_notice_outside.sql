-- A founder's card says when its notice to Slack or Discord was not
-- delivered (docs/sessions.md, "Out to Slack or Discord"): the store adds a
-- card-only update to the notice (no banner) with `outside`
-- {"state": "retrying" | "not_delivered" | "delivered", "on", "retry_at",
-- "line"}, written by the store's own code from fixed words.
ALTER TABLE notice ADD COLUMN outside jsonb;
