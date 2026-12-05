-- Who may do what to a page beyond opening it (docs/pages.md, "Who may
-- edit"): the least role for each of edit, delete and audience. Empty is
-- today's rule: members edit and delete, owners change who may open it. An
-- owner may always do all three; the store checks the shape. Additive;
-- touches only the page table's own columns. Rewrites no shared list.

ALTER TABLE page ADD COLUMN rights jsonb NOT NULL DEFAULT '{}';
