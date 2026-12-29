"""The client of a moved repository's ticket writes (scripts/agentlib/forgewrite.py):
github.py's names and arguments, each asked of the broker's /v1/forge/issue
with a fresh identity token, a key that a re-run of the job shares, and
GitHubError when the broker refuses or never answers."""
from __future__ import annotations

import json
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import brokerclient, forgewrite  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402


class Broker:
    def __init__(self, answers=None):
        self.asks, self.answers, self.tokens = [], list(answers or []), 0

    def token(self, audience):
        self.tokens += 1
        return f"a.b.{self.tokens}"

    def answer(self, request, max_bytes, timeout):
        self.asks.append({"url": request.full_url, "auth": request.headers["Authorization"], "body": json.loads(request.data), "raw": request.data})
        found = self.answers.pop(0) if self.answers else (200, {"result": "written", "answer": {"id": 1, "labels": [{"name": "x"}], "removed": True}})
        if isinstance(found, Exception):
            raise found
        return found


ENV_RUN = {"GITHUB_RUN_ID": "1", "GITHUB_REPOSITORY_OWNER": "example-org"}


def client(broker, run="4242", **more):
    return forgewrite.ForgeWrite("http://broker.example:8080", broker.token, environ={"GITHUB_RUN_ID": run, "GITHUB_REPOSITORY_OWNER": "example-org"}, answer=broker.answer,
                                 sleep=lambda s: None, **more)


