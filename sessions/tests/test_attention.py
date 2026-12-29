"""One card per session, and only when it matters (docs/sessions.md,
"Notices", "Cards" and "Purpose"; sessions/attention.py).

The replay is a noisy day in the shapes the store's writers send (the tick's
feed states with the feed's own plain words, attempts, verdicts, pull
requests; a ghost's requests): it counts what reached the owner. Set
ATTENTION_REPLAY_PRINT=1 to print the counts (the same replay run against
the store before this change gives the "before" numbers in the pull
request). Needs a Postgres (SESSIONS_TEST_DSN), like test_requests.py."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
import sessions as S  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from agentlib import feed as feedmod  # noqa: E402
from test_requests import RESERVED_OPTIONS, RequestCase, ask, tenant_of, pass_on  # noqa: E402
from test_sessions import OWNER, fleet_event  # noqa: E402

try:
    import attention  # noqa: E402  (beside sessions.py)
except ImportError:          # the store before this change: the replay alone runs
    attention = None

TENANT = ids.tenant_id("bromigos")
# A day ago, not a fixed date: the lead's poll (/v1/purpose/due) reads the
# sessions changed in the last week by the wall clock, so a fixed day falls out
# of it a week later (2026-12-07: T0 was 2026-11-30 15:00 UTC, and the test
# failed on every run from 15:10 on).
T0 = (datetime.now(timezone.utc) - timedelta(days=1)).replace(minute=0, second=0, microsecond=0)


def sid(anchor: str) -> str:
    return ids.session_id(TENANT, anchor)


class Day:
    """A noisy day's events, written in order through the writers' port."""

    def __init__(self, case: RequestCase, base: int):
        self.case, self.base, self.n, self.clock = case, base, 0, T0

    def anchor(self, n: int) -> str:
        return f"github:42#{self.base + n}"

    def _tick(self) -> str:
        self.clock += timedelta(minutes=10)
        return S.iso(self.clock)

    def send(self, event: dict) -> dict:
        event["occurred_at"] = self._tick()
        status, answer = self.case.post([event])
        receipt = answer["receipts"][0]
        self.case.assertIn(receipt["status"], ("appended", "unchanged"), receipt)
        return receipt

    def event(self, n: int, type_: str, payload: dict, origin: str = "owner") -> dict:
        self.n += 1
        event = fleet_event(type_=type_, key=f"{self.base}/{self.n}", anchor=self.anchor(n), payload={"repo": "app", "issue": self.base + n, **payload})
        event["session"]["origin"] = origin
        return event

    def start(self, n: int, origin: str = "owner") -> None:
        self.send(self.event(n, "attempt.started", {"mode": "new", "run_id": self.base * 10 + self.n}, origin))

    def state(self, n: int, lane: str, kind=None, why=None, phrase="", owner_level=None, origin: str = "owner") -> None:
        """A feed state, with the feed's own plain words (agentlib/feed.py)."""
        words = feedmod.plain_words(lane, kind, why, phrase=phrase)
        ask_ = feedmod.expand_ask(words["ask"])
        if ask_ is not None and attention is None:
            ask_.pop("pick", None)       # the store before this change knew no pick
        payload = {"lane": lane, "phrase": phrase, "plain": words["plain"] or None, "waiting_on": words["waiting_on"], "ask": ask_,
                   "next_actor": {"working": "ghost", "waiting": "planner", "needs_you": "owner"}.get(lane), "owner_level": owner_level}
        event = self.event(n, "state.changed", payload, origin)
        digest = hashlib.sha256(json.dumps([lane, phrase, self.n]).encode()).hexdigest()
        event["source"] = {"adapter": "feed", "key": f"state/{sid(self.anchor(n))}/{digest}"}
        self.send(event)

    def verdict(self, n: int, verdict: str, reviewer: str = "gate") -> None:
        self.send(self.event(n, "review.verdict", {"reviewer": reviewer, "round": 1, "verdict": verdict, "risk": "low"}))

    def pr(self, n: int, what: str) -> None:
        event = self.event(n, f"pr.{what}", {"pr": 900 + n, "display": f"bromigos-org/app#{900 + n}", "title": "A change"})
        event["source"] = {"adapter": "gh-pr", "key": f"pr/42/{self.base + n}/{what}"}
        self.send(event)


