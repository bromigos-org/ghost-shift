-- The notes of a session that were refused (docs/sessions.md): every read of a ghost's inbox asks for its own run's
-- (`undelivered`), and no index of `message` begins with who wrote it. Only the refused ones, a few in a hundred, so it stays
-- small. A plain CREATE INDEX: the table is small, and the store's start waits a moment.

CREATE INDEX message_refused ON message (tenant_id, from_session) WHERE state = 'refused';
