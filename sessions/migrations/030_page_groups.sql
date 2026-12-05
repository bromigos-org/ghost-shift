-- Groups of pages (docs/pages.md, "Groups"): a company's pages gathered by
-- topic, by a series of calls, or by hand, pinned or not, each group itself
-- listed and opened like a page. A group holds pages it names (`page_group_member`,
-- in their order) and, with `match`, every page of the company whose topics
-- or call it matches. Additive; same rules as 001.

CREATE TABLE page_group (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id          text NOT NULL CHECK (id ~ '^pgg_[0-9a-hjkmnp-tv-z]{26}$'),
    name        text NOT NULL CHECK (name ~ '^[a-z0-9][a-z0-9-]{0,59}$'),
    title       text NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
    kind        text NOT NULL CHECK (kind IN ('topic', 'series', 'set')),
    about       text CHECK (length(about) <= 200),
    match       jsonb NOT NULL DEFAULT '{}',
    pinned      boolean NOT NULL DEFAULT false,
    made_by     jsonb NOT NULL,
    save_key    text NOT NULL CHECK (length(save_key) <= 120),
    created_at  timestamptz NOT NULL,
    updated_at  timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, name)
);

CREATE TABLE page_group_member (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    group_id   text NOT NULL,
    page_id    text NOT NULL,
    position   integer NOT NULL CHECK (position >= 1),
    added_by   jsonb NOT NULL,
    added_at   timestamptz NOT NULL,
    removed_at timestamptz,
    PRIMARY KEY (tenant_id, group_id, page_id),
    FOREIGN KEY (tenant_id, group_id) REFERENCES page_group (tenant_id, id),
    FOREIGN KEY (tenant_id, page_id) REFERENCES page (tenant_id, id)
);

ALTER TABLE page_group ENABLE ROW LEVEL SECURITY;
ALTER TABLE page_group_member ENABLE ROW LEVEL SECURITY;
CREATE POLICY page_group_own ON page_group TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY page_group_member_own ON page_group_member TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON page_group, page_group_member FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON page_group, page_group_member TO sessions_app;