def replay_noisy_day(case: RequestCase, base: int) -> dict:
    """The day. Returns what reached the owner: every notice, the ones that
    would buzz (a banner), and the live cards per session at the end."""
    maker = S.NoticeMaker(case.config, case.pool, log=lambda **f: None)
    tenant = tenant_of(case.config)
    maker.process(tenant)
    before = case.store.notices([tenant], {OWNER}, 0, limit=100000)["notices"]
    start = before[-1]["notice_seq"] if before else 0
    day = Day(case, base)
    stuck = "Stuck · the reviewer turned it down {n} times"

    # 1. The owner's own fix: written, reviewed, sent back, stuck; tried
    #    again twice and stuck the same way each time; then it lands.
    day.start(1)
    day.state(1, "working", phrase="Writing")
    day.state(1, "waiting", phrase="Waiting for the reviewer")
    day.verdict(1, "request_changes")
    day.state(1, "working", phrase="Fixing · fix round 1 of 2")
    day.verdict(1, "request_changes")
    for n in (2, 3, 4):
        day.state(1, "needs_you", "stuck", f"the reviewer turned it down {n} times", phrase=stuck.format(n=n))
        maker.process(tenant)
        day.start(1)
        day.state(1, "working", phrase="Writing")
    day.pr(1, "opened")
    day.state(1, "waiting", phrase="Waiting on its pull request")
    day.verdict(1, "approve")
    day.pr(1, "merged")
    # 2. VECTOR's intake: queued for a slot, then an account, then done.
    day.state(2, "waiting", phrase="Queued · no free work slot", origin="lead")
    day.state(2, "waiting", phrase="Queued · no Claude account is free", origin="lead")
    day.start(2, origin="lead")
    day.state(2, "working", phrase="Writing", origin="lead")
    day.state(2, "working", phrase="Checks running", origin="lead")
    day.pr(2, "opened")
    day.pr(2, "merged")
    # 3. A ghost's own ticket that stopped and is the coordinator's call.
    day.start(3, origin="plane")
    day.state(3, "working", phrase="Writing", origin="plane")
    day.state(3, "needs_you", "stuck", "3 of 3 starts used and no pull request", phrase="Stuck · 3 of 3 starts used and no pull request",
              owner_level=False, origin="plane")
    # 4. A ghost asks which way to go, the lead passes it on, the ghost revises its question, the owner answers.
    req = case.open_request(f"day-{base}-ask", anchor=day.anchor(4))
    pass_on(case, req)
    maker.process(tenant)
    revised = ask(key=f"day-{base}-ask-2", anchor=day.anchor(4))
    revised["type"], revised["payload"] = "request.revised", {"request_id": req["request_id"], "question": "Which soundtrack, now that legal replied?"}
    case.assertEqual(case.ghost_post([revised], anchor=day.anchor(4))[1]["receipts"][0]["status"], "appended")
    maker.process(tenant)
    case.answer(req["short_id"], version=2)
    # 5. Money: always its own card.
    case.open_request(f"day-{base}-money", anchor=day.anchor(5), category="money", options=RESERVED_OPTIONS, cost={"amount_minor": 2400, "currency": "USD"})
    # 6. A parent that started a child review and only waits on it.
    parent, child = day.anchor(6), day.anchor(7)
    day.start(6)
    day.start(7)
    conn = case.connect()
    try:
        with conn.transaction():
            S.as_tenant(conn, TENANT)
            conn.execute("UPDATE session SET parent_session_id = %s WHERE tenant_id = %s AND id = %s", (sid(parent), TENANT, sid(child)))
    finally:
        conn.close()
    day.state(6, "needs_you", "stuck", "labelled stuck", phrase="Stuck · labelled stuck")
    # 7. A scheduled-looking stretch of "still running" states.
    for phrase in ("Starting", "Writing", "Checking the change", "Reviewing", "Checks running", "Merging"):
        day.state(8, "working", phrase=phrase)
    maker.process(tenant)

    mine = [n for n in case.store.notices([tenant], {OWNER}, start, limit=100000)["notices"]]
    sessions = {sid(day.anchor(n)) for n in range(1, 9)}
    mine = [n for n in mine if n["session_id"] in sessions]
    buzz = [n for n in mine if n["action"] in ("show", "update") and n["deliver"] == "banner"]
    live = {}
    for n in mine:
        live[(n["collapse_key"])] = n["action"] != "retract"
    out = {"notices": len(mine), "banners": len(buzz), "shows": sum(1 for n in mine if n["action"] == "show"),
           "live_keys_per_session": {s[-6:]: sum(1 for k, v in live.items() if v and s in k) for s in sorted(sessions)},
           "by_session_banners": {f"#{i}": sum(1 for n in buzz if n["session_id"] == sid(day.anchor(i))) for i in range(1, 9)},
           "notices_list": mine, "sessions": {i: sid(day.anchor(i)) for i in range(1, 9)}, "start": start}
    if os.environ.get("ATTENTION_REPLAY_PRINT"):
        print(json.dumps({k: v for k, v in out.items() if k not in ("notices_list", "sessions")}, indent=1))
    return out


