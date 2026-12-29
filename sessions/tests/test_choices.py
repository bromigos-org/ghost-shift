"""A person's choice on a card (docs/sessions.md, "Choices"): try again, try
again narrower, hand to the coordinator, drop. One route for every surface,
only for a choice the card offers now, `drop` only when confirmed, one at a
time; the tick reads them through the broker's relay and writes back one
plain line. Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import test_feedback as F  # noqa: E402
from agentlib import markers, sessionids as ids  # noqa: E402
from test_sessions import DSN, MEMBER, fleet_event  # noqa: E402

ASK = {"question": "What should happen with this ticket?",
       "choices": [{"id": k, "label": k, "does": "does it", "kind": k} for k in ("retry_narrow", "handoff", "drop")]}


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class ChoiceTest(F.T.DatabaseCase):
    send = F.OwnerInputTest.send
    events = F.OwnerInputTest.events

    @classmethod
    def setUpClass(cls):
        original = F.T.config
        F.T.config = F.TO.overview_config
        try:
            super().setUpClass()
        finally:
            F.T.config = original
        cls.bromigos = cls.config.tenants["bromigos"]

    def stuck(self, anchor):
        session_id = ids.session_id(self.bromigos.id, anchor)
        event = fleet_event(type_="state.changed", anchor=anchor, payload={"lane": "needs_you", "phrase": "Stuck", "attempt": 1,
                                                                          "plain": "Reviewed and sent back 2 times, so it stopped for a decision.", "ask": ASK},
                            source={"adapter": "feed", "key": f"state/{session_id}/" + "e" * 64})
        status, answer = self.post([event])
        assert status == 200 and answer["receipts"][0]["status"] == "appended", answer
        return session_id

    def decide(self, session_id, n, choice, sub=F.OWNER, surface="board", **extra):
        body = {"schema": 1, "key": F.key(n), "choice": choice, "device": {"id": "x", "surface": surface}, **extra}
        return self.send("POST", f"/v1/t/bromigos/sessions/{session_id}/decide", body, sub=sub)

    def relay(self, method, path, body=None):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        return self.writer.handle(method, path, headers, "x", json.dumps(body).encode() if body is not None else b"")[:2]

    def test_a_choice_the_card_offers_is_queued_carried_out_and_told(self):
        session_id = self.stuck("github:42#7101")
        status, answer = self.decide(session_id, 1, "retry_narrow", brief="Only the $ path and the direct launch.")
        self.assertEqual((status, answer["status"]), (202, "queued"), answer)
        choice_id = answer["choice_id"]
        self.assertEqual(self.decide(session_id, 1, "retry_narrow", brief="Only the $ path and the direct launch.")[1]["status"], "duplicate")
        self.assertEqual(self.decide(session_id, 2, "handoff")[1]["error"]["code"], "choice_pending", "one at a time")
        (made,) = self.events(session_id, "choice.made")
        self.assertEqual(made["payload"], {"choice_id": choice_id, "choice": "retry_narrow", "surface": "board"})
        self.assertNotIn("direct launch", json.dumps(made), "the brief never in an event")
        status, page = self.relay("POST", "/v1/choices", {"after": 0})
        mine = next(c for c in page["choices"] if c["choice_id"] == choice_id)
        self.assertEqual((mine["choice"], mine["brief"], mine["anchor"]), ("retry_narrow", "Only the $ path and the direct launch.", "github:42#7101"))
        self.assertIn("issue", mine)
        status, said = self.relay("POST", f"/v1/choices/{choice_id}/outcome", {"state": "done", "line": "Started again, narrower: REDLINE is on it."})
        self.assertEqual((status, said["status"]), (200, "recorded"))
        self.assertEqual(self.relay("POST", f"/v1/choices/{choice_id}/outcome", {"state": "refused", "line": "x"})[1]["status"], "kept", "final")
        (outcome,) = self.events(session_id, "choice.outcome")
        self.assertEqual(outcome["payload"]["line"], "Started again, narrower: REDLINE is on it.")
        status, state = self.send("GET", f"/v1/t/bromigos/choices/{choice_id}", None)
        self.assertEqual((status, state["state"], state["line"]), (200, "done", "Started again, narrower: REDLINE is on it."))
        self.assertNotIn(choice_id, [c["choice_id"] for c in self.relay("POST", "/v1/choices", {"after": 0})[1]["choices"]], "done: no longer queued")

    def test_refusals(self):
        session_id = self.stuck("github:42#7102")
        self.assertEqual(self.decide(session_id, 10, "retry")[1]["error"]["code"], "choice_not_offered", "this card offers retry_narrow, not retry")
        self.assertEqual(self.decide(session_id, 11, "drop")[1]["error"]["code"], "confirm_needed")
        self.assertEqual(self.decide(session_id, 12, "retry_narrow")[1]["error"]["code"], "brief_needed")
        self.assertEqual(self.decide(session_id, 13, "handoff", sub=MEMBER)[0], 403, "the owners'")
        self.assertEqual(self.decide(session_id, 14, "launch")[0], 400)
        self.assertEqual(self.decide(session_id, 15, "handoff", surface="fax")[0], 400)
        self.assertEqual(self.decide(session_id, 16, "drop", confirm=True)[0], 202, "the same route from every surface")
        self.assertEqual(self.relay("POST", "/v1/choices", {"after": 0})[0], 200)
        self.assertEqual(self.writer.handle("POST", "/v1/choices", {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}"}, "x")[0], 403,
                         "the relay's alone")



import test_tracker as TT  # noqa: E402
import test_overview as TO2  # noqa: E402


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class MoreChoicesTest(F.T.DatabaseCase):
    """Accept or decline a proposal in intake, run a job now, pause or resume
    it: the same rules as a session's choice (FIELDS.md §7)."""

    @classmethod
    def setUpClass(cls):
        original = F.T.config
        F.T.config = TT.tracker_config
        try:
            super().setUpClass()
        finally:
            F.T.config = original
        cls.bromigos = cls.config.tenants["bromigos"]

    receipts = TT.TrackerTest.receipts
    roadmap = TT.TrackerTest.roadmap

    def send(self, method, path, body, sub=F.OWNER):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {F.KEYS.token(sub=sub, scp=F.ANSWER)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def test_accept_or_decline_a_proposal_in_intake(self):
        self.receipts(self.roadmap())
        body = {"schema": 1, "key": F.key(201), "choice": "decline", "reason": "Not now: after the release.", "device": {"id": "x", "surface": "board"}}
        status, answer = self.send("POST", "/v1/t/bromigos/intake/ACME-40/decide", body)
        self.assertEqual((status, answer["status"]), (202, "queued"), answer)
        self.assertTrue(answer["session_id"].startswith("ses_"))
        events = [e for e in self.store.events(self.bromigos, answer["session_id"], 0, 500)["events"] if e["type"] == "choice.made"]
        self.assertEqual((events[-1]["payload"]["choice"], events[-1]["payload"]["ref"]), ("decline", "ACME-40"))
        self.assertNotIn("after the release", json.dumps(events), "the reason never in an event")
        self.assertEqual(self.send("POST", "/v1/t/bromigos/intake/ACME-40/decide", dict(body, key=F.key(202)))[1]["error"]["code"], "choice_pending")
        self.assertEqual(self.send("POST", "/v1/t/bromigos/intake/ACME-7/decide", dict(body, key=F.key(203)))[1]["error"]["code"],
                         "choice_not_offered", "being worked on")
        self.assertEqual(self.send("POST", "/v1/t/bromigos/intake/ACME-99/decide", dict(body, key=F.key(204)))[0], 404)
        self.assertEqual(self.send("POST", "/v1/t/bromigos/intake/ACME-40/decide", dict(body, key=F.key(206)), sub=MEMBER)[0], 403)
        status, command = self.send("GET", "/v1/command", None)
        card = next(n for n in command["needs_you"] if n.get("kind") == "intake" and n.get("short_id") == "ACME-40")
        self.assertEqual([c["kind"] for c in card["ask"]["choices"]], ["accept", "decline"])
        self.assertEqual(card["outcome"]["state"], "queued", "a reload shows the choice is in, not the buttons")
        relay = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        page = self.writer.handle("POST", "/v1/choices", relay, "x", json.dumps({"after": 0}).encode())[1]
        mine = next(c for c in page["choices"] if c["choice_id"] == answer["choice_id"])
        self.assertEqual((mine["choice"], mine["target"], mine["brief"]), ("decline", "ACME-40", "Not now: after the release."))

    def test_run_pause_and_resume_a_job(self):
        self.post([TO2.job("fb-run")])
        run = {"schema": 1, "key": F.key(301), "device": {"id": "x", "surface": "phone"}}
        status, answer = self.send("POST", "/v1/t/bromigos/schedules/fb-run/run", run)
        self.assertEqual((status, answer["status"]), (202, "queued"), answer)
        pause = {"schema": 1, "key": F.key(302), "paused": True, "device": {"id": "x", "surface": "phone"}}
        self.assertEqual(self.send("POST", "/v1/t/bromigos/schedules/fb-run/pause", pause)[1]["error"]["code"], "choice_pending", "one at a time per job")
        resume = dict(pause, key=F.key(303), paused=False)
        self.assertEqual(self.send("POST", "/v1/t/bromigos/schedules/fb-run/pause", resume)[1]["error"]["code"], "choice_not_offered", "it isn't paused")
        self.assertEqual(self.send("POST", "/v1/t/bromigos/schedules/nope/run", dict(run, key=F.key(304)))[0], 404)
        self.assertEqual(self.send("POST", "/v1/t/bromigos/schedules/fb-run/pause", {**pause, "key": F.key(305), "paused": "yes"})[0], 400)


COORDINATOR = "uid-coordinator-0007"   # VECTOR's account: the coordinator's seat, renamed in place (2026-12-12)
VECTOR = COORDINATOR


def coordinator_config(token_dir: str) -> S.Config:
    """The tracker tests' configuration, with VECTOR's seat a member of bromigos."""
    cfg = TO2._config_source(token_dir)
    cfg["tenants"]["bromigos"]["members"][0]["tracker_names"] = ["Nick"]
    cfg["tenants"]["bromigos"]["members"].append({"sub": COORDINATOR, "role": "member", "seat": "vector"})
    cfg["tenants"]["example-co"]["members"].append({"sub": F.OWNER, "role": "owner", "tracker_names": ["Nick"]})
    return S.parse_config(json.dumps(cfg))


class CoordinatorSeatConfigTest(unittest.TestCase):
    """`seat: coordinator` is a member's narrow role, never an owner's or a viewer's."""

    def source(self, member):
        return json.dumps({"tenants": {"bromigos": {"members": [{"sub": F.OWNER, "role": "owner"}, member]}}, "writers": {}})

    def test_only_a_member_and_only_vector_or_its_old_name(self):
        for name in ("vector", "coordinator"):
            config = S.parse_config(self.source({"sub": COORDINATOR, "role": "member", "seat": name}))
            self.assertEqual(config.tenants["bromigos"].coordinators, (COORDINATOR,), name)
        config = S.parse_config(self.source({"sub": COORDINATOR, "role": "member", "seat": "vector"}))
        tenant = config.tenants["bromigos"]
        self.assertTrue(S.vector_seat(tenant, COORDINATOR, "member"))
        self.assertTrue(S.coordinator_seat(tenant, COORDINATOR, "member"))
        self.assertFalse(S.coordinator_seat(tenant, F.OWNER, "owner"))
        self.assertFalse(S.coordinator_seat(tenant, MEMBER, "member"))
        for bad in ({"sub": COORDINATOR, "role": "owner", "seat": "coordinator"}, {"sub": COORDINATOR, "role": "viewer", "seat": "coordinator"},
                    {"sub": COORDINATOR, "role": "owner", "seat": "vector"}, {"sub": COORDINATOR, "role": "viewer", "seat": "vector"},
                    {"sub": COORDINATOR, "role": "member", "seat": "owner"}):
            with self.assertRaises(S.ConfigError):
                S.parse_config(self.source(bad))


class VectorWordsTest(unittest.TestCase):
    """How VECTOR's acts read (docs/sessions.md, "VECTOR's seat"), and which acts stay the person's."""

    def test_by_words(self):
        self.assertEqual(S.by_words({"by": "vector"}), "VECTOR")
        self.assertEqual(S.by_words({"by": "vector", "asked_by": "uid-1", "asked_by_name": "Nick"}), "VECTOR, asked by Nick")
        self.assertEqual(S.by_words({"by": "coordinator"}), "A session using VECTOR's account", "the shared account is a session's, never VECTOR itself")
        self.assertEqual(S.by_words({"by": "coordinator", "asked_by_name": "Nick"}), "A session using VECTOR's account, asked by Nick")
        self.assertIsNone(S.by_words({}))
        self.assertIsNone(S.by_words(None))

    def test_who_asked_is_recorded_only_for_this_request(self):
        self.assertEqual(S.vector_by(), {"by": "coordinator"})
        token = S._ASKED.set({"sub": "uid-1", "name": "Nick"})
        try:
            self.assertEqual(S.vector_by(), {"by": "coordinator", "asked_by": "uid-1", "asked_by_name": "Nick"})
        finally:
            S._ASKED.reset(token)
        self.assertEqual(S.vector_by(), {"by": "coordinator"})

    def test_reserved_acts(self):
        for rest in (["mail", "send"], ["mail", "decide"], ["mail", "undo"]):
            self.assertEqual(S.vector_refusal("POST", rest), "send", rest)
        self.assertEqual(S.vector_refusal("POST", ["imports", "claude"]), "export")
        self.assertEqual(S.vector_refusal("POST", ["imports", "claude", "check"]), "export")
        for rest in (["notify", "company"], ["people", "policy"], ["page-shares", "policy"], ["learning", "accept"]):
            self.assertEqual(S.vector_refusal("POST", rest), "switch", rest)
        for rest in (["learning", "override"], ["learning", "lessons"], ["cards", "GS-1", "close"], ["directions"], ["mail"]):
            self.assertIsNone(S.vector_refusal("POST", rest), rest)
        self.assertIsNone(S.vector_refusal("GET", ["mail"]), "reading is not a reserved act")
        status, body = S.needs_person("send")
        self.assertEqual((status, body["error"]["code"]), (403, "needs_person"))
        self.assertIn("bromigos mail sends", body["step"])
        # Since a person's VECTOR (delegation): inviting outside and a desk link for the seat too, the company's configuration for a delegation.
        self.assertEqual(set(S.NEEDS_PERSON), {"send", "export", "switch", "reserved", "outside", "yes", "grant", "config", "builders", "facts"})


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class CoordinatorSeatTest(F.T.DatabaseCase):
    """VECTOR's seat runs a job now and accepts or declines a proposal,
    recorded `by: coordinator` (and who asked); nothing else an owner may, and
    never a reserved act."""

    @classmethod
    def setUpClass(cls):
        original = F.T.config
        F.T.config = coordinator_config
        try:
            super().setUpClass()
        finally:
            F.T.config = original
        cls.bromigos = cls.config.tenants["bromigos"]

    receipts = TT.TrackerTest.receipts
    roadmap = TT.TrackerTest.roadmap
    send = MoreChoicesTest.send

    def test_decides_intake_by_coordinator(self):
        self.receipts(self.roadmap())
        body = {"schema": 1, "key": F.key(401), "choice": "accept", "device": {"id": "x", "surface": "cli"}}
        status, answer = self.send("POST", "/v1/t/bromigos/intake/ACME-40/decide", body, sub=COORDINATOR)
        self.assertEqual((status, answer["status"]), (202, "queued"), answer)
        made = [e for e in self.store.events(self.bromigos, answer["session_id"], 0, 500)["events"] if e["type"] == "choice.made"][-1]
        self.assertEqual((made["payload"]["choice"], made["payload"]["by"], made["actor"]["id"]), ("accept", "coordinator", COORDINATOR))
        self.assertEqual(self.send("POST", "/v1/t/bromigos/intake/ACME-40/decide", dict(body, key=F.key(402)), sub=MEMBER)[0], 403,
                         "any other member is still refused")

    def test_decides_a_card_on_a_lane_and_says_why_not(self):
        """2026-12-17: the lead's and the coordinator's cards are ordinary items, so every one was refused with
        "does not offer that choice now", and an accept with a reason got a bare 400."""
        def card(n, group="backlog", labels=(), **more):
            return TT.item(f"{n:08d}-0000-4000-8000-000000000000", f"ACME-{n}", f"Card {n}", group, labels=list(labels), **more)
        self.receipts(self.roadmap(extra=(card(61, labels=["for:lead"]), card(62, labels=["for:coordinator"]), card(63, labels=["needs-owner"]),
                                          card(64), card(65, "cancelled", ["for:lead"]), card(66, "started", ["for:lead"]), card(67, labels=["queued"]))))
        body = {"schema": 1, "choice": "accept", "reason": "Smallest fix by pull request.", "device": {"id": "x", "surface": "cli"}}

        def decide(n, key, sub=COORDINATOR, **more):
            return self.send("POST", f"/v1/t/bromigos/intake/ACME-{n}/decide", dict(body, key=F.key(key), **more), sub=sub)
        status, answer = decide(61, 421)
        self.assertEqual((status, answer["status"]), (202, "queued"), answer)
        relay = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        page = self.writer.handle("POST", "/v1/choices", relay, "x", json.dumps({"after": 0}).encode())[1]
        mine = next(c for c in page["choices"] if c["choice_id"] == answer["choice_id"])
        self.assertEqual((mine["choice"], mine["target"], mine["brief"], mine["detail"]["by"]),
                         ("accept", "ACME-61", "Smallest fix by pull request.", "coordinator"))
        self.assertEqual(decide(62, 422, choice="decline")[0], 202)
        for n, words in ((63, "waits for an owner"), (64, "waits for nobody's decision"), (66, "being worked on"), (67, "starts by itself")):
            status, answer = decide(n, 430 + n)
            self.assertEqual((status, answer["error"]["code"]), (409, "choice_not_offered"), n)
            self.assertIn(words, answer["error"]["message"])
        self.assertEqual(decide(63, 423, sub=F.OWNER)[0], 202, "an owner decides his own")
        # A closed one: a yes takes it back, a no has nothing to close. Who closed it is for the tick and the tracker to say.
        self.assertIn("closed already", decide(65, 441, choice="decline")[1]["error"]["message"])
        status, answer = decide(65, 442)
        self.assertEqual(status, 202, answer)
        page = self.writer.handle("POST", "/v1/choices", relay, "x", json.dumps({"after": 0}).encode())[1]
        self.assertEqual(next(c for c in page["choices"] if c["choice_id"] == answer["choice_id"])["detail"], {"by": "coordinator", "reopen": True})
        # In the intake too: the owner's label is looked at before where the card waits.
        intake = dict(group="triage", intake="pending")
        self.receipts(self.roadmap("pass-2", extra=(card(68, labels=["needs-owner"], pass_="pass-2", **intake), card(69, pass_="pass-2", **intake))))
        for choice, key in (("accept", 771), ("decline", 772)):
            status, answer = decide(68, key, choice=choice)
            self.assertEqual((status, answer), (409, {"error": {"code": "choice_not_offered", "message": "this card waits for an owner (it is labelled `needs-owner`): only they decide it"},
                                                      "say": "This card waits for an owner (it is labelled `needs-owner`): only they decide it.", "who": "an owner"}))
        self.assertEqual(decide(68, 773, sub=F.OWNER)[0], 202, "the same card, by an owner")
        self.assertEqual(decide(69, 774)[0], 202, "no lane: VECTOR's seat decides it, as before")
        self.assertEqual(decide(62, 424, sub=MEMBER)[0], 403, "any other member is still refused")

    def test_every_refusal_of_a_decision_says_why(self):
        self.receipts(self.roadmap(extra=(TT.item("00000071-0000-4000-8000-000000000000", "ACME-71", "Card", "backlog", labels=["money-alert", "for:lead"]),)))
        good = {"schema": 1, "key": F.key(781), "choice": "decline", "device": {"id": "x", "surface": "cli"}}
        path = "/v1/t/bromigos/intake/ACME-71/decide"
        for body, field in ((dict(good, choice="maybe"), "choice"), (dict(good, key="short"), "key"), (dict(good, schema=2), "schema"), (dict(good, extra=1), "extra"),
                            (dict(good, device={"surface": "fax"}), "device"), (dict(good, reason=7), "reason"), (dict(good, reason="x" * 301), "reason")):
            status, answer = self.send("POST", path, body, sub=COORDINATOR)
            self.assertEqual((status, answer["field"]), (400, field))
            self.assertGreater(len(answer["say"]), 15, answer)
        self.assertEqual(answer["limit"], 300)
        self.assertEqual(self.send("POST", "/v1/t/bromigos/intake/nope/decide", good, sub=COORDINATOR)[1]["field"], "ref")
        status, answer = self.send("POST", path, good, sub=COORDINATOR)
        self.assertEqual((status, answer["who"]), (409, "an owner"), "a founder's label holds whatever lane it is on")
        self.assertIn("money-alert", answer["say"])
        for sub, where, code in ((MEMBER, path, 403), (COORDINATOR, "/v1/t/bromigos/intake/ACME-999/decide", 404)):
            status, answer = self.send("POST", where, good, sub=sub)
            self.assertEqual((status, bool(answer["say"])), (code, True))

    def test_runs_a_job_never_pauses_it_never_an_owners_job(self):
        self.post([TO2.job("cs-run"), TO2.job("cs-owners", audience="owners")])
        run = {"schema": 1, "key": F.key(501), "device": {"id": "x", "surface": "cli"}}
        status, answer = self.send("POST", "/v1/t/bromigos/schedules/cs-run/run", run, sub=COORDINATOR)
        self.assertEqual((status, answer["status"]), (202, "queued"), answer)
        made = [e for e in self.store.events(self.bromigos, answer["session_id"], 0, 500)["events"] if e["type"] == "choice.made"][-1]
        self.assertEqual(made["payload"]["by"], "coordinator")
        status, page = self.send("GET", "/v1/t/bromigos/schedules/cs-run", None)
        self.assertEqual(page["job"]["changes"][0]["by"], "A session using VECTOR's account")
        pause = {"schema": 1, "key": F.key(502), "paused": True, "device": {"id": "x", "surface": "cli"}}
        self.assertEqual(self.send("POST", "/v1/t/bromigos/schedules/cs-run/pause", pause, sub=COORDINATOR)[0], 403, "pausing stays the owners'")
        status, answer = self.send("POST", "/v1/t/bromigos/schedules/cs-owners/run", dict(run, key=F.key(503)), sub=COORDINATOR)
        self.assertEqual((status, answer["error"]["message"]), (403, "an owners-only job is the owners' to run"))
        self.assertEqual(self.send("POST", "/v1/t/bromigos/schedules/cs-run/run", dict(run, key=F.key(504)), sub=MEMBER)[0], 403)

    # -- closing a card (docs/sessions.md, "Closing a card") -----------------

    def card(self, anchor, lane, owner_level=None):
        session_id = ids.session_id(self.bromigos.id, anchor)
        payload = {"lane": lane, "phrase": lane, "attempt": 1, "plain": "A proposal from the builder.",
                   **({"owner_level": owner_level} if owner_level is not None else {})}
        event = fleet_event(type_="state.changed", anchor=anchor, payload=payload, source={"adapter": "feed", "key": f"state/{session_id}/" + "f" * 64})
        status, answer = self.post([event])
        assert status == 200 and answer["receipts"][0]["status"] == "appended", answer
        return session_id

    def close(self, ref, n, outcome="done", reason="Shipped in lab-infra#489.", sub=COORDINATOR, **extra):
        body = {"schema": 1, "key": F.key(n), "outcome": outcome, "reason": reason, "device": {"id": "x", "surface": "cli"}, **extra}
        return self.send("POST", f"/v1/t/bromigos/cards/{ref}/close", body, sub=sub)

    def test_closes_a_proposed_ghost_card_by_coordinator_with_its_reason(self):
        session_id = self.card("github:42#8101", "proposed", owner_level=False)
        short = self.store.session(self.bromigos, session_id)["short_id"]
        ref = short if str(short).startswith("GS-") else f"GS-{short}"
        status, answer = self.close(ref, 601, reason="Done:\nthe pin moved to sha-1abec72.")
        self.assertEqual((status, answer["status"], answer["session_id"]), (202, "queued", session_id), answer)
        made = [e for e in self.store.events(self.bromigos, session_id, 0, 500)["events"] if e["type"] == "choice.made"][-1]
        self.assertEqual((made["payload"]["choice"], made["payload"]["by"], made["payload"]["ref"]), ("close_done", "coordinator", ref))
        self.assertNotIn("sha-1abec72", json.dumps(made), "the reason never in an event")
        self.assertEqual(self.close(ref, 601)[1]["status"], "duplicate", "the same key twice is one choice")
        self.assertEqual(self.close(session_id, 602, outcome="not_planned")[1]["error"]["code"], "choice_pending", "one at a time")
        relay = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        page = self.writer.handle("POST", "/v1/choices", relay, "x", json.dumps({"after": 0}).encode())[1]
        mine = next(c for c in page["choices"] if c["choice_id"] == answer["choice_id"])
        self.assertEqual((mine["choice"], mine["brief"], mine["issue"], mine["detail"]),
                         ("close_done", "Done: the pin moved to sha-1abec72.", "bromigos-org/app#7", {"by": "coordinator"}),
                         "one line, the issue the tick closes, who closed it")
        self.assertEqual(self.close("GS-999999", 603)[0], 404)

    def test_refuses_a_running_card_a_founders_card_and_another_member(self):
        working = self.card("github:42#8102", "working", owner_level=False)
        self.assertEqual(self.close(working, 611)[1]["error"]["code"], "running")
        founders = self.card("github:42#8103", "proposed")
        status, answer = self.close(founders, 612)
        self.assertEqual((status, answer["error"]["code"]), (403, "forbidden"), "a proposal that is the owner's stays the founders'")
        status, answer = self.close(founders, 613, sub=F.OWNER)
        self.assertEqual((status, answer["status"]), (202, "queued"), "an owner may close it")
        made = [e for e in self.store.events(self.bromigos, founders, 0, 500)["events"] if e["type"] == "choice.made"][-1]
        self.assertNotIn("by", made["payload"])
        other = self.card("github:42#8104", "proposed", owner_level=False)
        self.assertEqual(self.close(other, 614, sub=MEMBER)[0], 403, "any other member is refused")
        for bad in ({"reason": ""}, {"reason": "  "}, {"reason": "x" * 301}, {"outcome": "wontfix"}, {"extra": 1}):
            self.assertEqual(self.close(other, 615, **bad)[0], 400, bad)
        body = {"schema": 1, "key": F.key(616), "outcome": "done", "device": {"id": "x", "surface": "cli"}}
        self.assertEqual(self.send("POST", f"/v1/t/bromigos/cards/{other}/close", body, sub=COORDINATOR)[0], 400, "the reason is required")
        self.assertEqual(self.close("not-a-ref", 617)[0], 400)

    def test_closes_a_tracker_item_never_one_in_intake_started_or_closed(self):
        self.receipts(self.roadmap())
        status, answer = self.close("ACME-8", 621, outcome="not_planned", reason="Superseded by ACME-9.")
        self.assertEqual((status, answer["status"]), (202, "queued"), answer)
        relay = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        page = self.writer.handle("POST", "/v1/choices", relay, "x", json.dumps({"after": 0}).encode())[1]
        mine = next(c for c in page["choices"] if c["choice_id"] == answer["choice_id"])
        self.assertEqual((mine["choice"], mine["target"], mine["brief"], mine["detail"]["tracker"], mine["detail"]["by"]),
                         ("close_not_planned", "ACME-8", "Superseded by ACME-9.", "plane", "coordinator"))
        self.assertTrue(mine["detail"]["item"])
        self.assertEqual(self.close("ACME-40", 622)[1]["error"]["code"], "in_intake", "a proposal in intake is accepted or declined")
        status, answer = self.close("ACME-7", 623)
        self.assertEqual((status, answer["error"]["code"]), (409, "running"), "in progress, and no card of a ghost's belongs to it")
        self.assertIn("can't tell whether a run is going", answer["error"]["message"])
        self.assertEqual(self.close("ACME-404", 624)[0], 404)

    def test_closes_a_needs_owner_item_no_founder_question_is_open_on(self):
        """The label alone is the lead's hand-off: the owner's decision on such
        an item (rotations he declined) is carried out by closing it."""
        labelled = TT.item(TT.ITEM4.replace("d", "f"), "ACME-60", "Rotate the token credential found in app", "backlog", labels=["needs-owner"])
        self.receipts(self.roadmap(extra=(labelled,)))
        status, answer = self.close("ACME-60", 631, outcome="not_planned", reason="The owner declined rotation on 2026-12-07: closed and allowlisted.")
        self.assertEqual((status, answer["status"]), (202, "queued"), answer)

    # -- closing an item in progress: only a run that goes for it holds it ----

    def in_progress(self, *numbers):
        self.receipts(self.roadmap(extra=[TT.item(self.native(n), f"ACME-{n}", f"Item {n}", "started") for n in numbers]))

    def told(self, events):
        self.assertEqual([(r["status"], r.get("reason")) for r in self.receipts(events)], [("appended", None)] * len(events))

    @staticmethod
    def native(n):
        return f"{n:08d}-0000-4000-8000-000000000000"

    def filed(self, n, issue, lane="proposed", ref=True, **state):
        """The ghost's ticket filed from ACME-n, as the tick tells it: its line, its issue, the item's ref, its state."""
        anchor = f"github:42#{issue}"
        session = {"anchor": anchor, "kind": "fleet_task", "title": f"Item {n}", "display": f"bromigos-org/app#{issue}", "url": f"https://github.com/bromigos-org/app/issues/{issue}"}
        native = {"provider": "plane", "native_kind": "ref", "native_id": f"ACME-{n}", "display": f"ACME-{n}", "confidence": "exact"}
        github = {"provider": "github", "native_kind": "issue", "native_id": f"42#{issue}", "display": f"bromigos-org/app#{issue}", "confidence": "exact"}
        self.told([fleet_event("ticket.filed", f"{issue}/1", session=session, payload={"source": "plane", "item": self.native(n), "ref": f"ACME-{n}", "repo": "app", "issue": issue}),
                       fleet_event("ref.added", f"{issue}/1/ref", session=session, payload=github),
                       *([fleet_event("ref.added", f"{issue}/1/item", session=session, payload=native)] if ref else [])])
        return self.lane(issue, lane, **state) if lane else ids.session_id(self.bromigos.id, anchor)

    def lane(self, issue, lane, minutes=30, **state):
        anchor = f"github:42#{issue}"
        session_id = ids.session_id(self.bromigos.id, anchor)
        payload = {"lane": lane, "phrase": f"{lane} {minutes}", "owner_level": False, **state}
        self.told([fleet_event("state.changed", anchor=anchor, payload=payload, occurred_at=self.ago(minutes),
                                   source={"adapter": "feed", "key": f"state/{session_id}/" + F.key(issue * 1000 + minutes) * 2})])
        return session_id

    @staticmethod
    def ago(minutes):
        return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def attempt(self, issue, minutes, what="started", run=None):
        self.told([fleet_event(f"attempt.{what}", f"{issue}{minutes}/{len(what)}", anchor=f"github:42#{issue}", occurred_at=self.ago(minutes),
                                   payload={"repo": "app", "issue": issue}, attempt={"native": f"ghrun:{run or issue * 100 + minutes}"})])

    def short(self, session_id):
        return self.store.session(self.bromigos, session_id)["short_id"]

    def running(self, ref, n, **more):
        status, answer = self.close(ref, n, **more)
        self.assertEqual((status, answer.get("error", {}).get("code")), (409, "running"), answer)
        return answer["error"]["message"]

    def test_an_item_in_progress_closes_when_no_run_goes_for_it(self):
        self.in_progress(101, 102)
        card = self.filed(101, 9101, "working")
        self.assertEqual(self.running("ACME-101", 801), f"a ghost is working on it ({self.short(card)}): stop it first")
        self.lane(9101, "proposed", minutes=20)
        status, answer = self.close("ACME-101", 801, reason="Done on main.")
        self.assertEqual((status, answer["status"]), (202, "queued"), "the same key: a refused close kept nothing")
        relay = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        page = self.writer.handle("POST", "/v1/choices", relay, "x", json.dumps({"after": 0}).encode())[1]
        mine = next(c for c in page["choices"] if c["choice_id"] == answer["choice_id"])
        self.assertEqual((mine["choice"], mine["target"], mine["brief"], mine["detail"]),
                         ("close_done", "ACME-101", "Done on main.", {"by": "coordinator", "tracker": "plane", "item": self.native(101)}), "carried to the tick as any item's close")
        # A card that is done (its change merged, or its issue closed) holds nothing.
        self.filed(102, 9102, "done")
        self.assertEqual(self.close("ACME-102", 802)[0], 202)

    def test_every_card_filed_from_an_item_counts(self):
        """Only the first ticket filed from an item keeps the item's ref; a later one is found by its line."""
        self.in_progress(103)
        self.filed(103, 9103, "done")
        second = self.filed(103, 9203, "working", ref=False)
        self.assertIn(self.short(second), self.running("ACME-103", 803))

    def test_a_start_its_card_does_not_show_yet_is_a_run(self):
        self.in_progress(104)
        card = self.filed(104, 9104, "waiting", minutes=30)
        self.attempt(9104, 40)
        self.attempt(9104, 35, "finished", run=1)
        self.attempt(9104, 10)
        said = self.running("ACME-104", 804)
        self.assertIn(f"({self.short(card)}), and its card doesn't show yet how it goes", said)
        self.attempt(9104, 5, "finished", run=2)
        self.assertEqual(self.close("ACME-104", 805)[0], 202, "it ended")
        # A card whose state is newer than the start says itself where it stands; so does a start of long ago.
        self.in_progress(105, 106)
        self.filed(105, 9105, "waiting", minutes=5)
        self.attempt(9105, 10)
        self.assertEqual(self.close("ACME-105", 806)[0], 202)
        self.filed(106, 9106, "waiting", minutes=300)
        self.attempt(9106, 90)
        self.assertEqual(self.close("ACME-106", 807)[0], 202)

    def test_the_ticks_own_start_line_is_read_before_it_tells_the_start(self):
        relay = lambda path, body: self.writer.handle("POST", path, {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},  # noqa: E731
                                                      "192.0.2.1", json.dumps(body).encode())[1]
        writer = {"workflow": "tick.yml", "run": 9}
        relay("/v1/ledger/source", {"schema": 1, "ledger": "runs", "source": "dual", "writer": writer})

        def line(kind, key, minutes):
            now = datetime.now(timezone.utc)
            body = markers.run_marker(kind, "app", 9107, markers.epoch_of(now), mode="new" if kind == "start" else "", run=9) + "\napp#9107"
            answer = relay("/v1/ledger/lines", {"schema": 1, "ledger": "runs", "writer": writer, "lines": [
                {"key": f"st-{key:032x}", "month": now.strftime("%Y-%m"), "body": body, "author": S.DIRECT_AUTHOR, "at": self.ago(minutes)}]})
            self.assertEqual([r["result"] for r in answer["results"]], ["kept"], answer)
        self.in_progress(107)
        self.filed(107, 9107, "waiting", minutes=30)
        line("start", 9107, 2)
        self.assertIn("a run started on it", self.running("ACME-107", 808))
        line("cancel", 9108, 1)
        self.assertEqual(self.close("ACME-107", 809)[0], 202, "the start was taken back")

    def test_an_open_builder_holds_it(self):
        self.in_progress(108)
        card = self.filed(108, 9108, "proposed")
        ask = ("INSERT INTO builder (tenant_id, id, card, card_session, kind, state, session_id, by, asked_at, updated_at, tracker) "
               "VALUES (%s, %s, %s, %s, 'engine', 'working', %s, 'vector', now(), now(), %s)")
        for n, (where, session, kind) in enumerate((("ACME-108", None, "plane"), (self.short(card), card, None))):
            builder = "bld_" + str(n) * 26
            with self.pool.connection() as conn, conn.transaction():
                conn.execute(ask, (self.bromigos.id, builder, where, session, card, kind))
            self.assertIn("a builder has it open", self.running("ACME-108", 810 + n))
            with self.pool.connection() as conn, conn.transaction():
                conn.execute("UPDATE builder SET ended_at = now(), state = 'done' WHERE id = %s", (builder,))
        self.assertEqual(self.close("ACME-108", 812)[0], 202)

    def test_what_the_store_cannot_tell_is_said_as_that(self):
        self.in_progress(109, 110)
        self.filed(109, 9109, lane=None)
        self.assertIn("can't tell whether a run is going for this item: its card GS-", self.running("ACME-109", 813))
        self.filed(110, 9110, "proposed")
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("UPDATE source_seen SET last_ok_at = now() - interval '61 minutes' WHERE adapter = 'feed' AND tenant_id = %s", (self.bromigos.id,))
        self.assertIn("can't tell whether a run is going for this item: the cards' states were last heard at", self.running("ACME-110", 814))
        self.lane(9110, "proposed", minutes=1)
        self.assertEqual(self.close("ACME-110", 815)[0], 202, "heard again")

    def test_the_founders_checks_hold_for_an_item_in_progress(self):
        self.in_progress(111, 112)
        self.filed(111, 9111, "needs_you", owner_level=True)
        status, answer = self.close("ACME-111", 816)
        self.assertEqual((status, answer["error"]["message"]), (403, "this card waits for the founders: they decide it"))
        self.assertEqual(self.close("ACME-111", 817, sub=F.OWNER)[0], 202, "an owner may")
        card = self.filed(112, 9112, "waiting")
        for column, value in (("session_id", card), ("ticket", json.dumps({"ref": "ACME-112"}))):
            request = "req_" + ("1" if column == "ticket" else "2") * 26
            with self.pool.connection() as conn, conn.transaction():
                anchor = ids.session_id(self.bromigos.id, "github:42#9111")
                conn.execute("INSERT INTO request (tenant_id, id, short_id, session_id, requester, source_adapter, version, category, question, options, eligible, expires_at, opened_seq, ticket) "
                             "VALUES (%s, %s, %s, %s, '{}', 'lead', 1, 'direction', 'Which one?', '[]', '[]', now() + interval '1 day', 1, %s)",
                             (self.bromigos.id, request, 9000 + len(column), card if column == "session_id" else anchor, value if column == "ticket" else None))
            status, answer = self.close("ACME-112", 818)
            self.assertEqual((status, "founder question is open" in answer["error"]["message"]), (403, True), (column, answer))
            with self.pool.connection() as conn, conn.transaction():
                conn.execute("DELETE FROM request WHERE id = %s", (request,))
        self.assertEqual(self.close("ACME-112", 818)[0], 202)

    # -- who asked, and reserved acts (docs/sessions.md, "VECTOR's seat") ----

    def send_as(self, method, path, body, sub=VECTOR, asked=None):
        headers = {"authorization": f"Bearer {F.KEYS.token(sub=sub, scp=F.ANSWER)}", **({"session-asked-by": asked} if asked else {})}
        answer = self.reader.handle(method, path, headers, "192.0.2.4", json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def test_records_who_asked_vector(self):
        self.post([TO2.job("cs-asked")])
        run = {"schema": 1, "key": F.key(701), "device": {"id": "x", "surface": "cli"}}
        status, answer = self.send_as("POST", "/v1/t/bromigos/schedules/cs-asked/run", run, asked=F.OWNER)
        self.assertEqual((status, answer["status"]), (202, "queued"), answer)
        made = [e for e in self.store.events(self.bromigos, answer["session_id"], 0, 500)["events"] if e["type"] == "choice.made"][-1]
        self.assertEqual((made["payload"]["by"], made["payload"]["asked_by"], made["payload"]["asked_by_name"]), ("coordinator", F.OWNER, "Nick"))
        status, page = self.send("GET", "/v1/t/bromigos/schedules/cs-asked", None)
        self.assertEqual(page["job"]["changes"][0]["by"], "A session using VECTOR's account, asked by Nick")
        # the next request on the same port carries nobody's ask
        status, answer = self.send_as("POST", "/v1/t/bromigos/schedules/cs-asked/run", dict(run, key=F.key(702)))
        if status == 202:
            made = [e for e in self.store.events(self.bromigos, answer["session_id"], 0, 500)["events"] if e["type"] == "choice.made"][-1]
            self.assertNotIn("asked_by", made["payload"])

    def test_who_asked_must_be_a_person_of_the_company_and_only_vector_says_it(self):
        run = {"schema": 1, "key": F.key(711), "device": {"id": "x", "surface": "cli"}}
        for asked in (VECTOR, "uid-nobody-here", "bad id with spaces"):
            status, answer = self.send_as("POST", "/v1/t/bromigos/schedules/cs-run/run", run, asked=asked)
            self.assertEqual(status, 400, asked)
        status, answer = self.send_as("POST", "/v1/t/bromigos/schedules/cs-run/run", run, sub=MEMBER, asked=F.OWNER)
        self.assertEqual((status, answer["error"]["message"]), (400, "only VECTOR's account says who asked it"))

    def test_reserved_acts_need_the_person(self):
        for path, body in (("/v1/t/bromigos/mail/send", {"schema": 1}), ("/v1/t/bromigos/mail/decide", {"schema": 1}),
                           ("/v1/t/bromigos/notify/company", {"schema": 1}), ("/v1/t/bromigos/imports/claude", {"schema": 1})):
            status, answer = self.send_as("POST", path, body, asked=F.OWNER)
            self.assertEqual((status, answer["error"]["code"]), (403, "needs_person"), path)
            self.assertTrue(answer["step"], path)

    def test_the_shared_account_is_named_as_an_account(self):
        self.assertEqual(self.store.person_name(self.bromigos, VECTOR), "VECTOR's account")
        self.assertEqual(self.store.person_name(self.bromigos, F.OWNER), "Nick")


if __name__ == "__main__":
    unittest.main()
