-- A ghost's run on the lab forge as a chain of runs (docs/sessions.md, "The run chain").
--
-- On GitHub one run has ten jobs that hand each other files. On the forge the jobs that run a model or a ghost's code
-- are runs of a repository of their own, and the jobs that decide and write are runs of the control repository. A run
-- can't wait for one of another repository, so what comes next, and what is handed on, is kept here. Only the account
-- broker writes these rows; a run says nothing here about itself.
--
--   * run_chain: one start line's chain, and what its first run is told (`words`);
--   * run_chain_step: one row per start line and step. It only moves forward: asked, ready (every file is in), started,
--     claimed, result; or failed, with why. A new try goes back to ready, with `try` one higher, three at most;
--   * run_chain_run: what a run was started for. Written once, never changed;
--   * run_chain_object, run_chain_file: the files, by hash. The bytes are in the lab's object storage, never here;
--   * run_chain_grant: who may read or write which of them, by the grant's SHA-256.

CREATE TABLE run_chain (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    start_key   text NOT NULL CHECK (start_key ~ '^st-[0-9a-f]{32}$'),
    -- The control repository it belongs to: its home steps run there, and nowhere else.
    home        text NOT NULL CHECK (home ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$'),
    kind        text NOT NULL CHECK (kind ~ '^[a-z][a-z-]{0,30}$'),
    name        text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 200 AND name !~ '[[:cntrl:]]'),
    words       jsonb NOT NULL,
    state       text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'over', 'failed')),
    why         text CHECK (char_length(why) <= 200),
    created_at  timestamptz NOT NULL,
    over_at     timestamptz,
    PRIMARY KEY (tenant_id, start_key),
    CHECK ((state = 'open') = (over_at IS NULL))
);
CREATE INDEX run_chain_state ON run_chain (tenant_id, state, created_at);

