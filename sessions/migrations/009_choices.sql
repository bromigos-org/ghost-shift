-- A person's choice on a card (docs/sessions.md, "Choices"; the design in
-- docs/ticket-style.md, "Beyond tickets"): try again, try again narrower,
-- hand to the coordinator, drop. Made from the one route every surface uses,
-- only for a choice the card offers right now, and carried out by the tick,
-- which writes what came of it back here. The brief and the reason are the
-- person's own words: on this row, never in an event. Same rules as 001:
-- tenant_id on every row, the same row-level policy, sessions_app may not
-- delete.

CREATE TABLE choice (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id            text NOT NULL CHECK (id ~ '^cho_[0-9a-hjkmnp-tv-z]{26}$'),
    sub           text NOT NULL CHECK (length(sub) BETWEEN 1 AND 128),
    choice_key    text NOT NULL CHECK (choice_key ~ '^[0-9a-f]{32}$'),
    session_id    text NOT NULL,
    kind          text NOT NULL CHECK (kind IN ('retry', 'retry_narrow', 'handoff', 'drop')),
    -- Class sensitive: the person's own words.
    brief         text CHECK (length(brief) <= 300),
    surface       text,
    seq           bigint NOT NULL CHECK (seq >= 1),
    tenant_seq    bigint NOT NULL CHECK (tenant_seq >= 1),
    state         text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'done', 'refused')),
    line          text CHECK (length(line) <= 200),
    created_at    timestamptz NOT NULL,
    updated_at    timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, sub, choice_key),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);
CREATE INDEX choice_seq ON choice (tenant_id, tenant_seq);
CREATE UNIQUE INDEX choice_one_queued ON choice (tenant_id, session_id) WHERE state = 'queued';

ALTER TABLE choice ENABLE ROW LEVEL SECURITY;
CREATE POLICY choice_own ON choice TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON choice FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON choice TO sessions_app;

-- The Lab board acts for its signed-in owner too (a surface like the others).
ALTER TABLE presence DROP CONSTRAINT presence_surface_check;
ALTER TABLE presence ADD CONSTRAINT presence_surface_check CHECK (surface IN ('phone', 'watch', 'desktop', 'tui', 'cli', 'board'));