class NoisyDayTest(RequestCase):
    def test_a_noisy_day_reaches_the_owner_as_one_card_per_session_and_only_when_it_matters(self):
        self.put("/v1/me/notify", {"tenants": {"bromigos": {}}})
        got = replay_noisy_day(self, 9100)
        if attention is None:
            return
        s = got["sessions"]
        banners = got["by_session_banners"]
        # The owner's fix: the first stop buzzes, the same stop twice more says
        # "happened N times" quietly, the merge waits for the digest.
        self.assertEqual(banners["#1"], 1)
        repeats = [n for n in got["notices_list"] if n["session_id"] == s[1] and "happened" in n["because"] and n["action"] != "retract"]
        self.assertEqual([n["because"].split("happened ")[1] for n in repeats], ["2 times", "3 times"])
        self.assertTrue(all(n["deliver"] == "card" for n in repeats))
        result = [n for n in got["notices_list"] if n["session_id"] == s[1] and n["priority"] == "digest"]
        self.assertEqual([(n["deliver"], n["because"].endswith("finished: merged")) for n in result], [("held", True)])
        # Queued, started, still running, the coordinator's stop, a parent
        # waiting on its child: nothing.
        for quiet in (2, 3, 6, 8):
            self.assertEqual(banners[f"#{quiet}"], 0, quiet)
        self.assertEqual([n["priority"] for n in got["notices_list"] if n["session_id"] == s[2]], ["digest"], "VECTOR's intake: its result only")
        self.assertEqual([n for n in got["notices_list"] if n["session_id"] in (s[3], s[6], s[8])], [])
        # The question: shown, then updated in place when it changed, then taken back.
        asked = [n for n in got["notices_list"] if n["session_id"] == s[4]]
        self.assertEqual([n["action"] for n in asked], ["show", "update", "retract"])
        self.assertEqual({n["collapse_key"] for n in asked}, {f"bromigos/{s[4]}"}, "the session's one card")
        # Money keeps a card of its own and buzzes.
        money = [n for n in got["notices_list"] if n["session_id"] == s[5]]
        self.assertEqual([(n["action"], n["deliver"]) for n in money], [("show", "banner")])
        self.assertTrue(money[0]["collapse_key"].endswith(money[0]["request_id"]))
        # Never two live cards for one session.
        self.assertTrue(all(count <= 1 for count in got["live_keys_per_session"].values()), got["live_keys_per_session"])
        self.assertEqual(got["banners"], 4, "the first stop, the question and its change, money")
        # The digest's results come as cards, never a banner.
        clock = S.Clock(self.store, self.connect, log=lambda **f: None, clock=lambda: datetime.now(timezone.utc) + timedelta(days=2))
        clock.tick()
        released = [n for n in self.store.notices([tenant_of(self.config)], {OWNER}, got["notices_list"][-1]["notice_seq"], limit=1000)["notices"]
                    if n["priority"] == "digest" and n["session_id"] in (s[1], s[2])]
        self.assertEqual({(n["action"], n["deliver"]) for n in released}, {("update", "card")})


