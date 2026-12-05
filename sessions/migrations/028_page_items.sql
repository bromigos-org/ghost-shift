-- Pages and the work made from them (docs/pages.md, "Links"): which of a
-- founders' call's items (`call.item`, migration 025) belong to a page: an
-- ask handed over in the call (`desk/<run>/<n>`), an item heard while it was
-- on (`live/<run>/<n>`) or a wrap-up line (`meeting/<date>/L0123`). The item
-- carries its own state and ticket on the call's session; this row is only
-- the link, so a page shows its tickets with their live state and a ticket's
-- session finds its page. Never the call's words: an identity and a date.
--
-- Additive. Same rules as 001: tenant_id on every row, the same row-level
-- policy, sessions_app may not delete.

CREATE TABLE page_item (
    tenant_id  text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    page_id    text NOT NULL,
    identity   text NOT NULL CHECK (length(identity) <= 80),
    call_date  date NOT NULL,
    by_who     jsonb NOT NULL,
    position   integer NOT NULL CHECK (position >= 1),
    created_at timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, page_id, identity),
    FOREIGN KEY (tenant_id, page_id) REFERENCES page (tenant_id, id)
);
CREATE INDEX page_item_identity ON page_item (tenant_id, call_date, identity);

ALTER TABLE page_item ENABLE ROW LEVEL SECURITY;
CREATE POLICY page_item_own ON page_item TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON page_item FROM PUBLIC;
GRANT SELECT, INSERT ON page_item TO sessions_app;
