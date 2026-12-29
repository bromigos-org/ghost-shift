-- 092: Artist · Iris joins the cast (docs/ghosts.md). Data only.
-- ghosts/cast.json gained one ghost, `artist` (3D and technical art, with Blender); no ghost's id, job
-- or name changed, so every session keeps its ghost. Its identity_version (the cast file's SHA-1) is
-- new: the sessions stamped with 084's carry the new one, as a fresh assignment would. 083 and 084 are
-- never edited. The store takes `artist` once the lab's ghostIds list it (lab-infra helm/session-store).
-- tests/test_ghost_cast.py holds both versions to the cast file.
UPDATE session SET ghost = jsonb_set(ghost, '{identity_version}', to_jsonb('4f6bd50dbff893417229a4955660cd23e4847474'::text))
    WHERE ghost->>'identity_version' = '09f0359fe049fcd0d320ba0497a7acde0b3c6ce9';
