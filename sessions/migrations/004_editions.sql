-- Slice 2b, part two (docs/sessions.md, "Proof editions"): the files a run
-- stored in the agent-media bucket, as the tick reads them from the run's
-- receipt, and the editions people cut from them: a list of items, an
-- audience, an expiry. An edition is a draft until it is sealed; a sealed
-- edition never changes (a new cut is a new number), and a revoked one is
-- gone for its audience. A published copy is a read-only copy off the lab,
-- with an expiry, made by the edition publisher; a link to it never grants
-- anything in the lab.

CREATE TABLE artifact (
    tenant_id    text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id           text NOT NULL CHECK (id ~ '^art_[0-9a-hjkmnp-tv-z]{26}$'),
    session_id   text NOT NULL,
    attempt_id   text,
    bucket       text NOT NULL CHECK (bucket ~ '^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$'),
    key          text NOT NULL CHECK (length(key) BETWEEN 3 AND 300),
    name         text NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
    kind         text NOT NULL CHECK (length(kind) BETWEEN 1 AND 20),
    bytes        bigint NOT NULL CHECK (bytes > 0),
    sha256       text CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    recorded_seq bigint NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, bucket, key),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);
CREATE INDEX artifact_session ON artifact (tenant_id, session_id, created_at);

ALTER TABLE session ADD COLUMN next_edition int NOT NULL DEFAULT 1 CHECK (next_edition >= 1);

CREATE TABLE edition (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id            text NOT NULL CHECK (id ~ '^edn_[0-9a-hjkmnp-tv-z]{26}$'),
    session_id    text NOT NULL,
    number        int NOT NULL CHECK (number >= 1),
    created_by    text NOT NULL CHECK (length(created_by) BETWEEN 1 AND 128),
    items         jsonb NOT NULL,
    -- {subs: [...], roles: [...]}: a sub may be an account that is not a
    -- member of the company; it gets this edition's routes and nothing else.
    audience      jsonb NOT NULL,
    note          text CHECK (length(note) <= 300),
    expires_at    timestamptz NOT NULL,
    state         text NOT NULL DEFAULT 'draft' CHECK (state IN ('draft', 'sealed', 'revoked')),
    digest        text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    previewed_at  timestamptz,
    sealed_at     timestamptz,
    sealed_sha256 text CHECK (sealed_sha256 ~ '^[0-9a-f]{64}$'),
    revoked_at    timestamptz,
    -- The off-lab copy: {path, url, expires_at, state: pending|live|removing|removed, published_at, removed_at}.
    publish       jsonb,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, session_id, number),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id),
    CHECK (state = 'draft' OR sealed_sha256 IS NOT NULL OR revoked_at IS NOT NULL),
    -- Only a sealed edition is published.
    CHECK (publish IS NULL OR sealed_sha256 IS NOT NULL)
);
CREATE INDEX edition_session ON edition (tenant_id, session_id, number);

-- A sealed edition never changes: not its items, its audience, its expiry
-- or its seal. It can only be revoked, and a revoked one stays revoked.
CREATE FUNCTION edition_sealed_unchanged() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.state <> 'draft' AND (NEW.items <> OLD.items OR NEW.audience <> OLD.audience OR NEW.expires_at <> OLD.expires_at
            OR NEW.sealed_sha256 IS DISTINCT FROM OLD.sealed_sha256 OR NEW.number <> OLD.number OR NEW.session_id <> OLD.session_id) THEN
        RAISE EXCEPTION 'a sealed edition does not change' USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.state = 'revoked' AND NEW.state <> 'revoked' THEN
        RAISE EXCEPTION 'a revoked edition stays revoked' USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.state = 'sealed' AND NEW.state = 'draft' THEN
        RAISE EXCEPTION 'a sealed edition does not change' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER edition_sealed_unchanged BEFORE UPDATE ON edition FOR EACH ROW EXECUTE FUNCTION edition_sealed_unchanged();

ALTER TABLE artifact ENABLE ROW LEVEL SECURITY;
ALTER TABLE edition ENABLE ROW LEVEL SECURITY;
CREATE POLICY artifact_own ON artifact TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY edition_own ON edition TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON artifact, edition FROM PUBLIC;
REVOKE ALL ON FUNCTION edition_sealed_unchanged() FROM PUBLIC;
GRANT SELECT, INSERT ON artifact TO sessions_app;
GRANT SELECT, INSERT, UPDATE ON edition TO sessions_app;
