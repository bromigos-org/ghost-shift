-- Comments on a page (docs/pages.md, "Comments"): anchored to a widget's
-- id (or the whole page), on the version they were written on, in threads
-- one reply deep, open or resolved. A comment whose widget is no longer on
-- the page shows its anchor as gone, with the version it was written on.
-- The way people review and steer VECTOR from the page. Additive; same
-- rules as 001. Rewrites no shared list.

CREATE TABLE page_comment (
    tenant_id    text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    page_id      text NOT NULL,
    number       integer NOT NULL CHECK (number >= 1),
    parent       integer CHECK (parent >= 1 AND parent < number),
    widget_id    text CHECK (widget_id ~ '^[a-z][a-z0-9_-]{0,39}$'),
    version      integer NOT NULL CHECK (version >= 1),
    by_who       jsonb NOT NULL,
    body         text NOT NULL CHECK (length(body) BETWEEN 1 AND 2000),
    to_vector    boolean NOT NULL DEFAULT false,
    state        text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'resolved')),
    direction_id text,
    save_key     text NOT NULL CHECK (length(save_key) <= 120),
    created_at   timestamptz NOT NULL,
    resolved_at  timestamptz,
    resolved_by  jsonb,
    PRIMARY KEY (tenant_id, page_id, number),
    UNIQUE (tenant_id, page_id, save_key),
    FOREIGN KEY (tenant_id, page_id) REFERENCES page (tenant_id, id),
    FOREIGN KEY (tenant_id, page_id, version) REFERENCES page_version (tenant_id, page_id, number)
);

ALTER TABLE page_comment ENABLE ROW LEVEL SECURITY;
CREATE POLICY page_comment_own ON page_comment TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON page_comment FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON page_comment TO sessions_app;
