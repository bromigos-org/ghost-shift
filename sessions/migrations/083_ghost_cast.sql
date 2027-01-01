-- 083: the ghost cast (docs/ghosts.md; decided 2026-12-06). Data only.
-- Every ghost is now its job and one short name, "Builder · Max" (agents ghosts/cast.json). The old
-- lore roster's ids leave the stored rows, and a session that wore no ghost gets the one its work
-- had, so no screen reads "a ghost":
--   session.ghost       a fleet task: the Builder (a person's pin: its old ghost's new one); a schedule:
--                       its job's ghost (by its `ghost_role`); any other kind the cast names: that kind's
--                       ghost. A line, an interactive session and a machine job wear none.
--   line_post           a ghost's post: the Gatekeeper's for a verdict, else the Builder's; `to_ghost`
--                       (the writer a verdict or a hand-off speaks to): the Builder
--   direction.to_ghost  the Builder (a direction goes to the ghost on the work)
--   page, page_version, page_comment: a ghost author gains its name, from its run's session.
-- The maps below are ghosts/cast.json's (`ghosts`, `legacy`, `kinds`) and the schedules' `ghost_role`
-- at this commit; tests/test_ghost_cast.py holds them to those files. identity_version is the cast
-- file's SHA-1.
CREATE TEMP TABLE cast_ghost (id text PRIMARY KEY, display text NOT NULL) ON COMMIT DROP;
INSERT INTO cast_ghost VALUES
    ('vector', 'Lead · VECTOR'),
    ('builder', 'Builder · Max'),
    ('reviewer', 'Reviewer · Ruth'),
    ('gatekeeper', 'Gatekeeper · Grant'),
    ('tester', 'Tester · Tess'),
    ('scout', 'Scout · Skye'),
    ('researcher', 'Researcher · Ian'),
    ('writer', 'Writer · Paige'),
    ('analyst', 'Analyst · Nate'),
    ('triage', 'Triage · Tom'),
    ('planner', 'Planner · Owen'),
    ('plan_reviewer', 'Plan Reviewer · Lena'),
    ('architect', 'Architect · Hugo'),
    ('risk_reviewer', 'Risk Reviewer · Zoe'),
    ('verifier', 'Verifier · Vera'),
    ('judge', 'Design Judge · June'),
    ('designer', 'Designer · Diego'),
    ('ci_doctor', 'CI Doctor · Cole'),
    ('shift_doctor', 'Shift Doctor · Nina'),
    ('security', 'Security · Kai'),
    ('archivist', 'Archivist · Ada'),
    ('ops', 'Ops · Otto'),
    ('release', 'Release · Leo'),
    ('meeting_host', 'Meeting Host · Mia'),
    ('desk', 'Desk · Ben'),
    ('mail', 'Mail · Ellie');
CREATE TEMP TABLE cast_legacy (old text PRIMARY KEY, id text NOT NULL) ON COMMIT DROP;
INSERT INTO cast_legacy VALUES
    ('bacchus_fuze', 'judge'),
    ('baron_corbeau', 'analyst'),
    ('chimera', 'triage'),
    ('colonel_rourke', 'writer'),
    ('deepwire', 'security'),
    ('dynamo', 'designer'),
    ('exo_ronin', 'writer'),
    ('failsafe', 'ci_doctor'),
    ('fandroid', 'builder'),
    ('ghost_leopard', 'scout'),
    ('governor_voss', 'release'),
    ('jinx', 'tester'),
    ('koschei', 'builder'),
    ('lin_yao', 'archivist'),
    ('master_flint', 'verifier'),
    ('mimic_cuttlefish', 'tester'),
    ('nightshade', 'planner'),
    ('nixie', 'ops'),
    ('president_johnson', 'writer'),
    ('professor_arc', 'builder'),
    ('redline', 'builder'),
    ('revolver_lynx', 'reviewer'),
    ('sable', 'planner'),
    ('sage', 'triage'),
    ('sibyl', 'analyst'),
    ('sigil', 'security'),
    ('steel_cobra', 'planner'),
    ('storm_ronin', 'tester'),
    ('tsarina', 'reviewer');
