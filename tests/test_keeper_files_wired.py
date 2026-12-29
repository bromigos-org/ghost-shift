"""The project keeper's file lists on their way through scripts/schedule.py
(ticket 3099; docs/schedules.md, "The project keeper"): the prepare job writes
them into the run's archive, and the file job checks each proposal's declared
paths against that very archive. What the lists and the notes say is
tests/test_keeper_declared_paths.py's."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import fake_github as fx  # noqa: E402
import schedule as sched  # noqa: E402
import test_keeper_declared_paths as declared  # noqa: E402
import test_keeper_pathless as pathless  # noqa: E402
import test_project_keeper as keeper_case  # noqa: E402
from agentlib import handoff, projects, schedules  # noqa: E402

NEW_TEST = "\"Report a missing config file by its name\": not on tool's default branch: `config_test.go` (a file the change adds, or a wrong path)"


class Wired(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.keeper = schedules.parse("project-keeper", keeper_case.KEEPER)

    def temp(self, *parts):
        return os.path.join(self.tmp, *parts)

    def prepared(self) -> tuple:
        """The prepare job for a project whose default branch is `master`: (the calls for its tree, the archive's hash)."""
        gh = fx.FakeGitHub()
        gh.add_repo("tool", default_branch="master")
        trees = declared.TreeGitHub({"tool": {"files": ["main.go", "config.go"], "branches": ["master"]}}, org=fx.ORG)
        plain = gh.get
        gh.get = lambda path, **query: trees.get(path, **query) if "/git/trees/" in path else plain(path, **query)
        # The rota gives each project its day of the week.
        day = projects.day_of(keeper_case.REGISTRY, "tool")
        today = next(at for at in (fx.NOW + timedelta(days=n) for n in range(7)) if projects.DAYS[at.astimezone(fx.cfg().tz).weekday()] == day)
        env = {"IN_SCHEDULE": "project-keeper", "IN_ACCOUNT": "1", "GITHUB_OUTPUT": self.temp("out"), "RUNNER_TEMP": self.tmp, "GH_TOKEN": "t",
               "GITHUB_ACTOR": "alice", "GITHUB_TRIGGERING_ACTOR": "alice", "AGENT_ACCOUNT_COUNT": "1", "AGENTS_ENABLED": "true"}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(sched.config, "load", lambda path=None: fx.cfg()), \
                mock.patch.object(sched.runtime, "require_enabled", lambda *a, **k: None), \
                mock.patch.object(sched.runtime, "require_control_repo", lambda cfg: None), \
                mock.patch.object(sched.runtime, "require_actor", lambda cfg: None), \
                mock.patch.object(sched.runtime, "github_from_env", lambda name: gh), \
                mock.patch.object(sched.runtime, "now", lambda: today), \
                mock.patch.object(sched.projects, "load", lambda: keeper_case.REGISTRY), \
                mock.patch.object(sched.schedules, "load_one", lambda directory, schedule_id: self.keeper):
            self.assertEqual(sched.prepare(), 0)
        return trees.asked, handoff.sha256(self.temp("schedule-in.tar"))

    def filed(self, sha: str) -> dict:
        """The file job on that archive, with one proposal that names a file the project has and one it lacks: its tickets.json."""
        cfg = mock.Mock(people=["alice"], org=fx.ORG, trackers=["plane"], plane=mock.Mock(create_project="test-project"), ticket_style_enforce=True)
        answer = "# Projects\n\nAll well.\n\n```json\n" + json.dumps([pathless.WITH_PATHS]) + "\n```\n"
        with mock.patch.object(sched, "setup", lambda: (cfg, self.keeper, 0)), \
                mock.patch.object(sched.runtime, "require_actor", lambda cfg: None), \
                mock.patch.object(sched, "load_result", lambda: (answer, {"ok": True})), \
                mock.patch.object(sched, "archived_projects", lambda: keeper_case.FileJob.entries(keeper_case.FileJob())), \
                mock.patch.object(sched, "cite", lambda cfg, digest, notes, *a: (digest, notes)), \
                mock.patch.object(sched, "tracker_snapshot", lambda: None), \
                mock.patch.object(sched, "filed_titles", return_value={}), \
                mock.patch.object(sched.policies, "load", keeper_case.triage_policy), \
                mock.patch.object(sched.ticketshape, "goal_ids", return_value=None), \
                mock.patch.object(sched.GitHub, "_open", autospec=True, side_effect=AssertionError("unexpected GitHub lookup")), \
                mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp, "IN_SHA256": sha}):
            self.assertEqual(sched.plan_tickets(), 0)
            return sched.read_json(sched.temp("schedule-file", "tickets.json"))

    def handed_over(self) -> str:
        """The prepare job's archive where the file job gets it, with its hash."""
        _asked, sha = self.prepared()
        os.makedirs(self.temp("doctor-tar"))
        shutil.copy(self.temp("schedule-in.tar"), self.temp("doctor-tar", "schedule-in.tar"))
        return sha

    def test_the_prepare_job_puts_each_projects_files_in_the_archive(self):
        asked, sha = self.prepared()
        self.assertEqual(asked, [(f"repos/{fx.ORG}/tool/git/trees/master", {"recursive": "1"})], "once, at the project's own default branch")
        self.assertTrue(handoff.unpack_verified(self.temp("schedule-in.tar"), sha, self.temp("seen")))
        held = sched.projecthealth.read_files(self.temp("seen", "data"))
        self.assertEqual((held["tool"]["complete"], held["tool"]["paths"]), (True, ["config.go", "main.go"]))
        with open(self.temp("seen", "data", "index.md"), encoding="utf-8") as handle:
            self.assertIn("_projectfiles.json", handle.read())

    def test_the_file_job_names_the_path_the_project_lacks_and_holds_nothing_back(self):
        tickets = self.filed(self.handed_over())
        self.assertIn(NEW_TEST, json.dumps(tickets, ensure_ascii=False).replace('\\"', '"'))
        self.assertIn(pathless.WITH_PATHS["title"], [t.get("title") for part in tickets.values() if isinstance(part, list) for t in part if isinstance(t, dict)])

    def test_an_archive_that_is_not_the_announced_one_is_not_read(self):
        self.handed_over()
        said = json.dumps(self.filed("0" * 64), ensure_ascii=False)
        self.assertIn("paths not checked, as no file list reached the file job: `config.go`, `config_test.go`", said)
        self.assertNotIn("not on tool's default branch", said)


if __name__ == "__main__":
    unittest.main()
