-- Direct ledger lines (agents docs/sessions.md, "The ledgers in the store",
-- "Lines the engine writes here itself"; architecture P3, control#2829).
--
-- Until now every line was a copy of a GitHub issue comment, keyed
-- `gh-<comment id>`. A direct line is one the engine wrote to the store
-- itself, through the broker with the tick's identity: no comment is its
-- source, so its key is `st-<32 hex>` (the writer's own idempotency key).
-- While the comments are still written (the shadow), each direct line's key
-- is derived from its comment's id, so the two can be compared; readers do
-- not take direct lines until the switch.
--
-- Nothing else changes: still append-only (the store's role may read and
-- insert, never change or delete), every value 066 to 074 took still taken.

ALTER TABLE ledger_line DROP CONSTRAINT ledger_line_line_key_check;
ALTER TABLE ledger_line ADD CONSTRAINT ledger_line_line_key_check CHECK (line_key ~ '^(gh-[1-9][0-9]{0,19}|st-[0-9a-f]{32})$');
