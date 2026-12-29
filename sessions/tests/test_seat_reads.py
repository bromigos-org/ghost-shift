"""The coordinator's seat reads a company's calls and documents through the
company's broker (docs/sessions.md, "The seat's reads"; seatqueue.py):
`POST /v1/t/{t}/seat/read` for the seat alone, held in memory, taken and
answered by the broker on the writers' port as the relay writer, recorded
`by: coordinator` without a word of it. The shape and the queue need no
database; the routes need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import seatqueue as R  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OUTSIDER, OWNER  # noqa: E402

COORDINATOR = "uid-coordinator-0007"
DOC = "doc-plan-000001"


def seat_config(token_dir: str) -> S.Config:
    """The coordinator's seat a member of bromigos, not of example-co."""
    return S.parse_config(json.dumps({
        "tenants": {
            "bromigos": {"members": [{"sub": OWNER, "role": "owner"}, {"sub": MEMBER, "role": "member"},
                                     {"sub": COORDINATOR, "role": "member", "seat": "coordinator"}]},
            "example-co": {"members": [{"sub": OUTSIDER, "role": "member"}]},
            # NORTHWIND's shape: the coordinator's account a plain member, its seat's extra powers not granted there
            "partner-co": {"members": [{"sub": OUTSIDER, "role": "owner"}, {"sub": MEMBER, "role": "member"},
                                       {"sub": COORDINATOR, "role": "member"}]},
        },
        "writers": {
            "broker": {"profile": "relay", "token_file": f"{token_dir}/writer_broker", "tenants": ["bromigos", "example-co", "partner-co"]},
            "lead-bromigos": {"profile": "lead", "token_file": f"{token_dir}/writer_lead_bromigos", "tenants": ["bromigos"]},
        },
        "readers": {},
        "ghost_ids": T.GHOST_IDS,
        "resolution_key_file": f"{token_dir}/resolution_key",
        "introspect": {"key_file": f"{token_dir}/introspect_key"},
    }))


class Shape(unittest.TestCase):
    def test_what_the_seat_may_ask(self):
        self.assertEqual(R.check_read({"schema": 1, "op": "meetings", "args": {"since": "2026-12-11"}}), ("meetings", {"since": "2026-12-11"}))
        self.assertEqual(R.check_read({"schema": 1, "op": "documents"}), ("documents", {}))
        self.assertEqual(R.check_read({"schema": 1, "op": "document", "args": {"file_id": DOC, "offset": 41}}),
                         ("document", {"file_id": DOC, "offset": 41}))
        self.assertEqual(R.check_read({"schema": 1, "op": "ticket", "args": {"ref": "ACME-7", "offset": 3}}), ("ticket", {"ref": "ACME-7", "offset": 3}))
        for args in ({}, {"ref": "acme-7"}, {"ref": "ACME-0"}, {"ref": "ACME-7", "project": "ACME"}, {"ref": "https://plane.example/ACME-7"}):
            self.assertIsNone(R.check_read({"schema": 1, "op": "ticket", "args": args}), args)
        for bad in ({"schema": 1, "op": "meetings", "args": {}}, {"schema": 1, "op": "mail", "args": {}},
                    {"schema": 1, "op": "meeting", "args": {"record": "../x"}}, {"schema": 1, "op": "document", "args": {"file_id": DOC, "offset": 0}},
                    {"schema": 1, "op": "documents", "args": {"words": "x" * 101}}, {"schema": 1, "op": "documents", "args": {"limit": True}},
                    {"schema": 1, "op": "documents", "args": {"folder": "x"}}, {"schema": 2, "op": "documents"}, {"op": "documents"}, [], None):
            self.assertIsNone(R.check_read(bad), bad)

    def test_what_the_broker_may_answer(self):
        self.assertEqual(R.check_result({"status": "ok", "data": {"files": []}}), {"status": "ok", "data": {"files": []}})
        self.assertEqual(R.check_result({"status": "refused", "why": "file_id:  marked"}), {"status": "refused", "why": "file_id: marked"})
        for bad in ({"status": "ok"}, {"status": "ok", "data": [], "why": "x"}, {"status": "failed"}, {"status": "refused", "why": "x" * 201},
                    {"status": "done", "data": {}}):
            self.assertIsNone(R.check_result(bad), bad)


