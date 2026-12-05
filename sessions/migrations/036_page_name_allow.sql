-- Names a company keeps (docs/pages.md, "Names are not kept"): the store
-- takes personal names out of the free text Pages keeps, except the
-- company's own people, its ghosts, VECTOR and the names here, which an
-- owner marked as the company's own. Additive; same rules as 001. Rewrites
-- no shared list.

CREATE TABLE page_name_allow (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    name        text NOT NULL CHECK (name ~ '^[a-z][a-z''’-]{1,39}$'),
    allowed_by  jsonb NOT NULL,
    allowed_at  timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, name)
);

ALTER TABLE page_name_allow ENABLE ROW LEVEL SECURITY;
CREATE POLICY page_name_allow_own ON page_name_allow TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON page_name_allow FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON page_name_allow TO sessions_app;
