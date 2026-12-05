-- The documents index (docs/sessions.md, "Documents"; mail plan slice 14).
-- The account broker's documents reporter sends each Google account's
-- recently changed Drive files, every 15 minutes, as `documents.synced`
-- events in the company's standing session `documents:lab` (kind and origin
-- `documents`, never listed as work, for owners only: its events name a
-- founder's own account's files). The store keeps the latest 500 files per
-- account here, and answers them on GET /v1/documents, each row for the
-- audience its account allows: the company's default account for every
-- member, a founder's named account for owners alone. A file in a folder,
-- shared drive or label marked as holding customer data is kept without its
-- title. Never a word of a file: names, kinds, sizes, times and links only.
--
-- Additive. The two constraints only gain `documents`; they also name `mail`
-- (migration 059, reserved), so that whichever of the two is applied last
-- keeps the other's value; 059 must name `documents` for the same reason, and
-- so must any later migration that rewrites these lists (docs/migrations.md).

ALTER TABLE session DROP CONSTRAINT session_kind_check;
ALTER TABLE session ADD CONSTRAINT session_kind_check
    CHECK (kind IN ('fleet_task', 'schedule', 'review', 'machine_job', 'interactive', 'assistant', 'tracker', 'calendar', 'accounts', 'release',
                    'connections', 'wakes', 'call', 'keeper', 'pages', 'line', 'emoji', 'goals', 'events', 'mail', 'documents'));
ALTER TABLE work DROP CONSTRAINT work_origin_check;
ALTER TABLE work ADD CONSTRAINT work_origin_check
    CHECK (origin IN ('owner', 'lead', 'plane', 'schedule', 'machine', 'interactive', 'vector', 'tracker', 'calendar', 'accounts', 'release',
                      'connections', 'wakes', 'call', 'keeper', 'pages', 'line', 'emoji', 'goals', 'events', 'mail', 'documents'));

CREATE TABLE document_index (
    tenant_id      text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    account        text NOT NULL CHECK (account ~ '^[a-z][a-z0-9-]{0,30}$'),
    file_id        text NOT NULL CHECK (file_id ~ '^[A-Za-z0-9_-]{10,200}$'),
    source         text NOT NULL DEFAULT 'google_drive' CHECK (source IN ('google_drive')),
    title          text CHECK (length(title) BETWEEN 1 AND 200),
    mime           text NOT NULL CHECK (length(mime) BETWEEN 1 AND 100),
    bytes          bigint CHECK (bytes >= 0),
    modified_at    timestamptz NOT NULL,
    url            text CHECK (length(url) <= 300),
    shared_drive   boolean NOT NULL DEFAULT false,
    customer_data  boolean NOT NULL DEFAULT false,
    audience       text NOT NULL CHECK (audience IN ('members', 'owners')),
    digest         text NOT NULL CHECK (length(digest) = 64),
    session_id     text NOT NULL,
    seq            bigint NOT NULL CHECK (seq >= 1),
    synced_at      timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, account, file_id),
    -- A customer-marked file has no title, ever.
    CHECK (NOT customer_data OR title IS NULL),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);
CREATE INDEX document_index_newest ON document_index (tenant_id, account, modified_at DESC);

ALTER TABLE document_index ENABLE ROW LEVEL SECURITY;
CREATE POLICY document_index_own ON document_index TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON document_index FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON document_index TO sessions_app;
