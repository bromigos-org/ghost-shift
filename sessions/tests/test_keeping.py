"""The card keeper in the store (docs/sessions.md, "The card keeper";
sessions/keeping.py): `keeper.verdict` events in a card's own session or in
`keeper:cards`, a parked card listed apart from Needs you, a tracker card's
words, the cards cleared in the last day and their one digest line, the
daily digest notice, and the statistics. Needs a Postgres
(SESSIONS_TEST_DSN), like test_requests.py; the shape checks run without."""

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
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
import keeping  # noqa: E402
import sessions as S  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_requests import RequestCase  # noqa: E402
from test_sessions import fleet_event  # noqa: E402

TENANT = ids.tenant_id("bromigos")
AT = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)   # one time for the run: a resend is the same event


def verdict(card="app#7", verdict="done", by="lead", evidence="site#40", lane=None, line="The wording shipped in site#40.", run=900, anchor=None,
            at=None) -> dict:
    payload = {"card": card, "source": "github" if "#" in card else "plane", "verdict": verdict, "by": by, "evidence": evidence, "lane": lane,
               "line": line, "run": run}
    payload = {k: v for k, v in payload.items() if v is not None}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    tracker = "#" not in card
    anchor = anchor or ("keeper:cards" if tracker else "github:42#7")
    return {"type": "keeper.verdict",
            "session": {"anchor": anchor, "kind": "keeper" if tracker else "fleet_task", "title": "The card keeper" if tracker else "Pick the wording"},
            "occurred_at": S.iso(at or AT), "actor": {"kind": "lead", "id": "lead"},
            "source": {"adapter": "keeper", "key": f"keeper/{card}/{run}/{digest}"}, "class": "index", "payload": payload}


class Shapes(unittest.TestCase):
    def test_what_a_verdict_must_hold(self):
        good = verdict()
        self.assertIsNone(keeping.check_payload(good["payload"], good["session"]["anchor"], good["source"]["key"]))
        for change, why in ((dict(evidence=None), "keeper_done_needs_its_evidence"), (dict(verdict="agent", evidence=None), "keeper_agent_needs_its_lane"),
                            (dict(verdict="maybe"), "keeper_verdict_not_known"), (dict(anchor="keeper:cards"), "keeper_verdict_in_another_session")):
            event = verdict(**change)
            self.assertEqual(keeping.check_payload(event["payload"], event["session"]["anchor"], event["source"]["key"]), why, change)
        event = verdict()
        self.assertEqual(keeping.check_payload(event["payload"], event["session"]["anchor"], event["source"]["key"].replace("app#7", "app#8")),
                         "keeper_key_names_another_card")
        event = verdict("ACME-3", anchor="github:42#7")
        self.assertEqual(keeping.check_payload(event["payload"], "github:42#7", event["source"]["key"]), "keeper_verdict_in_another_session")

    def test_the_digest_line(self):
        items = [{"card": "app#7", "title": "Pick the wording", "verdict": "done", "evidence": "site#40", "lane": None},
                 {"card": "ACME-3", "title": "ACME-3", "verdict": "agent", "evidence": None, "lane": "coordinator"}]
        self.assertEqual(keeping.digest_line(items), "2 cards cleared for you: Pick the wording (done by site#40); ACME-3 (to the coordinator)")
        self.assertIsNone(keeping.digest_line([]))
        decided = [{"card": "ACME-8", "title": "Fix the export", "verdict": "agent", "decision": "accept", "who": "VECTOR", "lane": "lead"},
                   {"card": "ACME-9", "title": "Add dark mode", "verdict": "agent", "decision": "decline", "who": "VECTOR", "lane": "lead"}]
        self.assertEqual(keeping.digest_line(decided + items[:1]),
                         "VECTOR accepted 1, declined 1: Fix the export, Add dark mode; 1 card cleared for you: Pick the wording (done by site#40)")
        self.assertLessEqual(len(keeping.digest_line(items * 10)), keeping.MAX_DIGEST)


