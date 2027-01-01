"""Founder questions (docs/lead.md, "Questions for the founders"): when a tracker item waits on a founder,
the lead asks one question about it, which shows in Needs you. The store keeps the item it is about (`ticket`), lets a
question whose options are not exclusive take several choices (`multi`), takes a free-text "Other" as the answer's
note, and lists the open ones for the next call's brief, the ones left three days marked once. Needs a Postgres
(SESSIONS_TEST_DSN) beyond the shape's checks."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
import test_requests as R  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER  # noqa: E402

ITEM = "7b243f2e-a447-4a6a-9d68-8a08b53a10aa"
TICKET = {"tracker": "linear", "item": ITEM, "ref": "ENG-42", "url": "https://linear.app/acme/issue/ENG-42", "title": "Pick the launch markets"}
OPTIONS = [{"id": "go_us", "label": "Launch in the US", "effect": "a ghost starts the US launch work", "kind": "choose"},
           {"id": "go_eu", "label": "Launch in the EU", "effect": "a ghost starts the EU launch work", "kind": "choose"},
           {"id": "not_now", "label": "Not now", "effect": "the ticket goes back to the backlog", "kind": "decline"},
           {"id": "other", "label": "Other", "effect": "your own words go on the ticket for the ghost", "kind": "alternative"}]


def lead_question(key="ask/" + "f" * 32, anchor="lead:" + "a" * 32, ticket=None, multi=True, **payload) -> dict:
    """The lead's founder question, as lead/asking.py sends it."""
    body = {"category": "direction", "question": "Which markets should we launch in first?", "options": OPTIONS, "recommendation": "go_us",
            "pick_why": "The US list is ready.", "why": "ENG-42 waits on a founder's decision.",
            "eligible": {"roles": ["owner"], "subs": []}, "continue": False, "multi": multi, "ticket": ticket or TICKET,
            "expires_at": S.iso((datetime.now(timezone.utc) + timedelta(days=6)).replace(microsecond=0)), **payload}
    return {"type": "request.opened", "session": {"anchor": anchor, "kind": "fleet_task", "origin": "owner"},
            "occurred_at": S.iso(datetime.now(timezone.utc).replace(microsecond=0)), "actor": {"kind": "lead", "id": "lead-bromigos"},
            "source": {"adapter": "lead", "key": key}, "class": "work", "payload": body}


