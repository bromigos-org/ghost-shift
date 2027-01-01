-- What the broker opened a draft's pull request with, on the lab forge (docs/security.md, "What an owner chose, on the lab's forge").
--
-- VECTOR drafts a change to a job or to the goals, the broker opens its pull request in the control repository, and an owner says yes on
-- the card. The merge lane lands it on that yes only when the file is, byte for byte, the one kept here before they were asked: one row a
-- request of the lead's, written by the broker as it read the file back from the pull request's branch. `before`: the default branch's
-- file (the blob `was`), so that the card shows every line that changes.
--
-- Append-only: the store's role may read and insert, never change or delete. The text is a job's file or the goals: no secret, no person's.

CREATE TABLE owner_draft (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    request       text NOT NULL CHECK (request ~ '^[0-9a-f]{32}$'),
    branch        text NOT NULL CHECK (length(branch) BETWEEN 1 AND 100),
    number        bigint NOT NULL CHECK (number BETWEEN 1 AND 999999999),
    path          text NOT NULL CHECK (path ~ '^(schedules/[a-z0-9][a-z0-9-]{0,48}[.]md|goals[.]md)$'),
    was           text CHECK (was ~ '^[0-9a-f]{40}$'),
    before        text CHECK (octet_length(before) <= 65536),
    text          text NOT NULL CHECK (octet_length(text) BETWEEN 1 AND 65536),
    sha256        text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    kept_seq      bigint GENERATED ALWAYS AS IDENTITY,
    kept_at       timestamptz NOT NULL DEFAULT now(),
    CHECK ((was IS NULL) = (before IS NULL)),
    PRIMARY KEY (tenant_id, request),
    UNIQUE (tenant_id, branch)
);

ALTER TABLE owner_draft ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_draft_own ON owner_draft TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON owner_draft FROM PUBLIC;
GRANT SELECT, INSERT ON owner_draft TO sessions_app;
