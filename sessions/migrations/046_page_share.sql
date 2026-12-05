-- Sharing a page (docs/pages.md, "Sharing"): one control, two shapes. Inside
-- the company, with everyone, with one line of work, or with a named
-- person: it shows in their Pages with a notice, never past what each may
-- open. Outside, with a named invitee: their own link to a frozen copy,
-- drawn once to plain HTML, published by the edition publisher under a
-- random path, living while it is opened (it lapses after the company's
-- `lapse_days` unopened; the publisher reads "last opened" outward from the
-- host's own analytics), revocable one by one. The invitee's label is the
-- sharer's own note, private to the sharer and the owners, and dropped when
-- the link ends. Outside sharing is off for a company until an owner turns
-- it on (`page_share_policy`). Additive; same rules as 001. Rewrites no
-- shared list.

CREATE TABLE page_share_policy (
    tenant_id   text PRIMARY KEY REFERENCES tenant (id) ON DELETE CASCADE,
    enabled     boolean NOT NULL DEFAULT false,
    lapse_days  integer NOT NULL DEFAULT 30 CHECK (lapse_days BETWEEN 1 AND 365),
    set_by      jsonb NOT NULL,
    set_at      timestamptz NOT NULL
);

CREATE TABLE page_share (
    tenant_id       text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id              text NOT NULL CHECK (id ~ '^shr_[0-9a-hjkmnp-tv-z]{26}$'),
    page_id         text NOT NULL,
    kind            text NOT NULL CHECK (kind IN ('company', 'line', 'person', 'outside')),
    target          text CHECK (length(target) <= 128),
    label           text CHECK (length(label) <= 80),
    shown_number    integer CHECK (shown_number >= 1),
    version         integer NOT NULL CHECK (version >= 1),
    title           text NOT NULL CHECK (length(title) <= 120),
    state           text NOT NULL CHECK (state IN ('previewed', 'pending', 'live', 'revoking', 'lapsing', 'removed', 'lapsed', 'dropped', 'shared', 'unshared')),
    html            text CHECK (length(html) <= 700000),
    sha256          text CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    path            text CHECK (path ~ '^[0-9a-f]{32}$'),
    url             text CHECK (length(url) <= 300),
    shared_by       jsonb NOT NULL,
    created_at      timestamptz NOT NULL,
    published_at    timestamptz,
    last_opened_at  timestamptz,
    lapses_at       timestamptz,
    warned_at       timestamptz,
    ended_at        timestamptz,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (path),
    FOREIGN KEY (tenant_id, page_id) REFERENCES page (tenant_id, id),
    CHECK ((kind = 'outside') = (state NOT IN ('shared', 'unshared')))
);
CREATE INDEX page_share_page ON page_share (tenant_id, page_id);

ALTER TABLE page_share_policy ENABLE ROW LEVEL SECURITY;
ALTER TABLE page_share ENABLE ROW LEVEL SECURITY;
CREATE POLICY page_share_policy_own ON page_share_policy TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY page_share_own ON page_share TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));

REVOKE ALL ON page_share_policy, page_share FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON page_share_policy, page_share TO sessions_app;