CREATE TABLE run_chain_step (
    tenant_id      text NOT NULL,
    start_key      text NOT NULL,
    step           text NOT NULL CHECK (step ~ '^[a-z][a-z-]{0,30}$'),
    place          text NOT NULL CHECK (place IN ('home', 'room')),
    -- The step that takes this one's result, and the one that takes its failure ('' : the chain itself fails).
    then_step      text CHECK (then_step ~ '^[a-z][a-z-]{0,30}$'),
    else_step      text NOT NULL CHECK (else_step ~ '^([a-z][a-z-]{0,30})?$'),
    words          jsonb NOT NULL,
    asked_by       text NOT NULL,
    -- Which try of that step asked: one says it once, and only a later one may say it otherwise.
    asked_try      smallint NOT NULL DEFAULT 1,
    state          text NOT NULL CHECK (state IN ('asked', 'ready', 'started', 'claimed', 'result', 'failed')),
    try            smallint NOT NULL DEFAULT 1 CHECK (try BETWEEN 1 AND 3),
    -- How often a run of it ended before its job began (no runner came in time): no fault of its own, so none of its tries.
    unbegun        smallint NOT NULL DEFAULT 0,
    -- How often the broker took it to start it: what it says of one time never counts for the next.
    turn           integer NOT NULL DEFAULT 0,
    run_id         text CHECK (run_id ~ '^[1-9][0-9]{0,17}$'),
    pod            text CHECK (char_length(pod) <= 260),
    why            text CHECK (char_length(why) <= 200),
    -- When the broker looks at it next, and since when it could not be started through no fault of its own.
    look_at        timestamptz NOT NULL,
    held_since     timestamptz,
    -- A home step that waits for something outside (a commit's checks) keeps no runner: its run ended, and it is started
    -- again when that is there (`waits_for`), or at `look_at` in any case.
    waits_for      text CHECK (waits_for ~ '^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}@[0-9a-f]{40}$'),
    waiting_since  timestamptz,
    -- What a home run said as it ended (`end`), as a digest: the same again finds it done, anything else is refused.
    end_said       text CHECK (end_said ~ '^[0-9a-f]{64}$'),
    created_at     timestamptz NOT NULL,
    started_at     timestamptz,
    registered_at  timestamptz,
    claimed_at     timestamptz,
    settled_at     timestamptz,
    PRIMARY KEY (tenant_id, start_key, step),
    FOREIGN KEY (tenant_id, start_key) REFERENCES run_chain (tenant_id, start_key) ON DELETE CASCADE,
    CHECK ((state IN ('result', 'failed')) = (settled_at IS NOT NULL)),
    CHECK (state <> 'claimed' OR run_id IS NOT NULL)
);
CREATE INDEX run_chain_step_look ON run_chain_step (tenant_id, look_at) WHERE state IN ('ready', 'started', 'claimed');

CREATE INDEX run_chain_step_waits ON run_chain_step (tenant_id, waits_for) WHERE state = 'ready' AND waits_for IS NOT NULL;

CREATE TABLE run_chain_run (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    run_id      text NOT NULL CHECK (run_id ~ '^[1-9][0-9]{0,17}$'),
    repository  text NOT NULL CHECK (repository ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$'),
    workflow    text NOT NULL CHECK (workflow ~ '^[a-z0-9][a-z0-9-]{0,60}\.yml$'),
    start_key   text NOT NULL CHECK (start_key ~ '^st-[0-9a-f]{32}$'),
    step        text NOT NULL,
    try         smallint NOT NULL CHECK (try BETWEEN 1 AND 3),
    name        text NOT NULL,
    -- The ticket the chain began with (`repo`, `issue`, `subject`), in the start's own words.
    about       jsonb NOT NULL CHECK (jsonb_typeof(about) = 'object'),
    -- How the broker knows: the forge's answer to its own dispatch, or the inputs and the starter the forge kept of the run.
    proved      text NOT NULL CHECK (proved IN ('answer', 'inputs')),
    at          timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, run_id)
);

CREATE TABLE run_chain_object (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    object_key  text NOT NULL CHECK (object_key ~ '^[a-z0-9][A-Za-z0-9@._/-]+$' AND char_length(object_key) <= 400),
    sha256      text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    bytes       bigint NOT NULL CHECK (bytes > 0),
    -- A checkout, kept once for every chain that starts from the same commit.
    shared      text CHECK (shared ~ '^[A-Za-z0-9_.-]{1,100}@[0-9a-f]{40}$'),
    created_at  timestamptz NOT NULL,
    stored_at   timestamptz,
    -- When bytes were last let in under this name: not deleted while they may still be on their way.
    put_at      timestamptz,
    -- No longer given to anybody; when the broker was last told to delete it; and gone from the storage too.
    deleted_at  timestamptz,
    told_at     timestamptz,
    dropped_at  timestamptz,
    PRIMARY KEY (tenant_id, object_key)
);
CREATE UNIQUE INDEX run_chain_object_shared ON run_chain_object (tenant_id, shared) WHERE shared IS NOT NULL AND stored_at IS NOT NULL AND deleted_at IS NULL;
CREATE INDEX run_chain_object_kept ON run_chain_object (tenant_id, created_at) WHERE deleted_at IS NULL;

CREATE TABLE run_chain_file (
    tenant_id   text NOT NULL,
    start_key   text NOT NULL,
    step        text NOT NULL,
    name        text NOT NULL CHECK (name ~ '^[a-z][a-z0-9-]{0,30}$'),
    way         text NOT NULL CHECK (way IN ('in', 'out')),
    object_key  text NOT NULL,
    kept_at     timestamptz,
    run_id      text,
    pod         text,
    -- The grant it came with, as a hash: the last file ends its grant, and whoever lost that answer may ask again.
    kept_by     text CHECK (kept_by ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (tenant_id, start_key, step, way, name),
    FOREIGN KEY (tenant_id, start_key, step) REFERENCES run_chain_step (tenant_id, start_key, step) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, object_key) REFERENCES run_chain_object (tenant_id, object_key)
);
CREATE INDEX run_chain_file_object ON run_chain_file (tenant_id, object_key);

CREATE TABLE run_chain_grant (
    tenant_id   text NOT NULL,
    grant_hash  text NOT NULL CHECK (grant_hash ~ '^[0-9a-f]{64}$'),
    start_key   text NOT NULL,
    step        text NOT NULL,
    try         smallint NOT NULL,
    -- ask: writes the step's `in` files. open: reads every file of the start. claim: reads the step's, writes its result.
    -- earlier: reads the results of another, ended start (`reads`).
    kind        text NOT NULL CHECK (kind IN ('ask', 'open', 'claim', 'earlier')),
    reads       text NOT NULL,
    puts        smallint NOT NULL DEFAULT 0,
    until       timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, grant_hash),
    FOREIGN KEY (tenant_id, start_key, step) REFERENCES run_chain_step (tenant_id, start_key, step) ON DELETE CASCADE
);
CREATE INDEX run_chain_grant_step ON run_chain_grant (tenant_id, start_key, step);

DO $$
DECLARE name text;
BEGIN
    FOREACH name IN ARRAY ARRAY['run_chain', 'run_chain_step', 'run_chain_run', 'run_chain_object', 'run_chain_file', 'run_chain_grant'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', name);
        EXECUTE format('CREATE POLICY %I ON %I TO sessions_app USING (tenant_id = current_setting(''app.tenant'', true)) '
                       'WITH CHECK (tenant_id = current_setting(''app.tenant'', true))', name || '_own', name);
        EXECUTE format('REVOKE ALL ON %I FROM PUBLIC', name);
    END LOOP;
END $$;
GRANT SELECT, INSERT, UPDATE, DELETE ON run_chain, run_chain_step, run_chain_object, run_chain_file, run_chain_grant TO sessions_app;
-- What a run was started for is never changed and never taken back.
GRANT SELECT, INSERT ON run_chain_run TO sessions_app;
