-- VECTOR names the head it read when it sends a builder's pull request in (docs/sessions.md, "VECTOR's builders";
-- control#6475): `builder_ask.sha`, the full commit of a `queue_pr` that named one. The builder host checks it against
-- the pull request and writes it there, and the engine merges only at that head (scripts/agentlib/builderprs.py
-- `vector_pin`). NULL for every other ask, and for a `queue_pr` without one, which goes as it always did.
-- One column, no shared list; a store from before never writes it.
ALTER TABLE builder_ask ADD COLUMN sha text CHECK (sha IS NULL OR (sha ~ '^[0-9a-f]{40}$' AND op = 'queue_pr'));
