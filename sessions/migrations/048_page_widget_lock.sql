-- One editor at a time on a note (docs/pages.md, "One editor at a time"):
-- a short lease on a widget, held by a person or VECTOR, renewed while they
-- type and gone when they save, leave, or stop renewing it (90 seconds). A
-- save that changes a note someone else holds is refused with who holds it
-- and until when. A table of its own, so a lease never makes a version.
-- Additive; same rules as 001. Rewrites no shared list.

CREATE TABLE page_widget_lock (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    page_id     text NOT NULL,
    widget_id   text NOT NULL CHECK (widget_id ~ '^[a-z][a-z0-9_-]{0,39}$'),
    holder      jsonb NOT NULL,
    until       timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, page_id, widget_id),
    FOREIGN KEY (tenant_id, page_id) REFERENCES page (tenant_id, id)
);

ALTER TABLE page_widget_lock ENABLE ROW LEVEL SECURITY;
CREATE POLICY page_widget_lock_own ON page_widget_lock TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON page_widget_lock FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON page_widget_lock TO sessions_app;
