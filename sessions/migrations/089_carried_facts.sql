-- A fact carried between companies (agents docs/sessions.md, "Carrying a fact
-- between companies"; orchestrator design 2026-12-12, P2-9).
--
-- A person who belongs to two companies asks one company's agent, through
-- their own VECTOR, and the answer is given to the other company as
-- information: a post in the chosen channel there, by that person through
-- VECTOR ("VECTOR for <name>"), never a direction its lead could start work
-- from. So a post may now be a person's (`by_kind` `person`), and only with
-- `via` (only `vector`) and `carried` (the company it came from, in words).
--
-- No data change: every value 056 and 063 took is still taken.

ALTER TABLE line_post DROP CONSTRAINT line_post_by_kind_check;
ALTER TABLE line_post ADD CONSTRAINT line_post_by_kind_check CHECK (by_kind IN ('vector', 'ghost', 'job', 'person'));
ALTER TABLE line_post ADD COLUMN via text CHECK (via IS NULL OR via = 'vector');
ALTER TABLE line_post ADD COLUMN carried jsonb;
ALTER TABLE line_post ADD CONSTRAINT line_post_person_carried CHECK (by_kind <> 'person' OR (via IS NOT NULL AND carried IS NOT NULL));
