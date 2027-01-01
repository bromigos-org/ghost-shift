"""One ledger there and back, twice, through the code each side runs
(docs/sessions.md, "The store as the ledgers' record"): the
engine's one write path (agentlib/ledgerwrite.py), the tick's step that moves
a ledger (scripts/ledger_sources.py), the real store on Postgres, and the
readers' own reading of a part and GitHub's tail (agentlib/ledgerread.py).

Only GitHub and the broker are stood in for: a list of comments, and a relay
that stamps the writer as the broker does (broker/tests/test_ledger_write.py
holds the broker's own side).

What it holds: github -> dual -> store -> github -> dual -> store, with a
line of a work run and one of the tick's written in every interval and one
begun in each interval and finished in the next, and each is read exactly
once, before the session store's run has copied the newest comments (they
are GitHub's tail then) and after; so is one written while GitHub or the
store does not answer, or whose comment GitHub made without saying so.

Run: SESSIONS_TEST_DSN=... python3 -m unittest discover -s sessions/tests -p test_ledger_roundtrip.py -v
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))

import ledger_sources  # noqa: E402
import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import brokerclient, ledgerread, ledgerstore, ledgerwrite  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402
from test_sessions import DSN  # noqa: E402

TENANT = "example-co"


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def stamp() -> str:
    return now().strftime("%Y-%m-%dT%H:%M:%SZ")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class RoundTrip(T.DatabaseCase):
    def setUp(self):
        super().setUp()
        self.comments, self.copied, self.written, self.at_send = [], 0, [], None
        self.github_down = self.store_down = self.comment_lost = False
        self.copied_at = stamp()
        self.workflow, self.run = "work.yml", 5101
        self.wanted, self.ledger, self.title = "github", "github_spend", "GitHub spend"
        for patch in (mock.patch.object(S, "LEDGER_SOURCE_GAP", 1), mock.patch.object(S, "LEDGER_DUAL_SECONDS", 1),
                      mock.patch.object(brokerclient, "post", self.relay), mock.patch.object(ledgerwrite, "_IDENTITY", [lambda _b: f"t{time.monotonic_ns()}"]),
                      mock.patch.object(brokerclient, "identity_token", lambda _b: "tick"), mock.patch.object(brokerclient, "may_ask", lambda: True),
                      mock.patch.object(ledgerwrite, "_comment", self.comment), mock.patch.dict(ledgerwrite._KNOWN, {}, clear=True),
                      mock.patch.dict(os.environ, {"AGENT_BROKER_URL": "http://broker.test:8080"})):
            patch.start()
            self.addCleanup(patch.stop)

    def ask_store(self, path: str, body: dict):
        return self.writer.handle("POST", path, {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": TENANT},
                                  "192.0.2.1", json.dumps(body).encode())[:2]

    def relay(self, _broker, route, bearer, body, wait_for=None, **_kw):
        bearer()
        if self.at_send and body.get("lines"):
            then, self.at_send = self.at_send, None
            then()
        if self.store_down:
            raise brokerclient.NoToken("not usable")
        self.assertNotIn("writer", body)
        path = {"/v1/sessions/ledger/write": "/v1/ledger/lines", "/v1/sessions/ledger": "/v1/ledger/lines", "/v1/sessions/ledger/source": "/v1/ledger/source"}[route]
        self.assertTrue(route == ledgerwrite.WRITE_ROUTE or self.workflow == "tick.yml", "the tick's routes are the tick's")
        return self.ask_store(path, dict(body, writer={"workflow": self.workflow, "run": self.run}))

    def comment(self, _gh, _cfg, _base, line, body=""):
        if self.github_down:
            raise GitHubError(502, "POST", "comments", "down")
        self.comments.append({"id": 9000 + len(self.comments), "body": line, "created_at": stamp(), "user": {"login": ACTIONS_BOT}})
        if self.comment_lost:
            raise GitHubError(502, "POST", "comments", "the answer was lost")
        return self.comments[-1]

    def write(self, workflow="work.yml", then=None) -> None:
        self.workflow, self.run = workflow, self.run + 1
        self.at_send = then
        ledgerwrite._KNOWN.clear()          # each run is a process of its own
        line = f"<!-- agent-github-spend run={self.run} attempt=1 workflow={workflow[:-4]} jobs=finish -->\nspent"
        with mock.patch.dict(os.environ, {"GITHUB_WORKFLOW_REF": f"o/agents/.github/workflows/{workflow}@refs/heads/main"}), \
                contextlib.redirect_stdout(io.StringIO()):
            ledgerwrite.append(None, mock.Mock(ledger_sources={self.ledger: self.wanted}), self.title, line)
        self.written.append(line)

    def move(self) -> str:
        """The tick's step, as often as it takes to get where the configuration wants it."""
        held = self.workflow, self.run
        self.workflow, self.run = "tick.yml", 77
        for _ in range(12):
            time.sleep(1.1)        # a boundary is the store's next whole second
            if ledger_sources.move("http://broker.test:8080", self.ledger, self.wanted) == self.wanted:
                break
        else:
            self.fail(f"never got to {self.wanted}")
        time.sleep(1.1)
        self.workflow, self.run = held
        return self.wanted

    def copy(self) -> None:
        """The session store's run: every comment it has not copied yet, and when it did."""
        copies = [{"key": f"gh-{c['id']}", "comment_id": c["id"], "mirror_issue": 4, "month": c["created_at"][:7], "body": c["body"], "author": ACTIONS_BOT,
                   "at": c["created_at"]} for c in self.comments[self.copied:]]
        if copies:
            status, answer = self.ask_store("/v1/ledger/lines", {"schema": 1, "ledger": self.ledger, "writer": {"workflow": "sessions-tick.yml", "run": 8}, "lines": copies})
            self.assertEqual((status, {r["result"] for r in answer["results"]}), (200, {"kept"}))
            self.copied = len(self.comments)
        self.copied_at = stamp()

    def read(self) -> list:
        """What a reader counts: the store's part of the ledger, and GitHub's comments since the last copy."""
        months = sorted({c["created_at"][:7] for c in self.comments} | {now().strftime("%Y-%m")})
        status, part = self.ask_store("/v1/ledger/read", {"schema": 1, "ledger": self.ledger, "months": months, "direct": "include"})
        self.assertEqual((status, part["more"]), (200, False))
        complete = {"at": self.copied_at, "watermark": self.comments[self.copied - 1]["id"] if self.copied else 0, "months": months, "refused": []}
        part = {**part, "months": ledgerstore.months_back(now(), 2), "complete": complete}
        found, info = ledgerread.read(part, [{"number": 4}], lambda _n, since: [c for c in self.comments if c["created_at"] >= since], now(), 10, ledger=self.ledger)
        self.assertEqual(info["source"], "store", info)
        return sorted(line["body"] for line in found)

    def assert_each_once(self, where: str) -> None:
        self.assertEqual(self.read(), sorted(self.written), f"{where}, the newest comments from GitHub")
        self.copy()
        self.assertEqual(self.read(), sorted(self.written), f"{where}, every comment copied")

    def test_there_and_back_twice_and_every_line_once(self):
        seen = []
        for wanted in ("github", "dual", "store", "github", "dual", "store"):
            if wanted != self.wanted:
                # A line begun under the interval before and sent after the move: what the writer knew is wrong by then.
                self.wanted, before = wanted, self.wanted
                if before == "store" or wanted == "store":
                    self.write(then=self.move)
                    self.assertIsNone(self.at_send, "the move came between the answer and the line")
                else:
                    self.move()
            self.write("work.yml")
            self.write("tick.yml")
            comments = len(self.comments)
            self.write("review.yml")
            seen.append((wanted, len(self.comments) - comments))
            self.assert_each_once(f"in {wanted}")
        self.assertEqual(seen, [("github", 1), ("dual", 1), ("store", 0)] * 2, "a comment in github and in both, none in the store alone")

    def test_one_side_not_answering_in_dual_and_in_the_store_alone(self):
        self.wanted, self.ledger, self.title = "dual", "waits", "Waits"       # the database is the class's: a ledger of its own
        self.move()
        self.github_down = True
        self.write()
        self.github_down, self.store_down = False, True
        self.write()
        self.store_down = False
        self.wanted = "store"
        self.move()
        self.github_down = True
        self.write()
        self.store_down = True
        with self.assertRaises(ledgerwrite.NotWritten):
            self.write()
        self.store_down = False
        self.assert_each_once("the failed one is said to have failed and is nowhere")

    def test_a_comment_whose_answer_was_lost_before_a_move_and_two_moves_in_one_write(self):
        self.wanted, self.ledger, self.title = "dual", "acts", "Acts"
        self.move()
        self.comment_lost = True
        self.write()
        self.assert_each_once("in dual")

        def there():
            self.wanted = "store"
            self.move()

        def and_back():
            there()
            self.wanted = "github"
            self.move()

        self.write(then=there)
        self.assert_each_once("the comment in dual, its line in the store alone")
        self.comment_lost = False
        self.wanted = "github"
        self.move()
        self.wanted = "dual"
        self.move()
        self.write(then=and_back)
        self.assert_each_once("from both through the store to github in one write")

    def test_the_store_alone_only_after_a_day_of_both(self):
        self.ledger = "plan_cost"
        ask = lambda source: self.ask_store("/v1/ledger/source", {"schema": 1, "ledger": self.ledger, "source": source, "writer": {"workflow": "tick.yml", "run": 7}})[1]["result"]
        self.assertEqual(ask("store"), "not_from_here", "never straight from github")
        self.assertEqual(ask("dual"), "opened")
        time.sleep(2.1)
        with mock.patch.object(S, "LEDGER_DUAL_SECONDS", 24 * 3600):
            self.assertEqual(ask("store"), "too_soon")
        with mock.patch.object(S, "LEDGER_SOURCE_GAP", 60):     # the setUp's one second can pass between the two
            self.assertEqual((ask("store"), ask("github")), ("opened", "too_soon"))


if __name__ == "__main__":
    unittest.main()
