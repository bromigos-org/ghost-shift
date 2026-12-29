"""A ghost's question is answered (docs/sessions.md, "A question is answered";
sessions/asks.py, migration 099): to the ghost on the part that fits, else
the lead's, and the coordinator's after an hour. The database tests need a
Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import asks  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, KEYS, OWNER, fleet_event  # noqa: E402

READ = ("openid", "lab:read")


class Fit(unittest.TestCase):
    def test_a_title_without_its_number_cut_at_a_word(self):
        short = S.channelwork.short_title
        self.assertEqual(short("Generate hub summary"), "Generate hub summary")
        self.assertEqual(short("Add remaining live hub sources, weekday morning refresh, and generated"),
                         "Add remaining live hub sources, weekday morning refresh\u2026")
        self.assertEqual(short("Forward a message or a thread to another channel or a direct chat"),
                         "Forward a message or a thread to another channel\u2026", "never ending on a word that asks for the next")
        self.assertEqual(short("The and of to a an the or with for from in on at by its is as that so but into"), "The\u2026")

    def test_a_file_counts_more_than_the_title_and_the_title_more_than_the_text(self):
        question = "Which commit holds src/hub/sources/live.py and the refresh entry point?"
        self.assertGreater(asks.fit(question, "Live sources", "Files: src/hub/sources/*"), asks.fit(question, "Weekday refresh job", "The refresh."))
        self.assertGreater(asks.fit(question, "Weekday refresh job", ""), asks.fit(question, "Something else", "The refresh."))
        self.assertEqual(asks.fit("Which ticket is it?", "The ticket", "Which ticket"), 0, "words every ticket has say nothing")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class AsksTest(T.DatabaseCase):
    """Ticket 20 is split into 21 (live sources), 22 (the refresh) and 23 (the summary)."""

    def setUp(self):
        super().setUp()
        self.bromigos = self.config.tenants["bromigos"]
        self.n = getattr(type(self), "_n", 100)
        type(self)._n = self.n + 10

    def ticket(self, n, title, ghost=None):
        anchor = f"github:42#{n}"
        session = {"anchor": anchor, "kind": "fleet_task", "title": title, "display": f"bromigos-org/app#{n}",
                   "url": f"https://github.com/bromigos-org/app/issues/{n}"}
        events = [fleet_event(key=f"{n}/1", anchor=anchor, session=session)]
        if ghost:
            events.append(fleet_event(type_="ghost.assigned", key=f"{n}/2", anchor=anchor, session=session,
                                      payload={"repo": "app", "issue": n, "id": ghost, "roster": "public", "assigned_by": "rotation", "identity_version": "a" * 40}))
        status, answer = self.post(events)
        self.assertTrue(status == 200 and all(r["status"] == "appended" for r in answer["receipts"]), answer)
        return ids.session_id(self.bromigos.id, anchor)

    def split(self, *ghosts):
        """The split ticket and its three parts, each with its ghost or None: their sessions, the ticket's first."""
        n = self.n
        whole = self.ticket(n, "Hub page")
        parts = [self.ticket(n + i, title, ghost) for i, (title, ghost) in enumerate(zip(("Live sources", "Weekday refresh job", "Hub summary"), ghosts), 1)]
        edges = [{"anchor": f"github:42#{n + i}", "kind": "part_of", "source": "split", "to": {"kind": "ticket", "ref": f"app#{n}", "anchor": f"github:42#{n}"}}
                 for i in (1, 2, 3)]
        status, answer = self.call("broker", "POST", "/v1/edges", {"schema": 1, "complete": [], "edges": edges})
        self.assertEqual((status, [r["result"] for r in answer["results"]]), (200, ["kept"] * 3), answer)
        return whole, *parts

    def call(self, writer, method, path, body=None):
        token = self.tokens["writer_lead_bromigos" if writer == "lead" else f"writer_{writer}"]
        answer = self.writer.handle(method, path, {"authorization": f"Bearer {token}", "session-tenant": "bromigos"},
                                    "192.0.2.5", b"" if body is None else json.dumps(body).encode())
        return answer[0], answer[1]

    def ask(self, sender, to, text, key="q1", kind="ask"):
        who = {"party": sender, "session_id": sender, "actor": {"kind": "ghost", "id": "builder"}, "kind": "ghost"}
        status, sent = self.store.send_message(self.bromigos, who, f"bromigos-org/app#{to}", {"key": key, "kind": kind, "text": text, "reply_to": None, "refs": [],
                                                                                            "expires_in": None})
        self.assertEqual(status, 200, sent)
        return sent

    def state(self, message_id):
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            return conn.execute("SELECT m.to_session, m.state, a.holder FROM message m LEFT JOIN ghost_ask a ON a.tenant_id = m.tenant_id AND a.message_id = m.id "
                                "WHERE m.tenant_id = %s AND m.id = %s", (self.bromigos.id, message_id)).fetchone()

    def thread(self, n):
        answer = self.reader.handle("GET", "/v1/t/bromigos/directions?line=repo:app", {"authorization": f"Bearer {KEYS.token(sub=OWNER, scp=READ)}"}, "192.0.2.4", b"")
        return [i for i in answer[1]["items"] if (i.get("work") or {}).get("thread") == f"app#{n}" and i["work"]["kind"] == "message"]

    def notes(self, session):
        return self.store.ghost_inbox(self.bromigos, session, 0)["notes"]

    def test_a_question_to_a_split_ticket_goes_to_the_part_that_fits(self):
        whole, live, refresh, summary = self.split("designer", "builder", "builder")
        sent = self.ask(summary, self.n, "Which entry point does the weekday refresh job write its snapshot from?")
        self.assertEqual(self.state(sent["message_id"]), (refresh, "queued", "ghost"))
        self.assertIn("is split into parts", sent["delivery"]["say"])
        self.assertLess(len(sent["delivery"]["say"]), 300, "the broker cuts it there (broker.py `send`)")
        self.assertIn("go on with what it does not block", sent["delivery"]["say"])
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            told = conn.execute("SELECT payload FROM event WHERE tenant_id = %s AND session_id = %s AND type = 'message.sent'", (self.bromigos.id, refresh)).fetchone()[0]
        self.assertEqual((told["from_work"], told["to_work"]), (
            {"title": "Hub summary", "url": f"https://github.com/bromigos-org/app/issues/{self.n + 3}"},
            {"title": "Weekday refresh job", "url": f"https://github.com/bromigos-org/app/issues/{self.n + 2}"}), "what the conversation names them by")
        (post,) = self.thread(self.n + 2)
        self.assertEqual(post["text"], "Max, on Hub summary, asks Max, on Weekday refresh job: Which entry point does the weekday refresh job write its "
                                       "snapshot from? (asked of Hub page, which is split into parts)")
        other = self.ask(summary, self.n, "Where are the live sources defined?", key="q2")
        self.assertEqual(self.state(other["message_id"])[0], live)
        (named,) = self.thread(self.n + 1)
        self.assertEqual(named["to"]["name"], S.ghost_name("designer"), "its ghost, named in the thread")
        self.assertEqual(named["text"], f"@{S.ghost_name('designer')} Where are the live sources defined? (from Hub summary; asked of Hub page, which is "
                                        "split into parts)")
        again = self.ask(summary, self.n, "Where are the live sources defined?", key="q2")
        self.assertEqual((again["status"], again["message_id"]), ("duplicate", other["message_id"]))

    def test_never_to_the_asker_itself_and_never_to_a_part_that_ended(self):
        whole, live, refresh, summary = self.split("designer", None, "builder")
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            conn.execute("UPDATE session SET closed_at = now() WHERE tenant_id = %s AND id = %s", (self.bromigos.id, live))
        sent = self.ask(summary, self.n, "Where is the hub summary's input?")
        self.assertEqual(self.state(sent["message_id"]), (whole, "queued", "lead"))
        ended = self.ask(summary, self.n + 1, "Which commit holds your work?", key="q2")
        self.assertEqual(self.state(ended["message_id"])[2], "lead", "a ghost whose work ended reads nothing")

    def test_no_ghost_on_it_the_lead_reads_it_with_the_context_and_answers_in_the_thread(self):
        whole, live, refresh, summary = self.split(None, None, "builder")
        sent = self.ask(summary, self.n, "Which commit holds part 2's output?")
        self.assertIn("VECTOR has your question", sent["delivery"]["say"])
        self.assertIn("VECTOR answers here", self.thread(self.n)[0]["text"])
        self.assertEqual(self.call("broker", "GET", "/v1/asks")[0], 403, "the lead's alone")
        status, page = self.call("lead", "GET", "/v1/asks")
        self.assertEqual(status, 200, page)
        (mine,) = [a for a in page["asks"] if a["message_id"] == sent["message_id"]]
        self.assertEqual((mine["question"], mine["asker"]["issue"], mine["asked"]["title"]),
                         ("Which commit holds part 2's output?", f"bromigos-org/app#{self.n + 3}", "Hub page"))
        self.assertEqual([(p["title"], p["asker"]) for p in mine["parts"]], [("Live sources", False), ("Weekday refresh job", False), ("Hub summary", True)])
        body = {"schema": 1, "message_id": sent["message_id"], "kind": "answer", "text": "None yet: part 2 has not started, so there is no commit."}
        self.assertEqual(self.call("lead", "POST", "/v1/asks/answer", body), (200, {"schema": 1, "status": "answered"}))
        self.assertEqual(self.state(sent["message_id"])[1], "answered")
        self.assertIn("part 2 has not started", json.dumps(self.notes(summary)))
        said = [i for i in self.thread(self.n) if i["author"]["kind"] == "vector"]
        self.assertIn("part 2 has not started", said[0]["text"])
        self.assertEqual(self.call("lead", "POST", "/v1/asks/answer", body)[0], 409, "answered once")
        self.assertNotIn(sent["message_id"], json.dumps(self.call("lead", "GET", "/v1/asks")[1]))

    def coordinators(self):
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            return [c[0] for c in asks.cards(conn, self.bromigos.id)]

    def late(self, message_id, minutes):
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            conn.execute("UPDATE ghost_ask SET held_since = held_since - %s WHERE tenant_id = %s AND message_id = %s",
                         (timedelta(minutes=minutes), self.bromigos.id, message_id))
        S.Clock(self.store, None)._asks_overdue(self.bromigos, S.datetime.now(S.timezone.utc))

    def done(self, session):
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            conn.execute("UPDATE session SET snapshot = snapshot || '{\"lane\": \"done\"}'::jsonb WHERE tenant_id = %s AND id = %s",
                         (self.bromigos.id, session))

    def test_a_finished_ticket_counts_as_ended_though_its_session_is_open(self):
        # 2026-12-18: two questions from tickets closed on GitHub (lane done, session open) went to the coordinator.
        whole, live, refresh, summary = self.split("designer", "builder", "builder")
        self.done(live)
        sent = self.ask(summary, self.n, "Where are the live sources defined?")
        self.assertEqual(self.state(sent["message_id"])[0], refresh, "never to the ghost of a part that is done")
        asked = self.ask(summary, self.n + 1, "Is the source file final?", key="q2")
        self.assertEqual(self.state(asked["message_id"])[2], "lead", "a ghost whose work is done reads nothing")
        self.done(summary)
        self.late(sent["message_id"], 90)
        self.assertEqual(self.state(sent["message_id"])[2], "ghost", "its asker is done: nobody is asked any more")
        self.assertNotIn(asked["message_id"], json.dumps(self.call("lead", "GET", "/v1/asks")[1]))
        self.assertEqual(self.coordinators(), [])

    def test_unanswered_for_an_hour_it_is_the_coordinators_until_somebody_writes_to_the_asker(self):
        whole, live, refresh, summary = self.split("designer", "builder", "builder")
        sent = self.ask(summary, self.n, "Where are the live sources defined?")
        self.late(sent["message_id"], 50)
        self.assertEqual(self.state(sent["message_id"])[2], "ghost", "not yet")
        self.late(sent["message_id"], 15)
        self.assertEqual(self.state(sent["message_id"])[2], "coordinator")
        self.assertIn("with the coordinator now", json.dumps(self.notes(summary)), "the asker is told who has it, and to go on")
        count = len(self.notes(summary))
        self.late(sent["message_id"], 90)
        self.assertEqual(len(self.notes(summary)), count, "told once")
        page = self.reader.handle("GET", "/v1/command", {"authorization": f"Bearer {KEYS.token(sub=OWNER, scp=READ)}"}, "192.0.2.4", b"")[1]
        (card,) = [c for c in page["others"] if c["kind"] == "ghost_ask" and "live sources defined" in c["plain"]]
        self.assertEqual((card["kind"], card["for"], card["mover"]), ("ghost_ask", "coordinator", "builder"))
        note = {"party": f"person:{OWNER}", "session_id": None, "actor": {"kind": "person", "id": OWNER}, "kind": "person"}
        status, _answer = self.store.send_message(self.bromigos, note, summary, {"key": "c" * 32, "kind": "note", "text": "They are in app#21.", "reply_to": None,
                                                                                "refs": [], "expires_in": None})
        self.assertEqual(status, 200)
        self.assertEqual(self.state(sent["message_id"])[1], "answered")
        self.assertNotIn(sent["message_id"], self.coordinators())

    def test_the_lead_cannot_say_so_it_is_the_coordinators_at_once(self):
        whole, live, refresh, summary = self.split(None, None, "builder")
        sent = self.ask(summary, self.n, "Which repository is the hub in?")
        status, answer = self.call("lead", "POST", "/v1/asks/answer", {"schema": 1, "message_id": sent["message_id"], "kind": "cannot", "text": "Nothing on record says it."})
        self.assertEqual((status, answer["holder"]), (200, "coordinator"))
        self.assertIn(sent["message_id"], self.coordinators())

    def test_a_ghosts_own_answer_ends_it_and_a_note_is_never_held(self):
        whole, live, refresh, summary = self.split("designer", "builder", "builder")
        sent = self.ask(summary, self.n + 1, "Is the source file final?")
        back = {"party": live, "session_id": live, "actor": {"kind": "ghost", "id": "designer"}, "kind": "ghost"}
        status, _ = self.store.send_message(self.bromigos, back, summary, {"key": "a1", "kind": "note", "text": "Yes.", "reply_to": sent["message_id"], "refs": [],
                                                                         "expires_in": None})
        self.assertEqual((status, self.state(sent["message_id"])[1]), (200, "answered"))
        self.late(sent["message_id"], 90)
        self.assertEqual(self.state(sent["message_id"])[2], "ghost", "answered: nobody is asked again")
        self.assertIsNone(self.state(self.ask(summary, self.n + 1, "For you: I renamed it.", key="n1", kind="note")["message_id"])[2])


if __name__ == "__main__":
    unittest.main()
