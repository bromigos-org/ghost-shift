-- The company's icon (docs/sessions.md, "The company's icon"; the related change): one image per company, set by an owner (the
-- desktop's company settings, `bromigos assets icon`, or VECTOR from the asset library), read by its members; screens
-- draw it where the company shows and fall back to its letter when there is none. A small PNG, WebP or JPEG.
CREATE TABLE company_icon (
    tenant_id     text PRIMARY KEY REFERENCES tenant (id) ON DELETE CASCADE,
    content_type  text NOT NULL CHECK (content_type IN ('image/png', 'image/webp', 'image/jpeg')),
    data          bytea NOT NULL CHECK (octet_length(data) BETWEEN 1 AND 262144),
    sha256        text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    set_by        jsonb NOT NULL,
    updated_at    timestamptz NOT NULL
);
ALTER TABLE company_icon ENABLE ROW LEVEL SECURITY;
CREATE POLICY company_icon_own ON company_icon TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON company_icon FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON company_icon TO sessions_app;
