-- Talk and steer, complete (docs/sessions.md, "Messages": "A note to a
-- running ghost"). A note to a fleet session is delivered to one run and
-- shown there once (`delivered_to`, the run and attempt that took it: the
-- same run may fetch it again after a lost answer, no other run may take
-- it), read once the ghost took another step, and answered by the ghost
-- (`reply`, its words, class sensitive like the note's). A `steer` is a note
-- with standing: the ghost acknowledges it with what it changes (`ack`:
-- {changes, conflicts}), or says it conflicts with the ticket's acceptance.
--
-- `ghost_seen`: when a run of a session last called the store through its
-- grant, so a sender can be told whether the ghost reads the note now or
-- at its next run. Same row-level policy as every table.

ALTER TABLE message DROP CONSTRAINT message_kind_check;
ALTER TABLE message ADD CONSTRAINT message_kind_check CHECK (kind IN ('note', 'ask', 'steer'));
ALTER TABLE message DROP CONSTRAINT message_state_check;
ALTER TABLE message ADD CONSTRAINT message_state_check
    CHECK (state IN ('queued', 'delivered', 'read', 'answered', 'acknowledged', 'held', 'expired', 'stale_pane', 'refused', 'declined', 'withdrawn'));
ALTER TABLE message ADD COLUMN delivered_to text CHECK (delivered_to ~ '^[0-9]{1,15}\.[0-9]{1,4}$');
ALTER TABLE message ADD COLUMN reply text CHECK (length(reply) <= 2000);
ALTER TABLE message ADD COLUMN ack jsonb CHECK (ack IS NULL OR jsonb_typeof(ack) = 'object');

CREATE TABLE ghost_seen (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    session_id text NOT NULL,
    run        text NOT NULL CHECK (run ~ '^[0-9]{1,15}\.[0-9]{1,4}$'),
    last_at    timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, session_id),
    FOREIGN KEY (tenant_id, session_id) REFERENCES session (tenant_id, id)
);
ALTER TABLE ghost_seen ENABLE ROW LEVEL SECURITY;
CREATE POLICY ghost_seen_own ON ghost_seen TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON ghost_seen FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON ghost_seen TO sessions_app;
