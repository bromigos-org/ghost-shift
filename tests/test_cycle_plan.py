"""Each cycle's plan, kept a day (scripts/cycle_plan.py; docs/how-it-works.md,
"Each cycle's plan, kept a day").

Kept only in the company's private control repository, never on a public
repository's runs, with no credential in it; never a failed tick.
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from types import SimpleNamespace

import fake_github  # noqa: F401 - puts scripts/ on the path
import cycle_plan
from agentlib.github import GitHubError

CFG = SimpleNamespace(org="acme", control_repo="agents")
HERE = {"GITHUB_REPOSITORY": "acme/agents", "GITHUB_RUN_ID": "48605610098", "GITHUB_RUN_ATTEMPT": "1"}
# Shapes only; none is a real credential.
GITHUB_TOKEN_SHAPE = "ghp_" + "A1b2C3d4E5" * 3 + "F6g7H8"
JWT_SHAPE = "eyJ" + "a" * 20 + ".eyJ" + "b" * 20 + "." + "c" * 20
PLAN = {"actions": [{"kind": "start", "repo": "app", "issue": 7}],
        "waiting_on": [{"ref": "ticket 66", "on": "ticket ticket 63 done"}],
        "schedules": [{"id": "progress-highlights", "why": "its window passed"}],
        "lead": [{"words": f"The owner pasted {GITHUB_TOKEN_SHAPE} and {JWT_SHAPE} by mistake"}]}


class FakeRepo:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.asked = answer, error, []

    def repo(self, owner, repo):
        self.asked.append(f"{owner}/{repo}")
        if self.error:
            raise self.error
        return self.answer


class CyclePlan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.plan = os.path.join(self.tmp.name, "plan.json")
        self.out = os.path.join(self.tmp.name, "cycle-plan.json")
        with open(self.plan, "w", encoding="utf-8") as handle:
            json.dump(PLAN, handle)

    def keep(self, environ, github=None):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.assertEqual(cycle_plan.keep(self.plan, self.out, environ=environ, github=github, cfg=CFG), 0, "never a failed tick")
        return said.getvalue()

    def kept(self):
        with open(self.out, encoding="utf-8") as handle:
            return handle.read()

    def test_the_private_control_repository_keeps_the_whole_plan_with_no_credential(self):
        said = self.keep(dict(HERE, REPO_PRIVATE="true", CONTROL_TOKEN="ghs_" + "z" * 36))
        raw = self.kept()
        for credential in (GITHUB_TOKEN_SHAPE, JWT_SHAPE, "ghs_" + "z" * 36):
            self.assertNotIn(credential, raw)
        kept = json.loads(raw)
        self.assertEqual((kept["schema"], kept["run_id"], kept["replaced"]), (1, "48605610098", 2))
        # Why each waits, and each schedule's word, are all there.
        self.assertEqual(kept["plan"]["waiting_on"], PLAN["waiting_on"])
        self.assertEqual(kept["plan"]["schedules"], PLAN["schedules"])
        self.assertEqual(kept["plan"]["actions"], PLAN["actions"])
        self.assertIn("[REDACTED_GITHUB_TOKEN]", kept["plan"]["lead"][0]["words"])
        self.assertIn("artifact `cycle-plan` of https://github.com/acme/agents/actions/runs/48605610098", said)

    def test_a_public_repository_never_keeps_it(self):
        github = FakeRepo({"private": True})
        said = self.keep(dict(HERE, REPO_PRIVATE="false"), github)
        self.assertFalse(os.path.exists(self.out))
        self.assertIn("acme/agents is public", said)
        self.assertEqual(github.asked, [], "the event's word is final")

    def test_another_repository_never_keeps_it(self):
        said = self.keep(dict(HERE, GITHUB_REPOSITORY="acme/app", REPO_PRIVATE="true"))
        self.assertFalse(os.path.exists(self.out))
        self.assertIn("not the control repository acme/agents", said)

    def test_a_scheduled_run_asks_github_and_keeps_it_only_when_private(self):
        github = FakeRepo({"private": True, "visibility": "private"})
        self.keep(dict(HERE), github)
        self.assertEqual(github.asked, ["acme/agents"])
        self.assertIn("waiting_on", json.loads(self.kept())["plan"])
        for answer, error in (({"private": False}, None), ({}, None), (None, GitHubError(404, "GET", "/repos/acme/agents", "Not Found"))):
            with contextlib.suppress(FileNotFoundError):
                os.remove(self.out)
            said = self.keep(dict(HERE), FakeRepo(answer, error))
            self.assertFalse(os.path.exists(self.out), answer)
            self.assertIn("not kept", said)
        self.assertIn("no token to ask", self.keep(dict(HERE)))

    def test_a_plan_with_the_steps_own_token_is_not_kept_at_all(self):
        token = "ghs_" + "q" * 36
        with open(self.plan, "w", encoding="utf-8") as handle:
            json.dump(dict(PLAN, oops=token), handle)
        said = self.keep(dict(HERE, REPO_PRIVATE="true", CONTROL_TOKEN=token))
        self.assertFalse(os.path.exists(self.out))
        self.assertIn("holds this step's own token", said)

    def test_no_plan_or_a_broken_one_keeps_nothing_and_does_not_fail(self):
        with open(self.out, "w", encoding="utf-8") as handle:
            handle.write("an older file")
        os.remove(self.plan)
        self.assertIn("left no plan", self.keep(dict(HERE, REPO_PRIVATE="true")))
        self.assertFalse(os.path.exists(self.out), "an older file is never uploaded as this cycle's")
        with open(self.plan, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        self.assertIn("is not JSON", self.keep(dict(HERE, REPO_PRIVATE="true")))
        self.assertFalse(os.path.exists(self.out))


if __name__ == "__main__":
    unittest.main()
