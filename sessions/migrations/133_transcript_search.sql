-- Searching what runs said (docs/sessions.md, "Searching transcripts").
--
-- Split code identifiers and paths at punctuation so their individual terms
-- can be found with the same simple dictionary as ordinary transcript prose.
--
-- The index over the terms is NOT made here: on a store with months of runs
-- it takes minutes, and the store answers nobody while it migrates. The
-- running store makes it beside its work (transcripts.make_index).
CREATE FUNCTION transcript_search_terms(value text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
AS $$
    SELECT regexp_replace(value, '[^[:alnum:]]+', ' ', 'g')
$$;

-- Where the newest kept lines are that hold every word. It runs as the owner
-- (SECURITY DEFINER) because Postgres never serves a text match from an
-- index to a role under row-level security: as sessions_app each search
-- would read every line. What it gives away is held to three things:
--   * the company is the request's own (`app.tenant`, the setting the row
--     policies read), never an argument; without one it answers nothing;
--   * it answers where a line is, never a word of it: the caller reads the
--     lines as sessions_app, under the row policy and the reader's own reach
--     (transcripts.py `search`), whatever this function was told;
--   * the reach is an argument all the same, because the database knows no
--     reader (`app.tenant` is all as_tenant sets). It only chooses which lines
--     count towards the newest `p_limit`, so that lines the reader may not
--     see take no place of his: `p_kinds` for a ghost, else a person's
--     `p_sub`; `p_owner` counts owners-only sessions too.
CREATE FUNCTION transcript_lines_saying(p_words text, p_kinds text[], p_sub text, p_owner boolean, p_limit integer)
    RETURNS TABLE (session_id text, n bigint)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
AS $$
    SELECT l.session_id, l.n
    FROM transcript_line l JOIN session s ON s.tenant_id = l.tenant_id AND s.id = l.session_id
    WHERE l.tenant_id = current_setting('app.tenant', true) AND NOT l.expired
      AND to_tsvector('pg_catalog.simple', transcript_search_terms(coalesce(l.text, '') || ' ' || coalesce(l.path, '')))
          @@ plainto_tsquery('pg_catalog.simple', transcript_search_terms(p_words))
      AND (p_owner OR s.audience <> 'owners')
      AND CASE WHEN p_kinds IS NULL THEN s.kind <> 'interactive' OR s.opened_by IS NULL OR s.opened_by = p_sub ELSE s.kind = ANY(p_kinds) END
    ORDER BY l.at DESC, l.n DESC LIMIT p_limit
$$;
REVOKE ALL ON FUNCTION transcript_lines_saying(text, text[], text, boolean, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION transcript_lines_saying(text, text[], text, boolean, integer) TO sessions_app;
