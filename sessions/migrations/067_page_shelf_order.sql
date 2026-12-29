-- Where a page sits on the company's shelf among the pinned ones (docs/pages.md,
-- "The shelf's order"): 1 first, up to 99; none keeps the latest change first.
-- Additive; touches only the page table's own columns.

ALTER TABLE page ADD COLUMN shelf_order smallint CHECK (shelf_order BETWEEN 1 AND 99);
