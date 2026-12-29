"""The shift controller (scripts/controller.py; docs/shift-controller.md): the
store-first rule (no GitHub fallback), the allowance floor, the code fetched
once per head as data, conditional reads, no token to a redirect, the shadow
comparison, the pod's identity. Everything outside is a stand-in.

Run: python3 -m unittest tests.test_controller -v
"""

import io
import json
import os
import sys
import tarfile
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import controller as C  # noqa: E402
from agentlib import brokerclient  # noqa: E402

SHA = "a" * 40
NEW_SHA = "b" * 40
ENV = {"SHIFT_COMPANY": "bromigos", "SHIFT_CONTROL_REPO": "example-org/control", "AGENT_BROKER_URL": "http://agent-broker.agent-broker.svc:8080",
       "SHIFT_WAKE_URL": "http://agent-broker.agent-broker.svc:8087"}

# The checkout's scripts, as stand-ins: the fetch writes the ledgers file the test asks for,
# the plan writes a plan, its cost and the answers it kept.
LEDGERSTORE = 'LEDGERS = {"runs": "Runs", "reviews": "Reviews"}\n'
FETCH = '''import json, os, sys
mode = open(os.path.join(os.environ["HOME"], "store-mode")).read().strip()
if mode != "down":
    parts = {"runs": {"lines": [], "complete": {"watermark": 1}}, "reviews": {"lines": [], "complete": None if mode == "partial" else {"watermark": 2}}}
    if mode == "missing":
        del parts["reviews"]
    json.dump({"schema": 2, "ledgers": parts, "runs": {"records": []}}, open(sys.argv[2], "w"))
'''
PLAN = '''import json, os, sys
out = sys.argv[sys.argv.index("--out") + 1]
folder = os.path.dirname(out)
assert os.environ["AGENT_PACE"] == "controller" and os.environ["GH_TOKEN"].startswith("ghs_")
kept_in = os.path.exists(os.path.join(folder, "plan-kept-in.json"))
json.dump({"actions": [{"type": "work", "repo": "app", "number": 7}, {"type": "schedule", "id": "nightly"}], "kept_in": kept_in,
           "unexplained": [{"repo": "app", "issue": 8, "title": "held, nothing says why"}]}, open(out, "w"))
json.dump({"outcome": "ok", "calls": 300, "seconds": 12.5}, open(os.path.join(folder, "plan-cost.json"), "w"))
json.dump({"entries": []}, open(os.path.join(folder, "plan-kept.json"), "w"))
'''


def tarball(files: dict, top: str = "bromigos-org-agents-aaaaaaa") -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as archive:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return raw.getvalue()


CODE = {"scripts/plan.py": PLAN, "scripts/ledgers_fetch.py": FETCH, "scripts/agentlib/__init__.py": "", "scripts/agentlib/ledgerstore.py": LEDGERSTORE}


class FakeGitHub:
    """api.github.com, and the storage GitHub redirects downloads to."""

    def __init__(self):
        self.calls, self.head, self.remaining, self.limit = [], SHA, 5000, 5000
        self.tick = None

    def __call__(self, method, url, headers=None, body=None, timeout=30, limit=None):
        headers = headers or {}
        self.calls.append((method, url, dict(headers)))
        if url.startswith("https://storage.example/"):
            assert "Authorization" not in headers, "the token never goes to the redirect"
            return 200, {}, self.tick_zip() if "artifact" in url else tarball(CODE)
        assert headers.get("Authorization", "").startswith("Bearer ghs_"), url
        path = url[len(C.GITHUB_API):]
        if path == "/rate_limit":
            return 200, {}, json.dumps({"resources": {"core": {"remaining": self.remaining, "limit": self.limit, "reset": int(time.time()) + 900}}}).encode()
        if path == "/repos/example-org/control/commits/main":
            if headers.get("If-None-Match") == f'"{self.head}"':
                return 304, {}, b""
            return 200, {"ETag": f'"{self.head}"'}, self.head.encode()
        if path.startswith("/repos/example-org/control/tarball/"):
            return 302, {"Location": "https://storage.example/tarball"}, b""
        if path.startswith("/repos/example-org/control/actions/workflows/tick.yml/runs"):
            return 200, {}, json.dumps({"workflow_runs": [{"id": 900}] if self.tick else []}).encode()
        if path == "/repos/example-org/control/actions/runs/900/artifacts?name=cycle-plan":
            return 200, {}, json.dumps({"artifacts": [{"id": 77, "expired": False}]}).encode()
        if path == "/repos/example-org/control/actions/artifacts/77/zip":
            return 302, {"Location": "https://storage.example/artifact"}, b""
        raise AssertionError(f"unexpected {method} {url}")

    def tick_zip(self) -> bytes:
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as packed:
            packed.writestr("cycle-plan.json", json.dumps({"schema": 1, "plan": self.tick}))
        return raw.getvalue()


