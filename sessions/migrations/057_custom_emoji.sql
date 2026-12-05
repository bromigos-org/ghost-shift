-- A company's own emoji and emoji packs (docs/sessions.md, "Custom emoji";
-- sessions/emoji.py).
--
-- * emoji_pack: a pack of a company's emoji, in the shape of Matrix's image
--   packs (MSC2545): its name, the name it shows, and, for a pack from
--   elsewhere, its licence line and attribution, kept with it and shown in
--   the picker. `source`: the company's own (`company`), shipped with the
--   product (`bundled`), an optional download (`download`), or a pack a
--   person brought for their own company (`import`, licence required).
-- * emoji: one image by name (lowercase, inside MSC2545's shortcode rule),
--   PNG, GIF or WebP (animated allowed), square, at most 256 KiB: kept here
--   under the company's row-level policy and served only through the store,
--   never as a web address. A removed one keeps its row (`removed_at`), so
--   old reactions and words show its name; a name is unique among the live.
-- * reaction: an emoji of the company's as `mark:<name>`, its name rule.
-- * session kind and work origin `emoji`: the company's emoji session,
--   where `emoji.changed` (never an image) tells pickers to reread.
--
-- Additive. sessions_app inserts and reads, and marks an emoji or a pack
-- removed; never deletes.

CREATE TABLE emoji_pack (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id            bigserial NOT NULL,
    name          text NOT NULL CHECK (name ~ '^[a-z0-9][a-z0-9-]{0,39}$'),
    display_name  text NOT NULL CHECK (length(display_name) BETWEEN 1 AND 80),
    attribution   text CHECK (length(attribution) <= 1000),
    licence       text CHECK (length(licence) <= 200),
    source        text NOT NULL CHECK (source IN ('company', 'bundled', 'download', 'import')),
    added_by      jsonb NOT NULL,
    added_at      timestamptz NOT NULL,
    removed_at    timestamptz,
    PRIMARY KEY (tenant_id, id),
    CHECK (source = 'company' OR licence IS NOT NULL)
);
CREATE UNIQUE INDEX emoji_pack_live_name ON emoji_pack (tenant_id, name) WHERE removed_at IS NULL;

CREATE TABLE emoji (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id            bigserial NOT NULL,
    name          text NOT NULL CHECK (name ~ '^[a-z0-9][a-z0-9_-]{0,31}$'),
    pack_id       bigint NOT NULL,
    mime          text NOT NULL CHECK (mime IN ('image/png', 'image/gif', 'image/webp')),
    animated      boolean NOT NULL,
    side          integer NOT NULL CHECK (side BETWEEN 1 AND 512),
    image         bytea NOT NULL CHECK (octet_length(image) BETWEEN 1 AND 262144),
    sha256        text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    added_by      jsonb NOT NULL,
    added_at      timestamptz NOT NULL,
    removed_at    timestamptz,
    removed_by    jsonb,
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, pack_id) REFERENCES emoji_pack (tenant_id, id)
);
CREATE UNIQUE INDEX emoji_live_name ON emoji (tenant_id, name) WHERE removed_at IS NULL;
CREATE INDEX emoji_name ON emoji (tenant_id, name);

ALTER TABLE reaction DROP CONSTRAINT reaction_emoji_check;
ALTER TABLE reaction ADD CONSTRAINT reaction_emoji_check
    CHECK (emoji ~ '^([0-9a-f]{4,5}(-[0-9a-f]{4,5}){0,7}|mark:[a-z0-9][a-z0-9_-]{0,31})$');

ALTER TABLE session DROP CONSTRAINT session_kind_check;
ALTER TABLE session ADD CONSTRAINT session_kind_check
    CHECK (kind IN ('fleet_task', 'schedule', 'review', 'machine_job', 'interactive', 'assistant', 'tracker', 'calendar', 'accounts', 'release',
                    'connections', 'wakes', 'call', 'keeper', 'pages', 'line', 'emoji'));
ALTER TABLE work DROP CONSTRAINT work_origin_check;
ALTER TABLE work ADD CONSTRAINT work_origin_check
    CHECK (origin IN ('owner', 'lead', 'plane', 'schedule', 'machine', 'interactive', 'vector', 'tracker', 'calendar', 'accounts', 'release',
                      'connections', 'wakes', 'call', 'keeper', 'pages', 'line', 'emoji'));

ALTER TABLE emoji_pack ENABLE ROW LEVEL SECURITY;
ALTER TABLE emoji ENABLE ROW LEVEL SECURITY;
CREATE POLICY emoji_pack_own ON emoji_pack TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY emoji_own ON emoji TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON emoji_pack, emoji FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON emoji_pack, emoji TO sessions_app;
GRANT USAGE ON SEQUENCE emoji_pack_id_seq, emoji_id_seq TO sessions_app;
