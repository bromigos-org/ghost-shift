"""The owner's feedback and direction, and a job VECTOR drafted on the
request that asks his yes (docs/sessions.md, "Feedback" and "Direction").
Needs a Postgres (SESSIONS_TEST_DSN), like the other database tests."""

from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
