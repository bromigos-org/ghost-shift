-- 084: the cast's portraits and voices (docs/ghosts.md). Data only.
-- ghosts/cast.json gained each ghost's `portrait` and `voice`; no ghost's id, job or name changed, so
-- every session keeps its ghost. Its identity_version (the cast file's SHA-1) is new: the sessions
-- 083 stamped with the old one carry the new one, as a fresh assignment would. 083 is never edited
-- (an applied migration whose file changed stops the store). tests/test_ghost_cast.py holds both
-- versions to the cast file.
UPDATE session SET ghost = jsonb_set(ghost, '{identity_version}', to_jsonb('09f0359fe049fcd0d320ba0497a7acde0b3c6ce9'::text))
    WHERE ghost->>'identity_version' = '15004618283adc84e4b2902b47b974f68c1da20c';
