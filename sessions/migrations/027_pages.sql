-- Pages (docs/pages.md; docs/sessions.md, "Pages"): living pages and
-- dashboards an agent or a person makes for the company. A page is a row
-- here with every version kept; its widgets are data (a kind, a title, a
-- source, a map, options), never code the store runs. The store writes
-- `page.made`, `page.updated` and `page.data` itself, metadata only, in the
-- company's standing session `pages:lab` (kind `pages`), so pages ride the
-- change stream like every event.
--
-- `page_reading` holds what the account broker read for a page source (an
-- admin system's aggregates, held by the broker to the query's shape), per
-- source and parameters, the latest only. Never an event: the numbers stay
-- here, under the company's row-level security.
--
-- Additive. The two constraints below only gain values; they also name
-- `call` (migration 025) and `keeper` (026), so that whichever of these is
-- applied last keeps the others'. Same rules as 001: tenant_id on every row,
-- the same row-level policy, sessions_app may not delete.

ALTER TABLE session DROP CONSTRAINT session_kind_check;
ALTER TABLE session ADD CONSTRAINT session_kind_check
    CHECK (kind IN ('fleet_task', 'schedule', 'review', 'machine_job', 'interactive', 'assistant', 'tracker', 'calendar', 'accounts', 'release',
                    'connections', 'wakes', 'call', 'keeper', 'pages'));
ALTER TABLE work DROP CONSTRAINT work_origin_check;
ALTER TABLE work ADD CONSTRAINT work_origin_check
    CHECK (origin IN ('owner', 'lead', 'plane', 'schedule', 'machine', 'interactive', 'vector', 'tracker', 'calendar', 'accounts', 'release',
                      'connections', 'wakes', 'call', 'keeper', 'pages'));

CREATE TABLE page (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id          text NOT NULL CHECK (id ~ '^pg_[0-9a-hjkmnp-tv-z]{26}$'),
    anchor      text NOT NULL CHECK (length(anchor) <= 200),
    name        text NOT NULL CHECK (name ~ '^[a-z0-9][a-z0-9-]{0,59}$'),
    title       text NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
    home_kind   text NOT NULL CHECK (home_kind IN ('call', 'session', 'company')),
    home_ref    text CHECK (length(home_ref) <= 64),
    call_date   date,
    made_by     jsonb NOT NULL,
    audience    text NOT NULL DEFAULT 'members' CHECK (audience IN ('members', 'owners')),
    pinned      boolean NOT NULL DEFAULT false,
    version     integer NOT NULL CHECK (version >= 1),
    state       text NOT NULL CHECK (state IN ('making', 'final')),
    viewed_at   timestamptz,
    created_at  timestamptz NOT NULL,
    updated_at  timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, anchor)
);
CREATE INDEX page_updated ON page (tenant_id, updated_at DESC);
CREATE INDEX page_call ON page (tenant_id, call_date) WHERE call_date IS NOT NULL;

CREATE TABLE page_version (
    tenant_id    text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    page_id      text NOT NULL,
    number       integer NOT NULL CHECK (number >= 1),
    declaration  jsonb NOT NULL,
    sha256       text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    by_who       jsonb NOT NULL,
    why          text CHECK (length(why) <= 200),
    save_key     text NOT NULL CHECK (length(save_key) <= 120),
    session_id   text,
    seq          bigint,
    created_at   timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, page_id, number),
    UNIQUE (tenant_id, page_id, save_key),
    FOREIGN KEY (tenant_id, page_id) REFERENCES page (tenant_id, id)
);

CREATE TABLE page_reading (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    source      text NOT NULL CHECK (source ~ '^[a-z][a-z0-9_]{0,19}\.[a-z][a-z0-9_]{0,39}$'),
    params_sha  text NOT NULL CHECK (params_sha ~ '^[0-9a-f]{64}$'),
    params      jsonb NOT NULL,
    state       text NOT NULL CHECK (state IN ('ok', 'refused', 'failed', 'slow', 'over_budget', 'not_listed', 'not_allowed')),
    why         text CHECK (length(why) <= 200),
    data        jsonb,
    data_sha    text CHECK (data_sha ~ '^[0-9a-f]{64}$'),
    good_data   jsonb,
    good_at     timestamptz,
    as_of       timestamptz NOT NULL,
    ms          integer,
    PRIMARY KEY (tenant_id, source, params_sha)
);

-- The broker's registry of the sources it can read for this company:
-- names, parameters, the keys an answer may hold. Never a value.
CREATE TABLE page_source (
    tenant_id   text PRIMARY KEY REFERENCES tenant (id) ON DELETE CASCADE,
    registry    jsonb NOT NULL CHECK (jsonb_typeof(registry) = 'array' AND jsonb_array_length(registry) <= 200),
    digest      text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    synced_at   timestamptz NOT NULL
);

ALTER TABLE page ENABLE ROW LEVEL SECURITY;
ALTER TABLE page_version ENABLE ROW LEVEL SECURITY;
ALTER TABLE page_reading ENABLE ROW LEVEL SECURITY;
ALTER TABLE page_source ENABLE ROW LEVEL SECURITY;
CREATE POLICY page_own ON page TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY page_version_own ON page_version TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY page_reading_own ON page_reading TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY page_source_own ON page_source TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON page, page_version, page_reading, page_source FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON page, page_reading, page_source TO sessions_app;
GRANT SELECT, INSERT ON page_version TO sessions_app;
