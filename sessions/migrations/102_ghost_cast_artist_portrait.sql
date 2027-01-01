-- 102: Artist · Iris's portrait and voice land (docs/ghosts.md). Data only.
-- ghosts/cast.json gave `artist` its `portrait` (assets/ghosts/artist.webp, made on the lab by brodec
-- tools/bromigos/ghost_cast.py) and its `voice`; no ghost's id, job or name changed, so every
-- session keeps its ghost. Its identity_version (the cast file's SHA-1) is new: the sessions stamped with
-- 092's carry the new one, as a fresh assignment would. 083, 084 and 092 are never edited.
-- tests/test_ghost_cast.py holds both versions to the cast file.
UPDATE session SET ghost = jsonb_set(ghost, '{identity_version}', to_jsonb('0a51433d4e85552d1b75d4628c8d2473ce80a1fd'::text))
    WHERE ghost->>'identity_version' = '4f6bd50dbff893417229a4955660cd23e4847474';
