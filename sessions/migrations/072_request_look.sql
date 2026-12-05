-- 072: what a card asks someone to look at (docs/sessions.md, "What to look at"; the related change).
-- A request may carry up to 6 items: a picture or a clip by its stored file's key (the
-- company's own, `<company>/<run>-<attempt>/<name>`), or a page by its id, each with a
-- caption and the option it shows. Surfaces draw them inside the card, above its choices.
ALTER TABLE request ADD COLUMN look jsonb
    CHECK (look IS NULL OR (jsonb_typeof(look) = 'array' AND jsonb_array_length(look) BETWEEN 1 AND 6));
