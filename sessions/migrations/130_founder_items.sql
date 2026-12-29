-- The founders' own items from calls (docs/sessions.md, "The founders' own items"; sessions/founderitems.py):
-- each is a tracker item with a due day, and its person is reminded the morning before and the morning of it.
--
-- `item_reminder`: one row per person, item, due day and which of the two reminders, written with the notice it
-- stands for, so each is given once whatever restarts, and the company page can say that it was. Its title and
-- its state stay the tracker's. A new kind of notice, `due`: BRODEC shows it; it never goes to Slack or Discord
-- (sessions/outbound.py sends only the kinds it names).
--
-- Additive: the priority list gains one word (as 033), and the table is new. A store from before never writes `due`.
ALTER TABLE notice DROP CONSTRAINT notice_priority_check;
ALTER TABLE notice ADD CONSTRAINT notice_priority_check
    CHECK (priority IN ('request', 'asked_result', 'failure', 'digest', 'tag', 'lead_decided', 'due'));

CREATE TABLE item_reminder (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    sub         text NOT NULL CHECK (length(sub) BETWEEN 1 AND 128),
    tracker     text NOT NULL CHECK (tracker IN ('plane', 'linear')),
    ref         text NOT NULL CHECK (length(ref) BETWEEN 1 AND 40),
    due         date NOT NULL,
    moment      text NOT NULL CHECK (moment IN ('before', 'day')),
    reminded_at timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, sub, tracker, ref, due, moment)
);
ALTER TABLE item_reminder ENABLE ROW LEVEL SECURITY;
CREATE POLICY item_reminder_own ON item_reminder TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON item_reminder FROM PUBLIC;
GRANT SELECT, INSERT ON item_reminder TO sessions_app;
