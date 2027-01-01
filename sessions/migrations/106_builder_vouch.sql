-- The owner's VECTOR asks for a builder from a verified device (docs/sessions.md,
-- "From a verified device"; `POST /v1/relay/vouch`). The BRODEC bridge vouches
-- for each message the owner sent in their own chat with VECTOR from a device
-- their identity cross-signed; a builder ask made with the owner's delegated
-- token that names one (`Vector-Evidence`) is taken as the owner's own.
--
-- `builder_vouch`: one row per company of the bridge and message, kept ten
-- minutes from `sent_at`, then deleted. `used_op` and `used_ask`: the one
-- builder ask it was used for (one message, one op). The room and the event id
-- are never in a list, an event or a log line.
--
-- `builder_ask.via` also takes `vector-verified`: an ask made that way, with the
-- room and the event id as its `evidence`, as a relayed one has.
CREATE TABLE builder_vouch (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    sub        text NOT NULL CHECK (length(sub) BETWEEN 1 AND 255),
    room       text NOT NULL CHECK (room ~ '^![!-~]{1,254}$'),
    event_id   text NOT NULL CHECK (event_id ~ '^\$[!-~]{1,254}$'),
    sent_at    timestamptz NOT NULL,
    kept_at    timestamptz NOT NULL,
    used_op    text CHECK (used_op IN ('start', 'steer', 'stop', 'queue_pr')),
    used_ask   text CHECK (used_ask ~ '^bda_[0-9a-hjkmnp-tv-z]{26}$'),
    CHECK ((used_op IS NULL) = (used_ask IS NULL)),
    PRIMARY KEY (tenant_id, sub, event_id)
);
CREATE INDEX builder_vouch_sent ON builder_vouch (tenant_id, sent_at);
ALTER TABLE builder_vouch ENABLE ROW LEVEL SECURITY;
CREATE POLICY builder_vouch_own ON builder_vouch TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON builder_vouch FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON builder_vouch TO sessions_app;

ALTER TABLE builder_ask DROP CONSTRAINT builder_ask_via_check;
ALTER TABLE builder_ask ADD CONSTRAINT builder_ask_via_check CHECK (via IN ('brodec-dm', 'vector-verified'));
