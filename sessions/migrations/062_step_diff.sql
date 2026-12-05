-- A step's diff (agents docs/sessions.md, "A step's diff"; the related change): the
-- change a code-carrying step made (a `pr.opened`, an `attempt.finished`), as
-- the desktop's diff component reads it (company-faction diff/RECORD-SHAPE.md):
-- files, counts and hunks, screened like any store text, capped by the store
-- before it is kept. One per step, by the step's own event; sent by the tick
-- through the broker's relay after the event. Read by whoever reads the
-- session (GET /v1/t/{t}/sessions/{sid}/diffs/{seq}); the event itself carries
-- only `diff_summary` (files and counts).

CREATE TABLE step_diff (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    session_id  text NOT NULL,
    seq         bigint NOT NULL CHECK (seq >= 1),
    record      jsonb NOT NULL,
    bytes       integer NOT NULL CHECK (bytes BETWEEN 2 AND 1048576),
    created_at  timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, session_id, seq),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);
CREATE INDEX step_diff_age ON step_diff (tenant_id, created_at);

ALTER TABLE step_diff ENABLE ROW LEVEL SECURITY;
CREATE POLICY step_diff_own ON step_diff TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON step_diff FROM PUBLIC;
GRANT SELECT, INSERT ON step_diff TO sessions_app;
