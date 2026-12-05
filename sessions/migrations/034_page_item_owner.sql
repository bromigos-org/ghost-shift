-- Who has a page's item (docs/pages.md, "Assignment and hand-overs"): a
-- ghost (asked of the lead as the owner's direction, so it starts by the
-- company's policy), a named person (on their list, never agent work), a
-- line of work (handed over with a note), or no one yet. An item may also be
-- the page's own (written on the page, no call): its title is kept here.
-- The item keeps one identity through every hand-over; each change is a
-- `page.item` event (who has it, never the note). Additive.

ALTER TABLE page_item ALTER COLUMN call_date DROP NOT NULL;
ALTER TABLE page_item ADD COLUMN title text CHECK (length(title) <= 200);
ALTER TABLE page_item ADD COLUMN owner_kind text NOT NULL DEFAULT 'open' CHECK (owner_kind IN ('open', 'ghost', 'person', 'line'));
ALTER TABLE page_item ADD COLUMN owner text CHECK (length(owner) <= 80);
ALTER TABLE page_item ADD COLUMN note text CHECK (length(note) <= 300);
ALTER TABLE page_item ADD COLUMN assigned_by jsonb;
ALTER TABLE page_item ADD COLUMN assigned_at timestamptz;
ALTER TABLE page_item ADD COLUMN direction_id text;
CREATE INDEX page_item_owner ON page_item (tenant_id, owner_kind, owner) WHERE owner_kind IN ('person', 'line');
GRANT UPDATE ON page_item TO sessions_app;