@unittest.skipIf(attention is None, "the store before this change")
class CardAndPurposeTest(RequestCase):
    def lead_headers(self):
        return {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}"}

    def test_a_request_is_one_card_in_plain_words(self):
        req = self.open_request("card-1", anchor="github:42#9201", recommendation="house", checked="Both tracks are licensed for video; the house track is ours.",
                                pick_why="It costs nothing and we own it.")
        status, record = self.get(f"/v1/t/bromigos/requests/{req['short_id']}")
        card = record["card"]
        self.assertEqual(set(card), {"what", "why_you", "checked", "pick", "choices", "look"})
        self.assertEqual(card["what"], "pick one of two licensed tracks")
        self.assertEqual(card["checked"], "Both tracks are licensed for video; the house track is ours.")
        self.assertEqual(card["pick"], {"choice": "house", "label": "House track", "why": "It costs nothing and we own it.", "by": "ghost",
                                        "by_words": "The ghost's own pick"})
        self.assertEqual([c["id"] for c in card["choices"]], ["house", "none"])
        money = self.open_request("card-2", anchor="github:42#9202", category="money", options=RESERVED_OPTIONS)
        self.assertTrue(self.get(f"/v1/t/bromigos/requests/{money['short_id']}")[1]["card"]["why_you"].startswith("Only you decide money"))
        command = self.get("/v1/command")[1]
        item = next(n for n in command["needs_you"] if n.get("request") and n["request"]["request_id"] == req["request_id"])
        self.assertEqual(item["card"]["pick"]["choice"], "house")

    def test_a_kept_screen_shows_an_ask_and_its_answer_at_once(self):
        """The real screen with its answers kept for an hour (Shared): what is written and what a person does is on the next one."""
        self.store.screens.keep = 3600
        self.addCleanup(setattr, self.store.screens, "keep", 0)

        def waiting():
            return {n["request"]["request_id"] for n in self.get("/v1/command")[1]["needs_you"] if n.get("request")}
        until = time.monotonic() + 30
        before = waiting()
        while not self.store.screens._kept and time.monotonic() < until:        # a write of the test before, heard late, lets a kept screen go
            before = waiting()
        self.assertTrue(self.store.screens._kept)
        req = self.open_request("kept-1", anchor="github:42#9207")          # a ghost's, on the writers' port: the event says so
        until = time.monotonic() + 30
        while waiting() == before and time.monotonic() < until:
            time.sleep(0.02)
        self.assertEqual(waiting(), before | {req["request_id"]})
        self.assertEqual(self.answer(req["short_id"])[0], 200)
        self.assertEqual(waiting(), before, "the very next read")

    def test_a_stuck_session_is_one_card_with_the_facts_and_the_pick(self):
        day = Day(self, 9300)
        day.start(1)
        day.verdict(1, "request_changes")
        day.verdict(1, "request_changes")
        day.state(1, "needs_you", "stuck", "the reviewer turned it down 2 times", phrase="Stuck · the reviewer turned it down 2 times")
        row = self.get(f"/v1/t/bromigos/sessions/{sid(day.anchor(1))}")[1]
        card = row["card"]
        self.assertEqual(card["what"], "Reviewed and sent back 2 times, so it stopped for a decision.")
        self.assertEqual(card["checked"], "A ghost tried once; the reviewer sent it back 2 times.")
        self.assertEqual(card["pick"]["choice"], "retry_narrow")
        self.assertIn("smaller", card["pick"]["why"])
        self.assertNotRegex(json.dumps({k: card[k] for k in ("what", "why_you", "checked")}), r"ses_|GS-|#[0-9]|`", "no machine text above the fold")
        needs = next(n for n in self.get("/v1/command")[1]["needs_you"] if n["session_id"] == sid(day.anchor(1)))
        self.assertEqual(needs["card"], card)
        bad = day.event(2, "state.changed", {"lane": "needs_you", "ask": {"question": "What now?", "choices": [
            {"id": "retry", "label": "Try again", "does": "Again.", "kind": "retry"}], "pick": {"choice": "drop", "why": "x"}}})
        bad["source"] = {"adapter": "feed", "key": f"state/{sid(day.anchor(2))}/" + "e" * 64}
        receipt = self.post([bad])[1]["receipts"][0]
        self.assertEqual((receipt["status"], receipt["reason"]), ("refused", "ask_pick_not_a_choice"))

    def test_the_purpose_line_is_capped_by_the_facts(self):
        day = Day(self, 9400)
        anchor = day.anchor(1)
        day.state(1, "waiting", phrase="Queued · no free work slot")
        purpose = self.get(f"/v1/t/bromigos/sessions/{sid(anchor)}")[1]["purpose"]
        self.assertEqual((purpose["goal"], purpose["state"], purpose["stage"], purpose["by"]),
                         ("Fix the parser on empty input", "Queued for a free ghost.", 10, "facts"))
        day.start(1)
        day.state(1, "working", phrase="Writing")
        self.assertEqual(self.get(f"/v1/t/bromigos/sessions/{sid(anchor)}")[1]["purpose"]["stage"], 50)
        # The lead's words: taken for this state, the stage capped by the facts.
        status, page = self.writer.handle("GET", "/v1/purpose/due?limit=50", self.lead_headers(), "x")[:2]
        item = next(i for i in page["sessions"] if i["session_id"] == sid(anchor))
        self.assertEqual((item["cap"], item["facts"]["attempts"], item["facts"]["pushed"]), (75, 1, False))

        def words(**body):
            data = {"session_id": sid(anchor), "source_seq": item["source_seq"], "goal": "Fixing the empty input crash.", "state": "A fix is being written.",
                    "stage": 100, **body}
            return self.writer.handle("POST", "/v1/purpose", self.lead_headers(), "x", json.dumps(data).encode())[:2]

        self.assertEqual(words(goal="Fix GS-12 in parser.py now")[0], 400, "no ids, files or code")
        self.assertEqual(words(state="one two three four five six seven")[0], 400, "six words at most")
        self.assertEqual(words(stage=60)[0], 400)
        self.assertEqual(words(source_seq=item["source_seq"] - 1)[0], 409, "words for another state")
        status, taken = words()
        self.assertEqual((status, taken["stage"], taken["capped"]), (200, 75, True), "no pull request: never past 75, whatever the words say")
        purpose = self.get(f"/v1/t/bromigos/sessions/{sid(anchor)}")[1]["purpose"]
        self.assertEqual((purpose["goal"], purpose["state"], purpose["stage"], purpose["by"]), ("Fixing the empty input crash.", "A fix is being written.", 75, "model"))
        self.assertNotIn(sid(anchor), [i["session_id"] for i in self.writer.handle("GET", "/v1/purpose/due?limit=50", self.lead_headers(), "x")[1]["sessions"]])
        # A new state: the facts' words again, the lead's goal kept, due again.
        day.pr(1, "opened")
        purpose = self.get(f"/v1/t/bromigos/sessions/{sid(anchor)}")[1]["purpose"]
        self.assertEqual((purpose["goal"], purpose["state"], purpose["stage"]), ("Fixing the empty input crash.", "Pull request open, being checked.", 75))
        day.verdict(1, "approve")
        self.assertEqual(self.get(f"/v1/t/bromigos/sessions/{sid(anchor)}")[1]["purpose"]["stage"], 90, "pushed and approved, not merged: 90")
        day.pr(1, "merged")
        self.assertEqual(self.get(f"/v1/t/bromigos/sessions/{sid(anchor)}")[1]["purpose"]["stage"], 100)
        # Closed some other way (docs/sessions.md, "Closed without the ghost"): the card goes, the words say so.
        other = Day(self, 9450)
        other.start(1)
        other.state(1, "needs_you", "stuck", "labelled stuck", phrase="Stuck · labelled stuck")
        maker = S.NoticeMaker(self.config, self.pool, log=lambda **f: None)
        maker.process(tenant_of(self.config))
        other.state(1, "done", phrase="Closed: a duplicate")
        maker.process(tenant_of(self.config))
        closed = self.get(f"/v1/t/bromigos/sessions/{sid(other.anchor(1))}")[1]
        self.assertEqual((closed["purpose"]["state"], closed["card"]), ("Closed as a duplicate.", None))
        last = [n for n in self.store.notices([tenant_of(self.config)], {OWNER}, 0, limit=100000)["notices"] if n["session_id"] == sid(other.anchor(1))][-1]
        self.assertEqual(last["action"], "retract", "a settled card leaves at once")
        rows = {r["session_id"]: r for r in self.get("/v1/t/bromigos/sessions?limit=200")[1]["sessions"]}
        self.assertEqual(rows[sid(anchor)]["purpose"]["state"], "Merged.")
        # Only the lead's token, and only on the writers' port.
        self.assertEqual(self.writer.handle("GET", "/v1/purpose/due", {"authorization": f"Bearer {self.tokens['writer_broker']}"}, "x")[0], 403)


if __name__ == "__main__":
    unittest.main()
