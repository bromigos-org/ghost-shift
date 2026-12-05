"""A work run's critical steps read this repository with the App's read-only
token when the workflow's own is out of its allowance, and write only with
the workflow's own (agentlib/controlreads.py; EXAMPLE-1276).

What these tests hold:

  * Without CONTROL_READ_TOKEN the client is the workflow's own, as before
    (`Env`).
  * A read refused for the rate limit (RateLimited, or a 403 or 429 that says
    "rate limit") is asked again with the App's token, said once, and every
    later read goes to the App's token; any other refusal is final
    (`Reads`).
  * Writes (a ledger line, a dispatch, a label, a deletion, a POST) never
    fall back: they go to the workflow's own token with the step's wait,
    whatever became of the reads (`Writes`).
  * Why: a ledger line the App wrote counts for no reader, the start check
    included (`WhyWritesStay`).
  * The start check goes on through the fallback (`StartCheck`).

No network: GitHub is a fake."""

from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

import fake_github as fx
from fake_github import FakeGitHub

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import controlreads, markers, starts  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHub, GitHubError, RateLimited  # noqa: E402


def limited():
    return RateLimited(403, "GET", "repos/acme/control/issues/3/comments", "API rate limit exceeded for installation", 0.0)


class Recorder:
    """A client that says which token it is and what it was asked."""

    def __init__(self, name, fail=None):
        self.name, self.fail, self.asked = name, fail, []
        self.limit_wait = 300.0

    def __getattr__(self, method):
        def call(*args, **kwargs):
            self.asked.append(method)
            if self.fail is not None:
                raise self.fail
            return (self.name, method)
        return call


class Env(unittest.TestCase):
    def test_without_the_apps_token_it_is_the_workflows_own(self):
        own = Recorder("own")
        with mock.patch.dict(os.environ, {"CONTROL_TOKEN": "t"}, clear=False):
            os.environ.pop(controlreads.READ_TOKEN, None)
            self.assertIs(controlreads.wrap(own, lambda token, api=None: Recorder(token)), own)

    def test_with_it_reads_never_wait_on_the_workflows_token(self):
        made = []

        def make(token, api=None):
            made.append(Recorder(token))
            return made[-1]

        writer = Recorder("own")
        with mock.patch.dict(os.environ, {"CONTROL_TOKEN": "own-token", controlreads.READ_TOKEN: "app-token"}):
            client = controlreads.wrap(writer, make)
        self.assertIsInstance(client, controlreads.Fallback)
        self.assertEqual([r.name for r in made], ["own-token", "app-token"])
        self.assertEqual(made[0].limit_wait, 0.0, "the reader never waits for the reset")
        self.assertEqual(writer.limit_wait, 300.0, "the writer keeps the step's wait")

    def test_a_real_clients_reader_is_made_never_to_wait(self):
        with mock.patch.dict(os.environ, {"CONTROL_TOKEN": "own-token", controlreads.READ_TOKEN: "app-token"}):
            client = controlreads.wrap(GitHub("own-token", limit_wait=600))
        self.assertEqual((client._reader.limit_wait, client._writer.limit_wait), (0.0, 600.0))


