"""VECTOR learns the owner's answers before it answers for him
(docs/sessions.md, "Learning"; sessions/learning.py): the dry run, agreement
on the most recent answers, the one offer and his switch, never kinds, the
lead answering by itself within what the store allows, overrides that drop
a kind back, and lessons in his words. Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_requests import ANSWER, RESERVED_OPTIONS, RequestCase, ask, tenant_of  # noqa: E402
from test_sessions import KEYS, MEMBER, OWNER, fleet_event  # noqa: E402

TENANT = ids.tenant_id("bromigos")
DEVICE = {"id": "pixel-1", "surface": "phone"}


class LearningCase(RequestCase):
    def lead(self, method, path, body=None):
        headers = {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}"}
        answer = self.writer.handle(method, path, headers, "x", json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def cards(self):
        return self.lead("GET", "/v1/learn/cards?limit=50")[1]["cards"]

    def predict(self, key, choice, why="He keeps the house track for launches."):
        return self.lead("POST", "/v1/learn/predictions", {"card_key": key, "choice": choice, "why": why})

    def reply(self, short, choice, note=None, version=1, sub=OWNER):
        body = json.dumps({"schema": 1, "version": version, "choice": choice, "note": note, "answer_key": os.urandom(16).hex(), "device": DEVICE}).encode()
        answer = self.reader.handle("POST", f"/v1/t/bromigos/requests/{short}/answer", {"authorization": f"Bearer {KEYS.token(sub=sub, scp=ANSWER)}"},
                                    "192.0.2.2", body)
        return answer[0], answer[1]

    def people(self, method, path, body, sub=OWNER):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=ANSWER)}"}, "192.0.2.2",
                                    json.dumps({"schema": 1, "device": DEVICE, **body}).encode())
        return answer[0], answer[1]

    def kind(self, name, window=10, percent=95):
        found = [k for k in self.lead("GET", f"/v1/learn/kinds?window={window}&percent={percent}")[1]["kinds"] if k["kind"] == name]
        return found[0] if found else None

    def rounds(self, prefix, category, n, matched=True, cont=False):
        """n cards of one kind: the lead predicts `house`, the owner answers
        `house` (or `none` when it should not match)."""
        for i in range(n):
            req = self.open_request(f"{prefix}-{i}", anchor=f"github:42#{abs(hash(prefix)) % 100000 + 20000 + i}", category=category,
                                    **{"continue": cont})
            self.assertEqual(self.predict(f"request:{req['request_id']}", "house")[1]["status"], "recorded")
            self.assertEqual(self.reply(req["short_id"], "house" if matched else "none")[0], 200)


class DryRunTest(LearningCase):
    def test_a_prediction_is_recorded_before_the_answer_and_measured_by_kind(self):
        req = self.open_request("dry-1", anchor="github:42#7001")
        (card,) = [c for c in self.cards() if c["card_key"] == f"request:{req['request_id']}"]
        self.assertEqual((card["kind"], card["label"], card["never"], card["state"], card["lessons"]),
                         ("request.direction", "a ghost asking which way to go", None, "learning", []))
        self.assertEqual(set(card["card"]), {"what", "why_you", "checked", "pick", "choices", "look"})
        self.assertEqual(self.predict(card["card_key"], "launch")[0], 400, "only one of the card's choices")
        status, said = self.predict(card["card_key"], "house")
        self.assertEqual((status, said["status"], said["acted"]), (200, "recorded", None))
        self.assertEqual(self.predict(card["card_key"], "none")[1]["status"], "duplicate", "one prediction per card")
        self.assertNotIn(card["card_key"], [c["card_key"] for c in self.cards()], "predicted: not listed again")
        # Nothing changes for the owner: the card is as it was.
        record = self.get(f"/v1/t/bromigos/requests/{req['short_id']}")[1]
        self.assertEqual((record["state"], record["card"]["pick"]), ("open", None))
        self.reply(req["short_id"], "house")
        found = self.kind("request.direction", window=10)
        self.assertEqual((found["answers_seen"], found["agreement"]["agreed"], found["agreement"]["of"]), (1, 1, 1))
        # Too late after his answer.
        late = self.open_request("dry-2", anchor="github:42#7002")
        self.reply(late["short_id"], "none")
        self.assertEqual(self.predict(f"request:{late['request_id']}", "house")[0], 409)
        self.assertEqual(self.kind("request.direction")["answers_seen"], 1, "an answer the lead did not predict is not measured")

    def test_a_stop_card_and_its_choice(self):
        anchor = "github:42#7101"
        session_id = ids.session_id(TENANT, anchor)
        words = S.attention  # noqa: F841  (the store's module is loaded)
        state = fleet_event(type_="state.changed", key="7101/1", anchor=anchor, payload={
            "repo": "app", "issue": 7101, "lane": "needs_you", "plain": "Its checks still fail after 2 fix rounds and a clean restart.",
            "next_actor": "owner", "ask": {"question": "What should happen with this ticket?", "choices": [
                {"id": "retry", "label": "Try again", "does": "Again.", "kind": "retry"},
                {"id": "handoff", "label": "Hand to the coordinator", "does": "Theirs.", "kind": "handoff"}]}})
        state["source"] = {"adapter": "feed", "key": f"state/{session_id}/" + "a" * 64}
        self.assertEqual(self.post([state])[1]["receipts"][0]["status"], "appended")
        (card,) = [c for c in self.cards() if c["card_key"].startswith(f"stop:{session_id}:")]
        self.assertEqual((card["kind"], card["label"]), ("stop.checks_failing", "a ticket whose checks keep failing"))
        self.predict(card["card_key"], "retry")
        status, _ = self.people("POST", f"/v1/t/bromigos/sessions/{session_id}/decide", {"key": "1" * 32, "choice": "retry"})
        self.assertEqual(status, 202)
        self.assertEqual(self.kind("stop.checks_failing")["agreement"]["agreed"], 1)
        # The owner's own triage lane is never the lead's.
        owner_lane = fleet_event(type_="state.changed", key="7102/1", anchor="github:42#7102", payload={**state["payload"], "issue": 7102,
                                                                                                       "triage_lane": "owner"})
        owner_lane["source"] = {"adapter": "feed", "key": f"state/{ids.session_id(TENANT, 'github:42#7102')}/" + "b" * 64}
        self.post([owner_lane])
        (mine,) = [c for c in self.cards() if c["card_key"].startswith(f"stop:{ids.session_id(TENANT, 'github:42#7102')}:")]
        self.assertEqual(mine["never"], "owner_lane")

    def test_never_kinds(self):
        money = self.open_request("never-1", anchor="github:42#7201", category="money", options=RESERVED_OPTIONS)
        priced = self.open_request("never-2", anchor="github:42#7202", cost={"amount_minor": 900, "currency": "USD"})
        kinds = {c["card_key"]: (c["kind"], c["never"]) for c in self.cards()}
        self.assertEqual(kinds[f"request:{money['request_id']}"], ("request.money", "reserved"))
        self.assertEqual(kinds[f"request:{priced['request_id']}"], ("request.purchase", "purchase"))
        self.assertEqual(self.lead("POST", "/v1/learn/offer", {"kind": "request.money", "min_answers": 10, "agreement_percent": 95})[0], 409)
        self.assertEqual(self.people("PUT", "/v1/t/bromigos/learning/request.money", {"on": True})[0], 409)


class GraduationTest(LearningCase):
    def test_offered_on_accuracy_switched_by_him_and_dropped_by_an_override(self):
        # Old disagreement does not hold a kind back once the recent answers agree...
        self.rounds("grad-old", "clarify", 4, matched=False)
        self.rounds("grad-new", "clarify", 9)
        self.assertEqual(self.lead("POST", "/v1/learn/offer", {"kind": "request.clarify", "min_answers": 10, "agreement_percent": 95})[0], 409,
                         "9 of the last 10: below 95%")
        self.assertEqual(self.lead("POST", "/v1/learn/offer", {"kind": "request.clarify", "min_answers": 5, "agreement_percent": 95})[0], 400,
                         "below the store's floor of 10 answers")
        self.rounds("grad-more", "clarify", 1)
        found = self.kind("request.clarify", window=10)
        self.assertEqual((found["answers_seen"], found["agreement"]["agreed"], found["agreement"]["of"], found["eligible"]), (14, 10, 10, True))
        status, offer = self.lead("POST", "/v1/learn/offer", {"kind": "request.clarify", "min_answers": 10, "agreement_percent": 95})
        self.assertEqual((status, offer["status"], offer["agreed"], offer["of"]), (200, "offered", 10, 10))
        self.assertEqual(self.lead("POST", "/v1/learn/offer", {"kind": "request.clarify", "min_answers": 10, "agreement_percent": 95})[1]["status"], "kept",
                         "offered once")
        record = self.get(f"/v1/t/bromigos/requests/{offer['short_id']}")[1]
        self.assertEqual(record["question"], "I matched your last 10 of 10 answers on 'a ghost's question'. Let me answer these myself?")
        self.assertEqual((record["card"]["pick"]["choice"], record["eligible"], record["continue"]), ("yes", {"roles": ["owner"], "subs": []}, False))
        self.assertTrue(record["card"]["checked"].startswith("We agreed on every one"))
        self.assertNotIn(f"request:{offer['request_id']}", [c["card_key"] for c in self.cards()], "the offer is not a card the lead predicts")
        self.assertEqual(self.reply(offer["short_id"], "yes", sub=MEMBER)[0], 403, "his switch alone")
        self.assertEqual(self.reply(offer["short_id"], "yes")[0], 200)
        self.assertEqual(self.kind("request.clarify")["state"], "on")
        # On: the lead answers a card of that kind by itself, if it asks for no follow-up work.
        quiet = self.open_request("grad-on-1", anchor="github:42#7301", category="clarify", **{"continue": False})
        status, said = self.predict(f"request:{quiet['request_id']}", "house")
        self.assertEqual((said["status"], said["acted"]["choice"]), ("acted", "house"))
        resolved = self.get(f"/v1/t/bromigos/requests/{quiet['short_id']}")[1]
        self.assertEqual((resolved["state"], resolved["resolution"]["role"], resolved["resolution"]["via"]), ("answered", "lead", "lead"))
        lead_page = self.lead("GET", "/v1/resolutions?after=0&limit=500")[1]
        self.assertIn(quiet["request_id"], [r["request"]["request_id"] for r in lead_page["resolutions"]], "the ghost and the lead read it like any answer")
        busy = self.open_request("grad-on-2", anchor="github:42#7302", category="clarify", **{"continue": True})
        self.assertEqual(self.predict(f"request:{busy['request_id']}", "house")[1]["status"], "recorded", "follow-up work stays the owner's")
        self.assertEqual(self.get(f"/v1/t/bromigos/requests/{busy['short_id']}")[1]["state"], "open")
        self.assertEqual(self.kind("request.clarify")["answered_by_lead"], 1)
        # He overrides what the lead did: a disagreement; below the bar, back to the dry run.
        listed = self.get("/v1/t/bromigos/learning")[1]
        (done,) = [p for p in listed["answered_by_lead"] if p["kind"] == "request.clarify"]
        self.assertEqual(self.people("POST", "/v1/t/bromigos/learning/override", {"prediction_id": done["prediction_id"]}, sub=MEMBER)[0], 403)
        status, over = self.people("POST", "/v1/t/bromigos/learning/override", {"prediction_id": done["prediction_id"],
                                                                                "words": "Ask me when the question is about naming."})
        self.assertEqual((status, over["state"]), (200, "learning"), "9 of the last 10 now")
        self.assertEqual(self.people("PUT", "/v1/t/bromigos/learning/request.clarify", {"on": True})[0], 409, "on only above the bar")
        self.assertEqual(self.people("PUT", "/v1/t/bromigos/learning/request.clarify", {"on": False})[1]["state"], "off")
        lessons = [k for k in self.get("/v1/t/bromigos/learning")[1]["kinds"] if k["kind"] == "request.clarify"][0]["lessons"]
        self.assertEqual(lessons[0]["words"], "Ask me when the question is about naming.")
        stats = self.get("/v1/stats")[1]
        self.assertIn("request.clarify", [k["kind"] for k in stats["learning"]["kinds"]])


class LessonTest(LearningCase):
    def test_his_words_with_the_leads_reading_reach_the_next_card(self):
        req = self.open_request("lesson-1", anchor="github:42#7401", category="design")
        self.predict(f"request:{req['request_id']}", "house")
        self.assertEqual(self.reply(req["short_id"], "none", note="No music on product videos, ever.")[0], 200)
        status, page = self.lead("GET", "/v1/learn/lessons?pending=true&limit=10")
        (lesson,) = [x for x in page["lessons"] if x["kind"] == "request.design"]
        self.assertEqual((lesson["words"], lesson["predicted"], lesson["chosen"]), ("No music on product videos, ever.", "house", "none"))
        self.assertEqual(self.lead("POST", f"/v1/learn/lessons/{lesson['lesson_id']}/meaning", {"meaning": "He never wants music on product videos."})[0], 200)
        self.assertNotIn(lesson["lesson_id"], [x["lesson_id"] for x in self.lead("GET", "/v1/learn/lessons?pending=true")[1]["lessons"]])
        nxt = self.open_request("lesson-2", anchor="github:42#7402", category="design")
        (card,) = [c for c in self.cards() if c["card_key"] == f"request:{nxt['request_id']}"]
        self.assertEqual(card["lessons"][0], {"words": "No music on product videos, ever.", "meaning": "He never wants music on product videos.",
                                              "at": card["lessons"][0]["at"]})
        # A matched answer's note is not a lesson; his own lesson route is.
        self.assertEqual(self.people("POST", "/v1/t/bromigos/learning/lessons", {"kind": "request.design", "words": "Keep it calm."})[0], 200)
        self.assertEqual(self.people("POST", "/v1/t/bromigos/learning/lessons", {"kind": "request.design", "words": "x"}, sub=MEMBER)[0], 403)
        member_view = self.get_as("/v1/t/bromigos/learning", sub=MEMBER)[1]
        design = [k for k in member_view["kinds"] if k["kind"] == "request.design"][0]
        self.assertTrue(all(x["words"] is None for x in design["lessons"]), "his words are the owners' to read")

    def test_the_new_tables_keep_tenants_apart(self):
        import psycopg

        req = self.open_request("rls-l-1", anchor="github:42#7501")
        self.predict(f"request:{req['request_id']}", "house")
        conn = self.connect()
        try:
            with conn.transaction():
                conn.execute("SET LOCAL ROLE sessions_app")
                for table in ("prediction", "learning_kind", "lesson"):
                    self.assertEqual(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
            for table in ("prediction", "learning_kind", "lesson"):
                with self.assertRaises(psycopg.Error, msg=table):
                    with conn.transaction():
                        S.as_tenant(conn, TENANT)
                        conn.execute(f"DELETE FROM {table}")
        finally:
            conn.close()
        self.assertEqual(self.lead("GET", "/v1/learn/cards", None)[0], 200)
        self.assertEqual(self.writer.handle("GET", "/v1/learn/cards", {"authorization": f"Bearer {self.tokens['writer_broker']}"}, "x")[0], 403,
                         "only the lead's token")


if __name__ == "__main__":
    unittest.main()
