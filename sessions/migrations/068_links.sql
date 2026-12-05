-- The link graph (docs/sessions.md, "Card edges" and "Links"; the related change).
--
-- One graph per company, `card_edge` (063), grown to hold every link, not
-- only a card's: a Dossier made from a call's line, a pull request that
-- implements a tracker item, a digest that reported a ticket, an event that
-- triggered a card, a Dossier forked from another. An edge's own end is a
-- card (`session_id`, as before) or, new here, any other reference
-- (`from_kind`, `from_ref`): exactly one of the two. The other end is as it
-- was, with more kinds of node.
--
-- * kinds gain made_from, implements, discusses, decided_by, reported_in,
--   triggered_by and forked_from;
-- * the other end (and the new own end) may also be a card by its session
--   (`card`), a pull request (`pr`), a decision, a digest, a post in a
--   channel (`line`) or an event on the bus;
-- * a person may link too (`by_kind` person) and take a link back
--   (`removed_at`, `removed_by`: the row stays).
--
-- The primary key becomes a row id; the old key stays as a unique index, so
-- the tick's and a ghost's upserts on a card's edge infer it as before (a
-- row with no card never meets them: nulls are distinct). Additive: no row
-- changes; every existing edge keeps its card.

ALTER TABLE card_edge ADD COLUMN id bigserial;
ALTER TABLE card_edge DROP CONSTRAINT card_edge_pkey;
ALTER TABLE card_edge ADD PRIMARY KEY (tenant_id, id);
ALTER TABLE card_edge ALTER COLUMN session_id DROP NOT NULL;
CREATE UNIQUE INDEX card_edge_card ON card_edge (tenant_id, session_id, kind, other_kind, other_ref);

ALTER TABLE card_edge ADD COLUMN from_kind text CHECK (from_kind IN ('card', 'ticket', 'pr', 'tracker', 'call', 'page', 'request', 'decision',
                                                                     'digest', 'line', 'event', 'ghost'));
ALTER TABLE card_edge ADD COLUMN from_ref text CHECK (length(from_ref) BETWEEN 1 AND 120);
ALTER TABLE card_edge ADD COLUMN removed_by text CHECK (length(removed_by) BETWEEN 1 AND 80);
ALTER TABLE card_edge ADD CONSTRAINT card_edge_one_own_end
    CHECK ((session_id IS NOT NULL AND from_kind IS NULL AND from_ref IS NULL) OR (session_id IS NULL AND from_kind IS NOT NULL AND from_ref IS NOT NULL));
CREATE UNIQUE INDEX card_edge_ref ON card_edge (tenant_id, from_kind, from_ref, kind, other_kind, other_ref);
CREATE INDEX card_edge_from ON card_edge (tenant_id, from_kind, from_ref) WHERE from_ref IS NOT NULL AND removed_at IS NULL;
CREATE INDEX card_edge_to ON card_edge (tenant_id, other_kind, other_ref) WHERE removed_at IS NULL;

ALTER TABLE card_edge DROP CONSTRAINT card_edge_kind_check;
ALTER TABLE card_edge ADD CONSTRAINT card_edge_kind_check CHECK (kind IN ('waits_on', 'blocks', 'part_of', 'origin', 'handed_off_from',
    'made_from', 'implements', 'discusses', 'decided_by', 'reported_in', 'triggered_by', 'forked_from'));
ALTER TABLE card_edge DROP CONSTRAINT card_edge_other_kind_check;
ALTER TABLE card_edge ADD CONSTRAINT card_edge_other_kind_check CHECK (other_kind IN ('card', 'ticket', 'pr', 'tracker', 'call', 'page', 'request',
    'decision', 'digest', 'line', 'event', 'ghost'));
ALTER TABLE card_edge DROP CONSTRAINT card_edge_by_kind_check;
ALTER TABLE card_edge ADD CONSTRAINT card_edge_by_kind_check CHECK (by_kind IN ('tick', 'ghost', 'lead', 'person'));

GRANT USAGE ON SEQUENCE card_edge_id_seq TO sessions_app;
