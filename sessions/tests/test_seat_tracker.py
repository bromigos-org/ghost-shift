"""VECTOR's seat labels, links and files tracker items through the company's
broker (docs/sessions.md, "The seat's tracker writes"; seattracker.py): `POST /v1/t/{t}/seat/tracker` for the seat of that company
alone, the item found in the store's tracker entries (never an owners-only
one), held in memory, taken and answered by the broker on the writers' port
as the relay writer, recorded `by: coordinator` without a label, an address or
a word. The shape needs no database; the routes need a Postgres
(SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import secrets
import signal
import sys
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import seatqueue as Q  # noqa: E402
import seattracker as W  # noqa: E402
import test_choices as C  # noqa: E402
import test_feedback as F  # noqa: E402
from test_sessions import DSN, MEMBER  # noqa: E402

KEY = "0123456789abcdef0123456789abcdef"
ISSUE = "https://github.com/example-org/control/issues/2482"

# ticket 4637's exact message, 2026-12-22 07:03 UTC, sent by VECTOR's account in General.
FIRST = ("Three small proof tickets are filed: ticket 4634 (a shell check that says what a ghost's machine can do), ticket 4635 (one picture, one voice line "
         "and one render on the lab's models) and ticket 4636 (the Android debug app built in a shell). The coordinator needs their results tonight for a "
         "list of what ghosts can and cannot do. Please take them first when you next choose from the backlog, once GitHub's allowance is back at 00:22 "
         "Pacific. Each asks for one run; a failed step is a result to write down, not a reason to stop. If one cannot start, say which rule holds it.")


class SaidOrder(unittest.TestCase):
    """docs/sessions.md, "Said in a channel": what a message says of when tickets go."""

    def test_what_is_an_order(self):
        for text, order, refs in ((FIRST, "this-first", ["ticket 4634", "ticket 4635", "ticket 4636"]), ("Take ACME-12 and ACME-14 first.", "this-first", ["ACME-12", "ACME-14"]),
                                  ("Please prioritize ACME-7", "this-first", ["ACME-7"]), ("ACME-7 should go first", "this-first", ["ACME-7"]),
                                  ("ACME-7 (the parser): this first", "this-first", ["ACME-7"]), ("ACME-7 is ready. Can you do it next?", "this-first", ["ACME-7"]),
                                  ("Do ACME-7 before ACME-9.", "this-first", ["ACME-7"]), ("Put ACME-7 on hold.", "not-now", ["ACME-7"]),
                                  ("Leave ACME-1 alone. ACME-2 and ACME-3 are ready. Take both first.", "this-first", ["ACME-2", "ACME-3"]),
                                  ("Take ACME-7 first today, please, because a customer waits.", "this-first", ["ACME-7"]),
                                  ("ACME-7, ACME-8, and ACME-9: not now.", "not-now", ["ACME-7", "ACME-8", "ACME-9"])):
            found = W.said_order(text) or {}
            self.assertEqual((found.get("order"), found.get("refs")), (order, refs), text)
            self.assertEqual(found["rest"], "Leave ACME-1 alone.\nACME-2 and ACME-3 are ready." if text.startswith("Leave") else "", text)

    def test_what_is_not(self):
        for text in ("Do not take ACME-7 first.", "Why is ACME-7 first?", "ACME-7 first?", "If ACME-7 is ready, take it first.", "I'll do ACME-7 first.",
                     "Take ACME-7 first and put ACME-8 on hold.", "Take ACME-7 off hold.", "Take ACME-7 first, not ACME-8.", "Take ACME-7 first, but only today.",
                     "Take ACME-7 first. Put ACME-8 on hold.", "ACME-7 and ACME-8 are open. Do it first.", "Take the parser first.", "Start ACME-7 next week.",
                     "Take ACME-7 first once ACME-8 is done.", "Take ACME-7x first.", "Take acme-7 first.", "Take GS-7 first.", "ACME-7 is done.",
                     "File a ticket for the parser and do it first, like ACME-7.", "ACME-7 matters. Don't do it first.", "", None,
                     "Don't\ntake ACME-7 first.", "Take ACME-7 first once legal approves.", "Take ACME-7 (only if approved) first.", "Take ACME-7 first when ACME-8 is done.",
                     "Take ACME-7 first. Actually, cancel that.", "Take ACME-7 first. No, ACME-8.", "Take ACME-7 first. On second thought, don't.",
                     "ACME-2 and ACME-3 are ready. Take the three first.", "ACME-2 is ready. Take them first.", "ACME-2 and ACME-3, not ACME-4. Take them first.",
                     "Take ACME-7 first. ACME-7 can wait until Friday.",
                     "ACME-7 and ACME-8 are in scope, ACME-9 isn't. Take them first.", "Take ACME-7 first. I take that back.", "Take ACME-7 first. That was too soon.",
                     "Take ACME-7 first when you can confirm payment.", "ACME-7 (only if approved). Take it first.", "Take ACME-7 first. This is urgent: fix ACME-8 today.",
                     "Take ACME-7 first. The plan has changed, put it on hold.", "Take ACME-7 first. The team says to hold off.", "Take ACME-7 first. If one fails, tell me, and drop it.",
                     "ACME-7 and ACME-8 are in scope, excluding ACME-9. Take them first."):
            self.assertIsNone(W.said_order(text), text)

    def test_no_message_keeps_the_store_busy(self):
        """2026-12-22: ", since" twenty times over took the store's processor for good, and any member could send it."""
        def late(*_):
            raise TimeoutError
        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, late))
        for name, made in (("since", lambda n: "Take ACME-7 first" + ", since" * n + " ?x"), ("because", lambda n: "Take ACME-7 first" + " because" * n + " ? x"),
                           ("now", lambda n: "Take ACME-7 first" + " now" * n + " x"), ("when", lambda n: "Take ACME-7 first" + " when you can" * n + " x"),
                           ("dots", lambda n: "Take ACME-7 first because" + "!." * n + "?x"), ("please", lambda n: "please " * n + "x"),
                           ("cards", lambda n: "Take " + ", ".join(f"ACME-{i + 1}" for i in range(n)) + " x"),
                           ("asides", lambda n: "Take " + ", ".join(f"ACME-{i + 1} (a)" for i in range(n)) + " ("), ("open", lambda n: "Take ACME-7 " + "(" * n),
                           ("if one", lambda n: "Take ACME-7 first. " + "if one say " * n + ","), ("orders", lambda n: "Take ACME-7 first. " * n),
                           ("named", lambda n: "ACME-7 is, " * n + ". Take it first."), ("lines", lambda n: "Take ACME-7 first." + " \n" * n + "x")):
            for n in (20, 200, 2000):
                for text in (made(n), made(n)[:W.MAX_ORDER_TEXT]):
                    signal.setitimer(signal.ITIMER_REAL, 1)
                    try:
                        W.said_order(text)
                    except TimeoutError:
                        self.fail(f"{name} {n}: over a second")
                    finally:
                        signal.setitimer(signal.ITIMER_REAL, 0)
        self.assertIsNone(W.said_order("Take ACME-7 first." + " x" * W.MAX_ORDER_TEXT), "a long one is the models' to read")

    def test_what_else_it_may_ask_is_kept_whole(self):
        for rest in ("Also fix the login page's title.\nThe build is slow.", "Pause the wrap-up job on Fridays.", "The login page needs fixing.", "Is the build slow?",
                     "The page should say who wrote a note.", "Nobody reads the mails.", "ACME-8: fix the login bug.", "ACME-8 is broken.", "The build is red, please fix the parser."):
            self.assertEqual(W.said_order("Take ACME-7 first. " + rest)["rest"], rest)
        for before in ("This is urgent: fix the login page.", "The build waits on ACME-8."):
            self.assertEqual((W.said_order(before + " Take ACME-7 first.") or {}).get("rest"), before)
        self.assertEqual({k: W.said_order(FIRST)[k] for k in ("rest", "told")}, {"rest": "", "told": True})
        self.assertFalse(W.said_order("Take ACME-7 first.")["told"])


