"""Skills that earn their place (agentlib/skilluse.py): which skill files a
writer read, written on the Runs ledger, and the shift doctor's `skill_use`
check proposing the ones no writer read."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
import doctor as doctor_steps
from agentlib import claims, doctor, markers, schedules, skilluse, verdict
from agentlib.github import ACTIONS_BOT

NOW = datetime(2026, 12, 30, 20, 0, tzinfo=timezone.utc)


class TheReads(unittest.TestCase):
    def test_only_skill_files_once_each(self):
        reads = skilluse.Reads()
        tee = claims.Tee(claims.Record(), None, reads)
        for line in ({"kind": "read", "path": "skills/parse/SKILL.md"}, {"kind": "read", "path": "src/app.py"},
                     {"kind": "read", "path": "/knowledge/db.md"}, {"kind": "read", "path": "skills/parse/SKILL.md"},
                     {"kind": "edit", "path": "skills/new/SKILL.md"}, {"kind": "read", "path": "../skills/x.md"}, "noise"):
            tee.add(line)
        self.assertEqual(reads.paths, ["skills/parse/SKILL.md", "knowledge/db.md"])
        self.assertEqual(skilluse.checked(["skills/a/SKILL.md", "src/x.py", 3, "skills/a/SKILL.md"]), ["skills/a/SKILL.md"])
        self.assertEqual(skilluse.checked("x"), [])

    def test_the_ledger_line_goes_and_comes_back(self):
        line = markers.skills_line("app", 7, 900, ["skills/parse/SKILL.md", "knowledge/db.md"])
        self.assertTrue(line.startswith("<!-- agent-skills repo=app issue=7 run=900 read=2 -->"))
        (entry,) = markers.skills_entries([{"body": line, "user": {"login": ACTIONS_BOT}, "created_at": "2026-12-30T10:00:00Z"}], ACTIONS_BOT)
        self.assertEqual((entry["repo"], entry["issue"], entry["paths"]), ("app", 7, ["skills/parse/SKILL.md", "knowledge/db.md"]))
        with self.assertRaises(ValueError):
            markers.skills_line("app", 7, 900, [])

    def test_the_record(self):
        skills = [{"repo": "app", "path": "skills/parse/SKILL.md"}, {"repo": "app", "path": "skills/old/SKILL.md"}]
        reads = [{"repo": "app", "issue": 1, "paths": ["skills/parse/SKILL.md"]}, {"repo": "app", "issue": 2, "paths": ["skills/parse/SKILL.md"]}]
        found = skilluse.usage(skills, reads, {("app", 1): True, ("app", 2): False})
        self.assertEqual(found["rows"][0], {"repo": "app", "path": "skills/parse/SKILL.md", "reads": 2, "approved": 1})
        self.assertEqual(found["unused"], [{"repo": "app", "path": "skills/old/SKILL.md"}])


class TheCheck(unittest.TestCase):
    def test_registered(self):
        self.assertIn(("skill_use", doctor.check_skill_use), doctor.CHECKS)
        self.assertIn("skill_use", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("skill_use", schedules.DOCTOR_CHECKS)

    def test_proposed_only_once_the_record_covers_the_window(self):
        data = {"control_repo": "control", "skill_use": {"unused": [{"repo": "app", "path": "skills/old/SKILL.md"}], "history_days": 30}}
        (finding,) = doctor.check_skill_use(data)
        self.assertEqual((finding.lane, finding.ticket_title), ("lead", "Skills: 1 no writer read in 30 days"))
        self.assertEqual(finding.evidence, ["- app: skills/old/SKILL.md"])
        self.assertEqual(doctor.check_skill_use({"skill_use": dict(data["skill_use"], history_days=12)}), [], "too little record yet")
        self.assertEqual(doctor.check_skill_use({}), [])

    def test_the_collector_reads_both_ledgers(self):
        def comment(body, at):
            return {"body": body, "user": {"login": ACTIONS_BOT}, "created_at": at.strftime("%Y-%m-%dT%H:%M:%SZ")}
        result = verdict.evaluate('{"verdict":"approve","risk":"low","reasons":["ok"],"reviewed_paths":[],"omitted_paths":[],"complete":true,'
                                  '"limitations":[]}', changed=[])
        runs = [comment(markers.skills_line("app", 7, 900, ["skills/parse/SKILL.md"]), NOW - timedelta(days=29))]
        reviews = [comment(verdict.render_ledger_comment(result, "app", 7, "a" * 40, "gate", model="m"), NOW - timedelta(days=28))]
        gh = mock.Mock()
        gh.paginate.return_value = [{"title": "Runs 2026-12", "number": 1}, {"title": "Reviews 2026-12", "number": 2}]
        gh.comments.side_effect = lambda org, repo, number, since=None: runs if number == 1 else reviews
        collector = doctor_steps.Collector(gh, "acme", [], NOW, control_repo="control")
        found = collector.skill_use([{"repo": "app", "path": "skills/parse/SKILL.md"}, {"repo": "app", "path": "skills/old/SKILL.md"}])
        self.assertEqual(found["rows"][0], {"repo": "app", "path": "skills/parse/SKILL.md", "reads": 1, "approved": 1})
        self.assertEqual((found["unused"], found["history_days"]), ([{"repo": "app", "path": "skills/old/SKILL.md"}], 29))


if __name__ == "__main__":
    unittest.main()
