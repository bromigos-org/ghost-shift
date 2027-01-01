"""Talk and steer, the sandbox's side (docs/sessions.md, "A note to a running
ghost"): the ghosts tool's `reply` (only where the business turned steering
on), the notes left while no run worked handed to the next run's prompt and
claimed for it, the steering switch in business.yml and the capability the
tick sends."""

import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx

import ghosts_mcp
import work
from agentlib import config, sessions
from test_ghosts_mcp import GRANT, Broker
from scratch import tearDownModule  # noqa: E402,F401  (removes the temp folders the helpers it uses made)

NOTE = "msg_" + "a" * 26


class Reply(unittest.TestCase):
    def setUp(self):
        self.broker = Broker(self)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.grant_file = os.path.join(self.dir.name, "grant.json")
        self.grant = {"grant": GRANT, "url": self.broker.url, "expires_at": 1, "anchor": "github:1#7"}

    def call(self, arguments, talk=True):
        env = {"GHOSTS_GRANT_FILE": self.grant_file, **({"GHOSTS_TALK": "1"} if talk else {})}
        with mock.patch.dict(os.environ, env, clear=False):
            if not talk:
                os.environ.pop("GHOSTS_TALK", None)
            return ghosts_mcp.tool_call(self.grant, "reply", arguments, sleep=lambda _s: None)

    def test_only_where_steering_is_on(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GHOSTS_TALK", None)
            self.assertNotIn("reply", [t["name"] for t in ghosts_mcp.tools_for(self.grant)])
        with mock.patch.dict(os.environ, {"GHOSTS_TALK": "1"}):
            self.assertIn("reply", [t["name"] for t in ghosts_mcp.tools_for(self.grant)])
        self.assertEqual(self.call({"note": NOTE, "text": "x"}, talk=False)[0], True)
        self.assertEqual(self.broker.seen, [])

    def test_a_steer_acknowledged_is_written_down_for_the_hook(self):
        self.broker.answers.append((200, {"message_id": NOTE, "state": "acknowledged", "status": "applied"}))
        error, text = self.call({"note": NOTE, "changes": "API first, docs last", "conflicts": False})
        self.assertFalse(error, text)
        self.assertEqual(self.broker.seen[0]["path"], f"/v1/session/notes/{NOTE}/reply")
        self.assertEqual(json.loads(self.broker.seen[0]["body"]), {"changes": "API first, docs last", "conflicts": False})
        with open(os.path.join(self.dir.name, "notes-acked.json")) as handle:
            self.assertEqual(json.load(handle), [NOTE])

    def test_bad_arguments_and_refusals(self):
        self.assertTrue(self.call({"note": "nope", "text": "x"})[0])
        self.assertTrue(self.call({"note": NOTE, "text": "x", "to": "GS-1"})[0])
        self.broker.answers.append((400, {"error": "refused", "reason": "bad_request"}))
        error, text = self.call({"note": NOTE, "text": "OK"})
        self.assertTrue(error)
        self.assertIn("bad_request", text)


class NotesLeft(unittest.TestCase):
    def test_handed_to_the_next_runs_prompt_and_claimed_for_it(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
            area = os.path.join(tmp, "agent-area")
            os.makedirs(os.path.join(area, "control"))
            os.symlink(os.path.join(fx.ROOT if hasattr(fx, "ROOT") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"),
                       os.path.join(area, "control", "scripts"))
            self.assertEqual(work.waiting_notes(area, True), "", "no grant: nothing")
            os.makedirs(os.path.join(tmp, "agent-session"))
            with open(os.path.join(tmp, "agent-session", "grant.json"), "w") as handle:
                json.dump({"grant": GRANT, "url": "http://127.0.0.1:9"}, handle)
            steer = {"message_id": NOTE, "kind": "steer", "text": "API first.", "from": {"session_id": None, "kind": "person"}, "tenant": "bromigos"}
            calls = []

            def request(grant, method, path):
                calls.append((method, path))
                return (200, {"notes": [steer]}) if method == "GET" else (200, {"state": "delivered"})

            words = work.waiting_notes(area, True, request=request)
            self.assertIn("NOTES LEFT FOR THIS WORK", words)
            self.assertIn("API first.", words)
            self.assertIn("A steer from a person at Bromigos.", words)
            self.assertIn(("POST", f"/v1/session/notes/{NOTE}/delivered"), calls, "claimed for this run before it is shown")
            with open(os.path.join(tmp, "agent-session", "notes-state.json")) as handle:
                state = json.load(handle)
            self.assertEqual((state["shown"], state["unread"], state["steers"]), ([NOTE], [NOTE], [NOTE]), "the hook marks it read and never shows it again")
            self.assertEqual(work.waiting_notes(area, True, request=request), "", "once")


class Switch(unittest.TestCase):
    def test_off_unless_a_business_turns_it_on(self):
        self.assertFalse(config.parse(fx.BUSINESS).sessions_steer, "the other company: off")
        self.assertTrue(config.parse(fx.BUSINESS + "sessions:\n  steer: true\n").sessions_steer)
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS + "sessions:\n  steer: please\n")

    def test_the_capability(self):
        ctx = sessions.Context("bromigos", "acme", "control", "https://github.com", {"app": 101})
        caps = ctx.capabilities("app", 1, False)
        self.assertEqual((caps["message"]["state"], caps["steer"]["state"]), ("available", "not_enabled"))
        ctx.steer = True
        self.assertEqual(ctx.capabilities("app", 1, False)["steer"]["state"], "available")


if __name__ == "__main__":
    unittest.main()
