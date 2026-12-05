-- VECTOR learns the owner's answers before it answers for him
-- (docs/sessions.md, "Learning"; sessions/learning.py).
--
-- prediction:    what the lead would have answered on one card, and why,
--                recorded before the owner answers; then what he answered
--                and whether it matched. One per card (`card_key`).
-- learning_kind: each kind of card's state: learning (the dry run),
--                offered (one card asked him once), on (the lead answers
--                these by itself), off; and the bar it was offered at.
-- lesson:        his own words when he corrected a prediction, with the
--                lead's one-line reading of them. The words are class
--                sensitive: cleared after the tenant's sensitive_days, the
--                reading kept.
--
-- Same rules as 001: tenant_id on every row, the same row-level policy,
-- sessions_app may not delete. Numbered 019: main has 014, this stack's
-- one card per session has 015, and open changes hold 016 to 018.

CREATE TABLE prediction (
    tenant_id       text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id              text NOT NULL CHECK (id ~ '^prd_[0-9a-hjkmnp-tv-z]{26}$'),
    card_key        text NOT NULL CHECK (length(card_key) <= 200),
    card_kind       text NOT NULL CHECK (card_kind ~ '^[a-z_]{1,20}\.[a-z_]{1,30}$'),
    session_id      text,
    request_id      text,
    choice          text NOT NULL CHECK (length(choice) BETWEEN 1 AND 24),
    why             text CHECK (length(why) <= 300),
    choices         text[] NOT NULL,
    predicted_at    timestamptz NOT NULL,
    answered_choice text CHECK (length(answered_choice) <= 24),
    answered_by     text CHECK (answered_by IN ('owner', 'lead')),
    matched         boolean,
    overridden      boolean NOT NULL DEFAULT false,
    answered_at     timestamptz,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, card_key)
);
CREATE INDEX prediction_kind ON prediction (tenant_id, card_kind, answered_at DESC) WHERE matched IS NOT NULL;

CREATE TABLE learning_kind (
    tenant_id         text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    kind              text NOT NULL CHECK (kind ~ '^[a-z_]{1,20}\.[a-z_]{1,30}$'),
    state             text NOT NULL DEFAULT 'learning' CHECK (state IN ('learning', 'offered', 'on', 'off')),
    offer_request_id  text,
    offers            integer NOT NULL DEFAULT 0 CHECK (offers >= 0),
    offered_at        timestamptz,
    min_answers       integer CHECK (min_answers >= 10),
    agreement_percent integer CHECK (agreement_percent BETWEEN 80 AND 100),
    switched_by       text CHECK (length(switched_by) <= 128),
    switched_at       timestamptz,
    PRIMARY KEY (tenant_id, kind)
);

CREATE TABLE lesson (
    tenant_id     text NOT NULL REFERENCES tenant (id) ON DELETE CASCADE,
    id            text NOT NULL CHECK (id ~ '^lsn_[0-9a-hjkmnp-tv-z]{26}$'),
    card_kind     text NOT NULL CHECK (card_kind ~ '^[a-z_]{1,20}\.[a-z_]{1,30}$'),
    prediction_id text,
    -- Class sensitive: the owner's own words.
    words         text NOT NULL CHECK (length(words) <= 500),
    meaning       text CHECK (length(meaning) <= 200),
    created_at    timestamptz NOT NULL,
    meaning_at    timestamptz,
    PRIMARY KEY (tenant_id, id)
);
CREATE INDEX lesson_kind ON lesson (tenant_id, card_kind, created_at DESC);

ALTER TABLE prediction ENABLE ROW LEVEL SECURITY;
ALTER TABLE learning_kind ENABLE ROW LEVEL SECURITY;
ALTER TABLE lesson ENABLE ROW LEVEL SECURITY;
CREATE POLICY prediction_own ON prediction TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY learning_kind_own ON learning_kind TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
CREATE POLICY lesson_own ON lesson TO sessions_app
    USING (tenant_id = current_setting('app.tenant', true)) WITH CHECK (tenant_id = current_setting('app.tenant', true));
REVOKE ALL ON prediction, learning_kind, lesson FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON prediction, learning_kind, lesson TO sessions_app;