class Ghosts(unittest.TestCase):
    def test_the_broker_speaks_as_the_cast_and_no_one_else(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        sys.path.insert(0, os.path.join(root, "broker"))
        import forgewrites
        with open(os.path.join(root, "ghosts", "cast.json"), encoding="utf-8") as handle:
            cast = {"ghost-" + ghost["id"].replace("_", "-") for ghost in json.load(handle)["ghosts"]}
        self.assertEqual(forgewrites.GHOSTS, cast)


class Writes(unittest.TestCase):
    def test_each_method_asks_its_action_with_githubs_arguments(self):
        broker = Broker()
        gh = client(broker)
        gh.comment("example-org", "app", 7, "hi")
        gh.update_comment("example-org", "app", 55, "v2")
        self.assertEqual(gh.add_labels("example-org", "app", 7, ["a", "a", "b"]), [{"name": "x"}])
        self.assertTrue(gh.remove_label("example-org", "app", 7, "a"))
        gh.close_issue("example-org", "app", 7, "not_planned")
        gh.reopen_issue("example-org", "app", 7)
        gh.create_issue("example-org", "app", "T", "B", ["l"], milestone=31)
        gh.update_issue("example-org", "app", 7, "new")
        gh.assign("example-org", "app", 7, ["ghost-builder"])
        gh.ensure_label("example-org", "app", "n", "ededed", "d")
        actions = [ask["body"]["action"] for ask in broker.asks]
        self.assertEqual(actions, ["comment", "edit_comment", "add_labels", "remove_label", "close", "reopen", "create", "edit", "assign", "ensure_label"])
        self.assertEqual(broker.asks[2]["body"]["labels"], ["a", "b"])
        self.assertEqual(broker.asks[6]["body"], {**broker.asks[6]["body"], "title": "T", "text": "B", "labels": ["l"], "assignees": [], "milestone": 31})
        self.assertTrue(all(ask["url"] == "http://broker.example:8080/v1/forge/issue" and ask["body"]["repo"] == "app" for ask in broker.asks))
        self.assertEqual(len({ask["auth"] for ask in broker.asks}), len(broker.asks), "a fresh token for each ask")
        self.assertNotIn("one", broker.asks[6]["body"], "the run's key: bound to the text, as before")
        gh.create_issue("example-org", "app", "T", "B", ["l"], key="c" * 64)
        self.assertEqual((broker.asks[-1]["body"]["key"], broker.asks[-1]["body"]["one"]), ("c" * 64, True), "a caller's own key: one ticket per key")

    def test_the_key_is_the_runs_and_the_asks(self):
        one, two, other = Broker(), Broker(), Broker()
        client(one).comment("example-org", "app", 7, "hi")
        client(two).comment("example-org", "app", 7, "hi")
        client(other, run="4243").comment("example-org", "app", 7, "hi")
        self.assertEqual(one.asks[0]["body"]["key"], two.asks[0]["body"]["key"], "a re-run of the job asks with the same key")
        self.assertNotEqual(one.asks[0]["body"]["key"], other.asks[0]["body"]["key"])
        client(one).comment("example-org", "app", 7, "hello")
        client(one).comment("example-org", "app", 7, "hi", speaker="ghost-builder")
        self.assertEqual(len({ask["body"]["key"] for ask in one.asks}), 3)
        client(one).comment("example-org", "app", 7, "hi", key="c" * 64)
        self.assertEqual(one.asks[-1]["body"]["key"], "c" * 64)
        # Anything but a comment or a ticket: each ask its own key, shared only by its retries.
        labels = Broker([OSError("down"), (200, {"result": "written", "answer": {"labels": []}}), (200, {"result": "written", "answer": {"labels": []}})])
        client(labels).add_labels("example-org", "app", 7, ["a"])
        client(labels).add_labels("example-org", "app", 7, ["a"])
        keys = [ask["body"]["key"] for ask in labels.asks]
        self.assertEqual((keys[0] == keys[1], keys[1] == keys[2]), (True, False))

    def test_who_speaks(self):
        broker = Broker()
        client(broker).comment("example-org", "app", 7, "hi")
        client(broker, speaker="ghost-vector").comment("example-org", "app", 7, "hi")
        client(broker).comment("example-org", "app", 7, "hi", speaker="ghost-builder")
        self.assertEqual([ask["body"]["as"] for ask in broker.asks], ["engine", "ghost-vector", "ghost-builder"])

    def test_a_broker_away_is_asked_again_and_a_refusal_is_githubs_error(self):
        broker = Broker([OSError("down"), (503, {"error": "unavailable"}), (200, {"result": "there", "answer": {"id": 3}})])
        self.assertEqual(client(broker).comment("example-org", "app", 7, "hi"), {"id": 3})
        self.assertEqual(len({ask["body"]["key"] for ask in broker.asks}), 1, "the same key each time")
        broker = Broker([(409, {"error": "not_moved"})])
        with self.assertRaises(GitHubError) as caught:
            client(broker).comment("example-org", "web", 7, "hi")
        self.assertEqual((caught.exception.status, caught.exception.message), (409, "not_moved"))
        self.assertEqual(len(broker.asks), 1, "a refusal is not asked again")
        broker = Broker([(503, {})] * 20)
        with self.assertRaises(GitHubError):
            client(broker).comment("example-org", "app", 7, "hi")
        self.assertEqual(len(broker.asks), 1 + len(brokerclient.waits(brokerclient.SHORT_PATIENCE)))

    def test_a_long_text_in_any_script_fits_the_brokers_limit(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        sys.path.insert(0, os.path.join(root, "broker"))
        import forgewrites
        broker = Broker()
        client(broker).comment("example-org", "app", 7, "漢" * forgewrites.MAX_TEXT)
        sent = broker.asks[0]["raw"]
        self.assertLessEqual(len(sent), forgewrites.MAX_ISSUE_BODY, "the bytes the client sent")
        self.assertIsNotNone(forgewrites.read_issue(sent))

    def test_the_longest_answer_is_read(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        sys.path.insert(0, os.path.join(root, "broker"))
        import forgewrites
        answer = json.dumps({"result": "written", "answer": {"body": "\U0001F600" * forgewrites.MAX_TEXT}})
        self.assertLessEqual(len(answer.encode()) + 4096, forgewrite.MAX_ANSWER_BYTES)

    def test_only_the_runs_own_organisation(self):
        broker = Broker()
        with self.assertRaises(GitHubError):
            client(broker).comment("other-org", "app", 7, "hi")
        self.assertEqual(broker.asks, [])

    def test_a_job_with_the_runs_pass_writes_with_it_and_without_one_says_so(self):
        import tempfile
        broker = Broker()
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "pass")
            with open(path, "w", encoding="ascii") as handle:
                handle.write("P" * 43)
            env = {"GITHUB_RUN_ID": "1", "GITHUB_REPOSITORY_OWNER": "example-org", "FORGE_WRITE_PASS_FILE": path}
            with unittest.mock.patch.dict(os.environ, env):
                gh = forgewrite.ForgeWrite.with_pass("http://broker.example:8080", environ=env, answer=broker.answer, sleep=lambda s: None)
                gh.comment("example-org", "app", 7, "hi")
        self.assertEqual(broker.asks[0]["auth"], "Bearer " + "P" * 43)
        with unittest.mock.patch.dict(os.environ, {"FORGE_WRITE_PASS_FILE": "/nowhere"}):
            gh = forgewrite.ForgeWrite.with_pass("http://broker.example:8080", environ=ENV_RUN, answer=broker.answer, sleep=lambda s: None)
            import contextlib
            import io
            out = io.StringIO()
            with self.assertRaises(GitHubError), contextlib.redirect_stdout(out):
                gh.comment("example-org", "app", 7, "hi")
            self.assertIn("::warning::the lab forge was not asked", out.getvalue())

    def test_only_a_workflow_run_writes(self):
        with self.assertRaises(GitHubError):
            client(Broker(), run="").comment("example-org", "app", 7, "hi")
        with self.assertRaises(ValueError):
            forgewrite.ForgeWrite("broker.example", lambda audience: "a.b.c")


if __name__ == "__main__":
    unittest.main()
