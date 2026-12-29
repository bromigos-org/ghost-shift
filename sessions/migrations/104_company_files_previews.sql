-- Company Files' previews and the files keeper's reasons (docs/sessions.md,
-- "Company Files").
--
-- `document_thumb`: one small preview image per Drive file of the index, which
-- the broker's thumbnail job fetched from Drive's own thumbnail with the
-- company's own Google connection and sent through the writers' port (never a
-- Google token or address reaches an app). Keyed by the index row's digest: a
-- file that changed is asked for again. `data` NULL is a "Drive has none" row,
-- so a file without a preview is not asked about at every pass. Never a row
-- for customer data, a credential file, a call's notes or a folder (the store
-- refuses them); a row whose file leaves the index goes with it (documents.py).
--
-- `document_note.reasons`: the keeper's few words for each group it put an
-- item in, in the order of `groups`, shown as the label's hint.

CREATE TABLE document_thumb (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    account       text NOT NULL CHECK (account ~ '^[a-z][a-z0-9-]{0,30}$'),
    file_id       text NOT NULL CHECK (file_id ~ '^[A-Za-z0-9_-]{10,200}$'),
    digest        text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    content_type  text CHECK (content_type IN ('image/png', 'image/jpeg', 'image/webp')),
    data          bytea CHECK (octet_length(data) BETWEEN 1 AND 65536),
    sha256        text CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    fetched_at    timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, account, file_id),
    CHECK ((data IS NULL) = (content_type IS NULL) AND (data IS NULL) = (sha256 IS NULL))
);

ALTER TABLE document_thumb ENABLE ROW LEVEL SECURITY;
CREATE POLICY document_thumb_own ON document_thumb TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON document_thumb FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON document_thumb TO sessions_app;

ALTER TABLE document_note ADD COLUMN reasons text[] NOT NULL DEFAULT '{}' CHECK (cardinality(reasons) <= 3);