class FakeBroker:
    def __init__(self):
        self.tokens = 0

    def token(self):
        self.tokens += 1
        return {"token": "ghs_" + "r" * 36, "expires_at": time.time() + 3600}

    def wait(self, seconds):
        return False, ()


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.settings = C.Settings.from_env(dict(ENV, SHIFT_STATE_DIR=self.dir.name))
        self.github, self.broker = FakeGitHub(), FakeBroker()
        self.controller = C.Controller(self.settings, self.broker, C.GitHub(send=self.github))
        self.store("up")

    def store(self, mode):
        os.makedirs(os.path.join(self.dir.name, "work"), exist_ok=True)
        with open(os.path.join(self.dir.name, "work", "store-mode"), "w") as handle:
            handle.write(mode)

    def paths(self):
        return [url[len(C.GITHUB_API):].split("?")[0] for _m, url, _h in self.github.calls if url.startswith(C.GITHUB_API)]


class Settings(unittest.TestCase):
    def test_what_it_needs_and_refuses(self):
        s = C.Settings.from_env(ENV)
        self.assertEqual((s.mode, s.branch, s.resync, s.floor, s.state), ("shadow", "main", 600, 0.3, "/state"))
        for change in ({"SHIFT_MODE": "act"}, {"SHIFT_COMPANY": "Bad Name"}, {"SHIFT_CONTROL_REPO": "agents"}, {"AGENT_BROKER_URL": "file:///x"},
                       {"SHIFT_RESYNC_SECONDS": "5"}, {"SHIFT_FLOOR": "1"}):
            with self.assertRaises(SystemExit, msg=change):
                C.Settings.from_env(dict(ENV, **change))


