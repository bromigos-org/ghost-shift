-- Signed orders, and a member's order as a request for an owner (agents
-- docs/sessions.md, "Orders"; the related change).
--
-- A member's stop, pause or resume is no longer refused: it opens a request
-- that only an owner may answer (`order_kind` names the order asked for),
-- and only an owner's yes places the order, in that owner's name.
--
-- Every order the store keeps carries its signed record (`record`, `sig`:
-- ed25519 with the resolution key, under its own domain), and the request
-- it came from when a member asked for it (`request_id`). Orders kept
-- before this migration have none. A record, once written, never changes.

ALTER TABLE request ADD COLUMN order_kind text CHECK (order_kind IN ('stop', 'pause', 'resume'));
CREATE INDEX request_order_open ON request (tenant_id, session_id) WHERE state = 'open' AND order_kind IS NOT NULL;

ALTER TABLE choice ADD COLUMN record jsonb;
ALTER TABLE choice ADD COLUMN sig text CHECK (sig ~ '^ed25519:[A-Za-z0-9+/=]{1,200}$');
ALTER TABLE choice ADD COLUMN request_id text;
ALTER TABLE choice ADD CONSTRAINT choice_record_signed CHECK ((record IS NULL) = (sig IS NULL));
ALTER TABLE choice ADD CONSTRAINT choice_record_is_an_order CHECK (record IS NULL OR kind IN ('stop', 'pause', 'resume'));
CREATE UNIQUE INDEX choice_one_per_request ON choice (tenant_id, request_id) WHERE request_id IS NOT NULL;

CREATE FUNCTION choice_record_unchanged() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.record IS NOT NULL AND (NEW.record IS DISTINCT FROM OLD.record OR NEW.sig IS DISTINCT FROM OLD.sig
            OR NEW.request_id IS DISTINCT FROM OLD.request_id) THEN
        RAISE EXCEPTION 'a signed order does not change' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER choice_record_unchanged BEFORE UPDATE ON choice FOR EACH ROW EXECUTE FUNCTION choice_record_unchanged();
