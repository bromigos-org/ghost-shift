-- The engine's ledgers in the store, slice 2 (agents docs/sessions.md, "The
-- ledgers in the store"; the related change): the `Reviews` and `Accounts` ledgers join
-- `Runs` in `ledger_line` and `ledger_check` (migration 066).
--
-- An Accounts line is plain text (`account 1 usage window=... run=...`), with
-- no hidden marker, so a line's `marker` may be empty; its fields are then {}
-- and a reader parses its text, as it does the mirror's comment.
--
-- Rewrites the two tables' `ledger` lists: a later ledger's migration keeps
-- these three (docs/migrations.md).

ALTER TABLE ledger_line DROP CONSTRAINT ledger_line_ledger_check;
ALTER TABLE ledger_line ADD CONSTRAINT ledger_line_ledger_check CHECK (ledger IN ('runs', 'reviews', 'accounts'));
ALTER TABLE ledger_check DROP CONSTRAINT ledger_check_ledger_check;
ALTER TABLE ledger_check ADD CONSTRAINT ledger_check_ledger_check CHECK (ledger IN ('runs', 'reviews', 'accounts'));
ALTER TABLE ledger_line ALTER COLUMN marker DROP NOT NULL;
-- Reads of a window (the Accounts ledger: its last days only, by when each line was written).
CREATE INDEX ledger_line_written ON ledger_line (tenant_id, ledger, written_at);