class Shape(unittest.TestCase):
    def test_what_the_seat_may_ask(self):
        self.assertEqual(W.check_write({"schema": 1, "key": KEY, "op": "label", "ref": "ACME-8", "label": "docs", "reason": " Docs\tonly. "}),
                         {"op": "label", "key": KEY, "ref": "ACME-8", "label": "docs", "reason": "Docs only."})
        self.assertEqual(W.check_write({"schema": 1, "key": KEY, "op": "link", "ref": "ACME-8", "url": ISSUE}),
                         {"op": "link", "key": KEY, "ref": "ACME-8", "url": ISSUE})
        self.assertEqual(W.check_write({"schema": 1, "key": KEY, "op": "file", "title": "Fix  the page", "text": "Why: x.\nDone when: y.",
                                        "project": "ACME", "labels": ["docs"]}),
                         {"op": "file", "key": KEY, "title": "Fix the page", "text": "Why: x.\nDone when: y.", "project": "ACME", "labels": ["docs"]})
        self.assertEqual(W.check_write({"schema": 1, "key": KEY, "op": "priority", "ref": "ACME-8", "priority": "high", "reason": "A stranger can read it."}),
                         {"op": "priority", "key": KEY, "ref": "ACME-8", "priority": "high", "reason": "A stranger can read it."})
        for bad in ({"op": "priority", "ref": "ACME-8", "priority": "high"}, {"op": "priority", "ref": "ACME-8", "priority": "high", "reason": " "},
                    {"op": "priority", "ref": "ACME-8", "priority": "top", "reason": "x"}, {"op": "priority", "ref": "ACME-8", "priority": ["high"], "reason": "x"},
                    {"op": "label", "ref": "ACME-8"}, {"op": "label", "ref": "acme-8", "label": "docs"}, {"op": "label", "ref": "ACME-8", "label": "<b>"},
                    {"op": "link", "ref": "ACME-8", "url": "https://evil.example/x/y/issues/1"},
                    {"op": "link", "ref": "ACME-8", "url": "https://github.com/o/r/commit/abc"},
                    {"op": "link", "ref": "ACME-8", "url": ISSUE, "reason": "two\nlines"},
                    {"op": "file", "title": "", "text": "x"}, {"op": "file", "title": "x", "text": " "},
                    {"op": "file", "title": "x", "text": "y", "labels": ["a"] * 6}, {"op": "file", "title": "x", "text": "y", "project": "acme"},
                    {"op": "file", "title": "x", "text": "y", "ref": "ACME-8"}, {"op": "close", "ref": "ACME-8"}):
            self.assertIsNone(W.check_write({"schema": 1, "key": KEY, **bad}), bad)
        self.assertIsNone(W.check_write({"schema": 1, "key": "short", "op": "label", "ref": "ACME-8", "label": "docs"}))
        self.assertIsNone(W.check_write({"schema": 2, "key": KEY, "op": "label", "ref": "ACME-8", "label": "docs"}))

    def test_labels_that_start_or_hold_work_are_never_the_seats(self):
        for name in ("ghost-ready", "agent-ready", "Bromigos Ready", "queued", "needs-owner", "needs-founder", "for:lead", "agent-filed",
                     "shipping:pin", "kind:decision", "this-first", "not-now", "suggested:high"):
            self.assertTrue(W.reserved_label(name), name)
        for name in ("docs", "repo:agents", "priority-high", "bug"):
            self.assertFalse(W.reserved_label(name), name)

    def test_an_owners_word_on_when_a_ticket_goes(self):
        for order in W.ORDERS:
            self.assertEqual(W.check_order({"schema": 1, "key": KEY, "order": order, "device": {"surface": "desktop"}}), {"key": KEY, "order": order, "reason": ""})
        for bad in ({"order": "first"}, {"order": "this-first", "key": "x"}, {"order": "not-now", "reason": "two\nlines"}, {"order": "low", "ref": "ACME-8"}, {}):
            self.assertIsNone(W.check_order({"schema": 1, "key": KEY, **bad}), bad)

    def test_what_the_broker_may_answer(self):
        self.assertEqual(W.check_result({"status": "ok", "data": {"result": "posted", "label": "ok"}}),
                         {"status": "ok", "data": {"result": "posted", "label": "ok"}})
        self.assertEqual(W.check_result({"status": "refused", "why": "no  such label"}), {"status": "refused", "why": "no such label"})
        for bad in ({"status": "ok"}, {"status": "ok", "data": {"x": [1]}}, {"status": "failed"}, {"status": "done", "data": {}},
                    {"status": "refused", "why": "x" * 201}):
            self.assertIsNone(W.check_result(bad), bad)

    def test_the_queue_gives_writes_their_own_ids(self):
        writes = Q.SeatReads(prefix=W.WRITE_ID_PREFIX)
        self.assertRegex(writes.ask("tnt_a", "label", {}), W.WRITE_ID_RE.pattern)


