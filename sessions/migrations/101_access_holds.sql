-- Page-source access holds and owners-only overrides, kept in their own
-- tables (docs/pages.md, "When someone joins"; ticket 1779, from ticket 385).
--
-- A person the configuration makes a member is held from the company's
-- members' page sources until an owner answers the store's one question
-- (sessions/audience_review.py). Until now the hold and an owner's "owners
-- only" were read back out of that question's request row each time; here
-- they are state of their own, per company:
--
--   access_hold      one row per (membership, source) the question listed,
--                    written in the seeding's transaction with the question
--                    and removed only by an owner's answer. An unanswered
--                    question that expires keeps its rows: it fails closed.
--                    A person who leaves the company takes their rows along.
--                    A question still waiting from before this migration
--                    whose listed sources hold no name (an entry that is not
--                    a string, or none at all) keeps its person held as the
--                    request row did: one row with no source, never a made-up
--                    name.
--   access_override  one row per source an owner made owners-only. The
--                    broker's next registry is laid under it on every sync,
--                    and a store restart reads it as it is.
--
-- Additive: no list of kinds or origins changes. The rows already implied by
-- answered or pending questions are written below.

CREATE TABLE access_hold (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    sub         text NOT NULL,
    -- NULL: held from every members' source, the question named none readable.
    source      text CHECK (length(source) BETWEEN 1 AND 200),
    request_id  text NOT NULL,
    held_since  timestamptz NOT NULL,
    -- One row per membership and source; at most one without a source.
    UNIQUE NULLS NOT DISTINCT (tenant_id, sub, source),
    -- The question is asked before the seeding writes the new member, in the
    -- same transaction: the membership is checked at its commit.
    FOREIGN KEY (tenant_id, sub) REFERENCES member (tenant_id, sub) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (tenant_id, request_id) REFERENCES request (tenant_id, id)
);
CREATE INDEX access_hold_request ON access_hold (tenant_id, request_id);

CREATE TABLE access_override (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    source      text NOT NULL CHECK (length(source) BETWEEN 1 AND 200),
    audience    text NOT NULL CHECK (audience = 'owners'),
    request_id  text NOT NULL,
    decided_by  text NOT NULL CHECK (length(decided_by) BETWEEN 1 AND 128),
    decided_at  timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, source),
    FOREIGN KEY (tenant_id, request_id) REFERENCES request (tenant_id, id)
);

ALTER TABLE access_hold ENABLE ROW LEVEL SECURITY;
ALTER TABLE access_override ENABLE ROW LEVEL SECURITY;
CREATE POLICY access_hold_own ON access_hold TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY access_override_own ON access_override TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON access_hold, access_override FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON access_hold TO sessions_app;
GRANT SELECT, INSERT ON access_override TO sessions_app;

-- The holds of the questions still waiting (open, or expired unanswered), for people still members.
-- Only JSON strings are source names, as audience_review.overrides read them before. The
-- function is given an array whatever the row holds (JSON null, an object, a scalar: none),
-- so no legacy row can stop the migration whichever order the filters run in.
INSERT INTO access_hold (tenant_id, sub, source, request_id, held_since)
SELECT r.tenant_id, r.requester->>'for', e.listed #>> '{}', r.id, r.created_at
FROM request r CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(r.requester->'sources') = 'array' THEN r.requester->'sources' ELSE '[]'::jsonb END) AS e (listed)
JOIN member m ON m.tenant_id = r.tenant_id AND m.sub = r.requester->>'for'
WHERE r.source_adapter = 'audience' AND r.state IN ('open', 'expired') AND jsonb_typeof(r.requester->'sources') = 'array'
  AND jsonb_typeof(e.listed) = 'string' AND length(e.listed #>> '{}') BETWEEN 1 AND 200
ON CONFLICT DO NOTHING;

-- A question still waiting that named no readable source holds its person all the same
-- (before, any open or expired question held them): one row with no source.
INSERT INTO access_hold (tenant_id, sub, source, request_id, held_since)
SELECT DISTINCT ON (r.tenant_id, r.requester->>'for') r.tenant_id, r.requester->>'for', NULL, r.id, r.created_at
FROM request r
JOIN member m ON m.tenant_id = r.tenant_id AND m.sub = r.requester->>'for'
WHERE r.source_adapter = 'audience' AND r.state IN ('open', 'expired')
  AND NOT EXISTS (SELECT 1 FROM access_hold h WHERE h.tenant_id = r.tenant_id AND h.sub = r.requester->>'for')
ORDER BY r.tenant_id, r.requester->>'for', r.created_at
ON CONFLICT DO NOTHING;

-- The owners' "owners only" answers, the first for each source.
INSERT INTO access_override (tenant_id, source, audience, request_id, decided_by, decided_at)
SELECT DISTINCT ON (r.tenant_id, e.listed #>> '{}') r.tenant_id, e.listed #>> '{}', 'owners', r.id,
       left(coalesce(r.resolution->>'answered_by', 'owner'), 128), r.updated_at
FROM request r CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(r.requester->'sources') = 'array' THEN r.requester->'sources' ELSE '[]'::jsonb END) AS e (listed)
WHERE r.source_adapter = 'audience' AND r.state = 'answered' AND r.resolution->>'choice' = 'owners'
  AND jsonb_typeof(r.requester->'sources') = 'array'
  AND jsonb_typeof(e.listed) = 'string' AND length(e.listed #>> '{}') BETWEEN 1 AND 200
ORDER BY r.tenant_id, e.listed #>> '{}', r.updated_at;