CREATE TEMP TABLE cast_schedule (schedule text PRIMARY KEY, id text NOT NULL) ON COMMIT DROP;
INSERT INTO cast_schedule VALUES
    ('agent-summary', 'writer'),
    ('blog-writer', 'writer'),
    ('call-demo', 'writer'),
    ('call-prep', 'analyst'),
    ('call-wrapup', 'analyst'),
    ('ci-doctor', 'ci_doctor'),
    ('ci-doctor-public', 'ci_doctor'),
    ('claude-intake', 'analyst'),
    ('company-files-design', 'writer'),
    ('competitor-watch', 'scout'),
    ('corrections', 'analyst'),
    ('design-pick', 'analyst'),
    ('desktop-audit-judge', 'judge'),
    ('desktop-motion-audit', 'analyst'),
    ('docs-keeper', 'writer'),
    ('experiments', 'analyst'),
    ('expert-learning', 'writer'),
    ('fleet-plan', 'writer'),
    ('fleet-unstuck', 'writer'),
    ('follow-up-keeper', 'analyst'),
    ('founders-brief', 'analyst'),
    ('goal-keeper', 'analyst'),
    ('guide-writer', 'writer'),
    ('harness-architecture', 'writer'),
    ('ideas-filer', 'analyst'),
    ('ideas-scout', 'scout'),
    ('lazycodex', 'writer'),
    ('loop-guard-bench', 'writer'),
    ('mail-design', 'writer'),
    ('mcp-support', 'writer'),
    ('media-doctor', 'writer'),
    ('media-keeper', 'writer'),
    ('meetings-calendar-design', 'writer'),
    ('mission-control', 'analyst'),
    ('model-comparison', 'writer'),
    ('model-costs', 'writer'),
    ('model-watch', 'analyst'),
    ('model-watch-daily', 'analyst'),
    ('observability-research', 'scout'),
    ('oh-my-openagent', 'writer'),
    ('os-scout', 'scout'),
    ('overnight', 'writer'),
    ('own-forge', 'writer'),
    ('progress-highlights', 'writer'),
    ('project-keeper', 'triage'),
    ('retro', 'analyst'),
    ('rice-watch', 'scout'),
    ('roadmap-planner', 'analyst'),
    ('schedules-lists-design', 'writer'),
    ('security-nightly', 'security'),
    ('security-weekly', 'security'),
    ('shift-doctor', 'shift_doctor'),
    ('site-keeper', 'writer'),
    ('stale-triage', 'triage'),
    ('tool-coverage', 'analyst'),
    ('ui-review', 'analyst'),
    ('ui-scout', 'scout'),
    ('ux-walk', 'analyst'),
    ('visual-watch', 'scout'),
    ('weekly-recap', 'writer'),
    ('work-flow-audit', 'writer'),
    ('world-keeper', 'analyst');
CREATE TEMP TABLE cast_kind (kind text PRIMARY KEY, id text NOT NULL) ON COMMIT DROP;
INSERT INTO cast_kind VALUES
    ('accounts', 'ops'),
    ('assistant', 'vector'),
    ('calendar', 'meeting_host'),
    ('call', 'meeting_host'),
    ('connections', 'ops'),
    ('desk', 'desk'),
    ('events', 'shift_doctor'),
    ('goals', 'planner'),
    ('keeper', 'ops'),
    ('mail', 'mail'),
    ('pages', 'writer'),
    ('release', 'release'),
    ('review', 'gatekeeper'),
    ('tracker', 'triage'),
    ('wakes', 'vector');

-- Fleet tasks: the Builder; a person's pin keeps its ghost, as the new one of its old role.
UPDATE session s SET ghost = jsonb_build_object(
        'id', CASE WHEN s.ghost->>'assigned_by' = 'pin' THEN coalesce((SELECT l.id FROM cast_legacy l WHERE l.old = s.ghost->>'id'),
                                                                    (SELECT g.id FROM cast_ghost g WHERE g.id = s.ghost->>'id'), 'builder')
                   ELSE 'builder' END,
        'roster', 'public',
        'assigned_by', CASE WHEN s.ghost->>'assigned_by' = 'pin' THEN 'pin' ELSE 'role' END,
        'identity_version', '15004618283adc84e4b2902b47b974f68c1da20c')
    WHERE s.kind = 'fleet_task' AND (s.ghost IS NULL OR s.ghost->>'identity_version' IS DISTINCT FROM '15004618283adc84e4b2902b47b974f68c1da20c');

