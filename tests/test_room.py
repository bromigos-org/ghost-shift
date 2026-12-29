"""The room's two scripts (room/gate.py, room/claim.py; docs/security.md, "A model's run on the forge"), run as the forge
runs them: `python3 -I` on the file, from a folder that holds nothing else, against a stand-in broker."""

import hashlib
import http.server
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if not os.path.isdir(os.path.join(ROOT, "room")):          # that agents has it is held in test_this_business.py
    raise unittest.SkipTest("a copy: the room is made from agents alone")
sys.path[:0] = [os.path.join(ROOT, "room"), os.path.join(ROOT, "scripts")]
import claim  # noqa: E402
import gate  # noqa: E402
from agentlib import brokerclient  # noqa: E402

START = "st-" + "a1" * 16
IDENTITY, POD, JOB = "aWQ.aWQ.aWQ", "cG9k.cG9k.cG9k", "am9i.am9i.am9i"
GRANT, TOKEN = "G" * 43, "claude-token-value"
HERE = next((kind for kind, names in claim.MACHINES.items() if os.uname().machine in names), "")
FILES = {"in": b"the archive" * 1000, "commits": b"a bundle"}


class Broker(http.server.BaseHTTPRequestHandler):
    """Answers from `answers`, a list per path that is used up from the front (the last one stays), and keeps what it was sent."""

    def log_message(self, *_args):
        pass

    def _serve(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = self.path.split("?")[0]
        self.server.seen.append((self.command, self.path, self.headers.get("Authorization"), json.loads(body) if body else None))
        kept = self.server.answers.get(path) or [(404, {"error": "no_such_path"})]
        status, answer = kept.pop(0) if len(kept) > 1 else kept[0]
        raw = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        self.send_response(status)
        if 300 <= status < 400:
            self.send_header("Location", self.server.base + "/elsewhere")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = _serve


class Case(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        os.mkdir(os.path.join(self.folder, "room"))
        for name in ("gate.py", "claim.py"):
            shutil.copy(os.path.join(ROOT, "room", name), os.path.join(self.folder, "room", name))
        with open(os.path.join(self.folder, "pod-token"), "w", encoding="ascii") as handle:
            handle.write(POD + "\n")
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Broker)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = self.server.base = f"http://127.0.0.1:{self.server.server_port}"
        self.server.seen = []
        self.server.answers = {
            "/identity": [(200, {"value": IDENTITY})],
            "/v1/ticket": [(200, {"registered": True, "expires_at": 1})],
            "/v1/redeem": [(200, self.answer())],
            **{f"/v1/run/files/agent/{name}": [(200, data)] for name, data in FILES.items()},
        }

    def answer(self, **chain):
        return {"token": TOKEN, "session": {"grant": "S" * 43}, "chain": {
            "start": START, "step": "agent", "try": "1", "grant": GRANT, "files_url": self.base + "/v1/run/files",
            "in": {name: {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)} for name, data in FILES.items()},
            "out": {"session": 8, "out": 32}, **chain}}

    def env(self, **more):
        return {"PATH": os.environ["PATH"], "RUNNER_TEMP": self.folder, "RUN_START": START, "RUN_STEP": "agent", "RUN_TRY": "1", "AGENT_BROKER_URL": self.base, "RUN_MACHINE": HERE,
                "GITHUB_RUN_ID": "41", "GITHUB_RUN_ATTEMPT": "1", "ACTIONS_RUNTIME_TOKEN": JOB, "AGENT_POD_TOKEN_FILE": os.path.join(self.folder, "pod-token"),
                "ACTIONS_ID_TOKEN_REQUEST_URL": self.base + "/identity?api-version=2", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "ask", "HTTP_PROXY": "http://127.0.0.1:1", **more}

    def run_script(self, name, **more):
        done = subprocess.run([sys.executable, "-I", os.path.join(self.folder, "room", name)], env=self.env(**more), cwd=self.folder, capture_output=True, text=True, timeout=60)
        self.assertNotIn("Traceback", done.stderr + done.stdout)
        return done.returncode, done.stdout

    def asked(self, path):
        return [entry for entry in self.server.seen if entry[1].split("?")[0] == path]


