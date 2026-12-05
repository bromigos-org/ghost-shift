-- The wheel (docs/sessions.md, "The wheel"): an owner takes a running
-- ghost's terminal, works in the same sandbox, and hands it back. 005 made
-- the lease's data model with no grant; this makes it live.
--
-- One row per take, numbered by `epoch` per session; at most one live
-- (`requested`, `held`, `handback`) per session, by 005's unique index. The
-- terminal's bytes and the keystrokes are never kept here: the store holds
-- the output ring in memory, and a lease keeps counts only. A lease ends as
-- `returned` (to the ghost), `finished` (the person finished the work and
-- the run stopped) or `expired` (no input, no heartbeat, the run gone, the
-- store restarted), with `reason` in fixed words.
--
-- control_input and control_private_gap stay as 005 left them, with no
-- grant: nothing stores a keystroke, and there is no private stretch.
--
-- Numbered 022: main has 018 and 020 (orders); 019 and 021 are held by open
-- changes. Additive, plus the state list widened.

ALTER TABLE control_lease DROP CONSTRAINT control_lease_state_check;
ALTER TABLE control_lease ADD CONSTRAINT control_lease_state_check
    CHECK (state IN ('none', 'requested', 'pausing', 'held', 'private', 'handback', 'expired', 'returned', 'finished'));
-- The run (`<run id>.<attempt>`) whose terminal it is.
ALTER TABLE control_lease ADD COLUMN run text CHECK (run ~ '^[0-9]{1,15}\.[0-9]{1,4}$');
-- How it was handed back: to the ghost, or the person finished it.
ALTER TABLE control_lease ADD COLUMN mode text CHECK (mode IN ('ghost', 'finish'));
ALTER TABLE control_lease ADD COLUMN reason text CHECK (reason ~ '^[a-z_]{1,40}$');
-- Counts only: how many input frames and bytes the holder sent.
ALTER TABLE control_lease ADD COLUMN input_frames bigint NOT NULL DEFAULT 0 CHECK (input_frames >= 0);
ALTER TABLE control_lease ADD COLUMN input_bytes bigint NOT NULL DEFAULT 0 CHECK (input_bytes >= 0);
-- Who watched (subs), and the run's summary of what changed (scrubbed).
ALTER TABLE control_lease ADD COLUMN watchers jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(watchers) = 'array');
ALTER TABLE control_lease ADD COLUMN changes text CHECK (length(changes) <= 1000);
ALTER TABLE control_lease ADD COLUMN held_at timestamptz;
ALTER TABLE control_lease ADD COLUMN ended_at timestamptz;

GRANT SELECT, INSERT, UPDATE ON control_lease TO sessions_app;
