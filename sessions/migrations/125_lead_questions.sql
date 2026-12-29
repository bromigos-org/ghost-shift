-- One company's lead asks another's for a fact (docs/lead-questions.md, decided on 2026-12-22).
--
-- `lead_facts`: one row per company, the typed fact sheet its own lead keeps. `lead_question_allow`: which
-- facts an owner of this company lets another company's lead ask for. One row for each change, never changed
-- or deleted, so the owners can read who switched what and when; the newest row of a company is what holds,
-- and an empty list is no. `lead_question`: one row on each side of a question that got that far, in that
-- side's own space. No row holds free text, and no session event is written: members read those.
CREATE TABLE lead_facts (
    tenant_id   text PRIMARY KEY REFERENCES tenant (id) ON DELETE CASCADE,
    facts       jsonb NOT NULL,
    read_at     timestamptz NOT NULL,
    updated_at  timestamptz NOT NULL
);
ALTER TABLE lead_facts ENABLE ROW LEVEL SECURITY;
CREATE POLICY lead_facts_own ON lead_facts TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON lead_facts FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON lead_facts TO sessions_app;

CREATE TABLE lead_question_allow (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    number      bigint GENERATED ALWAYS AS IDENTITY,
    company     text NOT NULL CHECK (company ~ '^[a-z0-9][a-z0-9-]{0,40}$'),
    facts       text[] NOT NULL CHECK (facts <@ ARRAY['engine', 'fleet', 'flow']),
    set_by      text NOT NULL CHECK (length(set_by) BETWEEN 1 AND 255),
    set_at      timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, company, number)
);
ALTER TABLE lead_question_allow ENABLE ROW LEVEL SECURITY;
CREATE POLICY lead_question_allow_own ON lead_question_allow TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON lead_question_allow FROM PUBLIC;
GRANT SELECT, INSERT ON lead_question_allow TO sessions_app;

CREATE TABLE lead_question (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id          text NOT NULL CHECK (id ~ '^lqn_[0-9a-f]{32}$'),
    side        text NOT NULL CHECK (side IN ('out', 'in')),
    company     text NOT NULL CHECK (company ~ '^[a-z0-9][a-z0-9-]{0,40}$'),
    facts       text[] NOT NULL CHECK (cardinality(facts) BETWEEN 1 AND 3 AND facts <@ ARRAY['engine', 'fleet', 'flow']),
    state       text NOT NULL CHECK (state IN ('asked', 'given', 'not_open', 'stale', 'cap')),
    given       jsonb,
    read_at     timestamptz,
    -- The asking side's alone: its own key and what the question was for. Neither crosses.
    ask_key     text CHECK (ask_key ~ '^[0-9a-f]{32}$'),
    origin_kind text CHECK (origin_kind IN ('owner', 'card')),
    origin_ref  text CHECK (length(origin_ref) BETWEEN 1 AND 64),
    asked_at    timestamptz NOT NULL,
    ended_at    timestamptz,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, ask_key),
    CHECK ((side = 'out') = (ask_key IS NOT NULL)),
    CHECK ((side = 'out') = (origin_kind IS NOT NULL AND origin_ref IS NOT NULL)),
    CHECK (side = 'out' OR (origin_kind IS NULL AND origin_ref IS NULL)),
    CHECK (side = 'out' OR state = 'given'),
    CHECK ((state = 'given') = (given IS NOT NULL)),
    CHECK ((state = 'asked') = (ended_at IS NULL))
);
CREATE INDEX lead_question_day ON lead_question (tenant_id, side, company, asked_at);
ALTER TABLE lead_question ENABLE ROW LEVEL SECURITY;
-- A row changes once, on the asking side, from `asked` to how it ended. The database holds to that, not the store's word alone.
CREATE POLICY lead_question_read ON lead_question FOR SELECT TO sessions_app USING (tenant_id = current_setting('app.tenant', true));
CREATE POLICY lead_question_new ON lead_question FOR INSERT TO sessions_app WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY lead_question_end ON lead_question FOR UPDATE TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true) AND side = 'out' AND state = 'asked')
    WITH CHECK (tenant_id = current_setting('app.tenant', true) AND side = 'out');
REVOKE ALL ON lead_question FROM PUBLIC;
GRANT SELECT, INSERT ON lead_question TO sessions_app;
GRANT UPDATE (state, given, read_at, ended_at) ON lead_question TO sessions_app;
