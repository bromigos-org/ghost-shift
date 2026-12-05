-- The Progress pieces' highlights (docs/sessions.md, "Progress"; migration 078).
-- The highlights schedule (kind `highlights`, docs/schedules.md) reads each larger
-- piece of work that moved since its last highlights, writes up to three plain-
-- language highlights for it on the lab's model, each citing the pull requests it
-- speaks of, and sends them back through its session grant. The roll-up and a
-- piece's page read these first and fall back to the merged changes' titles.
-- One row a piece: the newest words replace the last. Display only.
CREATE TABLE piece_highlight (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    piece       text NOT NULL CHECK (piece ~ '^(module:[A-Z0-9]{1,12}:[0-9A-Za-z-]{1,64}|project:[A-Za-z0-9][A-Za-z0-9._-]{0,99})$'),
    highlights  jsonb NOT NULL CHECK (jsonb_typeof(highlights) = 'array' AND jsonb_array_length(highlights) <= 3),
    next_words  text CHECK (length(next_words) BETWEEN 1 AND 200),
    as_of       timestamptz NOT NULL,
    written_by  text NOT NULL CHECK (length(written_by) BETWEEN 1 AND 200),
    written_at  timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, piece)
);
ALTER TABLE piece_highlight ENABLE ROW LEVEL SECURITY;
CREATE POLICY piece_highlight_own ON piece_highlight TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON piece_highlight FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON piece_highlight TO sessions_app;