def waiting(items=(), readied=(), closed=(), date=None, at=None) -> dict:
    """A `keeper.waiting` as the tick sends it (agentlib/sessions.py `keeper_waiting_event`)."""
    payload = {"date": date or AT.date().isoformat(), "items": list(items), "readied": [{"ref": r} for r in readied],
               "closed": [{"ref": r} for r in closed]}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return {"type": "keeper.waiting", "session": {"anchor": "keeper:cards", "kind": "keeper", "title": "The card keeper"},
            "occurred_at": S.iso(at or AT), "actor": {"kind": "system", "id": "tick"},
            "source": {"adapter": "keeper", "key": f"keeper/waiting/{payload['date']}/{digest}"}, "class": "index", "payload": payload}


class Waiting(unittest.TestCase):
    """What the coordinator's lane waits on, for the owner's daily line
    (docs/lead.md, "What a ticket waits on")."""

    def test_its_shape(self):
        good = waiting([{"ref": "ACME-18", "kind": "owner-step", "line": "owner-step r2-bucket-token", "since": "2026-11-28T00:00:00Z"}])
        self.assertIsNone(keeping.check_payload(good["payload"], "keeper:cards", good["source"]["key"], keeping.WAITING))
        self.assertEqual(keeping.check_payload(good["payload"], "github:42#7", good["source"]["key"], keeping.WAITING), "keeper_waiting_in_another_session")
        self.assertEqual(keeping.check_payload(dict(good["payload"], date="2026-01-01"), "keeper:cards", good["source"]["key"], keeping.WAITING),
                         "keeper_waiting_key_not_its_date")
        bad = waiting([{"ref": "app#7", "kind": "pr", "line": "pr app#7 merged"}])
        self.assertEqual(keeping.check_payload(bad["payload"], "keeper:cards", bad["source"]["key"], keeping.WAITING), "keeper_waiting_not_a_ticket")

    def test_the_days_line(self):
        now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
        found = {"items": [{"ref": "ACME-18", "kind": "owner-step", "line": "owner-step r2-bucket-token", "since": "2026-11-26T00:00:00Z"},
                           {"ref": "ACME-331", "kind": "coordinator", "line": "coordinator workstation", "since": "2026-11-30T00:00:00Z"},
                           {"ref": "ACME-61", "kind": "coordinator", "line": "coordinator workstation", "since": "2026-11-30T06:00:00Z"},
                           {"ref": "ACME-180", "kind": "ticket", "line": "ticket ACME-63 done", "since": "2026-11-29T00:00:00Z"}],
                 "readied": ["ACME-253"], "closed": []}
        self.assertEqual(keeping.waiting_line(found, now),
                         "Parked, starting by themselves: 1 on a check code makes (oldest ACME-180: ticket ACME-63 done, 2 days). "
                         "On the coordinator's lane: 1 on the owner's step "
                         "(oldest ACME-18: owner-step r2-bucket-token, 5 days); 2 on a builder with lab access (oldest ACME-331: coordinator "
                         "workstation, 1 days). By itself today: 1 handed back to the ghosts, 0 closed.")
        self.assertIsNone(keeping.waiting_line({"items": [], "readied": [], "closed": []}, now))
        self.assertEqual(keeping.parked(found), {"ACME-180": "ticket ACME-63 done"}, "only a line code checks parks a ticket")


def carried(ids, at, complete=True, part=None, parts=None) -> dict:
    """A `keeper.carried` as the tick sends it (agentlib/sessions.py `carried_event`)."""
    stamp = S.iso(at)
    payload = {"at": stamp, "complete": complete, "sessions": [{"id": i} for i in ids],
               **({"part": part, "parts": parts} if parts else {})}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    key = "keeper/carried/" + stamp.replace("-", "").replace(":", "")[:15] + "Z/" + digest
    return {"type": "keeper.carried", "session": {"anchor": "keeper:cards", "kind": "keeper", "title": "The card keeper"},
            "occurred_at": stamp, "actor": {"kind": "system", "id": "tick"}, "source": {"adapter": "keeper", "key": key}, "class": "index",
            "payload": payload}


