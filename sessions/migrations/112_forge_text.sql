-- Who changed a ticket's text on the lab forge (docs/sessions.md, "Who edited what on the lab forge").
--
-- The engine starts work on a ticket by a label somebody it trusts gave it, and only while the text is still the one
-- they labelled. GitHub says who edited a text and when; the forge says neither, only that it was changed. It does
-- tell its webhook, once: each row here is one such event, as the broker heard it, of a ticket's or pull request's own
-- text (`comment` 0) or a comment's. Digests only (the first 32 hex of the text's SHA-256), never a word of it.
--
--   * `before` null, with an editor: how it was opened, and by whom;
--   * `before` and `after`: one edit; the two the same: how it was when a label was given or taken;
--   * `before` null, no editor: nobody saw how it came to be so (an event the forge never sent, or that never came):
--     how a reader found it, and when it said so.
--
-- Append-only: the store's role may read and insert, never change or delete, so an edit once seen stays seen.

CREATE TABLE forge_text (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    repo          text NOT NULL CHECK (repo ~ '^[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$'),
    number        bigint NOT NULL CHECK (number BETWEEN 1 AND 999999999),
    comment       bigint NOT NULL CHECK (comment BETWEEN 0 AND 999999999999999),
    seq           bigint GENERATED ALWAYS AS IDENTITY,
    at            timestamptz NOT NULL,
    editor_id     bigint CHECK (editor_id > 0),
    editor_login  text CHECK (editor_login ~ '^[A-Za-z0-9_.-]{1,100}$'),
    before        text CHECK (before ~ '^[0-9a-f]{32}$'),
    after         text NOT NULL CHECK (after ~ '^[0-9a-f]{32}$'),
    delivery      text CHECK (delivery ~ '^forge-[0-9a-f]{32}$'),
    PRIMARY KEY (tenant_id, repo, number, comment, seq),
    CHECK ((editor_id IS NULL) = (editor_login IS NULL)),
    CHECK ((editor_id IS NULL) = (delivery IS NULL)),
    CHECK (editor_id IS NOT NULL OR before IS NULL)
);
CREATE UNIQUE INDEX forge_text_delivery ON forge_text (tenant_id, delivery) WHERE delivery IS NOT NULL;

ALTER TABLE forge_text ENABLE ROW LEVEL SECURITY;
CREATE POLICY forge_text_own ON forge_text TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON forge_text FROM PUBLIC;
GRANT SELECT, INSERT ON forge_text TO sessions_app;
