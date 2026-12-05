-- Slice 2b, part three (docs/sessions.md, "The writer lease"): the data model
-- of taking the wheel, and nothing more. No route reads or writes these
-- tables yet, and the `control` capability stays `not_enabled`, until an
-- instrumented shell exists. sessions_app gets no grant on them.
--
-- A lease is one holder's turn at a session, numbered by `epoch`. At most
-- one lease per session is live at a time (a unique partial index), and an
-- input stamped with any epoch but the live lease's is refused (a trigger).
-- A private stretch (the holder typed what the log should not keep) is
-- recorded only as its start and its end.

CREATE TABLE control_lease (
    tenant_id        text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    session_id       text NOT NULL,
    epoch            bigint NOT NULL CHECK (epoch >= 1),
    -- {sub, device}
    holder           jsonb NOT NULL CHECK (jsonb_typeof(holder) = 'object' AND holder ? 'sub' AND holder ? 'device'),
    state            text NOT NULL CHECK (state IN ('none', 'requested', 'pausing', 'held', 'private', 'handback', 'expired')),
    heartbeat_at     timestamptz,
    lease_until      timestamptz,
    pending_transfer jsonb,
    created_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, session_id, epoch),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);
-- One live holder per session.
CREATE UNIQUE INDEX control_lease_one_holder ON control_lease (tenant_id, session_id)
    WHERE state IN ('requested', 'pausing', 'held', 'private', 'handback');

-- A private stretch: when it started and when it ended. Nothing else.
CREATE TABLE control_private_gap (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    session_id text NOT NULL,
    epoch      bigint NOT NULL,
    started_at timestamptz NOT NULL,
    ended_at   timestamptz,
    PRIMARY KEY (tenant_id, session_id, epoch, started_at),
    FOREIGN KEY (tenant_id, session_id, epoch) REFERENCES control_lease (tenant_id, session_id, epoch),
    CHECK (ended_at IS NULL OR ended_at >= started_at)
);

-- An input a holder sends (keys, a stop, a queued turn), by its epoch.
CREATE TABLE control_input (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    session_id text NOT NULL,
    epoch      bigint NOT NULL,
    seq        bigint NOT NULL CHECK (seq >= 1),
    kind       text NOT NULL CHECK (kind IN ('queue', 'steer', 'stop')),
    at         timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, session_id, epoch, seq),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);

-- An input whose epoch is not the session's live lease is refused: a
-- holder who lost the wheel cannot steer with an old lease.
CREATE FUNCTION control_input_epoch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM control_lease l WHERE l.tenant_id = NEW.tenant_id AND l.session_id = NEW.session_id AND l.epoch = NEW.epoch
                   AND l.state IN ('held', 'private')) THEN
        RAISE EXCEPTION 'stale_epoch' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER control_input_epoch BEFORE INSERT ON control_input FOR EACH ROW EXECUTE FUNCTION control_input_epoch();

ALTER TABLE control_lease ENABLE ROW LEVEL SECURITY;
ALTER TABLE control_private_gap ENABLE ROW LEVEL SECURITY;
ALTER TABLE control_input ENABLE ROW LEVEL SECURITY;
CREATE POLICY control_lease_own ON control_lease TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY control_private_gap_own ON control_private_gap TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY control_input_own ON control_input TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON control_lease, control_private_gap, control_input FROM PUBLIC;
REVOKE ALL ON FUNCTION control_input_epoch() FROM PUBLIC;