class Machine(Case):
    """A repository that builds on amd64 alone would fail on the other machine somewhere in its tests: it is said first, and nothing is spent."""

    def test_a_machine_of_another_kind_claims_nothing(self):
        for want, here, right in (("", "x86_64", True), ("", "aarch64", False), ("arm64", "aarch64", True), ("arm64", "x86_64", False), ("riscv", "riscv64", False), ("", "", False)):
            with self.subTest(want=want, here=here):
                env = {"RUN_MACHINE": want} if want else {}
                if right:
                    self.assertIsNone(claim.machine(env, lambda: here))
                    continue
                with self.assertRaises(claim.Stop) as stop:
                    claim.machine(env, lambda: here)
                self.assertIn(f"this run is for {want or 'amd64'} machines, and this one is {here or 'unknown'}. Nothing was claimed", str(stop.exception))

    def test_it_is_looked_at_before_the_claim(self):
        wrong = "amd64" if os.uname().machine in claim.MACHINES["arm64"] else "arm64"
        code, said = self.run_script("claim.py", RUN_MACHINE=wrong)
        self.assertEqual((code, self.server.seen), (1, []), said)
        self.assertIn(f"::error::this run is for {wrong} machines", said)


class Gate(Case):
    def test_it_says_which_step_and_no_more(self):
        code, said = self.run_script("gate.py")
        self.assertEqual(code, 0, said)
        [(method, _path, bearer, body)] = self.asked("/v1/ticket")
        self.assertEqual((method, bearer, body), ("POST", "Bearer " + IDENTITY, {"start": START, "step": "agent", "try": "1"}))
        [(_method, path, bearer, _body)] = self.asked("/identity")
        self.assertEqual(bearer, "Bearer ask")
        self.assertIn("audience=" + self.base.replace(":", "%3A").replace("/", "%2F"), path)
        self.assertNotIn(IDENTITY, said.replace("::add-mask::" + IDENTITY, ""))

    def test_refused_it_ends_there(self):
        for status, error in ((403, "forbidden"), (409, "old_try"), (409, "another_run"), (409, "over"), (400, "bad"), (200, None), (302, "x")):
            with self.subTest(status=status, error=error):
                self.server.seen.clear()
                self.server.answers["/v1/ticket"] = [(status, {"error": error})]
                code, said = self.run_script("gate.py")
                self.assertEqual(code, 1)
                self.assertIn("::error::", said)
                self.assertEqual(len(self.asked("/v1/ticket")), 1)
                self.assertEqual(self.asked("/elsewhere"), [])

    def test_a_broker_that_cannot_say_yet_is_asked_again_with_a_new_token(self):
        self.server.answers["/identity"] = [(200, {"value": f"aWQ.aWQ.{n}"}) for n in ("a", "b", "c")]
        self.server.answers["/v1/ticket"] = [(503, {"error": "not_yet"}), (502, b"nginx"), (200, {"registered": True})]
        waits = []
        with mock.patch("builtins.print"):
            gate.register(self.env(), sleep=waits.append)
        self.assertEqual([entry[2] for entry in self.asked("/v1/ticket")], ["Bearer aWQ.aWQ.a", "Bearer aWQ.aWQ.b", "Bearer aWQ.aWQ.c"])
        self.assertTrue(waits and min(waits) >= 2, waits)       # within a second Forgejo gives the same token again

    def test_it_gives_up_after_its_patience(self):
        self.server.answers["/v1/ticket"] = [(503, {})]
        waits = []
        with mock.patch("builtins.print"), self.assertRaises(gate.Stop):
            gate.register(self.env(), sleep=waits.append)
        self.assertLessEqual(sum(waits), gate.PATIENCE)
        self.assertGreater(sum(waits), 180)

    INSIDE = "http://forgejo-http.forgejo-bromigos.svc.cluster.local:3000"
    WAY = "/api/actions/_apis/pipelines/workflows/41/idtoken?placeholder=true"
    LAB = {"FORGE_INTERNAL_URL": INSIDE, "ACTIONS_ID_TOKEN_REQUEST_URL": "https://forge.example.com" + WAY}

    def test_in_the_lab_it_asks_for_its_token_inside_the_cluster(self):
        """The forge names its public address, which no pod of the room reaches (2026-12-26: run 710 of sandbox-control asked there). Here nobody
        answers under that name, and the forge's name in the cluster is the stand-in."""
        self.server.answers[self.WAY.split("?")[0]] = [(200, {"value": IDENTITY})]
        connect, tried = socket.create_connection, []

        def names(address, *args, **kwargs):
            tried.append(address)
            if address[0] == "127.0.0.1" or address == ("forgejo-http.forgejo-bromigos.svc.cluster.local", 3000):
                return connect(self.server.server_address, *args, **kwargs)
            raise socket.gaierror("nobody has this name")
        with mock.patch.object(socket, "create_connection", names), mock.patch("builtins.print"):
            gate.register(self.env(**self.LAB), sleep=lambda _seconds: None)
        self.assertNotIn("forge.example.com", [host for host, _port in tried])
        [(_method, path, bearer, _body)] = self.asked(self.WAY.split("?")[0])
        self.assertEqual((path, bearer), (self.WAY + "&audience=" + urllib.parse.quote(self.base, safe=""), "Bearer ask"))
        self.assertEqual([entry[2] for entry in self.asked("/v1/ticket")], ["Bearer " + IDENTITY])

    def test_the_way_inside_is_the_engines_own_rule(self):
        """gate.py stands alone in the room, so it has a copy: of brokerclient's `_token_address`, letter for letter."""
        self.assertEqual((gate.INSIDE.pattern, gate.ISSUED.pattern), (brokerclient._FORGE_INSIDE_RE.pattern, brokerclient._FORGE_TOKEN_RE.pattern))
        there = self.LAB["ACTIONS_ID_TOKEN_REQUEST_URL"]
        for change in ({}, {"FORGE_INTERNAL_URL": "http://elsewhere:3000"}, {"FORGE_INTERNAL_URL": self.INSIDE + "/x"}, {"FORGE_INTERNAL_URL": self.INSIDE.replace("http:", "https:")},
                       {"ACTIONS_ID_TOKEN_REQUEST_URL": "https://forge.example.com/elsewhere"}, {"ACTIONS_ID_TOKEN_REQUEST_URL": there.replace("https:", "http:")},
                       {"ACTIONS_ID_TOKEN_REQUEST_URL": there + "&x=1"}):
            env = self.env(**{**self.LAB, **change})
            with self.subTest(change=change), mock.patch.object(gate, "ask", return_value=(200, {"value": IDENTITY})) as asked, mock.patch("builtins.print"):
                with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge", "FORGE_INTERNAL_URL": env["FORGE_INTERNAL_URL"]}):
                    try:
                        engine = brokerclient._token_address(env["ACTIONS_ID_TOKEN_REQUEST_URL"])
                    except brokerclient.NoToken:
                        engine = None
                self.assertEqual(engine is None, bool(change))
                if engine is None:
                    with self.assertRaises(gate.Stop):
                        gate.identity(env, "x")
                    asked.assert_not_called()           # the bearer goes to the forge and nowhere else
                else:
                    gate.identity(env, "x")
                    asked.assert_called_once_with(engine + "&audience=x", "ask")

    def test_what_it_was_not_started_with(self):
        for name, value in (("RUN_START", ""), ("RUN_START", "st-x"), ("RUN_STEP", "agent;x"), ("RUN_TRY", "10"), ("RUN_TRY", "0"), ("AGENT_BROKER_URL", "http://a/b@c"),
                            ("ACTIONS_ID_TOKEN_REQUEST_URL", "")):
            with self.subTest(name=name, value=value):
                self.assertEqual(self.run_script("gate.py", **{name: value})[0], 1)
        self.assertEqual(self.asked("/v1/ticket"), [])


