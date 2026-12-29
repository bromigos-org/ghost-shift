-- A run chain's kept work (docs/sessions.md, "The run chain"): the result of a chain that ends with work to go on from
-- stays up to 14 days for its own ticket's next round, as a copy under `kept/` in the object storage, where the
-- storage's own rule is longer. Everything else a chain left goes within hours, as before.

-- Until when. Set to the present when the ticket's work landed or the ticket closed, or a newer round's is kept.
ALTER TABLE run_chain ADD COLUMN keep_until timestamptz;
-- Why nothing was kept although the chain asked for it (too_big, no_room, …): the shift doctor says it.
ALTER TABLE run_chain ADD COLUMN not_kept text CHECK (not_kept ~ '^[a-z_]{1,40}$');
CREATE INDEX run_chain_keep ON run_chain (tenant_id, keep_until) WHERE keep_until IS NOT NULL;

-- The chain a copy is kept for, and the object its bytes come from (until the broker has copied them, `stored_at` is null).
ALTER TABLE run_chain_object ADD COLUMN kept_for text CHECK (kept_for ~ '^st-[0-9a-f]{32}$');
ALTER TABLE run_chain_object ADD COLUMN copy_of text;
