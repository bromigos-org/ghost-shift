-- The engine's ledgers in the store, slice 3 (agents docs/sessions.md, "The
-- ledgers in the store"): every ledger, not only Runs, Reviews and Accounts.
-- The fixed list of ledger names (migrations 066, 069) becomes a name pattern:
-- a ledger's name is its mirror's title in lower case, `_` for a space
-- (`plan_cost`, `ghost_tickets`), so a ledger added later needs no migration.
-- The rows already kept (`runs`, `reviews`, `accounts`) match it.

ALTER TABLE ledger_line DROP CONSTRAINT ledger_line_ledger_check;
ALTER TABLE ledger_line ADD CONSTRAINT ledger_line_ledger_check CHECK (ledger ~ '^[a-z][a-z0-9_]{0,39}$');
ALTER TABLE ledger_check DROP CONSTRAINT ledger_check_ledger_check;
ALTER TABLE ledger_check ADD CONSTRAINT ledger_check_ledger_check CHECK (ledger ~ '^[a-z][a-z0-9_]{0,39}$');
