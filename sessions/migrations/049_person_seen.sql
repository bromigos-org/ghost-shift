-- A company's people, for anyone in it (docs/sessions.md, "People"): when
-- each person was last seen, kept as one row per person per company and
-- overwritten, never a history of presence; and whether the company shows
-- that time or only "away" (`people_policy`, an owner's; times shown by
-- default: it is the company's own team). Names and roles come from the
-- store's configuration; ghosts from the crew it already has. Additive;
-- same rules as 001. Rewrites no shared list.

CREATE TABLE person_seen (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    sub        text NOT NULL CHECK (length(sub) BETWEEN 1 AND 128),
    seen_at    timestamptz NOT NULL,
    surface    text NOT NULL CHECK (surface IN ('phone', 'watch', 'desktop', 'tui', 'cli')),
    PRIMARY KEY (tenant_id, sub)
);

CREATE TABLE people_policy (
    tenant_id   text PRIMARY KEY REFERENCES tenant (id) ON DELETE CASCADE,
    show_times  boolean NOT NULL DEFAULT true,
    set_by      jsonb NOT NULL,
    set_at      timestamptz NOT NULL
);

ALTER TABLE person_seen ENABLE ROW LEVEL SECURITY;
ALTER TABLE people_policy ENABLE ROW LEVEL SECURITY;
CREATE POLICY person_seen_own ON person_seen TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY people_policy_own ON people_policy TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON person_seen, people_policy FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON person_seen, people_policy TO sessions_app;