class SeatRoutes(F.T.DatabaseCase):
    """The seat asks, the company's broker answers (test_accept_filed.py too)."""

    @classmethod
    def setUpClass(cls):
        original = F.T.config
        F.T.config = C.coordinator_config
        try:
            super().setUpClass()
        finally:
            F.T.config = original
        cls.bromigos = cls.config.tenants["bromigos"]

    receipts = C.TT.TrackerTest.receipts
    roadmap = C.TT.TrackerTest.roadmap

    def setUp(self):
        self.store.seat_writes = Q.SeatReads(prefix=W.WRITE_ID_PREFIX)
        self.logs.clear()
        self.receipts(self.roadmap())

    def ask(self, body, sub=C.COORDINATOR, company="bromigos"):
        headers = {"authorization": f"Bearer {F.KEYS.token(sub=sub, scp=F.ANSWER)}"}
        return self.reader.handle("POST", f"/v1/t/{company}/seat/tracker", headers, "192.0.2.4", json.dumps(body).encode())[:2]

    def broker(self, method, path, body=None, company="bromigos"):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": company}
        return self.writer.handle(method, path, headers, "192.0.2.9", json.dumps(body).encode() if body is not None else b"")[:2]

    def answering(self, result, company="bromigos"):
        """The company's broker: asks for writes, answers the first with `result`."""
        self.assertEqual(self.broker("GET", "/v1/seat/writes?wait=0", company=company)[0], 200)
        seen = []

        def run():
            for _ in range(50):
                status, taken = self.broker("GET", "/v1/seat/writes?wait=1", company=company)
                if status == 200 and taken["writes"]:
                    seen.extend(taken["writes"])
                    seen.append(self.broker("POST", f"/v1/seat/writes/{taken['writes'][0]['id']}/result", result, company=company))
                    return
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread, seen

    def lines(self):
        return [f for f in self.logs if f.get("route") == "/v1/t/bromigos/seat/tracker" or f.get("event") == "seat_write"]


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class SeatTrackerRoutes(SeatRoutes):
    def test_labels_an_item_through_its_tracker_and_records_it_by_coordinator(self):
        thread, seen = self.answering({"status": "ok", "data": {"result": "posted", "label": "ok"}})
        status, answer = self.ask({"schema": 1, "key": KEY, "op": "label", "ref": "ACME-8", "label": "docs", "reason": "Only the docs change."})
        thread.join(5)
        self.assertEqual((status, answer["op"], answer["by"], answer["tracker"], answer["project"], answer["ref"], answer["data"]),
                         (200, "label", "coordinator", "plane", "ACME", "ACME-8", {"result": "posted", "label": "ok"}), answer)
        self.assertEqual(seen[0]["op"], "label")
        self.assertEqual({k: seen[0]["args"][k] for k in ("key", "ref", "label", "reason", "tracker", "project")},
                         {"key": KEY, "ref": "ACME-8", "label": "docs", "reason": "Only the docs change.", "tracker": "plane", "project": "ACME"})
        self.assertEqual(seen[0]["args"]["item"], C.TT.ITEM2, "the tracker's own id of the item")
        self.assertEqual(seen[1], (200, {"schema": 1, "status": "kept"}))
        done = [f for f in self.lines() if f.get("event") == "read"]
        self.assertEqual([(f["decision"], f["by"], f["op"], f["ref"], f["tracker"]) for f in done], [("done", "coordinator", "label", "ACME-8", "plane")])
        self.assertEqual({f["decision"] for f in self.lines() if f.get("event") == "seat_write"}, {"taken", "answered"})
        self.assertNotIn("Only the docs", json.dumps(self.logs), "never the words")
        self.assertNotIn('"docs"', json.dumps(self.logs), "never the label")
        self.assertEqual(self.store.seat_writes.reads, {}, "nothing kept once answered")

    def test_links_a_github_issue_and_files_a_ticket(self):
        thread, seen = self.answering({"status": "ok", "data": {"result": "posted", "links": "ok"}})
        status, answer = self.ask({"schema": 1, "key": KEY, "op": "link", "ref": "ACME-8", "url": ISSUE})
        thread.join(5)
        self.assertEqual((status, answer["data"]["links"]), (200, "ok"), answer)
        self.assertEqual(seen[0]["args"]["url"], ISSUE)
        thread, seen = self.answering({"status": "ok", "data": {"result": "created", "ref": "ACME-41", "url": "https://plane.example/x"}})
        status, answer = self.ask({"schema": 1, "key": KEY, "op": "file", "title": "Label from the seat",
                                   "text": "Why: the seat edits by hand.\nDone when: it does not.\nSize: medium."})
        thread.join(5)
        self.assertEqual((status, answer["project"], answer["data"]["ref"]), (200, "ACME", "ACME-41"), "the company's only project")
        self.assertEqual((seen[0]["op"], seen[0]["args"]["tracker"], seen[0]["args"]["project"], seen[0]["args"]["labels"]), ("file", "plane", "ACME", []))
        self.assertNotIn("Label from the seat", json.dumps(self.logs), "never a title")
        status, answer = self.ask({"schema": 1, "key": KEY, "op": "file", "title": "x", "text": "y", "project": "NOPE"})
        self.assertEqual((status, answer["error"]["code"]), (404, "not_found"))
        self.assertIn("ACME", answer["error"]["message"], "says which projects there are")

    def test_sets_a_priority_with_a_reason_and_says_whose_it_is_when_refused(self):
        body = {"schema": 1, "key": KEY, "op": "priority", "ref": "ACME-8", "priority": "high", "reason": "A stranger can read the page."}
        thread, seen = self.answering({"status": "ok", "data": {"result": "posted", "ref": "ACME-8", "priority": "high"}})
        status, answer = self.ask(body)
        thread.join(5)
        self.assertEqual((status, answer["op"], answer["by"], answer["data"]["priority"]), (200, "priority", "coordinator", "high"), answer)
        self.assertEqual({k: seen[0]["args"][k] for k in ("priority", "reason", "ref")}, {k: body[k] for k in ("priority", "reason", "ref")})
        self.assertNotIn("A stranger", json.dumps(self.logs), "never the words")
        thread, _seen = self.answering({"status": "refused", "why": "nick set ACME-8's priority to low: it is theirs to change"})
        status, answer = self.ask(body)
        thread.join(5)
        self.assertEqual((status, answer["error"]["code"]), (422, "refused"))
        self.assertIn("nick set", answer["error"]["message"])

    def test_refused_and_failed_say_why(self):
        thread, _seen = self.answering({"status": "refused", "why": "no label named docs in ACME: labels are found, never made"})
        status, answer = self.ask({"schema": 1, "key": KEY, "op": "label", "ref": "ACME-8", "label": "docs"})
        thread.join(5)
        self.assertEqual((status, answer["error"]["code"]), (422, "refused"))
        self.assertIn("never made", answer["error"]["message"])
        thread, _seen = self.answering({"status": "failed", "why": "plane_503"})
        status, answer = self.ask({"schema": 1, "key": KEY, "op": "link", "ref": "ACME-8", "url": ISSUE})
        thread.join(5)
        self.assertEqual((status, answer["error"]["code"]), (502, "tracker"))

    def test_an_owners_only_item_stays_the_founders(self):
        with self.connect() as conn:
            S.as_tenant(conn, self.bromigos.id)
            sid = conn.execute("SELECT session_id FROM tracker_entry WHERE record->>'ref' = 'ACME-8'").fetchone()[0]
            conn.execute("UPDATE session SET audience = 'owners' WHERE id = %s", (sid,))
        try:
            self.broker("GET", "/v1/seat/writes?wait=0")
            for body in ({"op": "label", "ref": "ACME-8", "label": "docs"}, {"op": "link", "ref": "ACME-8", "url": ISSUE}):
                status, answer = self.ask({"schema": 1, "key": KEY, **body})
                self.assertEqual((status, answer["error"]["message"]), (403, "an owners-only item is the owners' to change"), body)
            self.assertEqual(self.broker("GET", "/v1/seat/writes?wait=0")[1]["writes"], [], "nothing asked of the broker")
        finally:
            with self.connect() as conn:
                S.as_tenant(conn, self.bromigos.id)
                conn.execute("UPDATE session SET audience = 'members' WHERE id = %s", (sid,))

    def test_only_the_seat_never_a_reserved_label_never_an_unknown_item(self):
        self.broker("GET", "/v1/seat/writes?wait=0")
        body = {"schema": 1, "key": KEY, "op": "label", "ref": "ACME-8", "label": "docs"}
        for sub in (MEMBER, F.OWNER):
            status, answer = self.ask(body, sub=sub)
            self.assertEqual((status, answer["error"]["code"]), (403, "forbidden"), sub)
        status, answer = self.ask(dict(body, label="ghost-ready"))
        self.assertEqual((status, answer["error"]["code"]), (403, "forbidden"), "starting work is the tick's")
        self.assertEqual(self.ask(dict(body, ref="ACME-404"))[0], 404)
        self.assertEqual(self.ask(dict(body, label="<b>"))[0], 400)
        self.assertEqual(self.broker("GET", "/v1/seat/writes?wait=0")[1]["writes"], [], "nothing asked of the broker")

    def order(self, order="this-first", sub=F.OWNER, ref="ACME-8", **more):
        headers = {"authorization": f"Bearer {F.KEYS.token(sub=sub, scp=F.ANSWER)}"}
        body = json.dumps({"schema": 1, "key": KEY, "order": order, "device": {"surface": "desktop"}, **more}).encode()
        return self.reader.handle("POST", f"/v1/t/bromigos/tickets/{ref}/order", headers, "192.0.2.4", body)[:2]

    def test_an_owner_puts_a_ticket_first_in_one_action(self):
        """docs/sessions.md, "This first, not now"."""
        thread, seen = self.answering({"status": "ok", "data": {"result": "posted", "ref": "ACME-8", "order": "this-first"}})
        status, answer = self.order(reason="A customer waits.")
        thread.join(5)
        self.assertEqual((status, answer), (200, {"schema": 1, "ref": "ACME-8", "order": "this-first",
                                                  "data": {"result": "posted", "ref": "ACME-8", "order": "this-first"}}))
        self.assertEqual((seen[0]["op"], {k: seen[0]["args"][k] for k in ("key", "ref", "order", "reason", "tracker", "project")}),
                         ("order", {"key": KEY, "ref": "ACME-8", "order": "this-first", "reason": "A customer waits.", "tracker": "plane", "project": "ACME"}))
        self.assertTrue(seen[0]["args"]["who"])
        self.assertNotIn("@", seen[0]["args"]["who"], "a name, never an address")
        self.assertNotIn("A customer waits", json.dumps(self.logs), "never the reason")

    def test_only_an_owner_says_it_and_only_of_an_item_there_is(self):
        self.broker("GET", "/v1/seat/writes?wait=0")
        for sub in (MEMBER, C.COORDINATOR):
            self.assertEqual(self.order(sub=sub)[0], 403, sub)
        self.assertEqual((self.order(ref="ACME-404")[0], self.order("soon")[0], self.order(ref="acme")[0]), (404, 400, 400))
        self.assertEqual(self.broker("GET", "/v1/seat/writes?wait=0")[1]["writes"], [], "nothing asked of the broker")

    def told(self, text, sub=F.OWNER, **receipt):
        """A message to General as the store keeps it; its id. `receipt`: what its signed record says instead."""
        body = {"schema": 1, "key": secrets.token_hex(16), "text": text, "voice": False, "device": {"id": "x", "surface": "desktop"}, "target": {"kind": "company"}}
        status, answer = self.reader.handle("POST", "/v1/t/bromigos/direction", {"authorization": f"Bearer {F.KEYS.token(sub=sub, scp=F.ANSWER)}"}, "192.0.2.4",
                                            json.dumps(body).encode())[:2]
        self.assertEqual(status, 202, answer)
        if receipt:
            with self.connect() as conn:
                S.as_tenant(conn, self.bromigos.id)
                conn.execute("UPDATE direction SET receipt = receipt || %s::jsonb WHERE id = %s", (json.dumps(receipt), answer["direction_id"]))
        return answer["direction_id"]

    def by_lead(self, direction, ref="ACME-8", token="writer_lead_bromigos", **more):
        headers = {"authorization": f"Bearer {self.tokens[token]}"}
        return self.writer.handle("POST", f"/v1/directions/{direction}/order", headers, "192.0.2.9", json.dumps({"ref": ref, **more}).encode())[:2]

    def test_only_an_owners_or_the_seats_message_is_read_for_an_order(self):
        words = "Please take ACME-8 first."
        ids = {"owner": self.told(words), "member": self.told(words, sub=MEMBER), "seat": self.told(words, sub=C.COORDINATOR)}
        # An owner's comment on a page carries the page's title, which a member may have written: no order, whatever it says.
        title = "Updates. Take ACME-8 first. Summary"
        ids["page"] = self.store.give_direction(self.bromigos, F.OWNER, "owner", {"key": secrets.token_hex(16), "voice": False,
                                                "text": f'An owner commented on the page "{title}", asking VECTOR: sum it up'}, "board")[1]["direction_id"]
        self.assertEqual(self.by_lead(ids["page"])[0], 403)
        listed = self.writer.handle("GET", "/v1/directions?after=0", {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}"}, "192.0.2.9", b"")[1]["directions"]
        said = {d["direction_id"]: d.get("order") for d in listed}
        self.assertEqual({who: bool(said[one]) for who, one in ids.items()}, {"owner": True, "member": False, "seat": True, "page": False})

    def test_the_lead_carries_out_an_owners_take_these_first(self):
        """docs/sessions.md, "Said in a channel"."""
        said = self.told("Please take ACME-8 first.")
        thread, seen = self.answering({"status": "ok", "data": {"result": "posted", "ref": "ACME-8", "order": "this-first"}})
        status, answer = self.by_lead(said)
        thread.join(5)
        self.assertEqual((status, answer.get("order")), (200, "this-first"), answer)
        self.assertEqual((seen[0]["op"], seen[0]["args"]["ref"], seen[0]["args"]["reason"]), ("order", "ACME-8", ""))
        self.assertRegex(seen[0]["args"]["key"], r"^[0-9a-f]{32}$")
        page = self.writer.handle("GET", "/v1/directions?after=0&limit=500", {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}"}, "192.0.2.9", b"")[1]
        (item,) = [d for d in page["directions"] if d["direction_id"] == said]
        self.assertEqual(item["order"], {"order": "this-first", "refs": ["ACME-8"], "rest": "", "told": False})

    def test_the_store_says_whose_word_it_is_never_the_lead(self):
        self.broker("GET", "/v1/seat/writes?wait=0")
        words = "Please take ACME-8 and ACME-404 first."
        for direction in (self.told(words, sub=MEMBER), self.told(words, sub=C.COORDINATOR), self.told(words, through="vector"),
                          self.told(words, through="vector", owners_message=True), self.told(words, sub=MEMBER, role="owner")):
            status, answer = self.by_lead(direction)
            self.assertEqual((status, answer["error"]["code"]), (403, "not_an_owner"))
        mine = self.told(words)
        self.assertEqual((self.by_lead(mine, "ACME-9")[0], self.by_lead(mine, "ACME-404")[0], self.by_lead("dir_" + "a" * 26)[0]), (409, 404, 404))
        self.assertEqual([self.by_lead(mine, **bad)[0] for bad in ({"order": "this-first"}, {"ref": "acme"}, {"who": "x"})], [400] * 3, "the lead never says which order")
        self.assertEqual(self.broker("POST", f"/v1/directions/{mine}/order", {"ref": "ACME-8"})[0], 403, "the lead's key alone")
        many = self.told("Take " + ", ".join(f"ACME-{n}" for n in (*range(101, 111), 8)) + " first.")
        self.assertEqual(self.by_lead(many)[0], 409, "ten a message, by the store too")
        with self.connect() as conn:
            S.as_tenant(conn, self.bromigos.id)
            conn.execute("UPDATE direction SET created_at = now() - interval '25 hours' WHERE id = %s", (mine,))
        self.assertEqual(self.by_lead(mine)[0], 409, "yesterday's message orders nothing")
        for words in ("Do not take ACME-8 first.", "ACME-8 is slow.", "Take ACME-9 first. ACME-8 can go after it."):
            self.assertEqual(self.by_lead(self.told(words))[0], 409, words)
        self.assertEqual(self.broker("GET", "/v1/seat/writes?wait=0")[1]["writes"], [], "nothing asked of the broker")

    def test_no_broker_taking_writes_is_said_at_once(self):
        status, answer = self.ask({"schema": 1, "key": KEY, "op": "label", "ref": "ACME-8", "label": "docs"})
        self.assertEqual((status, answer["error"]["code"]), (503, "no_writer"))

    def test_a_bad_answer_or_another_companys_write_is_refused(self):
        self.assertEqual(self.broker("POST", "/v1/seat/writes/stw_" + "0a" * 12 + "/result", {"status": "ok", "data": {}})[0], 404)
        self.assertEqual(self.broker("POST", "/v1/seat/writes/stw_" + "0a" * 12 + "/result", {"status": "maybe"})[0], 400)
        self.assertEqual(self.broker("POST", "/v1/seat/writes/srd_" + "0a" * 12 + "/result", {"status": "ok", "data": {}})[0], 404)


if __name__ == "__main__":
    unittest.main()
