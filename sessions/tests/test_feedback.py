"""The owner's feedback and direction, and a job VECTOR drafted on the
request that asks his yes (docs/sessions.md, "Feedback" and "Direction").
Needs a Postgres (SESSIONS_TEST_DSN), like the other database tests."""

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
import test_overview as TO  # noqa: E402
import test_requests as R  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import COFOUNDER, DSN, KEYS, MEMBER, OWNER, VIEWER, fleet_event  # noqa: E402

ANSWER = ("openid", "lab:read", "ghosts:answer")


def key(n: int) -> str:
    return f"{n:032x}"


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class OwnerInputTest(T.DatabaseCase):
    """DatabaseCase with the overview's configuration (the owner in two
    companies)."""

    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = TO.overview_config
        try:
            super().setUpClass()
        finally:
            T.config = original
        cls.bromigos = cls.config.tenants["bromigos"]
        status, answer = cls.post(cls, [fleet_event(key="7001/1", anchor="github:42#7001")])
        assert status == 200, answer
        cls.session = answer["receipts"][0]["session_id"]
        cls.short = cls.store.session(cls.bromigos, cls.session)["short_id"]
        assert cls.post(cls, [TO.job("fb-job")])[0] == 200

    def send(self, method, path, body, sub=OWNER, scp=ANSWER):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scp)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def feedback(self, n, target, rating="down", comment=None):
        body = {"schema": 1, "key": key(n), "target": target, "rating": rating, "device": {"id": "pixel", "surface": "phone"}}
        if comment is not None:
            body["comment"] = comment
        return self.send("POST", "/v1/t/bromigos/feedback", body)

    def events(self, session_id, kind):
        page = self.store.events(self.bromigos, session_id, 0, 500)
        return [e for e in page["events"] if e["type"] == kind]

    # -- feedback ------------------------------------------------------------

    def test_feedback_on_a_session_a_job_and_a_ghost(self):
        status, answer = self.feedback(1, {"kind": "session", "ref": self.short}, "down", "too long")
        self.assertEqual((status, answer["status"]), (200, "recorded"), answer)
        self.assertTrue(answer["feedback_id"].startswith("fbk_"))
        # The event says what and how, never the words.
        (event,) = [e for e in self.events(self.session, "feedback.given") if e["payload"]["feedback_id"] == answer["feedback_id"]]
        self.assertEqual((event["payload"]["rating"], event["payload"]["has_comment"], event["actor"]["kind"]), ("down", True, "person"))
        self.assertNotIn("too long", json.dumps(event))
        # The same key again: one feedback. Another body under it: refused.
        self.assertEqual(self.feedback(1, {"kind": "session", "ref": self.short}, "down", "too long")[1]["status"], "duplicate")
        self.assertEqual(self.feedback(1, {"kind": "session", "ref": self.short}, "up")[0], 409)
        status, job = self.feedback(2, {"kind": "schedule", "ref": "fb-job"}, None, "don't file these")
        self.assertEqual(status, 200, job)
        self.assertEqual(job["event"]["session_id"], ids.session_id(self.bromigos.id, "schedule:fb-job"))
        status, ghost = self.feedback(3, {"kind": "ghost", "ref": "fandroid"}, "up", "good catch")
        self.assertEqual((status, ghost["event"]["session_id"]), (200, ids.session_id(self.bromigos.id, "assistant:vector")))
        # Owners read the words; the list is newest first.
        status, page = self.send("GET", "/v1/t/bromigos/feedback?target_kind=schedule&target=fb-job", None, scp=("openid", "lab:read"))
        self.assertEqual((status, [f["comment"] for f in page["feedback"]]), (200, ["don't file these"]))

    def test_feedback_refusals(self):
        target = {"kind": "session", "ref": self.short}
        self.assertEqual(self.send("POST", "/v1/t/bromigos/feedback", {"schema": 1, "key": key(10), "target": target, "rating": "up",
                                                                       "device": {"surface": "phone"}}, sub=MEMBER)[0], 403)
        self.assertEqual(self.send("POST", "/v1/t/bromigos/feedback", {"schema": 1, "key": key(11), "target": target, "rating": "up",
                                                                       "device": {"surface": "phone"}}, sub=VIEWER)[0], 403)
        # A token without ghosts:answer (a personal access token never has it).
        self.assertEqual(self.send("POST", "/v1/t/bromigos/feedback", {"schema": 1, "key": key(12), "target": target, "rating": "up",
                                                                       "device": {"surface": "phone"}}, scp=("openid", "lab:read", "ghosts:send"))[0], 403)
        self.assertEqual(self.feedback(13, {"kind": "schedule", "ref": "no-such-job"})[0], 404)
        self.assertEqual(self.feedback(14, {"kind": "ghost", "ref": "nobody"})[0], 404)
        self.assertEqual(self.feedback(15, {"kind": "session", "ref": "GS-99999"})[0], 404)
        self.assertEqual(self.feedback(16, target, None)[0], 400, "a rating or a comment")
        self.assertEqual(self.feedback(17, target, "meh")[0], 400)
        self.assertEqual(self.feedback(18, target, "up", "x" * 501)[0], 400)
        self.assertEqual(self.feedback(19, {"kind": "issue", "ref": "1"})[0], 400)
        self.assertEqual(self.send("GET", "/v1/t/bromigos/feedback", None, sub=MEMBER, scp=("openid", "lab:read"))[0], 403)
        # The board never reaches feedback.
        status, _ = self.service.handle("GET", "/v1/t/bromigos/feedback", {"authorization": f"Bearer {self.tokens['reader_board']}"}, "x")[:2]
        self.assertEqual(status, 404)

    def test_the_lead_reads_feedback_and_a_done_card_shows_the_thumb(self):
        merged = fleet_event("pr.merged", key="pr/42/7002/merged", anchor="github:42#7002", payload={"repo": "app", "pr": 7002, "title": "Docs"})
        merged["source"]["adapter"] = "gh-pr"
        merged["occurred_at"] = TO.iso(datetime.now(timezone.utc) - timedelta(hours=1))
        session = self.post([merged])[1]["receipts"][0]["session_id"]
        short = self.store.session(self.bromigos, session)["short_id"]
        self.assertEqual(self.feedback(20, {"kind": "session", "ref": short}, "up")[0], 200)
        card = next(d for d in self.get("/v1/command")[1]["done"] if d["session_id"] == session)
        self.assertEqual(card["feedback"]["rating"], "up")
        lead = {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}"}
        status, page = self.writer.handle("GET", "/v1/feedback?after=0", lead, "x")[:2]
        self.assertEqual(status, 200)
        self.assertIn(("session", short, "up"), [(f["target"]["kind"], f["target"]["ref"], f["rating"]) for f in page["feedback"]])
        self.assertEqual(self.writer.handle("GET", "/v1/feedback", {"authorization": f"Bearer {self.tokens['writer_broker']}"}, "x")[0], 403)

    # -- direction -----------------------------------------------------------

    def direct(self, n, text, sub=OWNER, scp=ANSWER):
        return self.send("POST", "/v1/t/bromigos/direction", {"schema": 1, "key": key(n), "text": text, "voice": False,
                                                               "device": {"id": "desk", "surface": "desktop"}}, sub=sub, scp=scp)

    def test_direction_is_kept_signed_and_read_by_the_lead(self):
        status, answer = self.direct(30, "pause the research job")
        self.assertEqual((status, answer["status"]), (202, "queued"), answer)
        direction_id = answer["direction_id"]
        vector = ids.session_id(self.bromigos.id, "assistant:vector")
        (event,) = [e for e in self.events(vector, "direction.given") if e["payload"]["direction_id"] == direction_id]
        self.assertNotIn("research", json.dumps(event))
        self.assertEqual(self.direct(30, "pause the research job")[1]["status"], "duplicate")
        self.assertEqual(self.direct(30, "something else")[0], 409)
        lead = {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}"}
        status, page = self.writer.handle("GET", "/v1/directions?after=0", lead, "x")[:2]
        mine = next(d for d in page["directions"] if d["direction_id"] == direction_id)
        self.assertEqual(mine["text"], "pause the research job")
        self.assertTrue(S.verify_resolution(mine["receipt"], mine["sig"], self.store.signer.public_keys(), S.DIRECTION_DOMAIN))
        self.assertFalse(S.verify_resolution(mine["receipt"], mine["sig"], self.store.signer.public_keys()), "not a resolution's signature")
        self.assertEqual((mine["receipt"]["role"], mine["receipt"]["via"]), ("owner", "desktop"))
        status, said = self.writer.handle("POST", f"/v1/directions/{direction_id}/outcome", lead, "x",
                                          json.dumps({"state": "answered", "outcome": "proposing", "line": "I'll draft that change."}).encode())[:2]
        self.assertEqual((status, said["status"]), (200, "recorded"))
        status, state = self.send("GET", f"/v1/t/bromigos/directions/{direction_id}", None, scp=("openid", "lab:read"))
        self.assertEqual((status, state["state"], state["line"]), (200, "answered", "I'll draft that change."))
        # Another owner does not read someone else's direction.
        self.assertEqual(self.send("GET", f"/v1/t/bromigos/directions/{direction_id}", None, sub=COFOUNDER, scp=("openid", "lab:read"))[0], 404)

    def test_direction_refusals(self):
        self.assertEqual(self.direct(40, "do it", sub=MEMBER)[0], 403)
        self.assertEqual(self.direct(41, "do it", scp=("openid", "lab:read", "ghosts:send"))[0], 403)
        self.assertEqual(self.direct(42, "")[0], 400)
        self.assertEqual(self.direct(43, "x" * 2001)[0], 400)
        self.assertEqual(self.reader.handle("GET", "/v1/t/bromigos/direction", {"authorization": f"Bearer {KEYS.token(scp=ANSWER)}"}, "x")[0], 405)
        self.assertEqual(self.writer.handle("GET", "/v1/directions", {"authorization": f"Bearer {self.tokens['writer_broker']}"}, "x")[0], 403)

    def test_the_clock_clears_the_owners_words(self):
        self.assertEqual(self.feedback(50, {"kind": "session", "ref": self.short}, "down", "old words")[0], 200)
        self.assertEqual(self.direct(51, "old direction")[0], 202)
        S.Clock(self.store, self.connect, log=lambda **f: None, clock=lambda: datetime.now(timezone.utc) + timedelta(days=91)).tick()
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            self.assertEqual(conn.execute("SELECT count(*) FROM feedback WHERE comment IS NOT NULL").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM direction WHERE text IS NOT NULL").fetchone()[0], 0)
            self.assertGreater(conn.execute("SELECT count(*) FROM feedback WHERE rating IS NOT NULL").fetchone()[0], 0)

    def scheduled(self, body, writer="writer_broker", tenant="bromigos"):
        headers = {"authorization": f"Bearer {self.tokens[writer]}", "session-tenant": tenant}
        status, answer = self.writer.handle("POST", "/v1/schedule/feedback", headers, "x", json.dumps(body).encode())[:2]
        return status, answer

    def test_a_scheduled_job_reads_a_window_of_feedback(self):
        self.assertEqual(self.feedback(70, {"kind": "ghost", "ref": "fandroid"}, "down", "stop proposing theme tickets")[0], 200)
        self.assertEqual(self.feedback(71, {"kind": "ghost", "ref": "fandroid"}, "down")[0], 200)
        self.assertEqual(self.feedback(72, {"kind": "session", "ref": self.short}, "up")[0], 200)
        status, page = self.scheduled({"schema": 1, "days": 7, "comments": False})
        self.assertEqual(status, 200, page)
        self.assertEqual((page["days"], page["comments"], set(page)), (7, False, {"schema", "from", "to", "days", "comments", "totals", "targets", "more"}))
        job = next(t for t in page["targets"] if (t["kind"], t["ref"]) == ("ghost", "fandroid"))
        self.assertGreaterEqual(job["down"], 2)
        self.assertGreaterEqual(job["comments_given"], 1)
        self.assertNotIn("comments", job, "counts only, unless the words were asked for")
        self.assertNotIn("theme tickets", json.dumps(page))
        self.assertNotIn(OWNER, json.dumps(page), "never who gave it")
        session = next(t for t in page["targets"] if t["kind"] == "session")
        self.assertEqual(session["title"], "Fix the parser on empty input", "a session's title, for matching it to what was proposed")
        status, page = self.scheduled({"schema": 1, "days": 7, "comments": True})
        job = next(t for t in page["targets"] if (t["kind"], t["ref"]) == ("ghost", "fandroid"))
        self.assertIn("stop proposing theme tickets", [c["text"] for c in job["comments"]])
        # Only the relay writer, only its own company's rows, only a window it may ask for.
        self.assertEqual(self.scheduled({"schema": 1, "days": 7, "comments": True}, writer="writer_lead_bromigos")[0], 403)
        status, other = self.scheduled({"schema": 1, "days": 7, "comments": True}, tenant="example-co")
        self.assertEqual((status, other["targets"]), (200, []), "another company's job sees none of these")
        for body in ({"schema": 1, "days": 31, "comments": False}, {"schema": 1, "days": 0, "comments": False}, {"schema": 1, "days": 7},
                     {"schema": 1, "days": 7, "comments": "yes"}, {"schema": 1, "days": 7, "comments": False, "tenant": "x"}):
            self.assertEqual(self.scheduled(body)[0], 400, body)

    def test_rows_stay_in_their_company(self):
        self.assertEqual(self.feedback(60, {"kind": "session", "ref": self.short}, "up")[0], 200)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants["example-co"].id)
            self.assertEqual(conn.execute("SELECT count(*) FROM feedback").fetchone()[0], 0)
            conn.execute("SELECT set_config('app.tenant', '', true)")
            self.assertEqual(conn.execute("SELECT count(*) FROM direction").fetchone()[0], 0)

    # -- a job VECTOR drafted ------------------------------------------------

    def test_a_drafted_job_is_a_schedule_card_and_the_leads_alone(self):
        preview = {"action": "add", "company": "bromigos", "id": "stale-tickets", "title": "Stale tickets", "when": "mon 09:00", "cron": "0 9 * * 1",
                   "timezone": "America/Los_Angeles", "tools": ["tracker-read"], "may_file": 0, "auto_start": False, "model_tier": "local",
                   "ghost_role": "scribe", "because": "asked", "pr": {"repo": "agents", "number": 12, "url": "https://github.com/example-org/agents/pull/12"}}
        event = R.ask(key="draft", options=[{"id": "add", "label": "Add it", "effect": "merge the job file", "kind": "choose"},
                                            {"id": "not_now", "label": "Not now", "effect": "close the pull request", "kind": "decline"}], schedule=preview)
        event["session"] = {"anchor": "lead:" + "e" * 32, "kind": "fleet_task"}
        event["actor"] = {"kind": "lead", "id": "lead"}
        event["source"] = {"adapter": "lead", "key": "ask/" + "f" * 32}
        status, answer = self.post([event], writer="writer_lead_bromigos", tenant=None)
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        card = next(n for n in self.get("/v1/command")[1]["needs_you"] if n.get("request") and n["request"]["request_id"] == answer["receipts"][0]["request_id"])
        self.assertEqual((card["kind"], card["schedule"]["when"], card["schedule"]["pr"]["number"]), ("schedule_draft", "mon 09:00", 12))
        # A ghost cannot put a drafted job in front of the owner.
        ghost = R.ask(key="ghost-draft", anchor="github:42#7003", schedule=preview)
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": "github:42#7003"}
        status, answer, *_ = self.writer.handle("POST", "/v1/append", headers, "x", json.dumps({"schema": 1, "events": [ghost]}).encode())
        self.assertEqual(answer["receipts"][0]["reason"], "schedule_draft_is_the_leads")
        bad = dict(event, source={"adapter": "lead", "key": "ask/" + "a" * 32})
        bad["payload"] = {**event["payload"], "schedule": {**preview, "prompt": "do things"}}
        self.assertTrue(self.post([bad], writer="writer_lead_bromigos", tenant=None)[1]["receipts"][0]["reason"].startswith("payload"))

    # -- their yes to it, for the forge's merge lane (ownerdraft.py) -------------

    def relay(self, path, data):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        return self.writer.handle("POST", path, headers, "192.0.2.1", json.dumps(data).encode())[:2]

    def kept(self, request, job, /, text="---\nwhen: mon 09:00\n---\nList.\n", **over):
        return self.relay("/v1/owner-drafts/keep", {"schema": 1, "request": request, "branch": f"schedule-draft/{job}-{request[:8]}", "number": 100012, "path": f"schedules/{job}.md",
                                                    "was": None, "before": None, "text": text, **over})

    def said(self, request, job):
        status, answer = self.relay("/v1/owners-change", {"schema": 1, "branch": f"schedule-draft/{job}-{request[:8]}"})
        self.assertEqual(status, 200, answer)
        return answer["choice"]

    def card(self, request, n):
        event = R.ask(key="draft", options=[{"id": "yes", "label": "Add it", "effect": "x", "kind": "choose"}, {"id": "not_now", "label": "Not now", "effect": "y", "kind": "decline"}],
                      schedule={"action": "add", "company": "bromigos", "id": "x", "title": "X", "when": "mon 09:00", "tools": ["tracker-read"], "may_file": 0,
                                "pr": {"repo": "agents", "number": 100012, "url": "https://github.com/example-org/control/pull/100012"}})
        event.update(session={"anchor": f"lead:{request}", "kind": "fleet_task"}, actor={"kind": "lead", "id": "lead"}, source={"adapter": "lead", "key": f"ask/{n:032x}"})
        status, answer = self.post([event], writer="writer_lead_bromigos", tenant=None)
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        return answer["receipts"][0]["request_id"]

    def answered(self, request_id, choice):
        return self.send("POST", f"/v1/t/bromigos/requests/{request_id}/answer", {"schema": 1, "version": 1, "choice": choice, "note": None, "answer_key": os.urandom(16).hex(),
                                                                                "device": {"id": "pixel-1", "surface": "phone"}})

    def test_an_owners_yes_is_to_the_text_that_was_kept_before_he_was_asked(self):
        request = "0a" * 16
        self.assertIsNone(self.said(request, "yes-job"))
        status, answer = self.kept(request, "yes-job")
        self.assertEqual((status, answer["result"]), (200, "kept"))
        self.assertEqual(self.kept(request, "yes-job")[1]["result"], "same")
        for over in (dict(text="another\n"), dict(number=100013), dict(was=self.blob("was\n"), before="was\n")):
            self.assertEqual(self.kept(request, "yes-job", **over)[1]["result"], "differs", "what is kept stays")
        self.assertEqual((self.said(request, "yes-job")["state"], self.said(request, "yes-job")["yes"]), ("unasked", False))
        card = self.card(request, 0x101)
        self.assertEqual((self.said(request, "yes-job")["state"], self.said(request, "yes-job")["yes"]), ("open", False))
        self.assertEqual(self.answered(card, "yes")[0], 200)
        found = self.said(request, "yes-job")
        self.assertEqual({k: found[k] for k in ("id", "kind", "number", "path", "was", "sha256", "yes", "owner", "own_hand", "newest", "whole", "shown")},
                         {"id": request, "kind": "draft", "number": 100012, "path": "schedules/yes-job.md", "was": None, "sha256": answer["sha256"], "yes": True, "owner": True,
                          "own_hand": True, "newest": True, "whole": True, "shown": {"action": "add", "id": "x", "when": "mon 09:00", "tools": ["tracker-read"], "may_file": 0}})

        def after(words, *args):
            with self.pool.connection() as conn, conn.transaction():
                conn.execute("ALTER TABLE request DISABLE TRIGGER USER")        # the store itself can change no answer (003)
                conn.execute(words, args)
                conn.execute("ALTER TABLE request ENABLE TRIGGER USER")
            return self.said(request, "yes-job")
        self.assertFalse(after("UPDATE request SET resolution = resolution || '{\"relayed_by\": \"bridge\"}' WHERE id = %s", card)["own_hand"], "passed on for them")
        self.assertFalse(after("UPDATE request SET resolution = resolution - 'relayed_by' || '{\"role\": \"lead\"}' WHERE id = %s", card)["own_hand"], "VECTOR's answer")
        self.assertFalse(after("UPDATE request SET resolution = resolution || '{\"role\": \"member\"}' WHERE id = %s", card)["owner"])
        self.assertTrue(after("UPDATE request SET resolution = resolution || '{\"role\": \"owner\"}' WHERE id = %s", card)["owner"])
        self.kept("0b" * 16, "yes-job", number=100014)
        self.assertFalse(self.said(request, "yes-job")["newest"])

    @staticmethod
    def blob(text):
        return hashlib.sha1(b"blob %d\0" % len(text.encode()) + text.encode()).hexdigest()

    def test_only_he_himself_answers_the_card_of_a_draft_the_forge_lands(self):
        """VECTOR drafted it, so VECTOR never says yes to it: not with the owner's delegated sign-in, not as the lead, not passed on from the watch."""
        import test_vector_delegation as TV  # here: it imports this file
        request, plain = "0e" * 16, "0f" * 16
        self.kept(request, "hand-job")
        card, other = self.card(request, 0x301), self.card(plain, 0x302)

        def by_vector(of):
            path, token = f"/v1/t/bromigos/requests/{of}/answer", TV.delegated_token(sub=OWNER)
            body = {"schema": 1, "version": 1, "choice": "yes", "note": None, "answer_key": os.urandom(16).hex(), "device": {"id": "pixel-1", "surface": "phone"}}
            headers = {"authorization": f"DPoP {token}", "dpop": TV.VECTOR_KEY.proof(token, method="POST", url=f"https://{TV.HOST}{path}"), "host": TV.HOST}
            was, self.reader.introspector = self.reader.introspector, S.Introspector(self.config, fetch=lambda _u, _k, _t: TV.live(OWNER))
            try:
                return self.reader.handle("POST", path, headers, "192.0.2.9", json.dumps(body).encode())[:2]
            finally:
                self.reader.introspector = was
                S._VIA.set(None)

        status, answer = by_vector(card)
        self.assertEqual((status, answer["error"]["code"]), (403, "needs_person"), answer)
        given = ("yes", None, os.urandom(16).hex(), "pixel-1")
        for more in (dict(as_lead=True), dict(relayed_by="bridge")):
            self.assertEqual(self.store.answer(self.bromigos, card, OWNER, "owner", 1, *given, via="phone", **more)[0], 403, more)
        self.assertEqual(self.said(request, "hand-job")["state"], "open", "it still waits for them")
        self.assertEqual(by_vector(other)[0], 200, "any other card is as it was")
        self.assertEqual(self.answered(card, "yes")[0], 200)
        found = self.said(request, "hand-job")
        self.assertEqual((found["yes"], found["owner"], found["own_hand"]), (True, True, True))
        # The answer's own event says so, and nothing else does.
        for actor in ({"kind": "system", "id": "store"}, {"kind": "person", "id": OWNER, "via": "vector"}, {"kind": "person", "id": "somebody"}):
            with self.pool.connection() as conn, conn.transaction():
                conn.execute("ALTER TABLE event DISABLE TRIGGER USER")
                conn.execute("UPDATE event SET actor = %s WHERE type = 'request.answered' AND payload->>'request_id' = %s", (json.dumps(actor), card))
                conn.execute("ALTER TABLE event ENABLE TRIGGER USER")
            self.assertFalse(self.said(request, "hand-job")["own_hand"], actor)

    def test_the_card_shows_every_line_that_changes_and_no_link_that_is_not_there(self):
        read = lambda card: self.send("GET", f"/v1/t/bromigos/requests/{card}", None, scp=("lab:read",))[1]
        new, goals, long, elsewhere = "1a" * 16, "1b" * 16, "1c" * 16, "1d" * 16
        self.kept(new, "new-job", text="---\nwhen: mon 09:00\n---\nRead it all.\n")
        found = read(self.card(new, 0x401))
        self.assertEqual(found["detail"], "schedules/new-job.md, the whole new file:\n\n---\nwhen: mon 09:00\n---\nRead it all.\n")
        self.assertEqual(found["schedule"]["pr"], {"repo": "agents", "number": 100012})
        before = "# Goals\n- one\n- two\n- three\n"
        self.assertEqual(self.kept(goals, "x", text="# Goals\n- one\n- second\n- three\n- four\n", path="goals.md", branch=f"goals-draft/{goals[:8]}", was=self.blob(before), before=before)[1]["result"], "kept")
        self.assertEqual(read(self.card(goals, 0x402))["detail"], 
                         "goals.md, every line that changes (- is taken out, + is put in), with the lines around it:\n\n"
                         "[at the top]\n  # Goals\n  - one\n- - two\n+ - second\n  - three\n+ - four\n  ")
        self.kept(long, "long-job", text="x\n" * 9000)
        self.assertIn("a person's", read(self.card(long, 0x403))["detail"])
        self.assertFalse(self.said(long, "long-job")["whole"])
        found = read(self.card(elsewhere, 0x404))
        self.assertIsNone(found["detail"], "at GitHub: as it was")
        self.assertIn("url", found["schedule"]["pr"])

    def test_the_card_says_where_a_line_stands_and_shows_nothing_that_reads_otherwise(self):
        goals = "# Goals\n\n## Now\n\n- one\n- x\n- y\n- z\n\n## Dropped\n\n- a\n- b\n- two\n"
        moved = S.ownerdraft._lines(goals, goals.replace("- two\n", "").replace("- z\n", "- z\n- two\n"))[0]
        self.assertEqual(moved, "[under \u201cNow\u201d]\n  - y\n  - z\n+ - two\n  \n  ## Dropped\n\n[under \u201cDropped\u201d]\n  - a\n  - b\n- - two\n  ", "a dropped goal that is live again")
        job = "---\nwhen: mon 09:00\ntools: [a]\n---\nRead.\nmore\nmore\nmore\nend\n"
        found = S.ownerdraft._lines(job, job.replace("mon", "tue").replace("end", "END"))[0]
        self.assertEqual([line for line in found.split("\n") if line.startswith("[")], ["[in the settings]", "[in the prompt]"])
        self.assertEqual(S.ownerdraft._lines("a\n", "a")[0], "[at the top]\n  a\n- ", "a line end is a change too")
        for odd in ("\u202e", "\u2066", "\u200b", "\r", "\x1b", "\u2028", "\u00a0", "\U000e0041"):
            self.assertIsNone(S.ownerdraft._lines(goals, goals + odd)[0], repr(odd))
            self.assertIsNone(S.ownerdraft._lines(None, goals + odd)[0], repr(odd))
        self.assertIsNotNone(S.ownerdraft._lines(odd + "\n" + goals, odd + "\n" + goals + "- more\n")[0], "far from the change it is no matter")
        self.assertIsNone(S.ownerdraft._lines("a\n" * 2001, "a\n" * 2002)[0], "too long to compare inside a transaction")

    def test_a_yes_to_a_card_that_does_not_show_the_lines_is_none(self):
        request = "2a" * 16
        self.kept(request, "other-card")
        card = self.card(request, 0x501)
        self.assertEqual(self.answered(card, "yes")[0], 200)
        self.assertTrue(self.said(request, "other-card")["yes"])
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("ALTER TABLE request DISABLE TRIGGER USER")
            conn.execute("UPDATE request SET category = 'clarify' WHERE id = %s", (card,))
            conn.execute("ALTER TABLE request ENABLE TRIGGER USER")
        self.assertFalse(self.said(request, "other-card")["yes"])

    def test_a_no_an_earlier_card_or_two_cards_are_no_yes(self):
        request = "0c" * 16
        self.assertEqual(self.answered(self.card(request, 0x201), "yes")[0], 200)
        self.kept(request, "no-job")
        self.assertEqual((self.said(request, "no-job")["state"], self.said(request, "no-job")["yes"]), ("unasked", False), "asked before the text was kept")
        self.assertEqual(self.answered(self.card(request, 0x202), "not_now")[0], 200)
        self.assertEqual((self.said(request, "no-job")["state"], self.said(request, "no-job")["yes"]), ("answered", False))
        self.assertEqual(self.answered(self.card(request, 0x203), "yes")[0], 200)
        self.assertFalse(self.said(request, "no-job")["yes"], "two cards: neither is known to be the one")

    def test_only_a_drafts_own_file_is_kept(self):
        request = "0d" * 16
        for over in (dict(path="policy.yml"), dict(path="goals.md"), dict(branch="goals-draft/0d0d0d0d"), dict(branch="schedule-draft/a-job-00000000"), dict(branch="main"),
                     dict(request="x"), dict(number=0), dict(number=True), dict(was="x"), dict(text=""), dict(text=None), dict(text="x" * 70000), dict(more=1), dict(schema=2),
                     dict(was="a" * 40), dict(before="x\n"), dict(was="a" * 40, before="x\n"), dict(was=self.blob("x\n"), before="y\n")):
            self.assertEqual(self.kept(request, "a-job", **over)[0], 400, over)
        self.assertEqual(self.kept(request, "a-job", path="goals.md", branch="goals-draft/0d0d0d0d")[1]["result"], "kept")
        import psycopg
        for change in ("UPDATE owner_draft SET sha256 = repeat('0', 64)", "DELETE FROM owner_draft"):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.store.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, self.bromigos.id)
                conn.execute(change)


if __name__ == "__main__":
    unittest.main()
