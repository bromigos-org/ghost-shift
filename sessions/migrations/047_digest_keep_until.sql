-- A scheduled job's digest kept only so long (docs/schedules.md, "Kept only
-- so long"; the related change). A job that says `keep_days: N` files a stub issue,
-- since GitHub keeps every earlier version of an issue's text; its digest's
-- text is in schedule_digest (041) with the moment it goes, and the store
-- removes it then. Same rules as 001. Rewrites no shared list.
--
-- The store's request role never deletes (001): the one way a row of
-- schedule_digest goes is this function, which runs as the owner and removes
-- only rows of one company whose keep_until has passed, and answers how many.

ALTER TABLE schedule_digest ADD COLUMN keep_until timestamptz;
CREATE INDEX schedule_digest_keep_until ON schedule_digest (tenant_id, keep_until) WHERE keep_until IS NOT NULL;

CREATE FUNCTION purge_schedule_digests(p_tenant text, p_now timestamptz) RETURNS integer
    LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp
AS $$
    WITH gone AS (
        DELETE FROM schedule_digest WHERE tenant_id = p_tenant AND keep_until IS NOT NULL AND keep_until <= p_now RETURNING 1
    )
    SELECT count(*)::integer FROM gone
$$;
REVOKE ALL ON FUNCTION purge_schedule_digests(text, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION purge_schedule_digests(text, timestamptz) TO sessions_app;
