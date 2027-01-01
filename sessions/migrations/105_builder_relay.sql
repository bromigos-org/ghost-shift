-- The owner asks for a builder in BRODEC (docs/sessions.md, "Asking in
-- BRODEC"; `POST /v1/relay/builder`). The BRODEC bridge hands the store a
-- command typed in the owner's own chat with VECTOR, under the Matrix event's id.
--
-- `via`: how the ask came, `brodec-dm`; NULL for one made in the app or by a
-- writer. `evidence`: the room and the event it came from, and a checksum of
-- what it asked, so the same event is never used for anything else. Never in a
-- list, an event or a log line.
--
-- `builder.tracker`: which tracker a builder's card is in, since two trackers
-- may have an item of one number: each may then have a builder of its own, and
-- a steer or a stop can tell them apart. NULL for a ghost's card, and for a
-- builder from before this. Three columns, no shared list.
ALTER TABLE builder ADD COLUMN tracker text CHECK (tracker IN ('plane', 'linear'));
DROP INDEX builder_one_open;
CREATE UNIQUE INDEX builder_one_open ON builder (tenant_id, card, COALESCE(tracker, '')) WHERE ended_at IS NULL;
ALTER TABLE builder_ask ADD COLUMN via text CHECK (via IN ('brodec-dm'));
ALTER TABLE builder_ask ADD COLUMN evidence jsonb;
ALTER TABLE builder_ask ADD CONSTRAINT builder_ask_relayed CHECK ((via IS NULL) = (evidence IS NULL));
