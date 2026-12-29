"""The always-on desk's two workflows' scripts (scripts/desk_service.py;
docs/desk-always-on.md, "A call's page and memory" and "Where a call's
outputs go"), and the desk's side of the page it is given (deskd
`call_files`). The broker and GitHub are stand-ins; nothing of a record or a
note reaches a log line or a job output."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # scratch.py, from any folder
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "desk"))

import deskd  # noqa: E402
import desk_finish  # noqa: E402
import desk_service  # noqa: E402
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)

PAGE = {"schema": 1, "date": "2026-12-09", "business": "example", "repo": "example-org/control", "issue": 41,
        "url": "https://github.com/example-org/control/issues/41", "anchor": "github:123#41", "records": [], "asked": ["2026-12-09", "2026-12-02"],
        "view": "", "earlier": [{"date": "2026-12-02", "issue": 30, "items": [], "decisions": ["Ship it"]}], "problems": [],
        "brief": [{"file": "call-demo", "title": "Since last call", "demo": True, "order": 1}]}
RECORD = {"date": "2026-12-02", "text": "We decided to ship.\nThen lunch.", "kind": "plane", "ref": "ticket 1", "url": ""}


class Scripts(unittest.TestCase):
    def setUp(self):
        self.temp = mkdtemp()
        self.output = os.path.join(self.temp, "github-output")
        self.env = mock.patch.dict(os.environ, {"RUNNER_TEMP": self.temp, "GITHUB_OUTPUT": self.output, "AGENT_BROKER_URL": "http://broker.test:8080",
                                                "AGENTS_ENABLED": "true"})
        self.env.start()
        self.addCleanup(self.env.stop)
        for target, value in (("load", lambda need_timezone=True: object()),):
            patcher = mock.patch.object(desk_service.config, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("require_enabled", "require_control_repo", "summary"):
            patcher = mock.patch.object(desk_service.runtime, name, lambda *a, **k: None)
            patcher.start()
            self.addCleanup(patcher.stop)

    def outputs(self) -> dict:
        with open(self.output, encoding="utf-8") as handle:
            return dict(line.rstrip("\n").split("=", 1) for line in handle if "=" in line)

    def hand_on(self, producer: str):
        """What the workflow's fetch and check steps do with a job's sealed file."""
        os.makedirs(os.path.join(self.temp, f"sealed-{producer}"))
        os.replace(os.path.join(self.temp, "sealed-out", "sealed.json"), os.path.join(self.temp, f"sealed-{producer}", "sealed.json"))

    def test_the_page_is_sealed_then_offered_with_its_records(self):
        calls = os.path.join(self.temp, "desk-in", "calls")
        os.makedirs(calls)
        with open(os.path.join(calls, "call.json"), "w", encoding="utf-8") as handle:
            json.dump(PAGE, handle)
        with mock.patch.dict(os.environ, {"DESK_IN": os.path.join(self.temp, "desk-in")}):
            self.assertEqual(desk_service.seal(), 0)
        digest = self.outputs()["sealed_sha256"]
        self.hand_on("prepare")
        sent, printed = [], io.StringIO()

        def post(broker, path, bearer, body):
            sent.append((broker, path, body))
            return 200, {"schema": 1, "offered": body["offer"]}

        def fetch(cfg, broker, identity, answer, when):
            return (dict(RECORD) if when == "2026-12-02" else None), []

        with mock.patch.dict(os.environ, {"DESK_OFFER": "dsj_" + "a" * 24, "SEALED_SHA256": digest}), contextlib.redirect_stdout(printed):
            self.assertEqual(desk_service.prepared(post=post, fetch=fetch), 0)
        (broker, path, body), = sent
        self.assertEqual((broker, path, body["offer"]), ("http://broker.test:8080", "/v1/desk/prepared", "dsj_" + "a" * 24))
        self.assertEqual({k: body["call"][k] for k in ("issue", "anchor", "date")}, {"issue": 41, "anchor": "github:123#41", "date": "2026-12-09"})
        self.assertEqual(body["call"]["brief"], PAGE["brief"])
        with open(os.path.join(desk_service.config.repo_root(), "desk.yml"), encoding="utf-8") as handle:
            self.assertEqual(body["settings"]["desk.yml"], handle.read(), "this business's own settings go with its call")
        self.assertIn("business.yml", body["settings"])
        self.assertLessEqual(set(body["settings"]), {"desk.yml", "business.yml", "tracker.md"})
        (record,) = body["records"]
        self.assertEqual(record["date"], "2026-12-02")
        self.assertIn("L0001 | We decided to ship.", record["text"], "numbered as the wrap-up numbers it")
        self.assertIn("2026-12-09: no record", body["call"]["problems"][0])
        self.assertNotIn("decided to ship", printed.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.temp, "sealed-prepare", "sealed.json")), "taken, not left for a later step")

    def test_a_tampered_seal_is_never_offered(self):
        calls = os.path.join(self.temp, "desk-in", "calls")
        os.makedirs(calls)
        with open(os.path.join(calls, "call.json"), "w", encoding="utf-8") as handle:
            json.dump(PAGE, handle)
        with mock.patch.dict(os.environ, {"DESK_IN": os.path.join(self.temp, "desk-in")}):
            desk_service.seal()
        self.hand_on("prepare")
        with mock.patch.dict(os.environ, {"DESK_OFFER": "dsj_" + "a" * 24, "SEALED_SHA256": "0" * 64}), \
                mock.patch.object(desk_service.runtime, "fail", side_effect=SystemExit(1)), self.assertRaises(SystemExit):
            desk_service.prepared(post=lambda *a: self.fail("nothing is sent"), fetch=lambda *a: (None, []))

    def test_the_outputs_are_fetched_sealed_then_unpacked_as_desk_finish_reads_them(self):
        files = {"desk.json": base64.b64encode(json.dumps({"decisions": ["Ship it"]}).encode()).decode(),
                 "call-notes.md": base64.b64encode(b"The founders' notes.").decode(),
                 "../evil": base64.b64encode(b"x").decode()}
        printed = io.StringIO()

        def post(broker, path, bearer, body, max_bytes=0):
            self.assertEqual((path, body), ("/v1/desk/finished", {"schema": 1, "id": "dsf_" + "b" * 24}))
            return 200, {"schema": 1, "date": "2026-12-09", "issue": 41, "files": files, "stored": "912345678901234-2"}

        with mock.patch.dict(os.environ, {"DESK_FINISHED": "dsf_" + "b" * 24}), contextlib.redirect_stdout(printed):
            self.assertEqual(desk_service.finished(post=post), 0)
        out = self.outputs()
        self.assertEqual((out["date"], out["issue"], out["stored"]), ("2026-12-09", "41", "912345678901234-2"))
        self.assertNotIn("founders' notes", open(self.output, encoding="utf-8").read() + printed.getvalue(), "never an output or a log line")
        self.hand_on("fetch")
        tar = os.path.join(self.temp, "out", "desk-out.tar")
        with mock.patch.dict(os.environ, {"SEALED_SHA256": out["sealed_sha256"], "DESK_RESULT_TAR": tar}):
            self.assertEqual(desk_service.unseal(), 0)
        found = desk_finish.unpack(tar)
        self.assertEqual(sorted(found), ["call-notes.md", "desk.json"])
        self.assertEqual(found["call-notes.md"], "The founders' notes.")

    def test_only_a_brokers_id_is_fetched(self):
        with mock.patch.dict(os.environ, {"DESK_FINISHED": "../../x"}), \
                mock.patch.object(desk_service.runtime, "fail", side_effect=SystemExit(1)), self.assertRaises(SystemExit):
            desk_service.finished(post=lambda *a, **k: self.fail("nothing is asked"))


class CallFiles(unittest.TestCase):
    def test_the_brokers_page_becomes_call_json_as_the_prepare_job_writes_it(self):
        home = mkdtemp()
        answer = {"call": {"repo": "example-org/control", "url": PAGE["url"], "issue": 41, "date": "2026-12-09", "business": "example",
                           "brief": PAGE["brief"], "problems": ["one"], "meet": "https://meet.google.com/abc-defg-hij"},
                  "earlier": PAGE["earlier"], "records": [{"date": "2026-12-02", "text": "# The call's record\n\nL0001 | Ship.\n"}]}
        env = deskd.call_files(home, answer, {"join": "dsj_" + "a" * 24, "date": "2026-12-09"})
        with open(os.path.join(env["DESK_CALLS"], "call.json"), encoding="utf-8") as handle:
            call = json.load(handle)
        self.assertEqual((call["issue"], call["brief"], call["problems"], call["earlier"][0]["decisions"]), (41, PAGE["brief"], ["one"], ["Ship it"]))
        self.assertEqual(env["DESK_MEET_URL"], "https://meet.google.com/abc-defg-hij")
        (record,) = call["records"]
        with open(os.path.join(env["DESK_CALLS"], record["file"]), encoding="utf-8") as handle:
            self.assertIn("L0001 | Ship.", handle.read())

    def test_the_companys_own_files_come_with_the_call(self):
        """One image serves every company: who directs VECTOR is in the call's own desk.yml, never the image's."""
        home = mkdtemp()
        board = deskd.Board(os.path.join(home, "shown"), deskd.Call(os.path.join(home, "standby")))
        plain = deskd.desklib.parse("")
        env = deskd.call_files(home, {"settings": {"desk.yml": "hours: 2\npeople:\n  acct_owner: Ada\n", "business.yml": "b", "tracker.md": "t",
                                                   "policy.yml": "never asked for"}}, {})
        self.assertEqual({k for k in env if k != "DESK_CALLS" and not k.startswith(("GITHUB", "DESK_MEET"))},
                         {"DESK_SETTINGS", "DESK_BUSINESS_FILE", "DESK_TRACKER_FILE"})
        self.assertEqual(os.stat(env["DESK_SETTINGS"]).st_mode & 0o777, 0o600)
        settings = deskd.call_settings(env, plain, board)
        self.assertEqual((settings.people, settings.hours), ({"acct_owner": "Ada"}, 2))
        self.assertEqual(board.says, [])
        self.assertIs(deskd.call_settings({}, plain, board), plain)
        self.assertIn("nobody in the chat can direct VECTOR", board.says[-1]["text"], "never silently")


if __name__ == "__main__":
    unittest.main()
