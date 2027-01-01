"""scripts/schedule_github.py (docs/schedules.md, "The scheduled jobs' own
budget"): the ledgers job seals this run's ticket for the scheduled jobs'
own App; the prepare and file jobs exchange it for their tokens. Without an
App, a broker or a ticket, or on any failure, nothing is written and the
fleet's App's step runs: never a failed job, never a value in the log."""

import ast
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import schedule_github  # noqa: E402
from agentlib import brokerclient, sealed  # noqa: E402

TICKET = "T" * 43
TOKEN = "ghs_" + "s" * 36


class ScheduleGitHub(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.output = os.path.join(self.dir.name, "output")
        open(self.output, "w").close()
        env = {"RUNNER_TEMP": self.dir.name, "GITHUB_OUTPUT": self.output, "AGENT_BROKER_URL": "http://agent-broker.example:8080"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.posts = []

    def run_it(self, argv, answer):
        def post(broker, path, bearer, body=None, **kwargs):
            self.posts.append((path, bearer() if callable(bearer) else bearer, body, kwargs))
            if isinstance(answer, Exception):
                raise answer
            return answer
        out = io.StringIO()
        with mock.patch.object(brokerclient, "post", post), mock.patch.object(brokerclient, "identity_token", lambda audience: "a.b.c"), \
                contextlib.redirect_stdout(out):
            code = schedule_github.main(argv)
        self.assertEqual(code, 0, "never fails the job")
        with open(self.output, encoding="utf-8") as handle:
            return out.getvalue(), handle.read()

    def seal_as_ledgers(self):
        """What the ledgers job sealed, where the fetch step puts it."""
        os.makedirs(os.path.join(self.dir.name, "sealed-ledgers"))
        with open(os.path.join(self.dir.name, "sealed-ledgers", "sealed.json"), "w", encoding="utf-8") as handle:
            json.dump({"github_ticket": TICKET}, handle)

    def test_the_ledgers_job_seals_the_ticket_and_announces_only_its_hash(self):
        said, output = self.run_it(["ticket"], (200, {"ticket": TICKET, "expires_at": 1, "uses": 6}))
        self.assertEqual(self.posts[0][:3], ("/v1/schedule/ticket", "a.b.c", None))
        with open(sealed.out_path(), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"github_ticket": TICKET})
        self.assertRegex(output, r"\Asealed_sha256=[0-9a-f]{64}\nsuffix=[0-9a-f]{16}\nown_app=1\n\Z", "and that the company has the App, nothing more")
        self.assertEqual(said.count(f"::add-mask::{TICKET}"), 1)
        self.assertNotIn(TICKET, said.replace(f"::add-mask::{TICKET}", ""))

    def test_no_app_no_broker_or_a_failure_seals_nothing(self):
        for answer in ((404, {"error": "no_app"}), (503, {"error": "unavailable"}), (200, {"ticket": "short"}),
                       brokerclient.NoToken("it did not answer")):
            said, output = self.run_it(["ticket"], answer)
            self.assertEqual(output, "", answer)
            self.assertFalse(os.path.exists(sealed.out_path()), answer)
            self.assertIn("mint from the fleet's App", said)
        with mock.patch.dict(os.environ, {"AGENT_BROKER_URL": ""}):
            self.posts.clear()
            said, output = self.run_it(["ticket"], (200, {"ticket": TICKET}))
            self.assertEqual((output, self.posts), ("", []))

    def test_a_job_exchanges_the_ticket_for_a_masked_token_output(self):
        self.seal_as_ledgers()
        said, output = self.run_it(["token", "--scopes", "issues=write", "--repositories", "site,app"],
                                   (200, {"token": TOKEN, "expires_at": 1, "app": "schedule"}))
        self.assertEqual(self.posts, [("/v1/schedule/token", TICKET, {"permissions": {"issues": "write"}, "repositories": ["app", "site"]},
                                       {"wait_for": 0})])
        self.assertEqual(output, f"token={TOKEN}\n")
        self.assertEqual(said.count(f"::add-mask::{TOKEN}"), 1)
        self.assertNotIn(TOKEN, said.replace(f"::add-mask::{TOKEN}", ""))
        self.assertNotIn(TICKET, said)
        # Its calls are counted against this App's allowance, apart from the fleet's (agentlib/ghspend.py).
        from agentlib import github as github_mod
        self.assertEqual(github_mod.budget_of(TOKEN), "schedule", "RUNNER_TEMP is the test's folder")
        # The ticket stays for the job's later mints (its last step removes the folder).
        self.run_it(["token", "--scopes", "metadata=read,pull-requests=read"], (200, {"token": TOKEN}))
        self.assertEqual(self.posts[-1][2], {"permissions": {"metadata": "read", "pull_requests": "read"}})

    def test_a_github_that_does_not_answer_is_said_in_the_broker_s_own_word_only(self):
        self.seal_as_ledgers()
        before = ""
        for reason, away in (("github_unreachable", True), ("github_slow", True), ("github_502", True), ("github_limited", False), ("github_429", False),
                             ("github_403", False), ("no_app", False), ("other_account", False), ("", False)):
            with self.subTest(reason), mock.patch.object(brokerclient, "answer", lambda request, *a, **k: (503, {"error": "unavailable", "reason": reason})):
                with self.assertRaises(brokerclient.NoToken) as said:
                    brokerclient.post("http://broker.example:8080", "/v1/schedule/token", TICKET, {}, wait_for=0)
            _said, output = self.run_it(["token", "--scopes", "issues=write"], said.exception)
            self.assertEqual(output[len(before):], "github=away\n" if away else "", reason)
            before = output

    def test_the_word_is_the_one_the_broker_s_own_code_says(self):
        """The broker's own mint, against an address where nobody answers: a word changed there turns this red."""
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "broker"))
        self.addCleanup(sys.path.remove, os.path.join(os.path.dirname(HERE), "broker"))
        import egress
        import schedtoken
        os.makedirs(os.path.join(self.dir.name, "acme"))
        for name, value in (("github_app_id", "1"), ("github_app_installation_id", "2"), ("github_app_private_key", "key")):
            with open(os.path.join(self.dir.name, "acme", name), "w", encoding="ascii") as handle:
                handle.write(value)
        desk = schedtoken.ScheduleDesk(self.dir.name, jwt=lambda *_a: "jwt")
        with mock.patch.object(egress, "GITHUB_API", "http://127.0.0.1:1"):
            minted, why = desk.mint("acme", "acme", {"metadata": "read"}, (), 0.0)
        self.assertEqual((minted, why), (None, "github_unreachable"))
        self.assertTrue(schedule_github._AWAY_RE.fullmatch(why))
        for status, away in ((502, True), (503, True), (401, False), (403, False), (404, False)):
            desk.send = lambda *_a, status=status, limit=None: (status, b"")
            _minted, why = desk.mint("acme", "acme", {"metadata": "read"}, (), 0.0)
            self.assertEqual((bool(schedule_github._AWAY_RE.fullmatch(why)), egress._away(why)), (away, away), why)

    def test_no_ticket_or_any_failure_leaves_the_fleets_app_to_mint(self):
        said, output = self.run_it(["token", "--scopes", "issues=write"], (200, {"token": TOKEN}))
        self.assertEqual((output, self.posts), ("", []), "no ticket: not even asked")
        self.seal_as_ledgers()
        for answer in ((403, {"error": "forbidden"}), (503, {"error": "unavailable", "reason": "github_403"}), (200, {"token": "x"}),
                       brokerclient.NoToken("it did not answer")):
            said, output = self.run_it(["token", "--scopes", "issues=write"], answer)
            self.assertEqual(output, "", answer)
            self.assertIn("minting from the fleet's App", said)

    def test_only_what_the_app_gives_is_asked_for(self):
        self.seal_as_ledgers()
        for scopes in ("contents=write", "administration=read", "issues=admin", ""):
            said, output = self.run_it(["token", "--scopes", scopes], (200, {"token": TOKEN}))
            self.assertEqual(output, "", scopes)
        said, output = self.run_it(["token", "--scopes", "issues=write", "--repositories", "a/b"], (200, {"token": TOKEN}))
        self.assertEqual((output, self.posts), ("", []))

    def test_the_apps_permissions_are_the_brokers_and_the_receivers(self):
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "broker"))
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "sessions"))
        try:
            import schedtoken  # noqa: PLC0415
        finally:
            sys.path.pop(0)
            sys.path.pop(0)
        self.assertEqual(schedule_github.PERMISSIONS, schedtoken.SCHEDULE_PERMISSIONS)
        with open(os.path.join(os.path.dirname(HERE), "sessions", "connect.py"), encoding="utf-8") as handle:
            text = handle.read()
        start = text.index("GITHUB_SCHEDULE_PERMISSIONS = ")
        self.assertEqual(ast.literal_eval(text[start + len("GITHUB_SCHEDULE_PERMISSIONS = "):text.index("}", start) + 1]), schedtoken.SCHEDULE_PERMISSIONS)


if __name__ == "__main__":
    unittest.main()
