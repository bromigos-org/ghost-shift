-- The incremental Plan's per-issue answers (agents docs/how-it-works.md, "The
-- incremental Plan"): for each issue of a company's repositories the tick read
-- facts of (who wrote it and its comments, its comments, the issue, its label
-- events, its edit history), GitHub's last answer to each read, with the
-- issue's updated_at when it was read and the answer's SHA-256. A later tick
-- takes an answer from here only when the issue's updated_at is still the
-- same and the digest matches; anything else it asks GitHub. These answers
-- hold a target repository's text, so they live here in the lab and never in
-- a GitHub artifact. A cache, not a record: each read's row is
-- replaced by the next answer, and rows no tick kept for two days are
-- removed. Written and read by the tick's own steps through the broker's
-- relay only.

CREATE TABLE plan_answer (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    repo       text NOT NULL CHECK (repo ~ '^[A-Za-z0-9._-]{1,100}$'),
    number     integer NOT NULL CHECK (number > 0),
    key        text NOT NULL CHECK (key ~ '^[a-z_]{1,20}([|][^[:space:]]{0,200})?$'),
    updated_at timestamptz NOT NULL,
    sha256     text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    answer     jsonb NOT NULL,
    seq        bigint GENERATED ALWAYS AS IDENTITY,
    kept_at    timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, repo, number, key)
);
CREATE INDEX plan_answer_seq ON plan_answer (tenant_id, seq);
CREATE INDEX plan_answer_kept ON plan_answer (tenant_id, kept_at);

ALTER TABLE plan_answer ENABLE ROW LEVEL SECURITY;
CREATE POLICY plan_answer_own ON plan_answer TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON plan_answer FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON plan_answer TO sessions_app;