class Queue(unittest.TestCase):
    def setUp(self):
        self.now = [100.0]
        self.reads = R.SeatReads(clock=lambda: self.now[0])

    def test_asked_taken_answered_and_forgotten(self):
        self.assertFalse(self.reads.reading("tnt_a"), "no broker has asked yet")
        self.assertEqual(self.reads.take("tnt_a", 0), [])
        self.assertTrue(self.reads.reading("tnt_a"))
        read_id = self.reads.ask("tnt_a", "documents", {"words": "plan"})
        self.assertEqual(self.reads.take("tnt_b", 0), [], "another company's broker never sees it")
        self.assertEqual(self.reads.take("tnt_a", 0), [{"id": read_id, "op": "documents", "args": {"words": "plan"}}])
        self.assertEqual(self.reads.take("tnt_a", 0), [], "taken once")
        self.assertFalse(self.reads.answer("tnt_b", read_id, {"status": "ok", "data": {}}), "only its own company's broker answers it")
        self.assertTrue(self.reads.answer("tnt_a", read_id, {"status": "ok", "data": {"files": []}}))
        self.assertEqual(self.reads.wait(read_id, 0), {"status": "ok", "data": {"files": []}})
        self.assertEqual(self.reads.reads, {}, "nothing kept")
        self.assertFalse(self.reads.answer("tnt_a", read_id, {"status": "ok", "data": {}}))

    def test_a_read_not_answered_is_offered_again_then_forgotten(self):
        read_id = self.reads.ask("tnt_a", "meetings", {"since": "2026-12-11"})
        self.assertEqual(len(self.reads.take("tnt_a", 0)), 1)
        self.now[0] += R.TAKE_AGAIN_SECONDS
        self.assertEqual([r["id"] for r in self.reads.take("tnt_a", 0)], [read_id])
        self.assertIsNone(self.reads.wait(read_id, 0))
        self.assertEqual(self.reads.reads, {})

    def test_a_broker_not_heard_from_is_not_reading(self):
        self.reads.take("tnt_a", 0)
        self.now[0] += R.HEARD_SECONDS + 1
        self.assertFalse(self.reads.reading("tnt_a"))

    def test_at_most_a_few_at_once(self):
        for _ in range(R.MAX_OPEN):
            self.assertIsNotNone(self.reads.ask("tnt_a", "documents", {}))
        self.assertIsNone(self.reads.ask("tnt_a", "documents", {}))
        self.assertIsNotNone(self.reads.ask("tnt_b", "documents", {}))
        self.assertEqual(len(self.reads.take("tnt_a", 0)), R.MAX_TAKE)

    def test_a_slow_lab_takes_no_other_reads_place(self):
        for _ in range(R.MAX_OPEN):
            self.assertIsNotNone(self.reads.ask("tnt_a", "lab_apps", {}))
        self.assertIsNone(self.reads.ask("tnt_a", "lab_pods", {"namespace": "x"}))
        self.assertIsNotNone(self.reads.ask("tnt_a", "documents", {}))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class SeatReadRoutes(T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = seat_config
        try:
            super().setUpClass()
        finally:
            T.config = original

    def setUp(self):
        self.store.seat_reads = R.SeatReads()
        self.logs.clear()

    def ask(self, body, sub=COORDINATOR, company="bromigos"):
        status, answer = self.reader.handle("POST", f"/v1/t/{company}/seat/read", {"authorization": f"Bearer {KEYS.token(sub=sub)}"}, "192.0.2.4",
                                            json.dumps(body).encode())[:2]
        return status, answer

    def broker(self, method, path, body=None, company="bromigos"):
        return self.writer.handle(method, path, {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": company}, "192.0.2.9",
                                  json.dumps(body).encode() if body is not None else b"")[:2]

    def answering(self, result, company="bromigos"):
        """The company's broker: asks for reads, answers the first with `result`."""
        self.assertEqual(self.broker("GET", "/v1/seat/reads?wait=0", company=company)[0], 200)
        seen = []

        def run():
            for _ in range(50):
                status, taken = self.broker("GET", "/v1/seat/reads?wait=1", company=company)
                if status == 200 and taken["reads"]:
                    seen.extend(taken["reads"])
                    seen.append(self.broker("POST", f"/v1/seat/reads/{taken['reads'][0]['id']}/result", result, company=company))
                    return
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread, seen

    def lines(self):
        return [f for f in self.logs if f.get("route") == "/v1/t/bromigos/seat/read" or f.get("event") == "seat_read"]

    def test_the_seat_reads_a_document_of_its_company(self):
        result = {"status": "ok", "data": {"file_id": DOC, "name": "Plan", "text": "L0001 | Plan\n", "first_line": 1, "last_line": 1,
                                           "total_lines": 1, "next_offset": None}}
        thread, seen = self.answering(result)
        status, answer = self.ask({"schema": 1, "op": "document", "args": {"file_id": DOC}})
        thread.join(5)
        self.assertEqual((status, answer["op"], answer["by"], answer["data"]), (200, "document", "coordinator", result["data"]))
        self.assertEqual((seen[0]["op"], seen[0]["args"], seen[1]), ("document", {"file_id": DOC}, (200, {"schema": 1, "status": "kept"})))
        self.assertEqual(self.store.seat_reads.reads, {}, "nothing kept once answered")

    def test_the_seat_reads_how_the_lab_is(self):
        data = {"lines": ["it starts", "error: no such ref"], "cut": False, "masked": 0}
        thread, seen = self.answering({"status": "ok", "data": data})
        args = {"namespace": "forgejo-mirror", "pod": "mirror-abc12", "previous": True, "since_minutes": 30}
        status, answer = self.ask({"schema": 1, "op": "lab_log", "args": args})
        thread.join(5)
        self.assertEqual((status, answer["data"], seen[0]["op"], seen[0]["args"]), (200, data, "lab_log", args))
        self.assertNotIn("no such ref", json.dumps(self.logs))
        thread, _ = self.answering({"status": "failed", "why": "lab: lab_slow"})
        status, answer = self.ask({"schema": 1, "op": "lab_apps", "args": {}})
        thread.join(5)
        self.assertEqual((status, answer["error"]["code"]), (502, "lab"))
        for op, bad in (("lab_apps", {"namespace": "x"}), ("lab_pods", {}), ("lab_events", {"namespace": "../x"}), ("lab_log", {"namespace": "x"}), ("lab_log", {**args, "previous": 1}),
                        ("lab_log", {**args, "since_minutes": 61}), ("lab_log", {**args, "pod": "a b"}), ("lab_secret", {})):
            self.assertEqual(self.ask({"schema": 1, "op": op, "args": bad})[0], 400, (op, bad))
        self.assertEqual(self.ask({"schema": 1, "op": "lab_apps", "args": {}}, sub="someone-else")[0] in (403, 404), True)

    def test_the_read_is_recorded_by_coordinator_without_its_words(self):
        thread, _seen = self.answering({"status": "ok", "data": {"text": "L0001 | Ship the brief on Monday.\n"}})
        self.ask({"schema": 1, "op": "documents", "args": {"words": "brief on Monday"}})
        thread.join(5)
        served = [f for f in self.lines() if f.get("event") == "read"]
        self.assertEqual([(f["decision"], f["by"], f["op"], f["sub"], f["tenant"]) for f in served],
                         [("served", "coordinator", "documents", COORDINATOR, "bromigos")])
        self.assertEqual({f["decision"] for f in self.lines() if f.get("event") == "seat_read"}, {"taken", "answered"})
        self.assertNotIn("Monday", json.dumps(self.logs), "never an argument's words or anything answered")

    def ticket(self, ref="ACME-7", audience="members", **record):
        """An item in the company's ticket list, as the tick's pass left it."""
        import test_tracker as K
        raw = K.item(ref=ref, title="Fix the parser", **record)
        answer = self.broker("POST", "/v1/append", {"schema": 1, "events": [raw, K.event("tracker.synced", {"complete": False, "items": 1})]})
        self.assertEqual(answer[0], 200, answer)
        session = answer[1]["receipts"][0]["session_id"]
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants["bromigos"].id)
            conn.execute("UPDATE session SET audience = %s WHERE id = %s", (audience, session))
        return raw["payload"]["item"]

    def test_the_seat_reads_one_tickets_description(self):
        item = self.ticket()
        key = "ghp_" + "a" * 36
        text = f"Why: it crashes.\n\nAsk nick@example.com with {key}.\nDone when: it does not."
        thread, seen = self.answering({"status": "ok", "data": {"text": text, "truncated": False}})
        status, answer = self.ask({"schema": 1, "op": "ticket", "args": {"ref": "ACME-7"}})
        thread.join(5)
        self.assertEqual((status, answer["op"], answer["by"]), (200, "ticket", "coordinator"), answer)
        self.assertEqual((seen[0]["op"], seen[0]["args"]), ("ticket", {"tracker": "plane", "project": "ACME", "item": item, "ref": "ACME-7"}))
        data = answer["data"]
        self.assertEqual(data["text"], "L0001 | Why: it crashes.\nL0002 | \nL0003 | Ask [email taken out] with [REDACTED_GITHUB_TOKEN].\n"
                                       "L0004 | Done when: it does not.\n")
        self.assertEqual((data["ref"], data["title"], data["state"], data["truncated"], data["next_offset"], data["total_lines"]),
                         ("ACME-7", "Fix the parser", "Todo", False, None, 4))
        self.assertEqual((data["list"]["stale"], data["list"]["age_minutes"]), (False, 0))
        self.assertNotIn("item", data, "no raw id")
        self.assertNotIn("crashes", json.dumps(self.logs))
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants["bromigos"].id)
            [(held,)] = conn.execute("SELECT count(*) FROM event WHERE payload::text LIKE '%%crashes%%'").fetchall()
        self.assertEqual((held, self.store.seat_reads.reads), (0, {}), "kept nowhere")

    def test_a_long_description_comes_in_parts_and_a_secret_is_never_cut_in_two(self):
        self.ticket()
        block = "-----BEGIN " + "PRIVATE KEY-----\n" + "\n".join("M" * 64 for _ in range(40)) + "\n-----END " + "PRIVATE KEY-----"
        text = "x" * 18_900 + "\n" + block + "\nlast"
        texts, offset = [], 1
        while offset:
            thread, _seen = self.answering({"status": "ok", "data": {"text": text, "truncated": True}})
            status, answer = self.ask({"schema": 1, "op": "ticket", "args": {"ref": "ACME-7", "offset": offset}})
            thread.join(5)
            self.assertEqual((status, answer["data"]["truncated"]), (200, True), answer)
            texts.append(answer["data"]["text"])
            offset = answer["data"]["next_offset"]
        self.assertNotIn("MMMM", "".join(texts))
        self.assertIn("[REDACTED_PRIVATE_KEY]", "".join(texts))
        thread, _seen = self.answering({"status": "ok", "data": {"text": "one line", "truncated": False}})
        status, answer = self.ask({"schema": 1, "op": "ticket", "args": {"ref": "ACME-7", "offset": 9}})
        thread.join(5)
        self.assertEqual((status, answer["error"]["message"]), (422, "offset: past the last line (1)"))

    def test_an_owners_only_ticket_and_one_not_in_the_list_are_never_asked_for(self):
        self.ticket(audience="owners")
        self.broker("GET", "/v1/seat/reads?wait=0")
        status, answer = self.ask({"schema": 1, "op": "ticket", "args": {"ref": "ACME-7"}})
        self.assertEqual((status, answer["error"]["code"]), (403, "forbidden"))
        status, answer = self.ask({"schema": 1, "op": "ticket", "args": {"ref": "ACME-999"}})
        self.assertEqual((status, answer["error"]["code"]), (404, "not_found"))
        self.assertIn("ACME-999 is not in the company's ticket list", answer["error"]["message"])
        self.assertEqual(self.broker("GET", "/v1/seat/reads?wait=0")[1]["reads"], [], "nothing asked of the broker")

    def test_a_ticket_the_tracker_did_not_give(self):
        self.ticket()
        for result, want in (({"status": "failed", "why": "no_token"}, (502, "tracker")), ({"status": "refused", "why": "ACME-7 is not in the tracker any more"}, (422, "refused")),
                             ({"status": "ok", "data": {"text": None}}, (502, "tracker")), ({"status": "ok", "data": {"text": "x" * (R.MAX_TICKET_CHARS + 1)}}, (502, "tracker"))):
            thread, _seen = self.answering(result)
            status, answer = self.ask({"schema": 1, "op": "ticket", "args": {"ref": "ACME-7"}})
            thread.join(5)
            self.assertEqual((status, answer["error"]["code"]), want, answer)

    def test_a_customer_marked_file_is_refused_with_the_brokers_reason(self):
        why = "file_id: marked as holding customer data; its content stays out of the lab"
        thread, _seen = self.answering({"status": "refused", "why": why})
        status, answer = self.ask({"schema": 1, "op": "document", "args": {"file_id": "doc-cust-000001"}})
        thread.join(5)
        self.assertEqual((status, answer["error"]["code"], answer["error"]["message"]), (422, "refused", why))
        self.assertEqual([f["decision"] for f in self.lines() if f.get("event") == "read"], ["refused"])

    def test_a_company_the_seat_is_not_a_member_of_is_not_found(self):
        self.broker("GET", "/v1/seat/reads?wait=0", company="example-co")
        status, _answer = self.ask({"schema": 1, "op": "documents", "args": {}}, company="example-co")
        self.assertEqual(status, 404)
        self.assertEqual(self.broker("GET", "/v1/seat/reads?wait=0", company="example-co")[1]["reads"], [], "nothing asked of its broker")

    def test_a_company_where_the_seats_account_is_a_plain_member(self):
        thread, _seen = self.answering({"status": "ok", "data": {"files": []}}, company="partner-co")
        status, answer = self.ask({"schema": 1, "op": "documents", "args": {}}, company="partner-co")
        thread.join(5)
        self.assertEqual((status, answer["by"], answer["data"]), (200, "coordinator", {"files": []}))
        self.broker("GET", "/v1/seat/reads?wait=0", company="partner-co")
        for sub in (MEMBER, OUTSIDER):
            status, answer = self.ask({"schema": 1, "op": "documents", "args": {}}, company="partner-co", sub=sub)
            self.assertEqual((status, answer["error"]["code"]), (403, "forbidden"), "another member or an owner, even there")

    def test_only_the_seat(self):
        self.broker("GET", "/v1/seat/reads?wait=0")
        for sub in (MEMBER, OWNER):
            status, answer = self.ask({"schema": 1, "op": "documents", "args": {}}, sub=sub)
            self.assertEqual((status, answer["error"]["code"]), (403, "forbidden"), sub)
        self.assertEqual(self.store.seat_reads.reads, {})

    def test_no_broker_reading_and_no_answer(self):
        status, answer = self.ask({"schema": 1, "op": "meetings", "args": {"since": "2026-12-11"}})
        self.assertEqual((status, answer["error"]["code"]), (503, "no_reader"))
        self.broker("GET", "/v1/seat/reads?wait=0")
        with mock.patch.object(R, "WAIT_SECONDS", 0.2):
            status, answer = self.ask({"schema": 1, "op": "meetings", "args": {"since": "2026-12-11"}})
        self.assertEqual((status, answer["error"]["code"]), (504, "no_answer"))
        self.assertEqual(self.store.seat_reads.reads, {})

    def test_what_is_refused_before_it_is_asked(self):
        self.broker("GET", "/v1/seat/reads?wait=0")
        self.assertEqual(self.ask({"schema": 1, "op": "meeting", "args": {"record": "rec-1", "words": "x"}})[0], 400)
        self.assertEqual(self.reader.handle("GET", "/v1/t/bromigos/seat/read", {"authorization": f"Bearer {KEYS.token(sub=COORDINATOR)}"}, "192.0.2.4",
                                            b"")[0], 405)
        self.assertEqual(self.store.seat_reads.reads, {})

    def test_only_the_relay_writer_takes_and_answers(self):
        status, _ = self.writer.handle("GET", "/v1/seat/reads?wait=0", {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}"}, "192.0.2.9", b"")[:2]
        self.assertEqual(status, 403)
        self.assertEqual(self.broker("POST", "/v1/seat/reads/srd_" + "0a" * 12 + "/result", {"status": "ok", "data": {}})[0], 404, "no such read")
        self.assertEqual(self.broker("POST", "/v1/seat/reads/srd_" + "0a" * 12 + "/result", {"status": "maybe"})[0], 400)
        self.assertEqual(S.WRITER_BODY_LIMITS["/v1/seat/reads/{id}/result"], R.MAX_RESULT_BYTES)
        self.assertEqual(S.writer_route("/v1/seat/reads/srd_" + "0a" * 12 + "/result"), "/v1/seat/reads/{id}/result")


if __name__ == "__main__":
    unittest.main()
