-- A Claude Team export handed to the lab (docs/sessions.md, "A Claude Team export";
-- sessions/claudeimports.py; migration 081). A founder's `bromigos import
-- claude-export` sends each conversation, and the export's artifacts list, as one
-- item, read and masked on his own computer: his own alone (each item's member is an
-- address he connected for the company; the address is never kept). The store keeps it until the account
-- broker, as the relay writer, writes it as a company document and says how it went
-- (`written` or `refused`, with the document's link); the item's text (`body`) is
-- dropped then. One row per company and item key (`conversation:<uuid>`,
-- `artifacts:list-<hash of the member>`): a changed item replaces the one held, and only
-- its sender may. `redacted` counts the customers' contact details taken out before it
-- came ({email, phone, address}). Additive: one table.
CREATE TABLE claude_import (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id         text NOT NULL CHECK (id ~ '^cim_[0-9a-f]{24}$'),
    item_key   text NOT NULL CHECK (item_key ~ '^(conversation:[A-Za-z0-9-]{8,80}|artifacts:list-[0-9a-f]{16})$'),
    kind       text NOT NULL CHECK (kind IN ('conversation', 'artifacts')),
    version    text NOT NULL CHECK (version ~ '^[0-9a-f]{64}$'),
    body       jsonb,
    redacted   jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(redacted) = 'object'),
    sent_by    text NOT NULL CHECK (length(sent_by) BETWEEN 1 AND 255),
    sent_at    timestamptz NOT NULL,
    result     text CHECK (result IN ('written', 'refused')),
    why        text CHECK (length(why) BETWEEN 1 AND 200),
    url        text CHECK (length(url) BETWEEN 1 AND 300),
    done_at    timestamptz,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, item_key),
    CHECK (result IS NOT NULL OR body IS NOT NULL)
);
CREATE INDEX claude_import_pending ON claude_import (tenant_id, sent_at) WHERE result IS NULL;
ALTER TABLE claude_import ENABLE ROW LEVEL SECURITY;
CREATE POLICY claude_import_own ON claude_import TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON claude_import FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON claude_import TO sessions_app;