-- Schedules: their job's ghost; one this file doesn't list (another company's) by its old ghost's role, else the CI Doctor.
UPDATE session s SET ghost = jsonb_build_object(
        'id', coalesce((SELECT c.id FROM cast_schedule c WHERE 'schedule:' || c.schedule = s.anchor),
                       (SELECT l.id FROM cast_legacy l WHERE l.old = s.ghost->>'id'),
                       (SELECT g.id FROM cast_ghost g WHERE g.id = s.ghost->>'id'), 'ci_doctor'),
        'roster', 'public', 'assigned_by', 'role', 'identity_version', '15004618283adc84e4b2902b47b974f68c1da20c')
    WHERE s.kind = 'schedule' AND (s.ghost IS NULL OR s.ghost->>'identity_version' IS DISTINCT FROM '15004618283adc84e4b2902b47b974f68c1da20c');

-- Every other kind the cast names, with no ghost or an old one.
UPDATE session s SET ghost = jsonb_build_object('id', k.id, 'roster', 'public', 'assigned_by', 'role', 'identity_version', '15004618283adc84e4b2902b47b974f68c1da20c')
    FROM cast_kind k
    WHERE s.kind = k.kind AND (s.ghost IS NULL OR NOT EXISTS (SELECT 1 FROM cast_ghost g WHERE g.id = s.ghost->>'id'));

-- The channels: a ghost's posts and whom they speak to.
-- A post_key is unique per poster, and two old ghosts (or an old one and the new ghost itself) can
-- hold the same one, so the move could clash on line_post's unique key. The first of a clash keeps
-- its key; the others put their own post id on it (still unique and in the key's pattern), so
-- every post moves and none is lost.
CREATE TEMP TABLE cast_post ON COMMIT DROP AS
    SELECT tenant_id, id, post_key, CASE WHEN work_kind = 'review' THEN 'gatekeeper' ELSE 'builder' END AS new_id
    FROM line_post
    WHERE by_kind = 'ghost' AND by_id NOT IN (SELECT id FROM cast_ghost);
UPDATE line_post p SET post_key = left(p.post_key, 37) || '.' || substr(p.id, 5)
    FROM (SELECT c.tenant_id, c.id,
                 row_number() OVER (PARTITION BY c.tenant_id, c.new_id, c.post_key ORDER BY c.id) AS n,
                 EXISTS (SELECT 1 FROM line_post q
                         WHERE q.tenant_id = c.tenant_id AND q.by_kind = 'ghost' AND q.by_id = c.new_id
                           AND q.post_key = c.post_key) AS held
          FROM cast_post c) r
    WHERE p.tenant_id = r.tenant_id AND p.id = r.id AND (r.held OR r.n > 1);
UPDATE line_post p SET by_id = c.new_id
    FROM cast_post c
    WHERE p.tenant_id = c.tenant_id AND p.id = c.id;
UPDATE line_post SET to_ghost = 'builder'
    WHERE to_ghost IS NOT NULL AND to_ghost NOT IN (SELECT id FROM cast_ghost);
UPDATE direction SET to_ghost = 'builder'
    WHERE to_ghost IS NOT NULL AND to_ghost NOT IN (SELECT id FROM cast_ghost);

-- Pages: a ghost author (`ghost:<session anchor>:<run>`) named by its session's ghost.
CREATE TEMP TABLE cast_author ON COMMIT DROP AS
    SELECT s.tenant_id, s.anchor, coalesce(g.display, 'Builder · Max') AS display
    FROM session s LEFT JOIN cast_ghost g ON g.id = s.ghost->>'id';
UPDATE page p SET made_by = p.made_by || jsonb_build_object('name', a.display)
    FROM cast_author a
    WHERE p.made_by->>'kind' = 'ghost' AND NOT p.made_by ? 'name' AND a.tenant_id = p.tenant_id
      AND a.anchor = regexp_replace(substr(p.made_by->>'id', 7), ':[^:]*$', '');
UPDATE page_version v SET by_who = v.by_who || jsonb_build_object('name', a.display)
    FROM cast_author a
    WHERE v.by_who->>'kind' = 'ghost' AND NOT v.by_who ? 'name' AND a.tenant_id = v.tenant_id
      AND a.anchor = regexp_replace(substr(v.by_who->>'id', 7), ':[^:]*$', '');
UPDATE page_comment c SET by_who = c.by_who || jsonb_build_object('name', a.display)
    FROM cast_author a
    WHERE c.by_who->>'kind' = 'ghost' AND NOT c.by_who ? 'name' AND a.tenant_id = c.tenant_id
      AND a.anchor = regexp_replace(substr(c.by_who->>'id', 7), ':[^:]*$', '');
