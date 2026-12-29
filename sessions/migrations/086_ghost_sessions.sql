-- ghost's own sessions (GS-650, brodec#711; docs/sessions.md, "Your own
-- sessions"): a person's ghost, the coding harness, registers its sessions
-- like the Claude Code and Codex hooks do, as the engine `ghost` on an
-- endpoint of the adapter `ghost`. Same rules as 001.

-- Each list keeps every value before it (migration 003): a value it left
-- out would be refused from here on.
ALTER TABLE registration DROP CONSTRAINT registration_engine_check;
ALTER TABLE registration ADD CONSTRAINT registration_engine_check
    CHECK (engine IN ('claude', 'codex', 'ghost'));
ALTER TABLE registration DROP CONSTRAINT registration_adapter_check;
ALTER TABLE registration ADD CONSTRAINT registration_adapter_check
    CHECK (adapter IN ('herdr', 'claude', 'codex', 'brodecd', 'ghost'));