class Shape(unittest.TestCase):
    def test_own_names_are_short_lines(self):
        S._payload("request.opened", dict(lead_question()["payload"], own_names=["Studio Max", "Pro"]))
        for bad in (["x" * 61], ["Pro", "Pro"], ["Pro"] * (S.MAX_OWN_NAMES + 1), "Studio Max"):
            with self.subTest(bad=str(bad)[:30]), self.assertRaises(S.Invalid):
                S._payload("request.opened", dict(lead_question()["payload"], own_names=bad))

    def test_a_ticket_names_its_tracker_item(self):
        S._request_payload("request.opened", dict(lead_question()["payload"]))
        for change, why in (({"item": "ENG-42"}, "not the item's id"), ({"ref": "eng 42"}, "not a reference"), ({"tracker": None}, "no tracker")):
            payload = dict(lead_question()["payload"], ticket={**TICKET, **change})
            with self.subTest(why=why), self.assertRaises(S.Invalid):
                S._request_payload("request.opened", payload)

    def test_choices_must_start_with_the_choice(self):
        self.assertEqual(S._answer_choices({"choice": "a", "choices": ["a", "b"]}), ["a", "b"])
        self.assertIsNone(S._answer_choices({"choice": "a"}))
        for bad in (["b", "a"], [], "a", ["a"] * 6, ["a", "B!"]):
            self.assertIs(S._answer_choices({"choice": "a", "choices": bad}), False, bad)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class FounderQuestions(R.RequestCase):
    def lead_post(self, events):
        return self.post(events, writer="writer_lead_bromigos", tenant=None)

    def lead_get(self, path, body=None, method="GET"):
        headers = {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}"}
        answer = self.writer.handle(method, path, headers, "192.0.2.4", json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def answer_with(self, ref, choice, choices=None, note=None, version=1, sub=OWNER):
        body = {"schema": 1, "version": version, "choice": choice, "note": note, "answer_key": os.urandom(16).hex(),
                "device": {"id": "pixel-1", "surface": "phone"}}
        if choices is not None:
            body["choices"] = choices
        answer = self.reader.handle("POST", f"/v1/t/bromigos/requests/{ref}/answer",
                                    {"authorization": f"Bearer {KEYS.token(sub=sub, scp=R.ANSWER)}"}, "192.0.2.2", json.dumps(body).encode())
        return answer[0], answer[1]

    def test_only_the_lead_asks_about_a_ticket(self):
        event = R.ask(key="fq-ghost", ticket=TICKET)
        status, answer = self.ghost_post([event])
        self.assertEqual((answer["receipts"][0]["status"], answer["receipts"][0].get("reason")), ("refused", "founder_question_is_the_leads"), answer)
        status, answer = self.ghost_post([R.ask(key="fq-ghost-multi", multi=True)])
        self.assertEqual(answer["receipts"][0]["status"], "refused", "nor may a ghost's question take several choices")

    def test_a_customers_name_never_reaches_the_question(self):
        status, answer = self.lead_post([lead_question(anchor="lead:" + "7" * 32, key="ask/" + "7" * 32,
                                                       question="Should we refund Margaret Thompson for the March order?",
                                                       ticket={**TICKET, "title": "Refund for Margaret Thompson"})])
        receipt = answer["receipts"][0]
        self.assertEqual(receipt["status"], "appended", answer)
        status, req = self.get_as(f"/v1/t/bromigos/requests/{receipt['short_id']}")
        self.assertNotIn("Margaret", req["question"] + req["ticket"]["title"])
        self.assertIn("[name taken out]", req["question"])

    def test_the_business_own_names_reach_the_question_whole_and_are_not_kept(self):
        options = [dict(OPTIONS[0], label="a 3rd Studio Max sub"), *OPTIONS[1:]]
        status, answer = self.lead_post([lead_question(anchor="lead:" + "6" * 32, key="ask/" + "6" * 32, options=options,
                                                       question="Should Max Jones get a 3rd Studio Max sub?",
                                                       own_names=["Studio Max", "Studio Min", "Starter"])])
        receipt = answer["receipts"][0]
        self.assertEqual(receipt["status"], "appended", answer)
        status, req = self.get_as(f"/v1/t/bromigos/requests/{receipt['short_id']}")
        self.assertEqual(req["question"], "Should [name taken out] get a 3rd Studio Max sub?")
        self.assertEqual(req["options"][0]["label"], "a 3rd Studio Max sub")
        self.assertNotIn("own_names", json.dumps(req))
        # Only the lead sends them.
        status, answer = self.ghost_post([R.ask(key="fq-ghost-own", own_names=["Studio Max"])])
        self.assertEqual(answer["receipts"][0]["status"], "refused", answer)

    def test_one_question_per_ticket_shown_as_a_card_and_answered_with_several_choices(self):
        anchor = "lead:" + "b" * 32
        # Built once: lead_question stamps the clock, and a resend a second later with other times under the
        # same key is another message (`same_key_other_content`), which failed this test now and then.
        asked = lead_question(anchor=anchor, key="ask/" + "b" * 32)
        status, answer = self.lead_post([asked])
        receipt = answer["receipts"][0]
        self.assertEqual(receipt["status"], "appended", answer)
        tenant = R.tenant_of(self.config).id
        session = ids.session_id(tenant, anchor)
        self.assertEqual(receipt["request_id"], ids.request_id(tenant, session, "lead|ask/" + "b" * 32), "the lead can name it without asking")
        # The same question again is the same request: never a second card for one ticket.
        again = self.lead_post([asked])[1]["receipts"][0]
        self.assertIn(again["status"], ("duplicate", "unchanged"), again)
        status, req = self.get_as(f"/v1/t/bromigos/requests/{receipt['short_id']}")
        self.assertEqual(status, 200, req)
        self.assertEqual((req["multi"], req["ticket"]["ref"], req["card"]["multi"], req["card"]["ticket"]["url"]),
                         (True, "ENG-42", True, TICKET["url"]))
        self.assertEqual((req["card"]["pick"]["choice"], req["card"]["pick"]["by"]), ("go_us", "vector"), "the recommendation is VECTOR's, not an answer")
        self.assertEqual([c["id"] for c in req["card"]["choices"]], ["go_us", "go_eu", "not_now", "other"])
        # It is in Needs you for the owner.
        status, cc = self.get_as("/v1/command")
        self.assertEqual(status, 200, cc)
        self.assertIn(receipt["request_id"], json.dumps(cc["needs_you"]))
        # A revision updates the same card.
        revised = {"type": "request.revised", "session": {"anchor": anchor, "kind": "fleet_task", "origin": "owner"},
                   "occurred_at": S.iso(datetime.now(timezone.utc).replace(microsecond=0)), "actor": {"kind": "lead", "id": "lead-bromigos"},
                   "source": {"adapter": "lead", "key": "ask/" + "9" * 32}, "class": "work",
                   "payload": {"request_id": receipt["request_id"], "question": "Which markets first, now that the EU list is ready?",
                               "ticket": TICKET}}
        before = {q["request_id"]: q["version"] for q in self.lead_get("/v1/founder-questions")[1]["questions"]}[receipt["request_id"]]
        revision = self.lead_post([revised])[1]["receipts"][0]
        self.assertEqual(revision["status"], "appended", revision)
        # Its version says it is the newer one: the lead's post of a question asked again (docs/lead.md, "Asking again").
        after = {q["request_id"]: q["version"] for q in self.lead_get("/v1/founder-questions")[1]["questions"]}[receipt["request_id"]]
        self.assertEqual((before, after), (1, 2))
        # A decline beside another choice, or several choices by a member who may not answer, is refused.
        self.assertEqual(self.answer_with(receipt["short_id"], "go_us", ["go_us", "not_now"], version=2)[0], 400)
        self.assertEqual(self.answer_with(receipt["short_id"], "go_us", ["go_us", "go_eu"], version=2, sub=MEMBER)[0], 403)
        status, applied = self.answer_with(receipt["short_id"], "go_us", ["go_us", "go_eu"], note="Start with Texas.", version=2)
        self.assertEqual(status, 200, applied)
        self.assertEqual((applied["resolution"]["choice"], applied["resolution"]["choices"]), ("go_us", ["go_us", "go_eu"]))
        self.assertTrue(S.verify_resolution(applied["resolution"], applied["sig"], self.store.signer.public_keys()), "the choices are signed")
        page = self.lead_get("/v1/resolutions?after=0")[1]
        (mine,) = [r for r in page["resolutions"] if r["request"]["request_id"] == receipt["request_id"]]
        self.assertEqual(mine["note"], "Start with Texas.", "the free text comes with the answer")
        self.assertEqual(mine["request"]["ticket"], TICKET)
        self.assertEqual([(c["id"], c["label"], c["kind"]) for c in mine["request"]["choices"]],
                         [("go_us", "Launch in the US", "choose"), ("go_eu", "Launch in the EU", "choose")])
        self.assertIsInstance(mine["request"]["answered_name"], str)

    def test_never_answered_by_the_lead(self):
        status, answer = self.lead_post([lead_question(anchor="lead:" + "8" * 32, key="ask/" + "8" * 32)])
        request_id = answer["receipts"][0]["request_id"]
        tenant = R.tenant_of(self.config)
        status, body = self.store.answer(tenant, request_id, self.store.LEAD_SUB, "lead", 1, "go_us", None, "k" * 32, "lead", "lead", as_lead=True)
        self.assertEqual((status, body["error"]["code"]), (403, "founder_question_is_the_founders"))

    def test_several_choices_only_where_the_options_are_not_exclusive(self):
        status, answer = self.lead_post([lead_question(anchor="lead:" + "c" * 32, key="ask/" + "c" * 32, multi=False)])
        ref = answer["receipts"][0]["short_id"]
        self.assertEqual(self.answer_with(ref, "go_us", ["go_us", "go_eu"])[0], 400)
        status, applied = self.answer_with(ref, "other", note="Ask the US distributor first.")
        self.assertEqual(status, 200, applied)
        self.assertNotIn("choices", applied["resolution"], "one choice signs as before")

    def test_open_questions_for_the_brief_and_stale_ones_shown_once(self):
        fresh = self.lead_post([lead_question(anchor="lead:" + "d" * 32, key="ask/" + "d" * 32)])[1]["receipts"][0]
        old = self.lead_post([lead_question(anchor="lead:" + "e" * 32, key="ask/" + "e" * 32,
                                            ticket={**TICKET, "item": "8b243f2e-a447-4a6a-9d68-8a08b53a10aa", "ref": "ENG-43"})])[1]["receipts"][0]
        ghosts = self.open_request("fq-not-a-founder-question")
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, R.tenant_of(self.config).id)
            conn.execute("UPDATE request SET created_at = now() - interval '4 days' WHERE id = %s", (old["request_id"],))
        status, page = self.lead_get("/v1/founder-questions")
        self.assertEqual(status, 200, page)
        found = {q["request_id"]: q for q in page["questions"]}
        self.assertNotIn(ghosts["request_id"], found, "a ghost's question is not a founder question")
        self.assertEqual((found[fresh["request_id"]]["stale"], found[fresh["request_id"]]["show_in_brief"]), (False, False))
        self.assertEqual((found[old["request_id"]]["stale"], found[old["request_id"]]["show_in_brief"], found[old["request_id"]]["days"]), (True, True, 4))
        self.assertEqual(found[old["request_id"]]["ticket"]["ref"], "ENG-43")
        status, marked = self.lead_get("/v1/founder-questions/shown", {"request_ids": [old["request_id"], fresh["request_id"]]}, method="POST")
        self.assertEqual((status, marked["marked"]), (200, [old["request_id"]]), "only a stale question is marked")
        again = {q["request_id"]: q for q in self.lead_get("/v1/founder-questions")[1]["questions"]}
        self.assertEqual(again[old["request_id"]]["show_in_brief"], False, "shown once")
        self.assertEqual(self.lead_get("/v1/founder-questions/shown", {"request_ids": [old["request_id"]]}, method="POST")[1]["marked"], [])
        self.assertEqual(self.lead_get("/v1/founder-questions/shown", {"request_ids": ["nope"]}, method="POST")[0], 400)
        # The tick's count (through the broker's relay) is the lead's list, a number only.
        relay = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        listed = len(self.lead_get("/v1/founder-questions")[1]["questions"])
        self.assertEqual(self.writer.handle("GET", "/v1/founder-questions/open", relay, "192.0.2.1", b"")[:2], (200, {"schema": S.SCHEMA, "open": listed}))
        self.assertEqual(self.lead_get("/v1/founder-questions/open")[0], 403, "the relay's alone")
        self.assertEqual(self.writer.handle("GET", "/v1/founder-questions", relay, "192.0.2.1", b"")[0], 403, "never the words")
        # Answered, it leaves the list, and the count.
        self.assertEqual(self.answer_with(fresh["short_id"], "not_now")[0], 200)
        self.assertNotIn(fresh["request_id"], {q["request_id"] for q in self.lead_get("/v1/founder-questions")[1]["questions"]})
        self.assertEqual(self.writer.handle("GET", "/v1/founder-questions/open", relay, "192.0.2.1", b"")[1]["open"], listed - 1)


if __name__ == "__main__":
    unittest.main()
