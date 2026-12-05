-- A page whose home is a tracker item's work says so on that item
-- (docs/pages.md, "Links"; the related change): the account broker adds one keyed
-- link, "Live page: <title>", through the tracker route it already uses, and
-- tells the store it did: the item's ref and when. Additive.

ALTER TABLE page ADD COLUMN tracker_link jsonb;
