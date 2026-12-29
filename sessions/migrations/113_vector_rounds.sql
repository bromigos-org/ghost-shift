-- VECTOR's rounds (rounds.py; docs/sessions.md, "VECTOR's rounds"): VECTOR
-- looks at what is stuck in each company, asks the part that owns it to move
-- it, and writes down what it saw and did. Written with VECTOR's own key
-- alone (the writer profile `rounds`, one company each).
--
-- `vector_ask`: one ask, "this one now", about one ticket or one ghost's
-- session. `before` is what the store itself read of it at that moment, so the
-- store can tell whether it moved. One open ask per reference.
--
-- `vector_record`: one line of what the owner reads, in plain words.
--
-- `vector_switch`: an owner's word on whether VECTOR goes its rounds here.
-- No row: as the store's configuration says.
CREATE TABLE vector_ask (
    tenant_id text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id        text NOT NULL CHECK (id ~ '^vra_[0-9a-f]{24}$'),
    move      text NOT NULL CHECK (move IN ('start', 'unstick', 'decide')),
    ref       text NOT NULL CHECK (ref ~ '^[A-Z0-9]{1,12}-[1-9][0-9]{0,8}$'),
    place     int NOT NULL CHECK (place BETWEEN 0 AND 1000),
    before    text NOT NULL CHECK (before ~ '^[0-9a-f]{64}$'),
    asked_at  timestamptz NOT NULL,
    state     text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'done', 'refused', 'expired', 'switched_off')),
    line      text CHECK (length(line) BETWEEN 1 AND 300),
    closed_by text CHECK (closed_by IN ('lead', 'tick', 'store', 'owner')),
    closed_at timestamptz,
    CHECK ((state = 'open') = (closed_at IS NULL)),
    PRIMARY KEY (tenant_id, id)
);
CREATE UNIQUE INDEX vector_ask_open ON vector_ask (tenant_id, ref) WHERE state = 'open';
CREATE INDEX vector_ask_ref ON vector_ask (tenant_id, ref, move, asked_at DESC);
CREATE INDEX vector_ask_at ON vector_ask (tenant_id, asked_at DESC);

CREATE TABLE vector_record (
    tenant_id text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    n         bigint GENERATED ALWAYS AS IDENTITY,
    key       text NOT NULL CHECK (key ~ '^[0-9a-f]{32}$'),
    at        timestamptz NOT NULL,
    kind      text NOT NULL CHECK (kind IN ('round', 'saw', 'asked', 'moved', 'not_moved', 'choice')),
    line      text NOT NULL CHECK (length(line) BETWEEN 1 AND 600),
    ref       text CHECK (ref ~ '^[A-Z0-9]{1,12}-[1-9][0-9]{0,8}$'),
    ask       text CHECK (ask ~ '^vra_[0-9a-f]{24}$'),
    model     text CHECK (length(model) BETWEEN 1 AND 80),
    mode      text NOT NULL CHECK (mode IN ('watch', 'on')),
    PRIMARY KEY (tenant_id, n),
    UNIQUE (tenant_id, key)
);

CREATE TABLE vector_switch (
    tenant_id text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    "off"     boolean NOT NULL,
    sub       text NOT NULL CHECK (length(sub) BETWEEN 1 AND 255),
    at        timestamptz NOT NULL,
    PRIMARY KEY (tenant_id)
);

ALTER TABLE vector_ask ENABLE ROW LEVEL SECURITY;
CREATE POLICY vector_ask_own ON vector_ask TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
ALTER TABLE vector_record ENABLE ROW LEVEL SECURITY;
CREATE POLICY vector_record_own ON vector_record TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
ALTER TABLE vector_switch ENABLE ROW LEVEL SECURITY;
CREATE POLICY vector_switch_own ON vector_switch TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON vector_ask, vector_record, vector_switch FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON vector_ask, vector_switch TO sessions_app;
GRANT SELECT, INSERT, DELETE ON vector_record TO sessions_app;
