"""scripts/wake_tick.py: a review's verdict or a run that ended starts the
tick at once, unless one is already waiting; never more, never anything
else, never a failed job."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx

import wake_tick
from agentlib.github import GitHubError


class Hub(fx.FakeGitHub):
    def __init__(self):
        super().__init__()
        self.add_repo(fx.CONTROL)
        self.tick_runs = []
        self.refuse = None
        self.list_fails = False

    def workflow_runs(self, owner, name, workflow=None, created=None):
        if self.list_fails:
            raise GitHubError(502, "GET", "runs", "bad gateway")
        return list(self.tick_runs) if workflow == "tick.yml" else []

    def dispatch(self, owner, name, workflow, ref, inputs):
        if self.refuse:
            raise self.refuse
        self.log.append(("dispatch", f"{owner}/{name}", workflow, ref, dict(inputs)))


class Wake(unittest.TestCase):
    def setUp(self):
        self.gh = Hub()
        self.dir = tempfile.TemporaryDirectory()
        self.event = os.path.join(self.dir.name, "event.json")
        with open(self.event, "w") as handle:
            json.dump({"repository": {"default_branch": "main"}}, handle)

    def tearDown(self):
        self.dir.cleanup()

    def run_main(self, argv=("wake_tick.py", "review"), **env):
        variables = {"AGENTS_ENABLED": "true", "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "GITHUB_REF_NAME": "main", "GITHUB_EVENT_PATH": self.event,
                     "CONTROL_TOKEN": "t"}
        variables.update(env)
        out = io.StringIO()
        with mock.patch.dict(os.environ, variables, clear=True), mock.patch.object(wake_tick.runtime, "github_from_env", lambda _name: self.gh), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = wake_tick.main(list(argv))
        return code, out.getvalue()

    def dispatched(self):
        return [entry for entry in self.gh.log if entry[0] == "dispatch"]

    def test_starts_the_tick_with_the_reason(self):
        for reason in ("review", "work"):
            self.gh.log.clear()
            code, out = self.run_main(("wake_tick.py", reason))
            self.assertEqual(code, 0)
            self.assertEqual(self.dispatched(), [("dispatch", f"{fx.ORG}/{fx.CONTROL}", "tick.yml", "main", {"by": reason})])
            self.assertIn("Started a tick now", out)

    def test_a_waiting_tick_is_enough_and_a_running_one_is_not(self):
        for status in ("queued", "pending", "waiting", "requested"):
            self.gh.log.clear()
            self.gh.tick_runs = [{"id": 9, "status": status}]
            self.assertIn("already waiting", self.run_main()[1])
            self.assertEqual(self.dispatched(), [], status)
        # One running may have read too early: one more waits behind it.
        self.gh.log.clear()
        self.gh.tick_runs = [{"id": 9, "status": "in_progress"}, {"id": 8, "status": "completed"}]
        self.run_main()
        self.assertEqual(len(self.dispatched()), 1)

    def test_nothing_fails_the_job(self):
        self.gh.list_fails = True
        code, out = self.run_main()
        self.assertEqual((code, len(self.dispatched())), (0, 1), "a list that fails still wakes")
        self.gh.log.clear()
        self.gh.refuse = GitHubError(500, "POST", "dispatches", "boom")
        code, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("::warning::", out)
        self.assertIn("was not started", out)

    def test_only_on_the_default_branch_with_the_switch_on_and_a_known_reason(self):
        self.assertEqual(self.run_main(GITHUB_REF_NAME="feature")[0], 0)
        self.assertEqual(self.run_main(AGENTS_ENABLED="false")[0], 0)
        self.assertEqual(self.dispatched(), [])
        for argv in (("wake_tick.py",), ("wake_tick.py", "heartbeat"), ("wake_tick.py", "review", "x"), ("wake_tick.py", "<b>")):
            self.assertEqual(self.run_main(argv)[0], 2, argv)
        self.assertEqual(self.dispatched(), [])
        # Without the event's file, GitHub says which branch is the default.
        self.assertEqual(self.run_main(GITHUB_EVENT_PATH=os.path.join(self.dir.name, "none.json"))[0], 0)
        self.assertEqual(len(self.dispatched()), 1)


if __name__ == "__main__":
    unittest.main()
