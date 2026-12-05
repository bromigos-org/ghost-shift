-- The session store's first schema (docs/sessions.md, "Data model").
--
-- Run by the store at start, as the database's owner role (`sessions`), in
-- one transaction, once (schema_migrations). Every request runs as the role
-- `sessions_app` (SET LOCAL ROLE), which is not the owner, has no BYPASSRLS,
-- may not delete, and sees only the rows of the tenant named by
-- `SET LOCAL app.tenant`. Without that setting it sees nothing and can write
-- nothing. The role itself is made by the database's first-start script
-- (infrastructure helm/session-store), not here: making roles needs more than the
-- owner has.

CREATE TABLE tenant (
    id              text PRIMARY KEY CHECK (id ~ '^tnt_[0-9a-hjkmnp-tv-z]{26}$'),
    slug            text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9-]{0,40}$'),
    retention       jsonb NOT NULL DEFAULT '{}'::jsonb,
    next_short      bigint NOT NULL DEFAULT 1 CHECK (next_short >= 1),
    last_tenant_seq bigint NOT NULL DEFAULT 0 CHECK (last_tenant_seq >= 0),
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE member (
    tenant_id text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    sub       text NOT NULL CHECK (length(sub) BETWEEN 1 AND 128),
    role      text NOT NULL CHECK (role IN ('owner', 'member', 'viewer')),
    PRIMARY KEY (tenant_id, sub)
);

CREATE TABLE work (
    tenant_id      text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id             text NOT NULL CHECK (id ~ '^wrk_[0-9a-hjkmnp-tv-z]{26}$'),
    title          text NOT NULL DEFAULT '' CHECK (length(title) <= 120),
    origin         text NOT NULL CHECK (origin IN ('owner', 'lead', 'plane', 'schedule', 'machine', 'interactive', 'vector')),
    goal_quote     text CHECK (length(goal_quote) <= 500),
    acceptance_ref text CHECK (length(acceptance_ref) <= 300),
    created_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);

CREATE TABLE session (
    tenant_id         text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id                text NOT NULL CHECK (id ~ '^ses_[0-9a-hjkmnp-tv-z]{26}$'),
    work_id           text NOT NULL,
    kind              text NOT NULL CHECK (kind IN ('fleet_task', 'schedule', 'review', 'machine_job', 'interactive', 'assistant')),
    anchor            text,
    short_id          bigint NOT NULL,
    snapshot          jsonb NOT NULL DEFAULT '{}'::jsonb,
    last_seq          bigint NOT NULL DEFAULT 0 CHECK (last_seq >= 0),
    ghost             jsonb,
    capabilities      jsonb NOT NULL DEFAULT '{}'::jsonb,
    endpoint          jsonb,
    parent_session_id text,
    opened_at         timestamptz NOT NULL,
    closed_at         timestamptz,
    updated_at        timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, short_id),
    UNIQUE (tenant_id, anchor),
    FOREIGN KEY (tenant_id, work_id) REFERENCES work (tenant_id, id)
);
CREATE INDEX session_updated ON session (tenant_id, updated_at DESC, id DESC);

CREATE TABLE attempt (
    tenant_id           text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id                  text NOT NULL CHECK (id ~ '^att_[0-9a-hjkmnp-tv-z]{26}$'),
    session_id          text NOT NULL,
    native              text NOT NULL,
    mode                text,
    engine              text,
    model               text,
    account             text,
    revision            text,
    started_at          timestamptz,
    ended_at            timestamptz,
    outcome             text,
    limits              jsonb,
    used                jsonb,
    previous_attempt_id text,
    created_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, session_id, native),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);

CREATE TABLE provider_ref (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    provider    text NOT NULL,
    native_kind text NOT NULL,
    native_id   text NOT NULL,
    entity_type text NOT NULL CHECK (entity_type IN ('work', 'session', 'attempt')),
    entity_id   text NOT NULL,
    confidence  text NOT NULL CHECK (confidence IN ('exact', 'proposed')),
    display     text,
    url         text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, provider, native_kind, native_id)
);
CREATE INDEX provider_ref_display ON provider_ref (tenant_id, provider, lower(display));
CREATE INDEX provider_ref_entity ON provider_ref (tenant_id, entity_id);

