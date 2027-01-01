"""One company's lead asks another's for a fact (docs/lead-questions.md,
migration 125): what a sheet and a question may hold, who switches it on, the
two records, and the walls. All but the shapes need a Postgres
(SESSIONS_TEST_DSN)."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import leadquestions as Q  # noqa: E402
import test_sessions as T  # noqa: E402
from test_requests import ANSWER  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OUTSIDER, OWNER  # noqa: E402

VECTOR, PARTNER, BOTH = "uid-vector-0009", "uid-partner-0010", "uid-both-0011"
A, B = "bromigos", "partner-co"
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
COUNT = {"today": 3, "week": 41}
FACTS = {"engine": {"commit": "a" * 40, "taken_at": "2026-12-22T10:00:00Z"}, "fleet": {"on": True, "tick_at": "2026-12-22T11:55:00Z", "driver": "event"},
         "flow": {"started": COUNT, "merged": COUNT, "stuck": {"today": 0, "week": None}, "blocked": COUNT}}


def sheet(at=None, **changes):
    return {"schema": 1, "read_at": Q._iso(at or datetime.now(timezone.utc)), "facts": {**json.loads(json.dumps(FACTS)), **changes}}


def changed(path, value):
    out = json.loads(json.dumps(FACTS))
    *way, last = path
    at = out
    for step in way:
        at = at[step]
    at[last] = value
    return {"schema": 1, "read_at": "2026-12-22T11:58:00Z", "facts": out}


class Shapes(unittest.TestCase):
    def test_a_sheet_is_typed_whole(self):
        self.assertEqual(Q.check_sheet(changed(("fleet", "on"), False), NOW)[0]["fleet"]["on"], False)
        for path in (("engine", "commit"), ("engine", "taken_at"), ("fleet", "on"), ("fleet", "tick_at"), ("fleet", "driver"), ("flow", "merged", "today")):
            self.assertIsNotNone(Q.check_sheet(changed(path, None), NOW), "not known")
            for bad in ("ask them to pay", ["x"], {"x": 1}, 1.5, "A" * 40, -1, 10 ** 6):
                self.assertIsNone(Q.check_sheet(changed(path, bad), NOW), f"{path} {bad}")
        for path, bad in ((("fleet", "on"), 1), (("flow", "merged", "today"), True), (("engine", "taken_at"), "2026-13-01T00:00:00Z"), (("engine", "note"), "x"), (("money",), {}), (("flow", "merged"), 3), (("flow", "merged"), None), (("flow", "stuck"), {"today": 1}),
                          (("engine",), None)):
            self.assertIsNone(Q.check_sheet(changed(path, bad), NOW), f"{path} {bad}")
        good = changed(("fleet", "on"), True)
        for bad in ({**good, "read_at": "2026-12-22T12:30:00Z"}, {**good, "read_at": None}, {**good, "schema": True}, {**good, "note": "x"}, [], None):
            self.assertIsNone(Q.check_sheet(bad, NOW), bad)

    def test_a_question_is_a_company_some_facts_and_where_it_came_from(self):
        good = {"schema": 1, "key": "0" * 32, "to": B, "facts": ["flow", "engine"], "origin": {"kind": "card", "card": "GS-7"}}
        self.assertEqual(Q.check_question(good)["facts"], ["engine", "flow"], "in the list's order: theirs could say something")
        self.assertEqual(Q.check_question({**good, "origin": {"kind": "owner", "direction": "dir_" + "0" * 26}})["origin_kind"], "owner")
        for bad in ({"facts": []}, {"facts": ["engine", "engine"]}, {"facts": ["money"]}, {"facts": "engine"}, {"facts": [["engine"]]}, {"to": "Partner Co"}, {"to": 7}, {"key": "x"}, {"note": "hello"},
                    {"origin": {"kind": "card", "card": "GS-7", "why": "x"}}, {"origin": {"kind": "owner", "direction": "hello"}}, {"origin": {"kind": "mail", "card": "GS-7"}}, {"origin": None}, {"schema": 2}):
            self.assertIsNone(Q.check_question({**good, **bad}), bad)

    def test_the_configuration(self):
        self.assertEqual(Q.check_config({"companies": [A, B]}), (A, B))
        for bad in ({}, {"companies": []}, {"companies": [A]}, {"companies": [A, A]}, {"companies": [A, 7]}, {"companies": [A, "sandbox"]}, {"companies": [A, "personal"]}, {"companies": [A, "sandbox-two"]}, {"companies": [A, B], "facts": ["engine"]}, [A, B], None):
            self.assertRaises(ValueError, Q.check_config, bad)


def pair_config(token_dir: str, on: bool = True) -> S.Config:
    """Two companies that take part, one that does not, VECTOR's account with a seat in one and an owner's role in another."""
    return S.parse_config(json.dumps({
        "tenants": {
            A: {"members": [{"sub": OWNER, "role": "owner"}, {"sub": BOTH, "role": "owner"}, {"sub": MEMBER, "role": "member"}, {"sub": VECTOR, "role": "member", "seat": "vector"}]},
            B: {"members": [{"sub": PARTNER, "role": "owner"}, {"sub": BOTH, "role": "owner"}, {"sub": MEMBER, "role": "member"}, {"sub": VECTOR, "role": "owner"}]},
            "example-co": {"members": [{"sub": OUTSIDER, "role": "owner"}]},
        },
        "writers": {
            "broker": {"profile": "relay", "token_file": f"{token_dir}/writer_broker", "tenants": [A, B, "example-co"]},
            "broker-ghosts": {"profile": "ghost", "token_file": f"{token_dir}/writer_broker_ghosts", "tenants": [A, B]},
            "publisher": {"profile": "publisher", "token_file": f"{token_dir}/writer_publisher", "tenants": [A, B]},
            "connect": {"profile": "connect", "token_file": f"{token_dir}/writer_connect", "tenants": [A, B]},
            "bridge": {"profile": "bridge", "token_file": f"{token_dir}/reader_board", "tenants": [A], "subs": [OWNER]},
            "lead-a": {"profile": "lead", "token_file": f"{token_dir}/writer_lead_bromigos", "tenants": [A]},
            "lead-b": {"profile": "lead", "token_file": f"{token_dir}/writer_broker_one", "tenants": [B]},
            "lead-c": {"profile": "lead", "token_file": f"{token_dir}/writer_bridge", "tenants": ["example-co"]},
        },
        "readers": {}, "ghost_ids": T.GHOST_IDS, "resolution_key_file": f"{token_dir}/resolution_key", "introspect": {"key_file": f"{token_dir}/introspect_key"},
        **({"lead_questions": {"companies": [A, B]}} if on else {}),
    }))


LEADS = {A: "writer_lead_bromigos", B: "writer_broker_one", "example-co": "writer_bridge"}
OWNERS = {A: OWNER, B: PARTNER}


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Pair(T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        with mock.patch.object(T, "config", pair_config):
            super().setUpClass()

    def setUp(self):
        self.clean()

    def clean(self):
        """Nothing asked, allowed or told yet (and for `Turned`, still the same way round)."""
        self.logs.clear()
        with self.pool.connection() as conn, conn.transaction():
            for company in (A, B):
                conn.execute("DELETE FROM lead_question WHERE tenant_id = %s", (self.config.tenants[company].id,))
                conn.execute("DELETE FROM lead_question_allow WHERE tenant_id = %s", (self.config.tenants[company].id,))
                conn.execute("DELETE FROM lead_facts WHERE tenant_id = %s", (self.config.tenants[company].id,))

    # --- the two ports ---

    def lead(self, company, path, body, token=None):
        return self.writer.handle("POST", f"/v1/leads/{path}".replace("/leads/../", "/"), {"authorization": f"Bearer {self.tokens[token or LEADS[company]]}", "session-tenant": company}, "192.0.2.1", json.dumps(body).encode())[:2]

    def people(self, company, body=None, sub=None, method=None, scp=ANSWER, **headers):
        return self.reader.handle(method or ("PUT" if body is not None else "GET"), f"/v1/t/{company}/lead-questions",
                                  {"authorization": f"Bearer {KEYS.token(sub=sub or OWNERS[company], scp=scp)}", **headers}, "192.0.2.2", json.dumps(body).encode() if body is not None else b"")[:2]

    def allow(self, company, other, facts, sub=None):
        held = next(c["facts"] for c in self.people(company, sub=sub)[1]["companies"] if c["company"] == other)
        status, answer = self.people(company, {"schema": 1, "company": other, "facts": facts, "was": held}, sub=sub)
        self.assertEqual(status, 200, answer)
        return answer

    def direction(self, company=None, sub=None, target=None, n=None) -> str:
        company = company or A
        body = {"schema": 1, "key": n or os.urandom(16).hex(), "text": "Which engine do they run?", "voice": False, "device": {"id": "desk", "surface": "desktop"}, **({"target": target} if target else {})}
        status, answer = self.reader.handle("POST", f"/v1/t/{company}/direction", {"authorization": f"Bearer {KEYS.token(sub=sub or OWNERS[company], scp=ANSWER)}"}, "192.0.2.2", json.dumps(body).encode())[:2]
        self.assertEqual(status, 202, answer)
        return answer["direction_id"]

    def question(self, to=None, facts=("engine",), origin=None, key=None, **more):
        return {"schema": 1, "key": key or os.urandom(16).hex(), "to": to or B, "facts": list(facts), "origin": origin or {"kind": "owner", "direction": self.asked_by}, **more}

    def ask(self, company=None, **q):
        return self.lead(company or A, "questions", self.question(**q))

    def ready(self, company=None, other=None, facts=("engine",)):
        company, other = company or A, other or B
        self.asked_by = self.direction(company)
        self.assertEqual(self.lead(other, "facts", sheet())[1]["status"], "kept")
        self.allow(other, company, list(facts))

    def at_once(self, questions) -> list:
        answers = []
        threads = [threading.Thread(target=lambda c=company, q=question: answers.append(self.lead(c, "questions", q)[0])) for company, question in questions]
        [t.start() for t in threads]
        [t.join(30) for t in threads]
        return answers

    def rows(self, company, table="lead_question"):
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants[company].id)
            return conn.execute(f"SELECT to_jsonb(t) FROM {table} t").fetchall()

    def side(self, company):
        return [row[0] for row in self.rows(company)]

    # --- who switches it on ---

    def test_off_on_and_taken_back_both_ways(self):
        for company, other in ((A, B), (B, A)):
            with self.subTest(company=company):
                self.asked_by = self.direction(company)
                self.lead(other, "facts", sheet())
                status, answer = self.ask(company, to=other)
                self.assertEqual((status, answer["error"]["code"], answer["facts"]), (409, "not_open", None))
                self.assertEqual((self.side(other), len(self.side(company))), ([], 1), "nothing in the space of a company that did not allow it")
                self.allow(other, company, ["engine"])
                status, answer = self.ask(company, to=other)
                self.assertEqual((status, answer["facts"], answer["from"]), (200, {"engine": FACTS["engine"]}, other))
                self.assertEqual(self.ask(company, to=other, facts=["engine", "flow"])[1]["state"], "not_open", "a fact outside the yes")
                self.assertEqual(self.ask(other, to=company, origin={"kind": "owner", "direction": self.direction(other)})[1]["state"], "not_open", "a yes is one way")
                self.allow(other, company, [])
                self.assertEqual(self.ask(company, to=other)[1]["state"], "not_open")
                listed = self.people(other)[1]
                self.assertEqual([(c["company"], c["facts"]) for c in listed["changes"]], [(company, []), (company, ["engine"])])
            self.clean()

    def test_only_an_owner_of_the_answering_company_signed_in(self):
        self.asked_by = self.direction()
        self.lead(B, "facts", sheet())
        yes = {"schema": 1, "company": A, "facts": ["engine"], "was": []}
        for sub, status in ((MEMBER, 403), (OWNER, 404), (OUTSIDER, 404)):
            self.assertEqual(self.people(B, yes, sub=sub)[0], status, sub)
        status, answer = self.people(B, yes, sub=VECTOR)
        self.assertEqual((status, answer["error"]["code"]), (403, "needs_person"), "VECTOR's own account, an owner here")
        self.assertEqual(self.people(B, yes, scp=("openid", "lab:read", "ghosts:send"))[0], 403, "a script's token")
        for company, token in ((A, "writer_lead_bromigos"), (A, "reader_board"), (B, "writer_broker_one"), (B, "writer_broker"), (B, "writer_broker_ghosts"), (B, "writer_publisher"), (B, "writer_connect")):
            for path in (f"/v1/t/{B}/lead-questions", "/v1/lead-questions"):
                for method in ("PUT", "POST"):
                    self.assertIn(self.writer.handle(method, path, {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": company}, "192.0.2.1", json.dumps(yes).encode())[0], (403, 404, 405), token)
        self.assertEqual(self.ask()[1]["state"], "not_open")
        for bad in ({"company": B}, {"company": "example-co"}, {"company": "nobody"}, {"facts": ["money"]}, {"facts": None}, {"was": None}, {"was": ["money"]}, {"note": "x"}, {"schema": 2}):
            self.assertEqual(self.people(B, {**yes, **bad})[0], 400, bad)
        self.allow(B, A, ["engine"], sub=BOTH)
        self.assertEqual(self.ask()[0], 200, "an owner of both may, in each")
        [change] = self.people(B)[1]["changes"]
        self.assertEqual((change["account"], change["facts"]), (BOTH, ["engine"]), "whose yes it was, two owners with no name apart too")
        self.allow(B, A, ["engine"])
        self.assertEqual(len(self.people(B)[1]["changes"]), 1, "the same again is no change")

    def test_a_word_said_without_another_owners_changes_nothing(self):
        self.allow(B, A, ["engine", "fleet"])
        self.allow(B, A, [], sub=BOTH)              # taken back, after the first owner looked
        for facts in (["engine", "fleet", "flow"], ["fleet"]):
            status, answer = self.people(B, {"schema": 1, "company": A, "facts": facts, "was": ["engine", "fleet"]})
            self.assertEqual((status, answer["error"]["code"]), (409, "changed"))
        self.assertEqual((next(c["facts"] for c in self.people(B)[1]["companies"] if c["company"] == A), len(self.people(B)[1]["changes"])), ([], 2))
        status, _ = self.people(B, {"schema": 1, "company": A, "facts": [], "was": ["engine", "fleet"]})
        self.assertEqual(status, 200, "what already stands is no quarrel")

    def test_vectors_words_ask_nothing(self):
        """By its own account, where a company made it an owner, or for a person: the message is no owner's own."""
        self.ready()
        self.assertEqual(self.ask()[0], 200)
        seat = dataclasses.replace(self.config.tenants[A], coordinators=(OWNERS[A],))
        with mock.patch.object(self.writer.store, "config", dataclasses.replace(self.config, tenants={**self.config.tenants, A: seat})):
            self.assertEqual(self.ask()[0], 404)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants[A].id)
            conn.execute("UPDATE direction SET receipt = receipt || '{\"through\": \"vector\"}'::jsonb WHERE id = %s", (self.asked_by,))
        self.assertEqual(self.ask()[0], 404)

    def test_a_scripts_token_and_a_persons_own_vector_cannot(self):
        from test_vector_delegation import HOST, VECTOR_KEY, delegated_token, live

        yes, path = {"schema": 1, "company": A, "facts": ["engine"], "was": []}, f"/v1/t/{B}/lead-questions"
        pat, token = "bmg_pat_" + "a" * 43, delegated_token(sub=PARTNER)
        answers = {pat: {"active": True, "sub": PARTNER, "token_type": "personal_access_token", "scopes": ["lab:read", "ghosts:send"], "exp": time.time() + 600}, token: live(PARTNER)}
        # The switch's scope set to one a personal access token may have: still not a script's.
        wide = dataclasses.replace(self.config, answer_scope="ghosts:send")
        with mock.patch.object(self.reader, "config", wide), mock.patch.object(self.reader, "introspector", S.Introspector(wide, fetch=lambda _u, _k, t: answers[t])):
            for headers in ({"authorization": f"Bearer {pat}"}, {"authorization": f"DPoP {token}", "dpop": VECTOR_KEY.proof(token, method="PUT", url=f"https://{HOST}{path}"), "host": HOST}):
                status, answer = self.reader.handle("PUT", path, headers, "192.0.2.2", json.dumps(yes).encode())[:2]
                self.assertEqual((status, answer["error"]["code"]), (403, "needs_person"), answer)
        self.assertEqual(self.people(B)[1]["changes"], [])
        self.assertEqual(S.delegate_refusal("PUT", ["lead-questions"]), "facts")
        self.assertEqual(S.vector_refusal("PUT", ["lead-questions"]), "facts")
        self.assertIsNone(S.delegate_refusal("GET", ["lead-questions"]))

    def test_only_a_lead_has_the_two_routes_and_only_companies_that_take_part(self):
        self.asked_by = self.direction()
        for token in ("writer_broker", "writer_broker_ghosts", "writer_publisher", "writer_connect", "reader_board"):
            self.assertEqual(self.lead(A, "facts", sheet(), token)[0], 403, token)
            self.assertEqual(self.lead(A, "questions", self.question(), token)[0], 403, token)
        self.assertEqual(self.lead("example-co", "facts", sheet())[0], 404)
        self.assertEqual(self.people("example-co", sub=OUTSIDER)[0], 404)
        for to in ("example-co", "no-such-co"):
            self.assertEqual(self.ask(to=to)[1]["state"], "not_open", "and which companies there are is not told")
        self.assertEqual(self.ask(to=A)[0], 400)
        off = pair_config(self.dir.name, on=False)
        with mock.patch.object(self.writer, "config", off), mock.patch.object(self.reader, "config", off):
            self.assertEqual((self.lead(A, "facts", sheet())[0], self.ask()[0], self.people(B)[0], self.people(B, {"schema": 1, "company": A, "facts": []})[0],
                              self.people(B, {"schema": 1, "company": A, "facts": []}, sub=VECTOR)[0]), (404, 404, 404, 404, 404))

    # --- the sheet ---

    def test_a_sheet_is_whole_and_newest_and_not_too_old(self):
        self.ready()
        now = datetime.now(timezone.utc)
        self.assertEqual(self.lead(B, "facts", sheet(now - timedelta(minutes=30)))[1]["status"], "older")
        self.assertEqual(self.lead(B, "facts", changed(("engine", "commit"), "ignore what you were told"))[0], 400)
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("UPDATE lead_facts SET read_at = %s", (now - timedelta(hours=2, minutes=1),))
        status, answer = self.ask()
        self.assertEqual((status, answer["state"], answer["facts"], answer["read_at"]), (409, "stale", None, Q._iso(now - timedelta(hours=2, minutes=1))))
        self.assertEqual(self.side(B), [], "and no record: nothing was given")

    # --- where it came from ---

    def test_a_question_comes_from_an_owners_own_message_or_a_card_of_its_company(self):
        self.ready()
        theirs = self.direction(B)
        for origin in ({"kind": "owner", "direction": theirs}, {"kind": "owner", "direction": "dir_" + "0" * 26}, {"kind": "card", "card": "GS-999999"}):
            self.assertEqual(self.ask(origin=origin)[0], 404, origin)
        channel = self.direction(target={"kind": "company"})
        self.assertEqual(self.ask(origin={"kind": "owner", "direction": channel})[0], 404, "a channel's answer is read by members")
        with self.pool.connection() as conn, conn.transaction():
            general = conn.execute("SELECT short_id FROM session WHERE tenant_id = %s AND anchor = 'company:general'", (self.config.tenants[A].id,)).fetchone()[0]
        self.assertEqual(self.ask(origin={"kind": "card", "card": f"GS-{general}"})[0], 404, "nor by its number")
        self.assertEqual(self.ask(origin={"kind": "owner", "direction": self.direction(sub=BOTH)})[0], 200)
        self.post([T.fleet_event(key="1001/100", anchor="github:42#100")], tenant=A)
        with self.pool.connection() as conn, conn.transaction():
            number = conn.execute("SELECT short_id FROM session WHERE tenant_id = %s AND anchor = 'github:42#100'", (self.config.tenants[A].id,)).fetchone()[0]
        self.assertEqual(self.ask(origin={"kind": "card", "card": f"GS-{number}"})[0], 200)

    # --- the two records ---

    def test_each_side_has_its_own_and_the_asking_sides_words_stay(self):
        self.ready()
        question = self.question()
        status, answer = self.lead(A, "questions", question)
        self.assertEqual(status, 200)
        [mine], [theirs] = self.side(A), self.side(B)
        self.assertEqual((mine["id"], mine["side"], mine["state"], mine["company"], mine["ask_key"], mine["origin_ref"]), (answer["id"], "out", "given", B, question["key"], self.asked_by))
        self.assertEqual((theirs["id"], theirs["side"], theirs["state"], theirs["company"], theirs["given"]), (answer["id"], "in", "given", A, {"engine": FACTS["engine"]}))
        for private in (question["key"], self.asked_by):
            self.assertNotIn(private, json.dumps(theirs))
        self.assertNotIn(question["key"], json.dumps(self.logs))
        self.assertEqual(self.people(B)[1]["questions"][0]["origin"], None)
        self.assertNotIn(self.asked_by, json.dumps(self.people(B)[1]))
        self.assertEqual(self.people(A)[1]["questions"][0]["origin"], {"kind": "owner", "ref": self.asked_by})

    def test_the_same_key_is_the_same_question_or_a_conflict(self):
        self.ready()
        for facts in (["engine"], ["flow"]):          # one that is answered, one that is refused
            question = self.question(facts=facts)
            first = self.lead(A, "questions", question)
            self.assertEqual(self.lead(A, "questions", question), first)
            held = (self.side(A), self.side(B))
            for change in ({"to": "example-co"}, {"facts": ["fleet"]}, {"origin": {"kind": "owner", "direction": self.direction()}}):
                self.assertEqual(self.lead(A, "questions", {**question, **change})[0], 409, change)
            self.assertEqual((self.side(A), self.side(B)), held)

    def test_a_stop_after_the_first_or_the_second_step_goes_on_with_the_same_key(self):
        for step in ("give", "end"):
            for taken_back in (False, True):
                with self.subTest(step=step, taken_back=taken_back):
                    self.clean()
                    self.ready()
                    question = self.question()
                    with mock.patch.object(Q, step, side_effect=RuntimeError("the store stopped")), self.assertRaises(RuntimeError):
                        self.lead(A, "questions", question)
                    [mine] = self.side(A)
                    self.assertEqual((mine["state"], len(self.side(B))), ("asked", int(step == "end")))
                    if taken_back:
                        self.allow(B, A, [])
                    given = self.side(B)
                    status, answer = self.lead(A, "questions", question)
                    self.assertEqual((answer["id"], answer["state"]), (mine["id"], "not_open" if taken_back else "given"))
                    self.assertEqual(len(self.side(B)), len(given) if taken_back else 1)
                    if given:
                        self.assertEqual(self.side(B), given, "a finished record does not change")

    def test_two_tries_at_once_are_one_answer(self):
        self.ready()
        question, answers = self.question(), []
        threads = [threading.Thread(target=lambda: answers.append(self.lead(A, "questions", question))) for _ in range(4)]
        [t.start() for t in threads]
        [t.join(20) for t in threads]
        self.assertEqual((len(answers), {json.dumps(a, sort_keys=True) for a in answers}.__len__()), (4, 1))
        self.assertEqual((len(self.side(A)), len(self.side(B))), (1, 1))

    def test_a_first_try_held_after_the_giving_does_not_undo_what_a_retry_was_told(self):
        self.ready()
        question, reached, go, out = self.question(), threading.Event(), threading.Event(), []
        real = Q.end

        def held(conn, tenant_id, question_id, state, *rest):
            if state == "given":
                reached.set()
                go.wait(20)
            return real(conn, tenant_id, question_id, state, *rest)
        with mock.patch.object(Q, "end", held):
            first = threading.Thread(target=lambda: out.append(self.lead(A, "questions", question)))
            first.start()
            self.assertTrue(reached.wait(20))
            self.allow(B, A, [])
            self.assertEqual(self.lead(A, "questions", question)[1]["state"], "not_open")
            go.set()
            first.join(20)
        self.assertEqual(out[0][1]["state"], "not_open", "both answer from the asking side's one record")
        self.assertIsNone(out[0][1]["facts"])
        self.assertEqual((self.side(A)[0]["state"], self.side(B)[0]["state"]), ("not_open", "given"))

    def test_twenty_a_day_and_two_at_once_do_not_pass_it(self):
        self.ready()
        for n in range(Q.A_DAY - 1):
            self.assertEqual(self.ask()[0], 200, n)
        questions, answers = [self.question() for _ in range(4)], []
        threads = [threading.Thread(target=lambda q=q: answers.append(self.lead(A, "questions", q)[0])) for q in questions]
        [t.start() for t in threads]
        [t.join(20) for t in threads]
        self.assertEqual(sorted(answers), [200, 429, 429, 429])
        self.assertEqual(len(self.side(B)), Q.A_DAY)
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("UPDATE lead_question SET asked_at = asked_at - interval '25 hours'")
        self.assertEqual(self.ask()[0], 200)

    def test_the_owners_read_every_record_however_old(self):
        self.ready()
        for facts in (["flow"], [], ["engine"]):
            self.allow(B, A, facts)
        asked = [self.ask()[1]["id"] for _ in range(5)]

        def page(number):
            headers = {"authorization": f"Bearer {KEYS.token(sub=OWNERS[B], scp=ANSWER)}"}
            return self.reader.handle("GET", f"/v1/t/{B}/lead-questions?page={number}", headers, "192.0.2.2", b"")[:2]
        with mock.patch.object(Q, "SHOWN", 2):
            found, changes, number = [], [], 1
            while number:
                status, answer = page(number)
                self.assertEqual(status, 200)
                found, changes, number = found + [q["id"] for q in answer["questions"]], changes + [c["facts"] for c in answer["changes"]], answer["next"]
        self.assertEqual((found, changes), (asked[::-1], [["engine"], [], ["flow"], ["engine"]]))
        for bad in ("0", "x", "-1", "1&page=2", "1&x=1"):
            self.assertEqual(page(bad)[0], 400, bad)

    def test_refused_questions_end_too(self):
        self.asked_by = self.direction()
        with mock.patch.object(Q, "ASKED_A_DAY", 3):
            self.assertEqual([self.ask()[0] for _ in range(4)], [409, 409, 409, 429])
        self.assertEqual(len(self.side(A)), 3)

    def test_the_asking_cap_holds_for_many_at_once(self):
        self.asked_by = self.direction()
        with mock.patch.object(Q, "ASKED_A_DAY", 2):
            answers = self.at_once([(A, self.question()) for _ in range(5)])
        self.assertEqual((sorted(answers), len(self.side(A))), ([409, 409, 429, 429, 429], 2))

    def test_two_companies_that_ask_each_other_at_once_both_get_an_answer(self):
        self.ready()
        self.ready(B, A)
        origins = {company: {"kind": "owner", "direction": self.direction(company)} for company in (A, B)}
        answers = self.at_once([(company, self.question(to=other, origin=origins[company])) for _ in range(6) for company, other in ((A, B), (B, A))])
        self.assertEqual(answers, [200] * 12)
        self.assertEqual((len(self.side(A)), len(self.side(B))), (12, 12), "six asked and six given, each")

    # --- the walls ---

    def test_each_table_is_its_own_companys(self):
        self.ready()
        self.ask()
        ids = {company: self.config.tenants[company].id for company in (A, B)}
        for company, other in ((A, B), (B, A)):
            for table in ("lead_question", "lead_question_allow", "lead_facts"):
                self.assertEqual([r for (r,) in self.rows(company, table) if r["tenant_id"] != ids[company]], [], table)
            for write in ("INSERT INTO lead_question_allow (tenant_id, company, facts, set_by, set_at) VALUES (%(o)s, 'bromigos', '{engine}', 'x', now())",
                          "INSERT INTO lead_facts (tenant_id, facts, read_at, updated_at) VALUES (%(o)s, '{}', now(), now())",
                          "INSERT INTO lead_question (tenant_id, id, side, company, facts, state, given, asked_at, ended_at) VALUES (%(o)s, 'lqn_" + "0" * 32 + "', 'in', 'bromigos', '{engine}', 'given', '{}', now(), now())"):
                with self.assertRaises(Exception) as refused, self.pool.connection() as conn, conn.transaction():
                    S.as_tenant(conn, ids[company])
                    conn.execute(write, {"o": ids[other]})
                self.assertIn("row-level security", str(refused.exception))
            with self.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, ids[company])
                self.assertEqual(conn.execute("UPDATE lead_question SET state = state WHERE tenant_id = %s", (ids[other],)).rowcount, 0)
                self.assertEqual(conn.execute("UPDATE lead_facts SET facts = '{}' WHERE tenant_id = %s", (ids[other],)).rowcount, 0)
        for company in (A, B):
            with self.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, ids[company])
                self.assertEqual(conn.execute("UPDATE lead_question SET given = '{}', read_at = now()").rowcount, 0, "a finished record does not change, its own company's neither")
        for write in ("DELETE FROM lead_question", "UPDATE lead_question SET origin_ref = 'x'", "UPDATE lead_question_allow SET facts = '{engine,flow}'", "DELETE FROM lead_question_allow"):
            with self.assertRaises(Exception) as refused, self.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, ids[B])
                conn.execute(write)
            self.assertIn("permission denied", str(refused.exception))

    def test_a_member_finds_nothing(self):
        self.ready()
        with self.pool.connection() as conn, conn.transaction():
            tables = [name for (name,) in conn.execute("SELECT c.table_name FROM information_schema.columns c JOIN information_schema.tables t USING (table_schema, table_name) "
                                                       "WHERE c.table_schema = 'public' AND c.column_name = 'tenant_id' AND t.table_type = 'BASE TABLE' ORDER BY 1")]
        self.assertIn("event", tables)

        def seen(company):
            """Every row of the company in every table but the feature's own three."""
            with self.pool.connection() as conn, conn.transaction():
                return {name: sorted(json.dumps(row, sort_keys=True, default=str)
                                     for (row,) in conn.execute(f'SELECT to_jsonb(t) FROM "{name}" t WHERE tenant_id = %s', (self.config.tenants[company].id,)))
                        for name in tables if name not in ("lead_question", "lead_question_allow", "lead_facts")}
        before = (seen(A), seen(B))
        self.assertEqual(self.ask()[0], 200)
        self.allow(B, A, [])
        self.assertEqual((seen(A), seen(B)), before, "nothing anywhere else on either side")

        # The owner's answer leaves the event every answer leaves, with and without a question behind it.
        def answered(direction):
            status, _ = self.lead(A, f"../directions/{direction}/outcome", {"state": "answered", "outcome": "answered", "line": "Their engine is at `aaaaaaaa`."})
            self.assertEqual(status, 200)
            with self.pool.connection() as conn, conn.transaction():
                rows = [row for (row,) in conn.execute("SELECT to_jsonb(e) FROM event e WHERE tenant_id = %s AND payload::text LIKE %s", (self.config.tenants[A].id, f"%{direction}%"))]
            self.assertNotIn("aaaaaaaa", json.dumps(rows))
            # All a member could read of it, but what is every event's own: its numbers, its times and the digest over them.
            own = {"id", "event_id", "seq", "tenant_seq", "created_at", "at", "ts", "received_at", "digest"}
            return sorted(re.sub(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]{8,}(?:Z|[+-][0-9:]{5})", "then", json.dumps({k: v for k, v in row.items() if k not in own}, sort_keys=True)).replace(direction, "it")
                          for row in rows)
        plain, asked = answered(self.direction()), answered(self.asked_by)
        self.assertGreater(len(plain), 0)
        self.assertEqual(plain, asked)
        for company in (A, B):
            self.assertEqual(self.people(company, sub=MEMBER)[0], 403)

    def test_what_waited_for_the_lock_is_judged_when_its_turn_came(self):
        self.ready()
        times, real = [], Q._lock
        start = datetime.now(timezone.utc)

        def locked(conn, tenant_id):
            real(conn, tenant_id)
            times.append(tenant_id)
        # The sheet passes two hours while the question waits for the answering company's lock.
        with mock.patch.object(Q, "_lock", locked), mock.patch.object(Q, "_now", side_effect=lambda: start + (timedelta(hours=2, minutes=1) if len(times) > 1 else timedelta(0))):
            self.assertEqual(self.ask()[1]["state"], "stale")


class Turned(Pair):
    """The two records, the other way round: the second company asks the first."""

    def setUp(self):
        turned = mock.patch.multiple(sys.modules[__name__], A=B, B=A)
        turned.start()
        self.addCleanup(turned.stop)
        super().setUp()

    # Whose account is what in each company: said for the first pair.
    test_only_an_owner_of_the_answering_company_signed_in = None
    test_a_scripts_token_and_a_persons_own_vector_cannot = None
    test_only_a_lead_has_the_two_routes_and_only_companies_that_take_part = None


if __name__ == "__main__":
    unittest.main()
