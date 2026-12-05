-- A page's life (docs/pages.md, "Life of a page"): deleted as a tombstone
-- that can be restored until `restore_until`, after which the store's clock
-- removes it for good (never one that is pinned or has an open item); a
-- review-by date with the person who reviews it. Additive; touches only the
-- page table's own columns. Rewrites no shared list.

ALTER TABLE page ADD COLUMN deleted_at timestamptz;
ALTER TABLE page ADD COLUMN deleted_by jsonb;
ALTER TABLE page ADD COLUMN restore_until timestamptz;
ALTER TABLE page ADD COLUMN review_by date;
ALTER TABLE page ADD COLUMN review_owner text CHECK (length(review_owner) <= 80);
ALTER TABLE page ADD CONSTRAINT page_tombstone_check CHECK ((deleted_at IS NULL) = (restore_until IS NULL));
CREATE INDEX page_restore_until ON page (restore_until) WHERE deleted_at IS NOT NULL;
