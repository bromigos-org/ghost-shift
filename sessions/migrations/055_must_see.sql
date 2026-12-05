-- The company's must-see notices to its Slack or Discord (docs/sessions.md,
-- "Out to Slack or Discord"; sessions/outbound.py): money, stuck work and
-- lab alerts, one message to the company's channel, on by default once the
-- company has a channel connected; and a founder's test message through the
-- stored webhook.
--
-- * notify_out gains the company-level form: a row with no founder (`sub`
--   null) of kind `must_see` or `test`. A test names the one channel it goes
--   to (`channel`) and keeps what the broker said of it (`outcome`). A
--   stuck item whose work moved on before it went out is taken out of its
--   message; a message left with nothing is `dropped`.
-- * notify_channel learns which channels are the company's and which the
--   broker holds an address for (`company`, `held`, `seen_at`), from the
--   broker's own word with every take.
-- * notify_company_kind is the owners' record of turning a must-see kind off
--   or back on: who and when, one row per change, never changed or deleted.
--   No row for a kind: on.
--
-- Additive: the founders' rows and kinds are as before. Same rules as 033:
-- each row under its tenant's row-level policy, and sessions_app may not delete.

ALTER TABLE notify_out ALTER COLUMN sub DROP NOT NULL;
ALTER TABLE notify_out DROP CONSTRAINT notify_out_kind_check;
ALTER TABLE notify_out ADD CONSTRAINT notify_out_kind_check CHECK (kind IN ('now', 'hourly', 'digest', 'must_see', 'test'));
ALTER TABLE notify_out DROP CONSTRAINT notify_out_state_check;
ALTER TABLE notify_out ADD CONSTRAINT notify_out_state_check CHECK (state IN ('queued', 'taken', 'sent', 'failed', 'dropped'));
ALTER TABLE notify_out ADD COLUMN channel text CHECK (channel ~ '^notify_(slack|discord)(_[a-z0-9][a-z0-9_]{0,30})?$');
ALTER TABLE notify_out ADD COLUMN outcome jsonb;
ALTER TABLE notify_out ADD CONSTRAINT notify_out_company_level CHECK ((sub IS NULL) = (kind IN ('must_see', 'test')));
ALTER TABLE notify_out ADD CONSTRAINT notify_out_test_channel CHECK ((kind = 'test') = (channel IS NOT NULL));

ALTER TABLE notify_channel ADD COLUMN company boolean NOT NULL DEFAULT false;
ALTER TABLE notify_channel ADD COLUMN held boolean NOT NULL DEFAULT false;
ALTER TABLE notify_channel ADD COLUMN seen_at timestamptz;

CREATE TABLE notify_company_kind (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    change_id   bigint GENERATED ALWAYS AS IDENTITY,
    kind        text NOT NULL CHECK (kind IN ('money', 'stuck', 'alert')),
    state       text NOT NULL CHECK (state IN ('on', 'off')),
    by_sub      text NOT NULL CHECK (length(by_sub) BETWEEN 1 AND 128),
    surface     text CHECK (surface IN ('phone', 'watch', 'desktop', 'tui', 'cli', 'board')),
    at          timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, change_id)
);
CREATE INDEX notify_company_kind_latest ON notify_company_kind (tenant_id, kind, change_id DESC);

ALTER TABLE notify_company_kind ENABLE ROW LEVEL SECURITY;
CREATE POLICY notify_company_kind_own ON notify_company_kind TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON notify_company_kind FROM PUBLIC;
GRANT SELECT, INSERT ON notify_company_kind TO sessions_app;
