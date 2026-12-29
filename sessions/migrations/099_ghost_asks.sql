-- A ghost's question to another ghost's work, kept until it is answered
-- (docs/sessions.md, "A question is answered"; sessions/asks.py). On
-- 2026-12-17 two ghosts asked a ticket split into parts, which no ghost
-- works on: the questions waited in its mailbox for a run that never
-- comes, and both ghosts stopped. Who holds it now: the ghost on the work it
-- went to, the lead (no ghost is on that work or on a part of it), or the
-- coordinator (nobody answered in an hour). Whether it is answered is the
-- message's own state; its words stay on the message.

CREATE TABLE ghost_ask (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    message_id    text NOT NULL,
    from_session  text NOT NULL,
    -- The work the ghost named; the message's `to_session` is the one it went to (a part of it).
    asked_session text NOT NULL,
    holder        text NOT NULL CHECK (holder IN ('ghost', 'lead', 'coordinator')),
    held_since    timestamptz NOT NULL,
    created_at    timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, message_id),
    FOREIGN KEY (tenant_id, message_id) REFERENCES message (tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, from_session) REFERENCES session (tenant_id, id),
    FOREIGN KEY (tenant_id, asked_session) REFERENCES session (tenant_id, id)
);
CREATE INDEX ghost_ask_holder ON ghost_ask (tenant_id, holder, held_since);

ALTER TABLE ghost_ask ENABLE ROW LEVEL SECURITY;
CREATE POLICY ghost_ask_own ON ghost_ask TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON ghost_ask FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON ghost_ask TO sessions_app;

-- The questions still open: the lead's when no ghost is on the work, else that ghost's.
INSERT INTO ghost_ask (tenant_id, message_id, from_session, asked_session, holder, held_since, created_at)
SELECT m.tenant_id, m.id, m.from_session, m.to_session,
       CASE WHEN s.closed_at IS NULL AND s.ghost->>'id' IS NOT NULL THEN 'ghost' ELSE 'lead' END, now(), m.created_at
FROM message m JOIN session s ON s.tenant_id = m.tenant_id AND s.id = m.to_session
JOIN session f ON f.tenant_id = m.tenant_id AND f.id = m.from_session
WHERE m.kind = 'ask' AND m.from_actor->>'kind' = 'ghost' AND m.reply_to IS NULL AND m.state IN ('queued', 'delivered', 'read')
  AND s.kind = 'fleet_task' AND f.kind = 'fleet_task' AND f.closed_at IS NULL AND m.expires_at > now();
