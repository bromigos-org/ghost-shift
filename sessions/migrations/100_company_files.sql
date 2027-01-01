-- Company Files (docs/sessions.md, "Company Files"):
-- every company's files in one place, grouped for people by the files keeper.
--
-- The documents index (065) gains each file's first parent folder, whether the
-- row is a folder (kept so a file's place reads as folder names, never listed
-- as a file) and when the file was made. The broker's files keeper sends, as
-- `documents.kept` in `documents:lab`, its smart groups and one note per item:
-- a line saying what it is, its groups, whether it is important and whether it
-- is an archive candidate (old, superseded, unused). People rename, pin and
-- hide groups, and pin, mark important or keep an item; the keeper never
-- writes over a person's mark. The broker's archive job moves due candidates
-- into an "Archive" folder in the same Drive (move only, never a delete) and
-- sends every result as `documents.archived`, kept here as the archive log.
--
-- Additive: no list of kinds or origins changes. Never a word of a file is
-- kept but the keeper's one line, which the company's own agents wrote.

ALTER TABLE document_index ADD COLUMN parent text CHECK (parent ~ '^[A-Za-z0-9_-]{10,200}$');
ALTER TABLE document_index ADD COLUMN folder boolean NOT NULL DEFAULT false;
ALTER TABLE document_index ADD COLUMN created_at timestamptz;
CREATE INDEX document_index_folders ON document_index (tenant_id, account) WHERE folder;

CREATE TABLE document_group (
    tenant_id    text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    group_id     text NOT NULL CHECK (group_id ~ '^[a-z0-9][a-z0-9-]{0,39}$'),
    kind         text NOT NULL CHECK (kind IN ('part', 'project', 'meeting')),
    name         text NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
    about        text CHECK (length(about) <= 200),
    icon         text CHECK (icon ~ '^[a-z]{1,20}$'),
    proposed_by  text NOT NULL CHECK (proposed_by IN ('keeper', 'person')),
    renamed      text CHECK (length(renamed) BETWEEN 1 AND 60),
    pinned       boolean NOT NULL DEFAULT false,
    hidden       boolean NOT NULL DEFAULT false,
    updated_by   text NOT NULL CHECK (length(updated_by) BETWEEN 1 AND 255),
    updated_at   timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, group_id)
);

CREATE TABLE document_note (
    tenant_id      text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    source         text NOT NULL CHECK (source IN ('google_drive', 'page', 'call')),
    account        text NOT NULL CHECK (account = '' OR account ~ '^[a-z][a-z0-9-]{0,30}$'),
    item_id        text NOT NULL CHECK (item_id ~ '^[A-Za-z0-9_:-]{3,200}$'),
    digest         text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    what           text CHECK (length(what) <= 160),
    groups         text[] NOT NULL DEFAULT '{}' CHECK (cardinality(groups) <= 3),
    important      boolean NOT NULL DEFAULT false,
    important_why  text CHECK (length(important_why) <= 140),
    archive        boolean NOT NULL DEFAULT false,
    archive_why    text CHECK (length(archive_why) <= 140),
    noted_at       timestamptz NOT NULL,
    by             text NOT NULL CHECK (by IN ('keeper')),
    PRIMARY KEY (tenant_id, source, account, item_id),
    CHECK ((source = 'google_drive') = (account <> ''))
);
CREATE INDEX document_note_archive ON document_note (tenant_id, account, noted_at) WHERE archive;

CREATE TABLE document_mark (
    tenant_id      text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    source         text NOT NULL CHECK (source IN ('google_drive', 'page', 'call')),
    account        text NOT NULL CHECK (account = '' OR account ~ '^[a-z][a-z0-9-]{0,30}$'),
    item_id        text NOT NULL CHECK (item_id ~ '^[A-Za-z0-9_:-]{3,200}$'),
    pinned         boolean NOT NULL DEFAULT false,
    important      boolean,
    keep           boolean NOT NULL DEFAULT false,
    groups_add     text[] NOT NULL DEFAULT '{}' CHECK (cardinality(groups_add) <= 10),
    groups_remove  text[] NOT NULL DEFAULT '{}' CHECK (cardinality(groups_remove) <= 10),
    by             text NOT NULL CHECK (length(by) BETWEEN 1 AND 255),
    at             timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, source, account, item_id),
    CHECK ((source = 'google_drive') = (account <> ''))
);

CREATE TABLE document_archive_log (
    tenant_id    text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id           bigserial,
    account      text NOT NULL CHECK (account ~ '^[a-z][a-z0-9-]{0,30}$'),
    file_id      text NOT NULL CHECK (file_id ~ '^[A-Za-z0-9_-]{10,200}$'),
    title        text CHECK (length(title) BETWEEN 1 AND 200),
    from_parent  text CHECK (length(from_parent) <= 400),
    to_folder    text NOT NULL CHECK (to_folder ~ '^[A-Za-z0-9_-]{10,200}$'),
    result       text NOT NULL CHECK (result IN ('moved', 'refused', 'skipped')),
    reason       text CHECK (length(reason) <= 80),
    at           timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, id)
);
CREATE INDEX document_archive_log_file ON document_archive_log (tenant_id, account, file_id);
CREATE INDEX document_archive_log_newest ON document_archive_log (tenant_id, at DESC);

ALTER TABLE document_group ENABLE ROW LEVEL SECURITY;
CREATE POLICY document_group_own ON document_group TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON document_group FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON document_group TO sessions_app;

ALTER TABLE document_note ENABLE ROW LEVEL SECURITY;
CREATE POLICY document_note_own ON document_note TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON document_note FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON document_note TO sessions_app;

ALTER TABLE document_mark ENABLE ROW LEVEL SECURITY;
CREATE POLICY document_mark_own ON document_mark TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON document_mark FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON document_mark TO sessions_app;

ALTER TABLE document_archive_log ENABLE ROW LEVEL SECURITY;
CREATE POLICY document_archive_log_own ON document_archive_log TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON document_archive_log FROM PUBLIC;
GRANT SELECT, INSERT ON document_archive_log TO sessions_app;
-- The log stays as written; only a title goes, when its file's folder is closed by its name (documents.py).
GRANT UPDATE (title) ON document_archive_log TO sessions_app;
GRANT USAGE ON SEQUENCE document_archive_log_id_seq TO sessions_app;
