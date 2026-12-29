-- An event the store could not write in the time one statement has, noted at each try (docs/sessions.md, "Set aside").
-- From its third it is set aside: kept here whole, tried again by the store each hour, and no other session waits for it.
-- What comes behind it in its own session waits here with it, in order (`place`). A row that ended keeps no words, but one
-- the store refused for another reason does, until `expires_at`. A new, small table; nothing else is rebuilt.
CREATE TABLE event_aside (
    tenant_id       text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    source_adapter  text NOT NULL,
    source_key      text NOT NULL,
    digest          text NOT NULL,
    place           bigint GENERATED ALWAYS AS IDENTITY,
    session_id      text NOT NULL,
    type            text NOT NULL,
    -- For a kind that says what is true now: what it speaks of, so that a newer one of the same replaces it. Else empty.
    about           text,
    -- A person's own words, or a question to one: said apart to the shift doctor.
    person          boolean NOT NULL,
    occurred_at     timestamptz NOT NULL,
    event           jsonb,
    state           text NOT NULL CHECK (state IN ('tried', 'aside', 'stored', 'replaced', 'refused', 'lapsed')),
    tries           integer NOT NULL CHECK (tries >= 0),
    -- The store's own word for why it isn't in the log, never the event's.
    why             text NOT NULL CHECK (length(why) BETWEEN 1 AND 80),
    first_at        timestamptz NOT NULL,
    last_at         timestamptz NOT NULL,
    expires_at      timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, source_adapter, source_key, digest),
    CHECK ((state IN ('tried', 'aside', 'refused')) = (event IS NOT NULL))
);
CREATE INDEX event_aside_waits ON event_aside (tenant_id, place) WHERE state IN ('tried', 'aside', 'refused');
ALTER TABLE event_aside ENABLE ROW LEVEL SECURITY;
CREATE POLICY event_aside_own ON event_aside TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON event_aside FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON event_aside TO sessions_app;