class Claim(Case):
    def left(self):
        return sorted(name for name in os.listdir(self.folder) if name not in ("room", "pod-token"))

    def test_both_proofs_once_and_what_it_leaves(self):
        code, said = self.run_script("claim.py")
        self.assertEqual(code, 0, said)
        [(method, _path, bearer, body)] = self.asked("/v1/redeem")
        self.assertEqual((method, bearer), ("POST", "Bearer " + POD))
        self.assertEqual(body, {"start": START, "step": "agent", "try": "1", "run_id": "41", "run_attempt": "1", "job_token": JOB})
        kept = os.path.join(self.folder, "claim.json")
        self.assertEqual(stat.S_IMODE(os.stat(kept).st_mode), 0o600)
        with open(kept, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), self.answer())
        for name, data in FILES.items():
            with open(os.path.join(self.folder, "in", name), "rb") as handle:
                self.assertEqual(handle.read(), data)
            self.assertEqual([entry[2] for entry in self.asked(f"/v1/run/files/agent/{name}")], ["Bearer " + GRANT])
        # Hidden in the log before anything could print it.
        for value in (TOKEN, GRANT, "S" * 43, POD, JOB):
            self.assertIn("::add-mask::" + value, said)
            self.assertNotIn(value, said.replace("::add-mask::" + value, ""))

    def test_refused_it_ends_there_and_leaves_nothing(self):
        for status, error in ((403, "forbidden"), (409, "old_try"), (409, "another_run"), (409, "over"), (404, "x"), (302, "x")):
            with self.subTest(status=status, error=error):
                self.server.seen.clear()
                self.server.answers["/v1/redeem"] = [(status, {"error": error})]
                self.assertEqual(self.run_script("claim.py")[0], 1)
                self.assertEqual(len(self.asked("/v1/redeem")), 1)
                self.assertEqual(self.left(), [])

    def test_an_answer_that_is_not_this_steps(self):
        for what, answer in {
            "no chain": {"token": TOKEN},
            "another start": self.answer(start="st-" + "b" * 32),
            "another step": self.answer(step="tests"),
            "another try": self.answer(**{"try": "2"}),
            "a value of two lines": {**self.answer(), "token": "a\nb"},
        }.items():
            with self.subTest(what):
                self.server.answers["/v1/redeem"] = [(200, answer)]
                self.assertEqual(self.run_script("claim.py")[0], 1)
                self.assertEqual(self.left(), [])

    def test_the_gate_may_still_be_on_its_way(self):
        self.server.answers["/v1/redeem"] = [(409, {"error": "not_registered"}), (503, {}), (200, self.answer())]
        with mock.patch("builtins.print"):
            self.assertEqual(claim.claim(self.env(), sleep=lambda _s: None), self.answer())
        self.assertEqual(len(self.asked("/v1/redeem")), 3)

    def test_a_pod_without_its_own_token_never_asks(self):
        self.assertEqual(self.run_script("claim.py", AGENT_POD_TOKEN_FILE="/nowhere")[0], 1)
        self.assertEqual(self.run_script("claim.py", ACTIONS_RUNTIME_TOKEN="")[0], 1)
        self.assertEqual(self.server.seen, [])

    def files(self, chain):
        with mock.patch("builtins.print"):
            claim.files(chain, os.path.join(self.folder, "in"), sleep=lambda _s: None)

    def test_a_file_that_is_not_what_was_named(self):
        for what, answers in {"another text": [(200, b"x" * len(FILES["in"]))], "longer": [(200, FILES["in"] + b"x")], "shorter": [(200, FILES["in"][:-1])],
                              "gone": [(403, {})], "sent elsewhere": [(302, b"")]}.items():
            with self.subTest(what):
                self.server.answers["/v1/run/files/agent/in"] = answers
                with self.assertRaises(claim.Stop):
                    self.files(self.answer()["chain"])
                self.assertEqual(self.asked("/elsewhere"), [])
                shutil.rmtree(os.path.join(self.folder, "in"))

    def test_a_file_is_asked_for_again(self):
        self.server.answers["/v1/run/files/agent/in"] = [(503, {}), (200, FILES["in"][:7]), (200, FILES["in"])]
        self.files(self.answer()["chain"])
        self.assertEqual(len(self.asked("/v1/run/files/agent/in")), 3)

    def test_names_and_addresses_that_lead_elsewhere(self):
        good = {"sha256": "a" * 64, "bytes": 3}
        for what, chain in {
            "a path": {"in": {"../x": good}}, "a hidden one": {"in": {".x": good}}, "no hash": {"in": {"in": {"bytes": 3}}}, "a size in words": {"in": {"in": {**good, "bytes": "3"}}},
            "a size below nothing": {"in": {"in": {**good, "bytes": -1}}}, "true": {"in": {"in": {**good, "bytes": True}}}, "too many": {"in": {f"f{n}": good for n in range(9)}},
            "another user's address": {"files_url": "http://a@evil/x"}, "a file on this machine": {"files_url": "file:///etc"}, "with a question": {"files_url": self.base + "/x?y"},
            "no grant": {"grant": ""}, "no list": {"in": []},
        }.items():
            with self.subTest(what):
                with self.assertRaises(claim.Stop):
                    self.files(self.answer(**chain)["chain"])
                shutil.rmtree(os.path.join(self.folder, "in"), ignore_errors=True)
        self.assertEqual(self.server.seen, [])


class Alone(unittest.TestCase):
    def test_they_use_nothing_of_this_repository(self):
        """The room holds these two and nothing else of ours."""
        import ast
        for name in ("gate.py", "claim.py"):
            with open(os.path.join(ROOT, "room", name), encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
            used = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
            used |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
            self.assertEqual(sorted(used - set(sys.stdlib_module_names)), ["gate"] if name == "claim.py" else [], name)


if __name__ == "__main__":
    unittest.main()
