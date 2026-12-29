"""Memory of calls (docs/meetings.md, "Memory of calls"): the
store's `/v1/ghost/calls` answers what came of each ask of a call, with its
words while they are kept and its pages; VECTOR's desk reads any call of its
company, a ghost only the one its work came from; the clock empties the
words after the company's sensitive_days. Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
from agentlib import sessionids as ids  # noqa: E402
from test_calls import CALL, ITEM, call_event, item_event, page_event  # noqa: E402
from test_sessions import DatabaseCase, fleet_event  # noqa: E402

WORDS = "Let's have the agents check the DMs every morning"


def quote_event(identity=CALL, words=WORDS, date="2026-11-29") -> dict:
    payload = {"identity": identity, "line": int(identity.rsplit("/L", 1)[1]), "speaker": "Nick", "quote": words}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return {"type": "call.quote", "session": {"anchor": f"call:{date}", "kind": "call", "title": f"Founders' call of {date}"},
            "occurred_at": "2026-11-29T20:00:00Z", "actor": {"kind": "planner", "id": "tick"},
            "source": {"adapter": "call", "key": f"call/{date}/quote/{identity.replace('/', '-')}/{digest}"}, "class": "sensitive", "payload": payload}


class CallMemoryTest(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        status, answer = cls.post(cls, [item_event(state="proposed", ref="ACME-41"), item_event("meeting/2026-11-29/L0200", state="said"),
                                        quote_event(), page_event(), call_event(key="95/30")])
        assert status == 200 and all(r["status"] == "appended" for r in answer["receipts"]), answer
        cls.work_session = answer["receipts"][-1]["session_id"]
        pr = call_event(type_="pr.opened", key="pr/42/9/opened",
                        payload={"repo": "app", "issue": 7, "pr": 9, "display": "bromigos-org/app#9", "title": "Check the DMs",
                                 "url": "https://github.com/bromigos-org/app/pull/9"}) | {"source": {"adapter": "gh-pr", "key": "pr/42/9/opened"}}
        status, answer = cls.post(cls, [pr, fleet_event(key="5011/1", anchor="github:42#5011"), item_event(date="2026-11-30", identity="meeting/2026-11-30/L0001")])
        assert status == 200, answer

    def read(self, anchor, as_, body=None):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": anchor,
                   "session-as": as_, "session-run": "5.1"}
        return self.writer.handle("POST", "/v1/ghost/calls", headers, "192.0.2.5", json.dumps(body or {}).encode())[:2]

    def test_a_ghost_reads_the_call_its_work_came_from(self):
        status, answer = self.read(f"plane:{ITEM}", "ghost")
        self.assertEqual(status, 200, answer)
        [call] = answer["calls"]
        self.assertEqual((call["call"], call["yours"], call["asks"][0]["identity"]), ("2026-11-29", CALL, CALL), "its own ask first")
        mine = call["asks"][0]
        self.assertEqual(mine["words"], {"line": 165, "speaker": "Nick", "quote": WORDS})
        self.assertEqual((mine["state"], mine["pull_request"]["display"]), ("started", "bromigos-org/app#9"), "its work's pull request is open")
        other = next(a for a in call["asks"] if a["identity"] == "meeting/2026-11-29/L0200")
        self.assertEqual((other["state"], "words" in other), ("said", False))
        self.assertEqual([p["name"] for p in call["pages"]], ["pricing.html"])
        self.assertEqual(self.read(f"plane:{ITEM}", "ghost", {"date": "2026-11-30"})[0], 403, "never another call")
        self.assertEqual(self.read("github:42#5011", "ghost")[0], 404, "work that did not come from a call has none")
        self.assertEqual(self.read(f"plane:{ITEM}", "job")[0], 403)
        self.assertEqual(self.read(f"plane:{ITEM}", "ghost", {"date": "yesterday"})[0], 400)

    def test_the_desk_reads_any_call_of_its_company(self):
        status, answer = self.read("github:42#5011", "vector")
        self.assertEqual(status, 200, answer)
        self.assertEqual([c["call"] for c in answer["calls"]][:2], ["2026-11-30", "2026-11-29"], "the newest first")
        status, one = self.read("github:42#5011", "vector", {"date": "2026-11-29"})
        self.assertEqual([c["call"] for c in one["calls"]], ["2026-11-29"])
        self.assertNotIn("yours", one["calls"][0])
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "example-co", "session-anchor": "github:42#5011",
                   "session-as": "vector", "session-run": "5.1"}
        status, theirs = self.writer.handle("POST", "/v1/ghost/calls", headers, "192.0.2.5", b"{}")[:2]
        self.assertTrue(status in (403, 404) or theirs.get("calls") == [], "another company's never")

    def test_the_clock_empties_the_words_after_sensitive_days(self):
        clock = S.Clock(self.store, self.connect, log=lambda **f: None, clock=lambda: datetime.now(timezone.utc) + timedelta(days=91))
        clock.tick()
        status, answer = self.read(f"plane:{ITEM}", "ghost")
        self.assertEqual(status, 200, answer)
        self.assertNotIn("words", answer["calls"][0]["asks"][0], "the words are gone")
        self.assertEqual(answer["calls"][0]["asks"][0]["identity"], CALL, "the ask stays")
        owner = self.connect()
        try:
            [(payload, kind)] = owner.execute("SELECT payload, type FROM event WHERE type = 'call.quote'").fetchall()
        finally:
            owner.close()
        self.assertEqual((kind, payload["identity"], payload["expired"], len(payload["sha256"])), ("call.quote", CALL, True, 64))
        self.assertNotIn("quote", payload)
        # The tick's resend of the same words is the same event, never a second copy.
        status, again = self.post([quote_event()])
        self.assertEqual(again["receipts"][0]["status"], "duplicate", again)


if __name__ == "__main__":
    unittest.main()