class Passes(Base):
    def test_a_pass_plans_with_the_store_and_keeps_its_answers(self):
        line = self.controller.one_pass("start")
        self.assertEqual(line["outcome"], "ok", line)
        self.assertEqual((line["calls"], line["decisions"], line["code"]), (300, 2, SHA[:12]))
        self.assertEqual((line["unexplained"], line["unexplained_first"]), (1, ["app#8"]), "the open-ticket rule, every pass")
        work = os.path.join(self.dir.name, "work")
        self.assertTrue(os.path.exists(os.path.join(work, "plan-kept-in.json")), "the next pass's kept answers")
        self.assertEqual(self.paths().count("/repos/example-org/control/tarball/" + SHA), 1)
        # The second pass: the head is a 304 (free), the code is not fetched again, and the plan had the kept answers.
        line = self.controller.one_pass("event")
        self.assertEqual(line["outcome"], "ok")
        with open(os.path.join(work, "plan.json"), encoding="utf-8") as handle:
            self.assertTrue(json.load(handle)["kept_in"])
        self.assertEqual(self.paths().count("/repos/example-org/control/tarball/" + SHA), 1)
        self.assertEqual(self.broker.tokens, 1, "the token is used until near its end")
        self.assertEqual((line["ok_share"], line["median_calls"]), (1.0, 300))

    def test_the_store_down_means_no_plan_and_no_github_fallback(self):
        for mode in ("down", "missing"):
            self.store(mode)
            line = self.controller.one_pass("resync")
            self.assertEqual(line["outcome"], "store_down", line)
            self.assertFalse(os.path.exists(os.path.join(self.dir.name, "work", "plan.json")))
        self.assertNotIn("/repos/example-org/control/actions/workflows/tick.yml/runs", self.paths())
        self.assertEqual(set(self.paths()), {"/rate_limit", "/repos/example-org/control/commits/main", "/repos/example-org/control/tarball/" + SHA})

    def test_a_ledger_without_a_complete_copy_is_named(self):
        self.store("partial")
        line = self.controller.one_pass("resync")
        self.assertEqual((line["outcome"], line["no_complete_copy"]), ("ok", ["reviews"]))

    def test_under_the_floor_it_defers_to_the_reset(self):
        self.github.remaining = 1000
        line = self.controller.one_pass("event")
        self.assertEqual(line["outcome"], "deferred")
        self.assertGreater(line["_wait"], 60)
        self.assertEqual(self.paths(), ["/rate_limit"])

    def test_a_new_head_is_fetched_and_the_old_code_removed(self):
        self.controller.one_pass("start")
        self.github.head = NEW_SHA
        self.controller.one_pass("event")
        self.assertEqual(sorted(os.listdir(os.path.join(self.dir.name, "code"))), [NEW_SHA])

    def test_shadow_compares_with_the_newest_tick_once(self):
        self.github.tick = {"actions": [{"type": "work", "repo": "app", "number": 7}, {"type": "merge", "repo": "app", "pr": 9}]}
        line = self.controller.one_pass("start")
        self.assertEqual((line["tick"], line["same"], line["only_controller"], line["only_tick"]), (900, 1, ["schedule:nightly"], ["merge:app#9"]))
        line = self.controller.one_pass("event")
        self.assertEqual(line["compare"], "no newer tick plan")


class FromTheLabsForge(Base):
    """SHIFT_FORGE=forgejo: the code from the lab's forge; GitHub is read for the plan alone."""

    def setUp(self):
        super().setUp()
        self.forge_calls = []
        token = os.path.join(self.dir.name, "forge-token")
        with open(token, "w", encoding="ascii") as handle:
            handle.write("f" * 40)
        self.settings = C.Settings.from_env(dict(ENV, SHIFT_STATE_DIR=self.dir.name, SHIFT_FORGE="forgejo",
                                                 SHIFT_FORGE_URL="http://forgejo-http.forgejo.svc:3000", SHIFT_FORGE_TOKEN_FILE=token))
        forge = C.Forgejo(self.settings, send=self.forgejo)
        self.controller = C.Controller(self.settings, self.broker, C.GitHub(send=self.github), forge=forge)

    def forgejo(self, method, url, headers=None, body=None, timeout=30, limit=None):
        self.forge_calls.append(url)
        self.assertEqual(headers, {"Authorization": "token " + "f" * 40})
        base = "http://forgejo-http.forgejo.svc:3000/api/v1/repos/example-org/control"
        if url == base + "/branches/main":
            return 200, {}, json.dumps({"commit": {"id": SHA}}).encode()
        if url == base + f"/archive/{SHA}.tar.gz":
            return 200, {}, tarball(CODE, top="agents")
        raise AssertionError(url)

    def test_the_code_comes_from_the_forge(self):
        line = self.controller.one_pass("start")
        self.assertEqual((line["outcome"], line["code"]), ("ok", SHA[:12]), line)
        self.assertEqual(len(self.forge_calls), 2)
        self.assertNotIn("/repos/example-org/control/commits/main", self.paths())
        self.assertFalse([p for p in self.paths() if "/tarball/" in p])

    def test_a_forge_needs_its_address(self):
        with self.assertRaises(SystemExit):
            C.Settings.from_env(dict(ENV, SHIFT_FORGE="forgejo"))
        with self.assertRaises(SystemExit):
            C.Settings.from_env(dict(ENV, SHIFT_FORGE="gitlab"))


