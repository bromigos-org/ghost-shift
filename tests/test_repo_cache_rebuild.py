"""A repository's dependency caches in a work run (docs/caches.md, "A
repository's caches in a run"), part 3: rebuild on a change. A
key the prepare job worked out that the broker does not keep means the lock
files changed: the finish job starts cache.yml for it once (a Runs ledger
line keeps it from being sent twice), and the next run is announced the
rebuilt archive.
"""

import hashlib
import json
import os
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from fake_github import ACTIONS_BOT, CONTROL, NOW, FakeGitHub

import repo_cache_lookup  # noqa: E402
import repo_cache_rebuild  # noqa: E402
from agentlib import brokerclient, markers, repocache, runtime  # noqa: E402
from test_repo_cache import GO_MOD, GO_SUM, business_cfg, repository  # noqa: E402
from test_repo_cache_start import go_archive, server  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Broker:
    """The broker's lookup over the keys it keeps: {key: (sha256, bytes)}."""
    def __init__(self):
        self.kept = {}

    def answer(self, request, max_bytes, timeout):
        body = json.loads(request.data)
        return 200, {"found": [{"arch": e["arch"], "key": e["key"], "sha256": self.kept[e["key"]][0], "bytes": self.kept[e["key"]][1]}
                               for e in body["entries"] if e["key"] in self.kept]}


class Rebuild(unittest.TestCase):
    def setUp(self):
        self.control = FakeGitHub()
        self.control.run_ledger()
        self.cfg = fx.cfg()
        patcher = mock.patch.object(runtime, "now", lambda: NOW)
        patcher.start()
        self.addCleanup(patcher.stop)

    def announce(self, lock: bytes, broker: Broker) -> str:
        with tempfile.TemporaryDirectory() as root:
            clone, commit = repository(root, {"go.mod": GO_MOD, "go.sum": lock})
            ask = repocache.ask_from_clone("app", (("go", "."),), "amd64", clone, commit, ["acme"])
        cfg = business_cfg()
        environ = {"AGENT_BROKER_URL": "http://agent-broker.example:8080", "GITHUB_REPOSITORY": f"{cfg.org}/{cfg.control_repo}", "REPO_CACHE_ASK": ask}
        with mock.patch.object(brokerclient, "identity_token", return_value="id-token"):
            return repo_cache_lookup.announce(environ, cfg, answer=broker.answer)

    def rebuild(self, text):
        return repo_cache_rebuild.rebuild(self.control, self.cfg, text, "lane-amd64", "main", NOW, 4242)

    def test_a_changed_lock_file_is_one_dispatch_and_the_next_run_starts_from_the_new_store(self):
        broker = Broker()
        old = self.announce(GO_SUM, broker)
        old_key = json.loads(old)["missing"][0]["key"]
        data = go_archive()
        broker.kept[old_key] = (hashlib.sha256(data).hexdigest(), len(data))
        self.assertEqual(json.loads(self.announce(GO_SUM, broker))["missing"], [], "the built store is kept: nothing to rebuild")
        # The lock file changes: another key, not kept.
        changed = self.announce(GO_SUM + b"golang.org/x/net v0.1.0 h1:x=\n", broker)
        (missing,) = json.loads(changed)["missing"]
        self.assertNotEqual(missing["key"], old_key)
        self.assertEqual([e["key"] for e in self.rebuild(changed)], [missing["key"]])
        self.assertEqual(self.control.did("dispatch"), [("dispatch", "cache.yml", "main", {"repo": "app", "ecosystem": "go", "dir": ".", "arch": "amd64",
                                                                                          "runner": "lane-amd64"})])
        (comment,) = self.control.did("comment")
        self.assertIn(f"<!-- agent-cache-build repo=app ecosystem=go dir=. arch=amd64 key={missing['key']} run=4242 -->", comment[3])
        # A second run before the build is kept: its line is on the ledger, so nothing is sent again.
        self.control.comment_map[(CONTROL, 3)].append({"body": comment[3], "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=5), "id": 7})
        self.assertEqual(self.rebuild(changed), [])
        self.assertEqual(len(self.control.did("dispatch")), 1)
        # cache.yml keeps the rebuilt archive: the next run is announced it and starts from it.
        broker.kept[missing["key"]] = (hashlib.sha256(data).hexdigest(), len(data))
        after = self.announce(GO_SUM + b"golang.org/x/net v0.1.0 h1:x=\n", broker)
        self.assertEqual([e["key"] for e in json.loads(after)["found"]], [missing["key"]])
        with tempfile.TemporaryDirectory() as root:
            env, _lines, miss = repocache.start_from(after, root, machine="x86_64", fetch=server(data, []))
        self.assertEqual((set(env), miss), ({"GOMODCACHE"}, ""))

    def test_a_line_older_than_a_day_lets_the_key_be_sent_again(self):
        broker = Broker()
        text = self.announce(GO_SUM, broker)
        key = json.loads(text)["missing"][0]["key"]
        line = markers.cache_build_line("app", "go", ".", "amd64", key, 1)
        self.control.comment_map[(CONTROL, 3)].append({"body": line, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(hours=30), "id": 7})
        self.assertEqual(len(self.rebuild(text)), 1)
        # Someone else's line counts for nothing.
        self.control.log.clear()
        self.control.comment_map[(CONTROL, 3)] = [{"body": line, "user": {"login": "mallory"}, "created_at": fx.ago(minutes=5), "id": 8}]
        self.assertEqual(len(self.rebuild(text)), 1)

    def test_nothing_missing_or_no_announcement_sends_nothing(self):
        self.assertEqual(self.rebuild(""), [])
        self.assertEqual(self.rebuild("{}"), [])
        kept = repocache.announcement("app", "http://front.example:8080", "c" * 40, [], [], [])
        self.assertEqual(self.rebuild(kept), [])
        self.assertEqual(self.control.did("dispatch"), [])

    def test_the_line_is_strict(self):
        with self.assertRaises(ValueError):
            markers.cache_build_line("app", "go", "../up", "amd64", "a" * 64, 1)
        with self.assertRaises(ValueError):
            markers.cache_build_line("app", "pip", ".", "amd64", "a" * 64, 1)

    def test_the_step_never_fails_the_job(self):
        with mock.patch.dict(os.environ, {"REPO_CACHE": "x"}), mock.patch.object(repo_cache_rebuild.config, "load", side_effect=OSError("x")), \
                mock.patch("sys.stdout"):
            self.assertEqual(repo_cache_rebuild.main(), 0)


class Workflow(unittest.TestCase):
    def test_the_finish_job_starts_it_with_the_workflows_own_token(self):
        with open(os.path.join(ROOT, ".github", "workflows", "work.yml"), encoding="utf-8") as handle:
            text = handle.read()
        finish = text.split("\n  finish:\n", 1)[1]
        self.assertIn("    needs: [ledgers, prepare, cachelookup, agent, verify, review, claude, labcheck, ledgers_publish]\n", finish)
        step = finish.split("      - name: Rebuild the repository's changed caches\n", 1)[1].split("\n      - name:", 1)[0]
        self.assertIn("if: always() && needs.cachelookup.outputs.repo_cache != ''", step)
        self.assertIn("REPO_CACHE: ${{ needs.cachelookup.outputs.repo_cache }}", step)
        self.assertIn("CONTROL_TOKEN: ${{ github.token }}", step)
        self.assertIn("run: python3 scripts/repo_cache_rebuild.py", step)
        self.assertNotIn("steps.app-token", step, "never the target repository's write token")


if __name__ == "__main__":
    unittest.main()
