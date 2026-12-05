-- The tracker projection (docs/sessions.md, "The tracker"): what each
-- company's tracker holds, as metadata, for the Command Center, the
-- calendar, the crew and /v1/tracker. The tick sends each project's items,
-- cycles and modules as `tracker.*` events in the project's standing
-- session (anchor `tracker:<kind>/<PROJECT>`, kind `tracker`).
--
-- A projection like the job catalog: rebuilt from the events, and the
-- events from the tracker. Metadata only: never a description, a comment or
-- anyone's address. Same rules as 001: every table carries tenant_id and the
-- same row-level policy, and sessions_app may not delete.

ALTER TABLE session DROP CONSTRAINT session_kind_check;
ALTER TABLE session ADD CONSTRAINT session_kind_check
    CHECK (kind IN ('fleet_task', 'schedule', 'review', 'machine_job', 'interactive', 'assistant', 'tracker'));
ALTER TABLE work DROP CONSTRAINT work_origin_check;
ALTER TABLE work ADD CONSTRAINT work_origin_check
    CHECK (origin IN ('owner', 'lead', 'plane', 'schedule', 'machine', 'interactive', 'vector', 'tracker'));

-- One row per item, cycle or module the tracker's index named: its latest
-- record (the event's payload without the pass's word), the pass that last
-- named it, and when a complete pass stopped naming it.
CREATE TABLE tracker_entry (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    tracker    text NOT NULL CHECK (tracker IN ('plane', 'linear')),
    project    text NOT NULL CHECK (project ~ '^[A-Z0-9]{1,12}$'),
    what       text NOT NULL CHECK (what IN ('item', 'cycle', 'module')),
    native_id  text NOT NULL CHECK (native_id ~ '^[0-9A-Za-z-]{1,64}$'),
    session_id text NOT NULL,
    record     jsonb NOT NULL,
    digest     text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    pass       text CHECK (length(pass) <= 40),
    seq        bigint NOT NULL CHECK (seq >= 1),
    updated_at timestamptz NOT NULL,
    removed_at timestamptz,
    PRIMARY KEY (tenant_id, tracker, project, what, native_id),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);
CREATE INDEX tracker_entry_live ON tracker_entry (tenant_id, what) WHERE removed_at IS NULL;

-- One row per project: what its last pass said (to know an unchanged
-- `tracker.synced`), when, and the company's time zone for all-day dates.
CREATE TABLE tracker_project (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    tracker       text NOT NULL CHECK (tracker IN ('plane', 'linear')),
    project       text NOT NULL CHECK (project ~ '^[A-Z0-9]{1,12}$'),
    session_id    text NOT NULL,
    synced_digest text CHECK (synced_digest ~ '^[0-9a-f]{64}$'),
    synced_at     timestamptz,
    pass          text CHECK (length(pass) <= 40),
    timezone      text CHECK (length(timezone) <= 64),
    PRIMARY KEY (tenant_id, tracker, project),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);

ALTER TABLE tracker_entry ENABLE ROW LEVEL SECURITY;
ALTER TABLE tracker_project ENABLE ROW LEVEL SECURITY;
CREATE POLICY tracker_entry_own ON tracker_entry TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY tracker_project_own ON tracker_project TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON tracker_entry, tracker_project FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON tracker_entry, tracker_project TO sessions_app;
