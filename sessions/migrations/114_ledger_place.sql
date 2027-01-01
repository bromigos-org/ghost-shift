-- Whose run number a ledger line's writer has (agents docs/sessions.md, "The store as the ledgers' record").
--
-- The engine's runs are on GitHub today, and some will be on the lab's forge. Each counts its runs by itself, so run 41
-- of one is another run than run 41 of the other. `writer_place` says which: `github`, as every row until now is, or
-- `forge`. The account broker says it, from the identity token it verified, never the line's own text.
--
-- The writer of a line, of a comparison with the mirror and of an interval have it. A column with a constant default
-- rewrites no row, and a check that is NOT VALID reads none (it holds for every new row; each row before it has the
-- default), so the lines are held for a moment only, and last. `ledger_line` and `ledger_source` stay append-only: no
-- right is added.
--
-- `ledger_check` is keyed by its writer's run, so its key takes the place too: one run of each, in the same second, are
-- two. That builds the key again, of the one small table of the three (a row a comparison); nothing reads it to decide.

ALTER TABLE ledger_check ADD COLUMN writer_place text NOT NULL DEFAULT 'github';
ALTER TABLE ledger_check ADD CONSTRAINT ledger_check_writer_place_check CHECK (writer_place IN ('github', 'forge')) NOT VALID;
ALTER TABLE ledger_check DROP CONSTRAINT ledger_check_pkey;
ALTER TABLE ledger_check ADD CONSTRAINT ledger_check_pkey PRIMARY KEY (tenant_id, ledger, checked_at, writer_run, writer_place);
ALTER TABLE ledger_source ADD COLUMN writer_place text NOT NULL DEFAULT 'github';
ALTER TABLE ledger_source ADD CONSTRAINT ledger_source_writer_place_check CHECK (writer_place IN ('github', 'forge')) NOT VALID;
ALTER TABLE ledger_line ADD COLUMN writer_place text NOT NULL DEFAULT 'github';
ALTER TABLE ledger_line ADD CONSTRAINT ledger_line_writer_place_check CHECK (writer_place IN ('github', 'forge')) NOT VALID;