class Reads(unittest.TestCase):
    def setUp(self):
        self.writer, self.reader, self.app = Recorder("own"), Recorder("own-read", fail=limited()), Recorder("app")
        self.said = []
        self.client = controlreads.Fallback(self.writer, self.reader, self.app, said=self.said.append)

    def test_a_read_refused_for_the_limit_goes_on_with_the_app(self):
        self.assertEqual(self.client.comments("acme", "control", 3), ("app", "comments"))
        self.assertEqual(self.client.workflow_run("acme", "control", 9), ("app", "workflow_run"))
        self.assertEqual(self.client.issues("acme", "control", labels="agent-state", state="all"), ("app", "issues"))
        self.assertEqual(self.reader.asked, ["comments"], "the workflow's token is not asked again for a read")
        self.assertEqual(len(self.said), 1)
        self.assertIn("App's read-only token", self.said[0])

    def test_a_403_or_429_that_says_rate_limit_falls_back(self):
        for status in (403, 429):
            reader = Recorder("own-read", fail=GitHubError(status, "GET", "x", "You have exceeded a secondary rate limit"))
            client = controlreads.Fallback(Recorder("own"), reader, Recorder("app"), said=lambda _t: None)
            self.assertEqual(client.repo("acme", "control"), ("app", "repo"))

    def test_any_other_refusal_is_final(self):
        reader = Recorder("own-read", fail=GitHubError(403, "GET", "x", "Resource not accessible by integration"))
        app = Recorder("app")
        client = controlreads.Fallback(Recorder("own"), reader, app, said=lambda _t: None)
        with self.assertRaises(GitHubError):
            client.comments("acme", "control", 3)
        self.assertEqual(app.asked, [])

    def test_a_read_that_works_never_asks_the_app(self):
        reader, app = Recorder("own-read"), Recorder("app")
        client = controlreads.Fallback(Recorder("own"), reader, app, said=lambda _t: None)
        self.assertEqual(client.comments("acme", "control", 3), ("own-read", "comments"))
        self.assertEqual(client.request("GET", "repos/acme/control"), ("own-read", "request"))
        self.assertEqual(app.asked, [])

    def test_a_get_request_falls_back_and_a_post_does_not(self):
        self.assertEqual(self.client.request("GET", "repos/acme/control/actions/runs/1/jobs"), ("app", "request"))
        self.assertEqual(self.client.request("POST", "repos/acme/control/issues/3/comments", body={}), ("own", "request"))


class Writes(unittest.TestCase):
    WRITES = ("comment", "update_comment", "create_issue", "close_issue", "update_issue", "add_labels", "remove_label", "ensure_label", "dispatch",
              "delete_run_artifacts", "merge", "create_pull", "put_file", "delete_branch", "assign")

    def test_no_write_goes_to_the_app_even_after_the_reads_fell_back(self):
        writer, app = Recorder("own"), Recorder("app")
        client = controlreads.Fallback(writer, Recorder("own-read", fail=limited()), app, said=lambda _t: None)
        client.comments("acme", "control", 3)
        for name in self.WRITES:
            self.assertEqual(getattr(client, name)("acme", "control", 3), ("own", name))
        self.assertEqual(app.asked, ["comments"])
        self.assertEqual(writer.asked, list(self.WRITES))

    def test_a_write_refused_for_the_limit_is_refused(self):
        writer, app = Recorder("own", fail=limited()), Recorder("app")
        client = controlreads.Fallback(writer, Recorder("own-read"), app, said=lambda _t: None)
        with self.assertRaises(RateLimited):
            client.comment("acme", "control", 3, "a ledger line")
        self.assertEqual(app.asked, [])

    def test_every_listed_read_is_a_read_of_the_client(self):
        for name in controlreads.READS:
            self.assertTrue(callable(getattr(GitHub, name, None)), name)
        for name in self.WRITES:
            self.assertNotIn(name, controlreads.READS)


class WhyWritesStay(unittest.TestCase):
    def test_a_ledger_line_the_app_wrote_counts_for_no_reader(self):
        body = markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "", run=fx.TICK_RUN) + "\nnote"
        by_actions = fx.comment(body, user=ACTIONS_BOT, id=1)
        by_app = fx.comment(body, user=fx.BOT, id=2)
        self.assertEqual(len(markers.run_entries([by_actions], ACTIONS_BOT)), 1)
        self.assertEqual(markers.run_entries([by_app], ACTIONS_BOT), [])
        self.assertEqual(starts.records([by_app]), [], "the start check takes no line the App wrote")


class StartCheck(unittest.TestCase):
    def test_the_start_check_goes_on_with_the_apps_reads(self):
        from test_starts import ME, Scene
        scene = Scene()
        reader = Recorder("own-read", fail=limited())
        client = controlreads.Fallback(FakeGitHub(), reader, scene.gh, said=lambda _t: None)
        line = starts.check(client, fx.cfg(), "work", scene.inputs, ME, fx.NOW)
        self.assertEqual(line["kind"], "start")
        self.assertTrue(client.fell_back)


if __name__ == "__main__":
    unittest.main()