class Pieces(unittest.TestCase):
    def test_a_tarball_is_unpacked_as_data_only(self):
        with tempfile.TemporaryDirectory() as where:
            C.unpack(tarball({"scripts/plan.py": "x"}), os.path.join(where, "ok"))
            self.assertTrue(os.path.isfile(os.path.join(where, "ok", "scripts", "plan.py")))
            with self.assertRaises(tarfile.TarError):
                C.unpack(tarball({"../../escape": "x"}), os.path.join(where, "bad"))
            self.assertFalse(os.path.exists(os.path.join(where, "escape")))

    def test_decision_keys(self):
        self.assertEqual(C.decision_key({"type": "merge", "repo": "app", "pr": 3}), "merge:app#3")
        self.assertEqual(C.decision_key({"type": "schedule", "id": "nightly"}), "schedule:nightly")
        self.assertEqual(C.decision_key({"type": "file_tracker_item", "kind": "plane", "item": {"key": "k1"}}), "file_tracker_item:plane k1")

    def test_the_pods_token_is_its_identity_and_never_printed(self):
        token = "eyJhbGciOiJSUzI1NiJ9.eyJpc3MiOiJrOHMifQ.c2ln"
        with tempfile.TemporaryDirectory() as where:
            path = os.path.join(where, "token")
            with open(path, "w", encoding="ascii") as handle:
                handle.write(token + "\n")
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"AGENT_IDENTITY_FILE": path}), redirect_stdout(out):
                self.assertEqual(brokerclient.identity_token("http://broker"), token)
            self.assertNotIn(token, out.getvalue(), "no ::add-mask:: line with it either")
            with mock.patch.dict(os.environ, {"AGENT_IDENTITY_FILE": path + ".missing"}), self.assertRaises(brokerclient.NoToken):
                brokerclient.identity_token("http://broker")


class Health(unittest.TestCase):
    """The kubelet's probe, served for real: the lab's first pod crash-looped at
    serve_health (2026-12-13) because `http`, this file's request function,
    shadowed the http.server module, and no test had started it."""

    def get(self, port, path):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as answer:
                return answer.status, json.loads(answer.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def serve(self, controller, serve_health=None):
        server = (serve_health or C.serve_health)(controller, 0, host="127.0.0.1")
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_healthz_answers_on_a_free_port(self):
        now = [1000.0]
        controller = mock.Mock(clock=lambda: now[0], beat=0.0, started=1000.0)
        port = self.serve(controller)
        self.assertEqual(self.get(port, "/healthz"), (200, {"status": "ok"}))
        self.assertEqual(self.get(port, "/elsewhere")[0], 404)
        now[0] += C.HEALTHY_SECONDS + 1
        self.assertEqual(self.get(port, "/healthz"), (503, {"status": "stale"}))

    def test_main_serves_health_before_its_first_pass(self):
        with tempfile.TemporaryDirectory() as state:
            seen = {}
            real = C.serve_health

            def serve(controller, port):
                self.assertEqual(port, 8081, "SHIFT_HEALTH_PORT's default")
                seen["port"] = self.serve(controller, real)

            def first_pass(_controller, once=False):
                seen["once"], seen["health"] = once, self.get(seen["port"], "/healthz")
            env = dict(ENV, SHIFT_STATE_DIR=state)
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(C, "serve_health", side_effect=serve), \
                    mock.patch.object(C.Controller, "run_forever", first_pass), redirect_stdout(io.StringIO()):
                self.assertEqual(C.main([]), 0)
            self.assertEqual(seen, {"port": seen["port"], "once": False, "health": (200, {"status": "ok"})})


if __name__ == "__main__":
    unittest.main()
