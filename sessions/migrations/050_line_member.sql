-- A line of work has members (the related change; docs/sessions.md, "Lines of
-- work"): its lead (set by an owner), its members (people, and the
-- company's ghosts as `ghost:<id>`; added and removed by the lead, an owner,
-- or the lead agent as the line's steward), and its audience (an
-- owners-only line is changed only by an owner). The steward flags a member
-- with no work on the line before it removes them. Every change is a row of
-- the line's history, with who made it, why and which rule; an Undo is the
-- inverse change, linked to the one it undoes. Additive; same rules as 001.
-- Rewrites no shared list.

CREATE TABLE line_policy (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    line       text NOT NULL CHECK (line ~ '^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$'),
    audience   text NOT NULL DEFAULT 'members' CHECK (audience IN ('members', 'owners')),
    set_by     jsonb NOT NULL,
    set_at     timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, line)
);

CREATE TABLE line_member (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    line       text NOT NULL,
    sub        text NOT NULL CHECK (length(sub) BETWEEN 1 AND 128),
    role       text NOT NULL CHECK (role IN ('lead', 'member')),
    since      timestamptz NOT NULL,
    flagged_at timestamptz,
    flag_rule  text CHECK (length(flag_rule) <= 60),
    PRIMARY KEY (tenant_id, line, sub),
    FOREIGN KEY (tenant_id, line) REFERENCES line_policy (tenant_id, line)
);
CREATE UNIQUE INDEX line_one_lead ON line_member (tenant_id, line) WHERE role = 'lead';

CREATE TABLE line_change (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id         text NOT NULL CHECK (id ~ '^lnc_[0-9a-hjkmnp-tv-z]{26}$'),
    seq        bigint GENERATED ALWAYS AS IDENTITY,
    line       text NOT NULL,
    sub        text CHECK (length(sub) BETWEEN 1 AND 128),
    action     text NOT NULL CHECK (action IN ('joined', 'left', 'lead', 'audience', 'flagged', 'unflagged')),
    role       text CHECK (role IN ('lead', 'member')),
    audience   text CHECK (audience IN ('members', 'owners')),
    by_who     jsonb NOT NULL,
    why        text CHECK (length(why) <= 300),
    rule       text CHECK (length(rule) <= 60),
    undoes     text,
    undone_by  text,
    at         timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, line) REFERENCES line_policy (tenant_id, line)
);
CREATE INDEX line_change_line ON line_change (tenant_id, line, seq DESC);

ALTER TABLE line_policy ENABLE ROW LEVEL SECURITY;
ALTER TABLE line_member ENABLE ROW LEVEL SECURITY;
ALTER TABLE line_change ENABLE ROW LEVEL SECURITY;
CREATE POLICY line_policy_own ON line_policy TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY line_member_own ON line_member TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY line_change_own ON line_change TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON line_policy, line_member, line_change FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON line_policy, line_change TO sessions_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON line_member TO sessions_app;
