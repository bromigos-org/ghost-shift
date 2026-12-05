-- A page as it was shown (docs/pages.md, "As shown"): a version with each
-- widget's reading at that moment, so "as shown on the call of <date>" can
-- be answered: when a call with the page on its shared screen ends, or when
-- a person keeps it as shown now. Each widget's reading is capped, and the
-- whole; what the cap left out is listed (`capped`). Additive; same rules
-- as 001. Rewrites no shared list.

CREATE TABLE page_shown (
    tenant_id   text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    page_id     text NOT NULL,
    number      integer NOT NULL CHECK (number >= 1),
    version     integer NOT NULL CHECK (version >= 1),
    occasion    text NOT NULL CHECK (occasion IN ('call', 'screen', 'kept')),
    call_date   date,
    label       text CHECK (length(label) <= 120),
    by_who      jsonb NOT NULL,
    readings    jsonb NOT NULL,
    capped      jsonb NOT NULL DEFAULT '[]',
    bytes       integer NOT NULL CHECK (bytes >= 0),
    save_key    text NOT NULL CHECK (length(save_key) <= 120),
    shown_at    timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, page_id, number),
    UNIQUE (tenant_id, page_id, save_key),
    FOREIGN KEY (tenant_id, page_id) REFERENCES page (tenant_id, id),
    FOREIGN KEY (tenant_id, page_id, version) REFERENCES page_version (tenant_id, page_id, number)
);

ALTER TABLE page_shown ENABLE ROW LEVEL SECURITY;
CREATE POLICY page_shown_own ON page_shown TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON page_shown FROM PUBLIC;
GRANT SELECT, INSERT ON page_shown TO sessions_app;
