"""The lead answers a ghost's question (docs/sessions.md, "The lead
answers"): the store's own bound on which questions are the lead's (a
ghost's, direction or clarify, no cost, no person named, not an order; one
that asks for follow-up work too, since 2026-12-16), an answer kept only with a basis it names (else an
assumption, never VECTOR's decision), what would widen a ticket always a
person's, and the ghost told through its inbox either way.

Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import unittest
from datetime import timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
from agentlib import sessionids as ids  # noqa: E402
from test_requests import RESERVED_OPTIONS, RequestCase, ask, tenant_of  # noqa: E402
from test_sessions import MEMBER  # noqa: E402
from test_sessions import fleet_event  # noqa: E402

ANCHOR = "github:42#5101"
BASIS = [{"kind": "issue", "ref": "app#5101"}, {"kind": "file", "ref": "src/video.py", "commit": "a" * 40}]


class LeadAnswers(RequestCase):
    def lead(self, method, path, body=None):
        headers = {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}", "session-tenant": "bromigos"}
        status, answer, *_ = self.writer.handle(method, path, headers, "192.0.2.5", json.dumps(body).encode() if body is not None else b"")
        return status, answer

    def ghost_inbox(self, anchor=ANCHOR):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": anchor}
        return self.writer.handle("GET", "/v1/ghost/inbox?after=0", headers, "192.0.2.3", b"")[1]

    def asked(self, key, anchor=ANCHOR, **kw):
        kw.setdefault("continue", False)
        return self.open_request(key, anchor=anchor, **kw)

    def question(self, request_id):
        page = self.lead("GET", "/v1/questions")[1]
        return next((q for q in page["questions"] if q["request_id"] == request_id), None)

    def test_only_the_questions_that_are_the_leads(self):
        mine = self.asked("lead-1")
        self.assertIsNotNone(self.question(mine["request_id"]))
        found = self.question(mine["request_id"])
        self.assertEqual((found["category"], found["short_session"][:3], found["version"]), ("direction", "GS-", 1))
        for key, kw in (("money", {"category": "money", "options": [{"id": "o", "label": "I'll do it", "kind": "owner_does_it"},
                                                                   {"id": "s", "label": "Skip", "kind": "decline"}]}),
                        ("cost", {"cost": {"amount_minor": 100, "currency": "USD"}}),
                        ("named", {"eligible": {"roles": ["owner"], "subs": ["uid-owner-0001"]}})):
            other = self.asked(key, anchor=f"github:42#{5110 + len(key)}", **kw)
            self.assertIsNone(self.question(other["request_id"]), key)
            status, answer = self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": other["request_id"], "version": 1, "kind": "answer",
                                                                       "choice": "house", "basis": BASIS, "why": "the ticket says so"})
            self.assertEqual((status, answer["error"]["code"]), (409, "not_the_leads"), key)
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        self.assertEqual(self.writer.handle("GET", "/v1/questions", headers, "x", b"")[0], 403, "the lead's writer only")

    def test_a_question_that_asks_for_follow_up_work_is_the_leads_too(self):
        # 2026-12-16: Q-231, Q-236, Q-239 and Q-242 (`continue: true`) waited in Needs you
        # until they expired while the same ghost's `continue: false` Q-237 was answered in
        # seconds. The store now offers them to the lead and takes its answer.
        mine = self.asked("lead-followup", anchor="github:42#5171", **{"continue": True})
        self.assertIsNotNone(self.question(mine["request_id"]), "offered to the lead")
        status, answer = self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": mine["request_id"], "version": 1, "kind": "answer",
                                                                   "choice": "house", "basis": BASIS, "why": "The ticket's done-when names the house track."})
        self.assertEqual((status, answer["status"]), (200, "applied"), answer)
        self.assertEqual(answer["resolution"]["role"], "lead")
        self.assertEqual([(r["state"], r["choice"]) for r in self.ghost_inbox("github:42#5171")["resolutions"]], [("answered", "house")])
        self.assertIsNone(self.question(mine["request_id"]), "answered: not asked again")

    def test_a_question_names_its_tickets_issue_for_the_basis(self):
        anchor = "github:42#5150"
        status, answer = self.post([fleet_event(key="5150/1", anchor=anchor)])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        mine = self.asked("lead-issue", anchor=anchor)
        self.assertEqual(self.question(mine["request_id"])["issue"], "bromigos-org/app#7", "which repository the lead reads files of")

    def test_an_answer_with_its_basis_is_signed_shown_as_the_leads_and_reaches_the_ghost(self):
        mine = self.asked("lead-2", anchor="github:42#5102")
        status, answer = self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": mine["request_id"], "version": 1, "kind": "answer",
                                                                   "choice": "house", "basis": BASIS, "why": "The ticket's done-when names the house track."})
        self.assertEqual((status, answer["status"]), (200, "applied"), answer)
        resolution = answer["resolution"]
        self.assertEqual((resolution["answered_by"], resolution["role"], resolution["via"]), ("lead:vector", "lead", "lead"))
        keys = self.reader.handle("GET", "/v1/keys", {}, "x")[1]["resolution"]
        self.assertTrue(S.verify_resolution(resolution, answer["sig"], keys))
        (event,) = [e for e in self.events_of(resolution["event"]["session_id"], "request.answered")]
        self.assertEqual(event["payload"]["evidence"], {"basis": BASIS}, "the basis, as references, on the record")
        inbox = self.ghost_inbox("github:42#5102")
        self.assertEqual([(r["state"], r["choice"]) for r in inbox["resolutions"]], [("answered", "house")])
        self.assertIsNone(self.question(mine["request_id"]), "answered: not asked again")

    def test_no_basis_is_an_assumption_never_a_decision(self):
        for n, body in enumerate(({"kind": "answer", "choice": "house", "basis": []}, {"kind": "no_basis"})):
            anchor = f"github:42#{5120 + n}"
            mine = self.asked(f"lead-nb-{n}", anchor=anchor)
            status, answer = self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": mine["request_id"], "version": 1,
                                                                       "why": "No basis on record: proceed with your stated assumption.", **body})
            self.assertEqual((status, answer["status"]), (200, "no_basis"), "an answer that names no reference is an assumption")
            self.assertEqual([r["state"] for r in self.ghost_inbox(anchor)["resolutions"]], ["no_basis"])
            request = self.store.request(tenant_of(self.config), mine["request_id"])
            self.assertEqual(request["state"], "open", "still a person's to answer")
            self.assertIsNone(self.question(mine["request_id"]), "the lead said its word once")

    def test_what_would_widen_the_ticket_is_a_persons(self):
        asks = (
            ("tests", "May I change the existing test file tests/test_video.py to match?"),
            ("size", "Can I exceed the size limit for this change?"),
            ("skip", "Should I skip the flaky test in CI?"),
        )
        for n, (key, words) in enumerate(asks):
            anchor = f"github:42#{5130 + n}"
            mine = self.asked(f"lead-w-{key}", anchor=anchor, question=words,
                              options=[{"id": "yes", "label": "Yes", "effect": "go ahead", "kind": "choose"}, {"id": "no", "label": "No", "kind": "decline"}])
            status, answer = self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": mine["request_id"], "version": 1, "kind": "answer",
                                                                       "choice": "yes", "basis": BASIS, "why": "The ticket says so."})
            self.assertEqual((status, answer["status"]), (200, "for_a_person"), key)
            self.assertEqual([r["state"] for r in self.ghost_inbox(anchor)["resolutions"]], ["for_a_person"], key)
        # And on the answer, after the model: a plain question whose answer would grant it.
        anchor = "github:42#5139"
        mine = self.asked("lead-w-answer", anchor=anchor)
        status, answer = self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": mine["request_id"], "version": 1, "kind": "answer",
                                                                   "choice": "house", "basis": BASIS, "why": "Yes, and you may skip the failing tests."})
        self.assertEqual(answer["status"], "for_a_person")

    def test_the_tick_reads_how_its_ghosts_settled_questions_stand(self):
        # docs/how-it-works.md, "A parked run": states only, whose answer it was, and the run that asked.
        def by_run(key, anchor, run):
            event = ask(key=key, anchor=anchor, **{"continue": False})
            event["actor"]["id"] = f"run-{run}.1"  # as the broker names a ghost's run
            return self.ghost_post([event], anchor=anchor)[1]["receipts"][0]
        person = by_run("parked-person", "github:42#5160", 46779503951)
        by_lead = by_run("parked-lead", "github:42#5161", 46779503952)
        noted = by_run("parked-noted", "github:42#5162", 46779503953)
        still = by_run("parked-open", "github:42#5163", 46779503954)
        unnamed = self.asked("not-a-run", anchor="github:42#5164")
        self.assertEqual(self.answer(person["request_id"], choice="house")[0], 200)
        self.assertEqual(self.answer(unnamed["request_id"], choice="house")[0], 200)
        self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": by_lead["request_id"], "version": 1, "kind": "answer", "choice": "house",
                                                   "basis": BASIS, "why": "The ticket's done-when names it."})
        self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": noted["request_id"], "version": 1, "kind": "no_basis", "why": "No basis."})
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        status, page = self.writer.handle("POST", "/v1/questions/state", headers, "x", json.dumps({"days": 15}).encode())[:2]
        self.assertEqual((status, "open" in {q["state"] for q in page["questions"]}, [q for q in page["questions"] if "owners" in q]), (200, False, []), "an older tick's answer is as it was")
        status, page = self.writer.handle("POST", "/v1/questions/state", headers, "x", json.dumps({"days": 15, "open": True}).encode())[:2]
        self.assertEqual(status, 200, page)
        states = {q["short_id"]: q for q in page["questions"]}
        self.assertEqual((states[person["short_id"]]["state"], states[person["short_id"]]["by"], states[person["short_id"]]["choice"],
                          states[person["short_id"]]["run"]), ("answered", "person", "house", 46779503951))
        self.assertEqual(states[by_lead["short_id"]]["by"], "lead", "the lead's own answer is not a person's")
        self.assertEqual(states[noted["short_id"]]["state"], "open", "an assumption note leaves it open: it stays parked")
        self.assertEqual((states[still["short_id"]]["state"], states[still["short_id"]]["owners"], states[still["short_id"]]["by"], states[still["short_id"]]["choice"]),
                         ("open", False, None, None))
        self.assertNotIn(unnamed["short_id"], states, "not asked by a run")
        # A done ticket's question frees nothing: it takes no place of the 200 from one that waits.
        with contextlib.closing(self.connect()) as conn, conn.transaction():
            S.as_tenant(conn, ids.tenant_id("bromigos"))
            conn.execute("UPDATE session SET snapshot = jsonb_set(snapshot, '{lane}', '\"done\"') WHERE tenant_id = %s AND id = "
                         "(SELECT session_id FROM request WHERE tenant_id = %s AND id = %s)", (ids.tenant_id("bromigos"), ids.tenant_id("bromigos"), person["request_id"]))
        for ask_for, kept in (({"days": 15, "open": True}, False), ({"days": 15}, True)):
            page = self.writer.handle("POST", "/v1/questions/state", headers, "x", json.dumps(ask_for).encode())[1]
            self.assertEqual(person["short_id"] in {q["short_id"] for q in page["questions"]}, kept, ask_for)
        self.assertNotIn("soundtrack", json.dumps(page), "never a word of the question")
        for bad in ({"days": 0}, {"days": 16}, {"days": "3"}, {"days": 3, "open": False}, {"request_ids": ["Q-1"]}):
            self.assertEqual(self.writer.handle("POST", "/v1/questions/state", headers, "x", json.dumps(bad).encode())[0], 400, bad)
        self.assertEqual(self.lead("POST", "/v1/questions/state", {"days": 15})[0], 403, "the relay's writer only")

    def test_a_runs_question_only_the_owner_answers_does_not_run_out_and_the_tick_is_told_whose_it_is(self):
        # 2026-12-07, Q-87 (a licence): it ran out after a day, and its ticket was closed over it.
        def by_run(key, number, category):
            event = ask(key=key, anchor=f"github:42#{number}", category=category, **{"continue": False}, **({"options": RESERVED_OPTIONS, "recommendation": None} if category == "legal" else {}))
            event["actor"]["id"] = f"run-{46779504000 + number}.1"
            return self.ghost_post([event], anchor=f"github:42#{number}")[1]["receipts"][0]
        owners, leads = by_run("runs-out-legal", 5181, "legal"), by_run("runs-out-plain", 5182, "direction")
        with contextlib.closing(self.connect()) as conn, conn.transaction():
            S.as_tenant(conn, ids.tenant_id("bromigos"))
            for asked in (owners, leads):
                conn.execute("UPDATE request SET expires_at = now() - interval '1 second' WHERE tenant_id = %s AND id = %s", (ids.tenant_id("bromigos"), asked["request_id"]))
        S.Clock(self.store, self.connect, log=lambda **f: None).tick()
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        page = self.writer.handle("POST", "/v1/questions/state", headers, "x", json.dumps({"days": 15, "open": True}).encode())[1]
        states = {q["short_id"]: (q["state"], q["owners"]) for q in page["questions"]}
        self.assertEqual((states[owners["short_id"]], states[leads["short_id"]]), (("open", True), ("expired", False)))
        self.assertEqual(self.answer(owners["request_id"], choice=RESERVED_OPTIONS[0]["id"])[0], 200, "the owner can still answer it")

    def steer(self, anchor, cid, text, author="nick"):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        status, page = self.writer.handle("POST", "/v1/steers", headers, "x", json.dumps({"steers": [
            {"key": f"gh/42/{cid}/{'a' * 12}", "anchor": anchor, "author": author, "text": text}]}).encode())[:2]
        self.assertEqual(status, 200, page)
        self.assertEqual(page["results"][0]["result"], "sent", page)
        return page["results"][0]

    def test_a_decision_on_the_ticket_is_a_basis_the_lead_may_name(self):
        # docs/sessions.md, "The lead answers": an allowed person's comment on the ticket (the tick's steer).
        anchor = "github:42#5170"
        asked = self.asked("decided-on-ticket", anchor=anchor)
        self.steer(anchor, 7335749753, "Coordinator's decision (1 Dec 2026): use the house track.", author="jordan-owner")
        found = self.question(asked["request_id"])
        (comment,) = found["comments"]
        self.assertEqual((comment["by"], comment["text"][:22]), ("jordan-owner", "Coordinator's decision"))
        status, page = self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": asked["request_id"], "version": 1, "kind": "answer",
                                                                  "choice": "house", "basis": [{"kind": "comment", "ref": comment["id"]}],
                                                                  "why": "Decided on the ticket by jordan-owner: use the house track."})
        self.assertEqual((status, page["status"]), (200, "applied"), page)
        answered = [e for e in self.events_of(asked["session_id"]) if e["type"] == "request.answered"][-1]
        self.assertIn({"kind": "comment", "ref": comment["id"], "by": "jordan-owner"}, answered["payload"]["evidence"]["basis"],
                      "the record says who wrote the comment, never that the person it names typed it")
        # A comment of another ticket is not this question's basis.
        other = self.asked("other-ticket", anchor="github:42#5171")
        status, _page = self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": other["request_id"], "version": 1, "kind": "answer",
                                                                   "choice": "house", "basis": [{"kind": "comment", "ref": comment["id"]}], "why": "x"})
        self.assertEqual(status, 400)

    def test_a_design_question_is_the_leads_only_from_the_ticket_or_a_comment(self):
        anchor = "github:42#5175"
        asked = self.asked("names", anchor=anchor, category="design")
        self.assertIsNotNone(self.question(asked["request_id"]), "offered to the lead")
        status, page = self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": asked["request_id"], "version": 1, "kind": "answer",
                                                                  "choice": "house", "basis": BASIS[1:], "why": "The file suggests it."})
        self.assertEqual(page["status"], "no_basis", "never from files alone: the lead's taste is no basis for design")
        self.steer(anchor, 7335749756, "The owner decided: working names.")
        again = self.question(asked["request_id"])
        status, page = self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": asked["request_id"], "version": 1, "kind": "answer",
                                                                  "choice": "house", "basis": [{"kind": "comment", "ref": again["comments"][0]["id"]}],
                                                                  "why": "Decided on the ticket by nick: working names."})
        self.assertEqual(page["status"], "applied")
        priority = self.asked("first", anchor="github:42#5176", category="priority")
        self.assertIsNotNone(self.question(priority["request_id"]), "priority is the lead's")
        for reserved in ("money", "legal"):
            owners = self.asked(f"owners-{reserved}", anchor="github:42#5177", category=reserved,
                                options=[{"id": "o", "label": "I'll do it", "kind": "owner_does_it"}, {"id": "s", "label": "Skip", "kind": "decline"}])
            self.assertIsNone(self.question(owners["request_id"]), reserved)

    def test_a_noted_question_is_offered_again_only_on_new_grounds(self):
        anchor = "github:42#5172"
        asked = self.asked("regrounded", anchor=anchor)
        first = self.question(asked["request_id"])
        self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": asked["request_id"], "version": 1, "kind": "no_basis", "why": "No basis."})
        self.assertIsNone(self.question(asked["request_id"]), "noted: not offered while nothing changed")
        self.steer(anchor, 7335749754, "Use the house track.")
        again = self.question(asked["request_id"])
        self.assertIsNotNone(again, "an allowed person's comment since: offered again")
        self.assertGreater(again["grounds"], first["grounds"])
        self.assertFalse(again["files_retry"])
        # A widening question the lead said is a person's is never offered again.
        widening = self.asked("persons", anchor="github:42#5173")
        self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": widening["request_id"], "version": 1, "kind": "for_a_person", "why": "A person's."})
        self.steer("github:42#5173", 7335749755, "Go ahead.")
        self.assertIsNone(self.question(widening["request_id"]))

    def test_files_that_could_not_be_read_are_tried_again_after_the_wait(self):
        anchor = "github:42#5174"
        asked = self.asked("files-later", anchor=anchor)
        status, _ = self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": asked["request_id"], "version": 1, "kind": "no_basis",
                                                               "why": "The files could not be read.", "retry": "files"})
        self.assertEqual(status, 200)
        self.assertIsNone(self.question(asked["request_id"]), "not before the wait")
        with self.store.pool.connection() as conn:
            # Seven hours later.
            conn.execute("UPDATE event SET recorded_at = recorded_at - interval '7 hours' WHERE type = 'request.noted' AND payload->>'request_id' = %s",
                         (asked["request_id"],))
        again = self.question(asked["request_id"])
        self.assertTrue(again["files_retry"], "offered only because the files could not be read before")
        self.assertEqual(self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": asked["request_id"], "version": 1, "kind": "no_basis",
                                                                    "why": "x", "retry": "later"})[0], 400)

    def test_a_question_asked_of_a_person_by_name_says_so_to_them_alone(self):
        # The desktop puts in "Needs you" a reserved question, or one asked of you by name.
        named = self.asked("named-owner", anchor="github:42#5182", eligible={"roles": ["owner"], "subs": ["uid-owner-0001"]})
        role = self.asked("any-owner", anchor="github:42#5183")
        status, page = self.get_as("/v1/t/bromigos/requests?state=open&limit=50")
        self.assertEqual(status, 200, page)
        rows = {r["request_id"]: r for r in page["requests"]}
        self.assertEqual((rows[named["request_id"]]["names_me"], rows[role["request_id"]]["names_me"]), (True, False))
        self.assertTrue(rows[role["request_id"]]["eligible_me"], "eligible as an owner, but not named")
        member = self.get_as("/v1/t/bromigos/requests?state=open&limit=50", sub=MEMBER)[1]
        self.assertFalse(any(r["names_me"] for r in member["requests"]), "it names the owner, not the member")
        status, command = self.get_as("/v1/command")
        item = next(i for i in command["needs_you"] if (i.get("request") or {}).get("request_id") == named["request_id"])
        self.assertEqual((item["names_me"], item["reserved"]), (True, False))

    def test_a_note_made_without_its_grounds_does_not_hold_against_a_comment(self):
        # 2 Dec 2026: the store rolled before Bromigos's lead, and the old lead (which cannot read comments) noted
        # re-offered questions again after the coordinator's comments. Such a note does not hold; one made on its grounds does.
        anchor = "github:42#5190"
        asked = self.asked("out-of-order", anchor=anchor)
        self.steer(anchor, 7335749760, "Coordinator's decision: use the house track.")
        self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": asked["request_id"], "version": 1, "kind": "no_basis", "why": "Old lead."})
        again = self.question(asked["request_id"])
        self.assertIsNotNone(again, "a note without grounds does not hold against the comment")
        # The new lead is offered it and answers from the comment.
        status, page = self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": asked["request_id"], "version": 1, "kind": "answer",
                                                                  "choice": "house", "basis": [{"kind": "comment", "ref": again["comments"][0]["id"]}],
                                                                  "why": "Decided on the ticket by nick: the house track.", "grounds": again["grounds"]})
        self.assertEqual((status, page["status"]), (200, "applied"), page)
        # A note made on its grounds holds.
        held = self.asked("held-note", anchor="github:42#5191")
        self.steer("github:42#5191", 7335749761, "No option fits this.")
        offered = self.question(held["request_id"])
        self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": held["request_id"], "version": 1, "kind": "no_basis",
                                                   "why": "Decided on the ticket, but no option says it.", "grounds": offered["grounds"]})
        self.assertIsNone(self.question(held["request_id"]), "a note on its grounds holds")
        self.assertEqual(self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": held["request_id"], "version": 1, "kind": "no_basis",
                                                                    "why": "x", "grounds": "7"})[0], 400)

    def test_a_lead_by_newer_rules_is_offered_once_what_an_earlier_one_noted(self):
        anchor = "github:42#5192"
        asked = self.asked("newer-rules", anchor=anchor)
        self.steer(anchor, 7335749762, "Answers the question with option house.")
        offered = self.question(asked["request_id"])
        # A lead by rules 1 notes it on its grounds.
        self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": asked["request_id"], "version": 1, "kind": "no_basis",
                                                   "why": "Old rules.", "grounds": offered["grounds"], "rules": 1})
        self.assertIsNone(self.question(asked["request_id"]), "held for a lead by the same rules")
        newer = next((q for q in self.lead("GET", "/v1/questions?rules=2")[1]["questions"] if q["request_id"] == asked["request_id"]), None)
        self.assertIsNotNone(newer, "offered to a lead by newer rules")
        self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": asked["request_id"], "version": 1, "kind": "no_basis",
                                                   "why": "Still no option.", "grounds": offered["grounds"], "rules": 2})
        self.assertFalse(any(q["request_id"] == asked["request_id"] for q in self.lead("GET", "/v1/questions?rules=2")[1]["questions"]), "once")
        self.assertEqual(self.lead("GET", "/v1/questions?rules=x")[0], 400)

    def test_a_note_by_older_rules_is_new_reading_not_a_files_retry(self):
        # 2 Dec 2026, 07:09 UTC: after the rules version went to 2, the questions an earlier lead had noted
        # with `retry: files` were offered as files-only retries, and the lead skipped them unread.
        anchor = "github:42#5193"
        asked = self.asked("older-rules-files", anchor=anchor)
        self.steer(anchor, 7335749763, "Answers the question with option house.")
        offered = self.question(asked["request_id"])
        self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": asked["request_id"], "version": 1, "kind": "no_basis",
                                                   "why": "Files unreadable.", "retry": "files", "grounds": offered["grounds"], "rules": 1})
        newer = next(q for q in self.lead("GET", "/v1/questions?rules=2")[1]["questions"] if q["request_id"] == asked["request_id"])
        self.assertFalse(newer["files_retry"], "offered for newer rules: to be read, not skipped")
        with self.store.pool.connection() as conn:
            conn.execute("UPDATE event SET recorded_at = recorded_at - interval '7 hours' WHERE type = 'request.noted' AND payload->>'request_id' = %s",
                         (asked["request_id"],))
        same = next(q for q in self.lead("GET", "/v1/questions?rules=1")[1]["questions"] if q["request_id"] == asked["request_id"])
        self.assertTrue(same["files_retry"], "by the same rules, after the wait: a files-only retry")

    def test_a_question_of_work_off_the_ghosts_is_withdrawn(self):
        # The work left the ghosts (or was done); nobody would read the answer.
        off = self.asked("off-the-ghosts", anchor="github:42#5180")
        running = self.asked("still-running", anchor="github:42#5181")
        with self.store.pool.connection() as conn:
            conn.execute("UPDATE session SET snapshot = jsonb_build_object('lane', 'done', 'phrase', 'Off the ghosts') WHERE id = %s", (off["session_id"],))
        S.Clock(self.store, self.connect, log=lambda **f: None).tick()
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        with self.store.pool.connection() as conn:
            states = dict(conn.execute("SELECT id, state FROM request WHERE id IN (%s, %s)", (off["request_id"], running["request_id"])).fetchall())
        self.assertEqual((states[off["request_id"]], states[running["request_id"]]), ("withdrawn", "open"))
        (withdrawn,) = [e for e in self.events_of(off["session_id"]) if e["type"] == "request.withdrawn"]
        self.assertEqual(withdrawn["payload"]["why"], S.Clock.WITHDRAWN_WHY)
        self.assertIsNone(self.question(off["request_id"]), "and the lead is not offered it")
        S.Clock(self.store, self.connect, log=lambda **f: None).tick()
        self.assertEqual(len([e for e in self.events_of(off["session_id"]) if e["type"] == "request.withdrawn"]), 1, "once")

    def test_a_question_whose_ticket_went_on_another_way_is_withdrawn(self):
        """lab-infra#1462, 2026-12-18: its ticket was narrowed, started again and split, and ten hours later a person
        still found the first run's question open and answered it. Nothing read the answer."""
        split = self.asked("went-split", anchor="github:42#5190")
        again = self.asked("went-again", anchor="github:42#5191")
        waits = self.asked("still-parked", anchor="github:42#5192")
        with self.store.pool.connection() as conn:
            conn.execute("UPDATE session SET snapshot = jsonb_build_object('lane', 'waiting', 'held', jsonb_build_object('class', 'split')) WHERE id = %s",
                         (split["session_id"],))
        for n, (asked, at) in enumerate(((again, 3600), (waits, -3600))):
            with self.store.pool.connection() as conn, conn.transaction():
                tenant = self.store.config.tenants["bromigos"]
                S.as_tenant(conn, tenant.id)
                created = conn.execute("SELECT created_at FROM request WHERE id = %s", (asked["request_id"],)).fetchone()[0]
                self.store._store_event(conn, tenant, asked["session_id"], self.store._next_seq(conn, tenant, asked["session_id"]), "attempt.started",
                                        f"test-start/{n}", {"repo": "app", "issue": 5191 + n, "workflow": "work"}, created + timedelta(seconds=at))
        S.Clock(self.store, self.connect, log=lambda **f: None).tick()
        with self.store.pool.connection() as conn:
            states = dict(conn.execute("SELECT id, state FROM request WHERE id = ANY(%s)", ([r["request_id"] for r in (split, again, waits)],)).fetchall())
        self.assertEqual([states[r["request_id"]] for r in (split, again, waits)], ["withdrawn", "withdrawn", "open"])

    def test_shapes_refused(self):
        mine = self.asked("lead-bad", anchor="github:42#5140")
        for body in ({"kind": "answer", "choice": "house", "basis": [{"kind": "file", "ref": "src/x.py"}], "why": "w"},
                     {"kind": "answer", "choice": "house", "basis": [{"kind": "url", "ref": "x"}], "why": "w"},
                     {"kind": "decide", "why": "w"}, {"kind": "no_basis", "why": ""}, {"kind": "no_basis", "why": "w", "extra": 1}):
            self.assertEqual(self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": mine["request_id"], "version": 1, **body})[0], 400, body)


if __name__ == "__main__":
    unittest.main()