class Gone(unittest.TestCase):
    """docs/sessions.md, "Gone from the feed"."""

    def test_two_complete_ticks_without_it_after_its_last_state(self):
        t0, t1, t2 = AT, AT + timedelta(minutes=8), AT + timedelta(minutes=16)
        found = [{"at": t2, "complete": True, "ids": {"ses_a"}}, {"at": t1, "complete": True, "ids": {"ses_a"}}]
        self.assertTrue(keeping.gone(found, "ses_b", t0))
        self.assertFalse(keeping.gone(found, "ses_a", t0), "carried")
        self.assertFalse(keeping.gone(found, "ses_b", t1 + timedelta(minutes=1)), "its state is newer than one of them")
        self.assertFalse(keeping.gone(found[:1], "ses_b", t0), "one tick is not a full tick without it")
        self.assertFalse(keeping.gone([dict(found[0], complete=False), found[1]], "ses_b", t0), "a partial list says nothing")

    def test_a_list_in_parts_counts_when_every_part_is_there(self):
        t1, t2, t3 = (AT + timedelta(minutes=8 * n) for n in (1, 2, 3))

        def part(at, n, of, *ids, complete=True):
            return {"complete": complete, "part": n, "parts": of, "sessions": [{"id": i} for i in ids]}, at
        one = ({"complete": True, "sessions": [{"id": "ses_a"}, {"id": "ses_b"}]}, t1)
        two = [part(t2, 1, 2, "ses_a"), part(t2, 2, 2, "ses_b")]
        both = {"ses_a", "ses_b"}
        self.assertEqual(keeping.whole([*two, one]), [{"at": t2, "complete": True, "ids": both}, {"at": t1, "complete": True, "ids": both}])
        self.assertTrue(keeping.gone(keeping.whole([*two, one]), "ses_c", AT))
        self.assertFalse(keeping.gone(keeping.whole([two[0], one]), "ses_c", AT), "half a list is no list")
        self.assertFalse(keeping.whole([two[0], part(t2, 2, 2, "ses_b", complete=False), one])[0]["complete"])
        # The newest one still on its way: the two whole ones before it stand, and what it names already is carried.
        later = [part(t3, 1, 3, "ses_c"), *two, one]
        self.assertEqual([f["at"] for f in keeping.whole(later)], [t2, t1])
        self.assertFalse(keeping.gone(keeping.whole(later), "ses_c", AT))
        self.assertTrue(keeping.gone(keeping.whole(later), "ses_d", AT))
        # The same tick sent twice is one tick, and two that do not agree say nothing.
        self.assertEqual(len(keeping.whole([one, one])), 1)
        self.assertEqual(keeping.whole([part(t2, 1, 2, "ses_a"), part(t2, 1, 1, "ses_a"), one]), [{"at": t1, "complete": True, "ids": both}])

    def test_its_shape(self):
        good = carried(["ses_" + "a" * 26], AT)
        self.assertIsNone(keeping.check_payload(good["payload"], "keeper:cards", good["source"]["key"], keeping.CARRIED))
        self.assertEqual(keeping.check_payload(good["payload"], "github:42#7", good["source"]["key"], keeping.CARRIED), "keeper_carried_in_another_session")
        for n, of, said in ((1, 2, None), (2, 2, None), (0, 2, "keeper_carried_part_not_known"), (3, 2, "keeper_carried_part_not_known"),
                            (1, keeping.MAX_CARRIED_PARTS + 1, "keeper_carried_part_not_known"), (None, 2, "keeper_carried_part_not_known")):
            some = carried(["ses_" + "a" * 26], AT)["payload"]
            some.update(part=n, parts=of)
            self.assertEqual(keeping.check_payload(some, "keeper:cards", good["source"]["key"], keeping.CARRIED), said, (n, of))
        bad = carried(["not-a-session"], AT)
        self.assertEqual(keeping.check_payload(bad["payload"], "keeper:cards", bad["source"]["key"], keeping.CARRIED), "keeper_carried_not_a_session")


