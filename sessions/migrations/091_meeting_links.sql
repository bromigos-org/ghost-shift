-- Meeting links in the link graph (docs/sessions.md, "Links"; ticket 2133,
-- part 1 of control#2028).
--
-- A meeting, by the calendar event's keyed link (`calendar/<event>@<start>`,
-- as the call-prep job records it, docs/meetings.md), links to the Dossiers,
-- pages and Drive files that are its agenda before the call or its outcome
-- after it. They are `card_edge` rows like every link (068): the meeting is
-- the own end (`from_kind` meeting), the page or file the other end.
--
-- * node kinds gain `meeting` and `file` (a Drive file, by its id);
-- * link kinds gain `agenda` and `outcome`.
--
-- Additive: no row changes; each list keeps every value it had.

ALTER TABLE card_edge DROP CONSTRAINT card_edge_from_kind_check;
ALTER TABLE card_edge ADD CONSTRAINT card_edge_from_kind_check CHECK (from_kind IN ('card', 'ticket', 'pr', 'tracker', 'call', 'page', 'request',
    'decision', 'digest', 'line', 'event', 'ghost', 'meeting', 'file'));
ALTER TABLE card_edge DROP CONSTRAINT card_edge_kind_check;
ALTER TABLE card_edge ADD CONSTRAINT card_edge_kind_check CHECK (kind IN ('waits_on', 'blocks', 'part_of', 'origin', 'handed_off_from',
    'made_from', 'implements', 'discusses', 'decided_by', 'reported_in', 'triggered_by', 'forked_from', 'agenda', 'outcome'));
ALTER TABLE card_edge DROP CONSTRAINT card_edge_other_kind_check;
ALTER TABLE card_edge ADD CONSTRAINT card_edge_other_kind_check CHECK (other_kind IN ('card', 'ticket', 'pr', 'tracker', 'call', 'page', 'request',
    'decision', 'digest', 'line', 'event', 'ghost', 'meeting', 'file'));
