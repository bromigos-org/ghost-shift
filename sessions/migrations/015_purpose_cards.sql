-- One card per session, and only when it matters (docs/sessions.md,
-- "Notices", "Cards" and "Purpose").
--
-- The purpose line: a session's goal and state in at most six words each and
-- a stage the facts cap, written by the store on every change and worded by
-- the lead (sessions/attention.py). A projection like the snapshot: rebuilt
-- from the log on the next change, never read by a decision.
--
-- A request's card: what the asker checked, and why it picks what it
-- recommends, beside the question and the options. Optional, plain words.
--
-- Numbered 015: main has 013, and 014 is held by the open choices change.
-- Additive only.
ALTER TABLE session ADD COLUMN purpose jsonb;
ALTER TABLE request ADD COLUMN checked text CHECK (length(checked) <= 300);
ALTER TABLE request ADD COLUMN pick_why text CHECK (length(pick_why) <= 200);