class Stored(RequestCase):
    def send(self, *events):
        status, answer = self.post(list(events))
        self.assertEqual(status, 200, answer)
        return answer["receipts"]

    def test_a_verdict_is_on_the_cards_history_and_refused_elsewhere(self):
        (receipt,) = self.send(verdict())
        self.assertEqual(receipt["status"], "appended", receipt)
        self.assertEqual([e["type"] for e in self.events_of(receipt["session_id"], "keeper.verdict")], ["keeper.verdict"])
        (again,) = self.send(verdict())
        self.assertEqual(again["status"], "duplicate")
        bad = verdict()
        bad["source"]["adapter"] = "feed"
        (refused,) = self.send(bad)
        self.assertEqual(refused["status"], "refused")
        (tracker,) = self.send(verdict("ACME-3", verdict="not_yet", evidence=None, line="Waits for the sign-in page first."))
        self.assertEqual(tracker["status"], "appended", tracker)

    def test_parked_cards_and_cleared_ones(self):
        anchor = "github:42#71"
        state = fleet_event(type_="state.changed", key="state/x/1", anchor=anchor,
                            payload={"repo": "app", "issue": 71, "lane": "not_yet", "phrase": "Proposed", "plain": "Not yet: waits for the sign-in page.",
                                     "waiting_on": "other", "next_actor": "nobody"})
        state["source"] = {"adapter": "feed", "key": f"state/{ids.session_id(TENANT, anchor)}/{'a' * 64}"}
        # Newer than any tick another test sent: a parked card the feed stopped carrying is gone (2026-12-16).
        state["occurred_at"] = S.iso(datetime.now(timezone.utc))
        self.send(state, verdict("app#7", run=901), verdict("ACME-4", verdict="agent", evidence=None, lane="coordinator", line="An engineer can do it."))
        status, answer = self.get("/v1/command")
        self.assertEqual(status, 200, answer)
        self.assertIn(ids.session_id(TENANT, anchor), [n["session_id"] for n in answer["not_yet"]])
        self.assertNotIn(ids.session_id(TENANT, anchor), [n["session_id"] for n in answer["needs_you"]])
        self.assertEqual(sorted(c["card"] for c in answer["cleared"]), ["ACME-4", "app#7"])
        self.assertTrue(answer["cleared_line"].startswith("2 cards cleared for you: "), answer["cleared_line"])
        self.assertEqual((answer["counts"]["not_yet"], answer["counts"]["cleared"]), (1, 2))

    def test_a_card_gone_from_the_feed_is_no_ones(self):
        """1 Dec 2026: cards stayed as "From Plane, not started" after their
        tickets had left the feed. Two complete ticks without it: gone."""
        now = datetime.now(timezone.utc)
        states = []
        for n, anchor in ((81, "github:42#81"), (82, "github:42#82")):
            st = fleet_event(type_="state.changed", key=f"state/g/{n}", anchor=anchor,
                             payload={"repo": "app", "issue": n, "lane": "proposed", "phrase": "From Plane, not started", "next_actor": "owner"})
            st["source"] = {"adapter": "feed", "key": f"state/{ids.session_id(TENANT, anchor)}/{str(n) * 32}"}
            st["occurred_at"] = S.iso(now - timedelta(minutes=30))
            states.append(st)
        self.send(*states)
        kept = ids.session_id(TENANT, "github:42#81")
        self.send(carried([kept], now - timedelta(minutes=16)), carried([kept], now - timedelta(minutes=8)))
        status, answer = self.get("/v1/command")
        self.assertEqual(status, 200, answer)
        gone_id = ids.session_id(TENANT, "github:42#82")
        listed = [n["session_id"] for n in answer["needs_you"] + answer["others"]]
        self.assertIn(kept, listed)
        self.assertNotIn(gone_id, listed)
        self.assertIn(gone_id, [g["session_id"] for g in answer["gone"]])
        self.assertEqual(answer["counts"]["gone"], len(answer["gone"]))

    def test_a_plane_card_in_others_gone_from_the_feed(self):
        """The four of 1 Dec 2026 (GS-72, -74, -84, -90): sessions anchored
        on their Plane item, proposed, not the owner's (so in `others`),
        "From Plane, not started", while the feed wrote their tickets'
        states elsewhere. Two complete ticks without them: gone."""
        now = datetime.now(timezone.utc)
        anchor = "plane:26f07464-fc91-4f5b-82e9-740384597ba6"
        st = fleet_event(type_="state.changed", key="state/p/1", anchor=anchor,
                         payload={"repo": "app", "issue": 278, "lane": "proposed", "phrase": "From Plane, not started", "next_actor": "owner",
                                  "owner_level": False, "origin": "plane"})
        st["session"]["origin"] = "plane"
        st["source"] = {"adapter": "feed", "key": f"state/{ids.session_id(TENANT, anchor)}/{'e' * 64}"}
        # Newer than any tick another test sent (its card's last change), older than this test's two.
        st["occurred_at"] = S.iso(now - timedelta(minutes=5))
        self.send(st)
        card = ids.session_id(TENANT, anchor)
        status, answer = self.get("/v1/command")
        self.assertIn(card, [o["session_id"] for o in answer["others"]], "before: in others, as on the live screen")
        self.send(carried([], now - timedelta(minutes=3)), carried([], now - timedelta(minutes=1)))
        status, answer = self.get("/v1/command")
        self.assertNotIn(card, [o["session_id"] for o in answer["others"] + answer["needs_you"]])
        self.assertIn(card, [g["session_id"] for g in answer["gone"]])

    def test_a_parked_twin_gone_from_the_feed(self):
        """2026-12-16: 7 of the 25 "split into parts" cards were the GitHub-
        anchored twins of a Plane ticket's own session (GS-1336 beside GS-392,
        both control#2324), made by ticks that could not read the tracker's
        ledger. Not yet, and two complete ticks without it: gone, like a
        Needs-you card."""
        now = datetime.now(timezone.utc)
        anchor = "github:42#93"
        st = fleet_event(type_="state.changed", key="state/t/1", anchor=anchor,
                         payload={"repo": "app", "issue": 93, "lane": "not_yet", "phrase": "Split · waits on its 2 parts", "next_actor": "nobody",
                                  "plain": "Split into 2 parts filed under it; it is done when they are.", "waiting_on": "other", "owner_level": False})
        st["source"] = {"adapter": "feed", "key": f"state/{ids.session_id(TENANT, anchor)}/{'f' * 64}"}
        # Older than the other tests' cards, and its two ticks older than theirs:
        # the store's last two carried events are the whole run's.
        st["occurred_at"] = S.iso(now - timedelta(minutes=50))
        self.send(st)
        card = ids.session_id(TENANT, anchor)
        self.send(carried([], now - timedelta(minutes=46)), carried([], now - timedelta(minutes=45)))
        status, answer = self.get("/v1/command")
        self.assertNotIn(card, [o["session_id"] for o in answer["not_yet"]])
        self.assertIn(card, [g["session_id"] for g in answer["gone"]])

    def test_the_lane_s_day_in_one_line(self):
        """Each tick reads part of the lane: the day's line unions them by
        ticket, and one handed back since is no longer waiting."""
        early, late = AT - timedelta(minutes=30), AT
        self.send(waiting([{"ref": "ACME-18", "kind": "owner-step", "line": "owner-step r2-bucket-token", "since": "2026-11-26T00:00:00Z"},
                           {"ref": "ACME-253", "kind": "ticket", "line": "ticket ACME-223 done", "since": "2026-11-29T00:00:00Z"}], at=early),
                  waiting([{"ref": "ACME-331", "kind": "coordinator", "line": "coordinator workstation", "since": "2026-11-30T00:00:00Z"}],
                          readied=["ACME-253"], at=late))
        status, answer = self.get("/v1/command")
        self.assertEqual(status, 200, answer)
        line = answer["waiting_line"]
        self.assertIn("1 on the owner's step (oldest ACME-18", line)
        self.assertIn("1 on a builder with lab access (oldest ACME-331", line)
        self.assertNotIn("ACME-253:", line, "handed back since: no longer waiting")
        self.assertIn("By itself today: 1 handed back to the ghosts, 0 closed.", line)

    def test_the_statistics(self):
        anchor = "github:42#72"
        asked = fleet_event(type_="state.changed", key="state/y/1", anchor=anchor,
                            payload={"repo": "app", "issue": 72, "lane": "needs_you", "phrase": "Stuck", "plain": "It stopped.", "next_actor": "owner"})
        asked["source"] = {"adapter": "feed", "key": f"state/{ids.session_id(TENANT, anchor)}/{'b' * 64}"}
        asked["occurred_at"] = S.iso(datetime.now(timezone.utc) - timedelta(hours=3))
        self.send(asked, verdict("app#72", verdict="owner", evidence=None, line="Open the Plane app and pick one; the page waits on it.", anchor=anchor),
                  verdict("app#7", run=902))
        status, answer = self.get("/v1/stats")
        self.assertEqual(status, 200, answer)
        kept = answer["keeper"]
        self.assertGreaterEqual(kept["opened"], 1)
        self.assertGreaterEqual(kept["resolved_done"], 1)
        self.assertGreaterEqual(kept["owners"], 1)
        self.assertGreaterEqual(kept["owner_wait_median_seconds"], 3 * 3600 - 120)

    def test_two_ticks_lists_in_parts_and_a_card_with_an_open_question(self):
        """2026-12-23: 339 living cards, 300 to an event. Gone once two ticks' lists are whole, but never a card a
        person still has a question on. (Its name keeps it last: it sends the newest ticks.)"""
        now = datetime.now(timezone.utc)
        cards = {n: ids.session_id(TENANT, f"github:42#{n}") for n in (94, 95, 96)}
        for n in cards:
            st = fleet_event(type_="state.changed", key=f"state/w/{n}", anchor=f"github:42#{n}",
                             payload={"repo": "app", "issue": n, "lane": "proposed", "phrase": "From Plane, not started", "next_actor": "owner"})
            st["source"] = {"adapter": "feed", "key": f"state/{cards[n]}/{str(n) * 32}"}
            st["occurred_at"] = S.iso(now - timedelta(seconds=50))
            self.send(st)
        self.open_request("parts1", anchor="github:42#96")

        def of(answer, name):
            return {row["session_id"] for row in answer[name]}
        others = [f"ses_{n:026d}" for n in range(300)]
        first, second = now + timedelta(seconds=20), now + timedelta(seconds=30)        # newer than the question
        self.send(carried(others, first, part=1, parts=2), carried([cards[94]], first, part=2, parts=2), carried(others, second, part=1, parts=2))
        status, answer = self.get("/v1/command")
        self.assertEqual(status, 200, answer)
        self.assertNotIn(cards[95], of(answer, "gone"), "the second list has a part missing")
        (receipt,) = self.send(carried([cards[94]], second, part=2, parts=2))
        self.assertEqual(receipt["status"], "appended", receipt)
        status, answer = self.get("/v1/command")
        self.assertIn(cards[95], of(answer, "gone"))
        self.assertNotIn(cards[94], of(answer, "gone"), "the last part names it")
        self.assertNotIn(cards[96], of(answer, "gone"), "a person has a question on it")
        (refused,) = self.send(carried(others, now, part=3, parts=2))
        self.assertEqual((refused["status"], refused["reason"]), ("refused", "keeper_carried_part_not_known"))


if __name__ == "__main__":
    unittest.main()
