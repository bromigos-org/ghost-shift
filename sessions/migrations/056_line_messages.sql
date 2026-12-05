-- Messages in a company's channels (docs/sessions.md, "Messages in a channel"):
-- a founder's message to a line of work, to the company's General channel or
-- about a goal; the answers to it; and the posts the lead, a ghost or a
-- scheduled job make there unasked, with pages attached.
--
-- * direction gains where it goes (`target_kind`, `target_ref`), to whom
--   (`to_ghost`, a roster id; none means the lead) and its links (`links`,
--   up to ten https addresses). Like its text, the links are class
--   sensitive: on the row, never in an event. A direction with no target is
--   the owner's word to VECTOR, as before.
-- * direction_answer: an answer to one direction, from the lead or the
--   ghost it named, with what it did (`did`: a ticket, a page, a steer or an
--   answer in words). Its text is class sensitive too.
-- * line_post: a post nobody asked for, made by the lead (`vector`), a
--   ghost or a scheduled job (`job`) through its grant, into a line's
--   channel or General, with up to three pages attached (`attachments`:
--   page ids; the reads fill in each page's title and version).
-- * reaction: one emoji on an item of a channel (a founder's message, a
--   post, an answer) or of a ghost's work thread (a message), by a person,
--   the lead (`vector`), a ghost or a job: one of a fixed set, by code point
--   (`1f44d`), with room for the product's own marks later (`mark:<name>`,
--   never an uploaded image). One of a kind per author per item, and an
--   agent's one reaction per item at most (the partial index): reactions are
--   signals, never a conversation between agents.
-- * session kind and work origin `line`: a line's own standing session
--   (anchor `line:<key>`, or `company:general`), never listed as work.
--
-- Additive. Each row under its tenant's row-level policy; sessions_app may
-- insert and read, and the clock empties the words after the tenant's
-- sensitive_days; never delete, but for a reaction its author takes back.

ALTER TABLE direction ADD COLUMN target_kind text CHECK (target_kind IN ('line', 'company', 'goal'));
ALTER TABLE direction ADD COLUMN target_ref text CHECK (length(target_ref) BETWEEN 1 AND 64);
ALTER TABLE direction ADD COLUMN to_ghost text CHECK (to_ghost ~ '^[a-z][a-z0-9_]{0,47}$');
ALTER TABLE direction ADD COLUMN links jsonb;
ALTER TABLE direction ADD COLUMN role text CHECK (role IN ('owner', 'member'));
ALTER TABLE direction ADD CONSTRAINT direction_target_whole CHECK ((target_kind IS NULL) = (target_ref IS NULL));
CREATE INDEX direction_target ON direction (tenant_id, target_kind, target_ref, created_at);

CREATE TABLE direction_answer (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    direction_id  text NOT NULL,
    answer_key    text NOT NULL CHECK (answer_key ~ '^[a-z0-9][a-z0-9._-]{0,63}$'),
    by_kind       text NOT NULL CHECK (by_kind IN ('vector', 'ghost')),
    by_id         text NOT NULL CHECK (length(by_id) BETWEEN 1 AND 80),
    -- Class sensitive: the answer's words, emptied (NULL) after the tenant's sensitive_days.
    text          text CHECK (length(text) BETWEEN 1 AND 4000),
    did           jsonb,
    session_id    text,
    seq           bigint,
    created_at    timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, direction_id, answer_key),
    FOREIGN KEY (tenant_id, direction_id) REFERENCES direction (tenant_id, id)
);

CREATE TABLE line_post (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id            text NOT NULL CHECK (id ~ '^pst_[0-9a-hjkmnp-tv-z]{26}$'),
    post_key      text NOT NULL CHECK (post_key ~ '^[a-z0-9][a-z0-9._-]{0,63}$'),
    target_kind   text NOT NULL CHECK (target_kind IN ('line', 'company')),
    target_ref    text NOT NULL CHECK (length(target_ref) BETWEEN 1 AND 64),
    by_kind       text NOT NULL CHECK (by_kind IN ('vector', 'ghost', 'job')),
    by_id         text NOT NULL CHECK (length(by_id) BETWEEN 1 AND 80),
    -- Class sensitive: the post's words, emptied (NULL) after the tenant's sensitive_days.
    text          text CHECK (length(text) BETWEEN 1 AND 2000),
    text_sha256   text NOT NULL CHECK (text_sha256 ~ '^[0-9a-f]{64}$'),
    attachments   jsonb NOT NULL DEFAULT '[]'::jsonb,
    reply_to      text,
    session_id    text NOT NULL,
    seq           bigint NOT NULL CHECK (seq >= 1),
    created_at    timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, by_kind, by_id, post_key),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);
CREATE INDEX line_post_target ON line_post (tenant_id, target_kind, target_ref, created_at);

CREATE TABLE reaction (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    item_kind     text NOT NULL CHECK (item_kind IN ('message', 'post', 'answer', 'thread')),
    item_id       text NOT NULL CHECK (length(item_id) BETWEEN 1 AND 120),
    by_kind       text NOT NULL CHECK (by_kind IN ('person', 'vector', 'ghost', 'job')),
    by_id         text NOT NULL CHECK (length(by_id) BETWEEN 1 AND 128),
    emoji         text NOT NULL CHECK (emoji ~ '^([0-9a-f]{4,5}(-[0-9a-f]{4,5}){0,7}|mark:[a-z][a-z0-9-]{0,30})$'),
    session_id    text NOT NULL,
    created_at    timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, item_kind, item_id, by_kind, by_id, emoji)
);
-- An agent reacts at most once to an item, whatever the emoji.
CREATE UNIQUE INDEX reaction_agent_once ON reaction (tenant_id, item_kind, item_id, by_kind, by_id) WHERE by_kind <> 'person';
CREATE INDEX reaction_item ON reaction (tenant_id, item_kind, item_id);

ALTER TABLE session DROP CONSTRAINT session_kind_check;
ALTER TABLE session ADD CONSTRAINT session_kind_check
    CHECK (kind IN ('fleet_task', 'schedule', 'review', 'machine_job', 'interactive', 'assistant', 'tracker', 'calendar', 'accounts', 'release',
                    'connections', 'wakes', 'call', 'keeper', 'pages', 'line'));
ALTER TABLE work DROP CONSTRAINT work_origin_check;
ALTER TABLE work ADD CONSTRAINT work_origin_check
    CHECK (origin IN ('owner', 'lead', 'plane', 'schedule', 'machine', 'interactive', 'vector', 'tracker', 'calendar', 'accounts', 'release',
                      'connections', 'wakes', 'call', 'keeper', 'pages', 'line'));

ALTER TABLE direction_answer ENABLE ROW LEVEL SECURITY;
ALTER TABLE line_post ENABLE ROW LEVEL SECURITY;
ALTER TABLE reaction ENABLE ROW LEVEL SECURITY;
CREATE POLICY direction_answer_own ON direction_answer TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY line_post_own ON line_post TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY reaction_own ON reaction TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON direction_answer, line_post, reaction FROM PUBLIC;
-- UPDATE only for the clock that empties their words after sensitive_days.
GRANT SELECT, INSERT, UPDATE ON direction_answer, line_post TO sessions_app;
-- A reaction is taken back by its author: the one table here a row leaves.
GRANT SELECT, INSERT, DELETE ON reaction TO sessions_app;
