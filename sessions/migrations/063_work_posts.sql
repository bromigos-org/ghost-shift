-- The ghosts' work as conversation in the company's channels, and the cards'
-- edges (docs/sessions.md, "Work in the channels" and "Card edges").
--
-- * line_post gains what a work post is: its thread (`thread_key`, the
--   ticket as `<repo>#<n>` or a tracker ref; one thread per ticket per
--   channel, its first post the root every later one replies to), its kind
--   (`work_kind`: started, plan, step, note, pr, review, fixing, merged,
--   closed, stuck, handoff, ruling, consult, message, status), to whom it is
--   addressed (`to_kind` and `to_ghost`: a ghost by roster id, or VECTOR),
--   its links (`links`: https addresses and app links, each with its kind
--   and title), the rest of its record (`work`: the ticket, the pull
--   request, the session, the renders attached) and its state: `posted`,
--   or `capped` (over the per-ticket hourly cap: kept so its key is never
--   posted later, and never read). A post made before this has none of
--   them and reads as before.
-- * card_edge: one edge of a card (a session): what it waits on, what it
--   blocks, what it is part of (a split), where it came from (a call, a
--   Dossier, a request) and whom it was handed off from (the ladder). The
--   other end is a ticket (`<repo>#<n>`, with its session when it has one),
--   a tracker ref, a call's line, a page or a request. Written by the tick
--   (`by_kind` tick: each pass says which cards it read whole, and an edge
--   of the tick's that a later pass of that card no longer names is
--   removed, `removed_at`), by a ghost through its grant on its own card
--   (`ghost`, never removed by the tick), or by the lead. Never deleted.
--
-- Additive. Each row under its tenant's row-level policy; sessions_app may
-- insert, read and update.

ALTER TABLE line_post ADD COLUMN thread_key text CHECK (thread_key ~ '^[A-Za-z0-9._-]{1,100}#[0-9]{1,9}$' OR thread_key ~ '^[A-Z0-9]{1,12}-[0-9]{1,9}$');
ALTER TABLE line_post ADD COLUMN work_kind text CHECK (work_kind IN ('started', 'plan', 'step', 'note', 'pr', 'review', 'fixing', 'merged', 'closed',
                                                                    'stuck', 'handoff', 'ruling', 'consult', 'message', 'status'));
ALTER TABLE line_post ADD COLUMN to_kind text CHECK (to_kind IN ('ghost', 'vector'));
ALTER TABLE line_post ADD COLUMN to_ghost text CHECK (to_ghost ~ '^[a-z][a-z0-9_]{0,47}$');
ALTER TABLE line_post ADD COLUMN links jsonb;
ALTER TABLE line_post ADD COLUMN work jsonb;
ALTER TABLE line_post ADD COLUMN state text NOT NULL DEFAULT 'posted' CHECK (state IN ('posted', 'capped'));
CREATE INDEX line_post_thread ON line_post (tenant_id, target_kind, target_ref, thread_key, created_at) WHERE thread_key IS NOT NULL;

CREATE TABLE card_edge (
    tenant_id      text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    session_id     text NOT NULL,
    kind           text NOT NULL CHECK (kind IN ('waits_on', 'blocks', 'part_of', 'origin', 'handed_off_from')),
    other_kind     text NOT NULL CHECK (other_kind IN ('ticket', 'tracker', 'call', 'page', 'request', 'ghost')),
    other_ref      text NOT NULL CHECK (length(other_ref) BETWEEN 1 AND 120),
    other_session  text CHECK (other_session ~ '^ses_[0-9a-hjkmnp-tv-z]{26}$'),
    title          text CHECK (length(title) BETWEEN 1 AND 120),
    why            text CHECK (length(why) BETWEEN 1 AND 300),
    by_kind        text NOT NULL CHECK (by_kind IN ('tick', 'ghost', 'lead')),
    by_id          text CHECK (length(by_id) BETWEEN 1 AND 80),
    source         text CHECK (source IN ('plane', 'linear', 'issue', 'split', 'ladder', 'call', 'page', 'request', 'ghost', 'lead')),
    created_at     timestamptz NOT NULL,
    seen_at        timestamptz NOT NULL,
    removed_at     timestamptz,
    PRIMARY KEY (tenant_id, session_id, kind, other_kind, other_ref),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);
CREATE INDEX card_edge_other ON card_edge (tenant_id, other_session) WHERE other_session IS NOT NULL AND removed_at IS NULL;
CREATE INDEX card_edge_live ON card_edge (tenant_id, session_id) WHERE removed_at IS NULL;

ALTER TABLE card_edge ENABLE ROW LEVEL SECURITY;
CREATE POLICY card_edge_own ON card_edge TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON card_edge FROM PUBLIC;
-- UPDATE for a pass that no longer names an edge (removed_at) and for one it names again (seen_at).
GRANT SELECT, INSERT, UPDATE ON card_edge TO sessions_app;