CREATE TABLE event (
    tenant_id      text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    session_id     text NOT NULL,
    seq            bigint NOT NULL CHECK (seq >= 1),
    event_id       text NOT NULL CHECK (event_id ~ '^evt_[0-9a-hjkmnp-tv-z]{26}$'),
    tenant_seq     bigint NOT NULL CHECK (tenant_seq >= 1),
    type           text NOT NULL,
    occurred_at    timestamptz NOT NULL,
    recorded_at    timestamptz NOT NULL DEFAULT now(),
    actor          jsonb NOT NULL,
    attempt_id     text,
    parent_seq     bigint,
    source_adapter text NOT NULL,
    source_key     text NOT NULL,
    source_url     text,
    class          text NOT NULL CHECK (class IN ('index', 'work', 'sensitive')),
    expires_at     timestamptz NOT NULL,
    payload        jsonb NOT NULL,
    evidence       jsonb NOT NULL DEFAULT '[]'::jsonb,
    digest         text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (tenant_id, session_id, seq),
    UNIQUE (tenant_id, event_id),
    UNIQUE (tenant_id, source_adapter, source_key),
    UNIQUE (tenant_id, tenant_seq),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id),
    CHECK (parent_seq IS NULL OR (parent_seq >= 1 AND parent_seq < seq))
);

-- How fresh each writer's report is, per adapter: when a batch of its was
-- last taken (even if every event in it was a repeat), and when one last
-- added something. Lets a screen tell "the feed stopped" from "a read
-- failed".
CREATE TABLE source_seen (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    adapter       text NOT NULL,
    last_ok_at    timestamptz NOT NULL,
    last_event_at timestamptz,
    PRIMARY KEY (tenant_id, adapter)
);

-- Row-level security: every table, keyed on app.tenant. current_setting(...,
-- true) is NULL when the setting is absent, and NULL matches nothing.
ALTER TABLE tenant ENABLE ROW LEVEL SECURITY;
ALTER TABLE member ENABLE ROW LEVEL SECURITY;
ALTER TABLE work ENABLE ROW LEVEL SECURITY;
ALTER TABLE session ENABLE ROW LEVEL SECURITY;
ALTER TABLE attempt ENABLE ROW LEVEL SECURITY;
ALTER TABLE provider_ref ENABLE ROW LEVEL SECURITY;
ALTER TABLE event ENABLE ROW LEVEL SECURITY;
ALTER TABLE source_seen ENABLE ROW LEVEL SECURITY;

CREATE POLICY tenant_own ON tenant TO sessions_app
    USING (id = current_setting('app.tenant', true)) WITH CHECK (id = current_setting('app.tenant', true));
CREATE POLICY member_own ON member TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY work_own ON work TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY session_own ON session TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY attempt_own ON attempt TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY provider_ref_own ON provider_ref TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY event_own ON event TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY source_seen_own ON source_seen TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

-- What the request role may do. No DELETE anywhere: the log is append-only
-- and nothing is updated in place but a session's index fields, an
-- attempt's, a work item's title, a provider id's display and address, a
-- source's freshness, and the tenant's two counters.
REVOKE ALL ON tenant, member, work, session, attempt, provider_ref, event, source_seen FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO sessions_app;
GRANT SELECT, UPDATE ON tenant TO sessions_app;
GRANT SELECT ON member TO sessions_app;
GRANT SELECT, INSERT, UPDATE ON work, session, attempt TO sessions_app;
GRANT SELECT, INSERT, UPDATE ON provider_ref TO sessions_app;
GRANT SELECT, INSERT ON event TO sessions_app;
GRANT SELECT, INSERT, UPDATE ON source_seen TO sessions_app;

-- GET /v1/me: which tenants an account is a member of. Across tenants, so
-- it runs as the owner (SECURITY DEFINER) and answers slugs and roles only.
CREATE FUNCTION tenants_of(p_sub text) RETURNS TABLE (slug text, role text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
AS $$
    SELECT t.slug, m.role FROM member m JOIN tenant t ON t.id = m.tenant_id WHERE m.sub = p_sub ORDER BY t.slug
$$;
REVOKE ALL ON FUNCTION tenants_of(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tenants_of(text) TO sessions_app;
