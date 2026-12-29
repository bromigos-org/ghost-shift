"""The doors of what a run may read of earlier runs (sessions/runwords.py;
docs/sessions.md, "What a run may read of earlier runs"): the broker's route,
and what clears the words by itself: a person's note, another run's, a person
at the terminal, a transcript with a gap. Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
import runwords as W  # noqa: E402
from test_sessions import DSN  # noqa: E402
from test_slice2b import TENANT  # noqa: E402
from test_transcript_store import line  # noqa: E402
from test_wheel import RUN, WheelCase  # noqa: E402

GOOD = {name: True for name in W.FACTS}
INBOX = "/v1/ghost/inbox?after=0&wait=0"


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Doors(WheelCase):
    def words(self, anchor, body, run=RUN):
        return self.ghost(anchor, "POST", "/v1/ghost/words", {"schema": 1, **body}, run=run)

    def open(self, anchor, run=RUN, powers=(), took_up=(), **facts):
        status, answer = self.words(anchor, {"open": {"repo": "App", "ticket": int(anchor.split("#")[1]), "facts": {**GOOD, **facts}, "powers": list(powers),
                                                      "took_up": list(took_up)}}, run=run)
        self.assertEqual(status, 200, answer)
        return answer

    def row(self, run=RUN):
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, TENANT)
            return conn.execute("SELECT may_read, readable, may_read_closed, readable_closed FROM run_words WHERE tenant_id = %s AND run = %s AND attempt = %s",
                                (TENANT, *W.attempt_of(run))).fetchone()

    def begun(self, n, run, **facts):
        anchor, session = self.work(n)
        answer = self.open(anchor, run=run, **facts)
        self.assertTrue(answer["readable"], answer)
        return anchor, session

    def test_the_broker_opens_clears_and_asks_for_a_power(self):
        anchor, _session = self.work(9101)
        answer = self.open(anchor, run="9101.1")
        self.assertEqual({k: answer[k] for k in ("may_read", "readable", "read_lines", "power")}, {"may_read": True, "readable": True, "read_lines": False, "power": False})
        self.assertEqual(self.open(anchor, run="9101.2", private=False)["why"], "public")
        self.assertEqual(self.words(anchor, {"close": "lab_read"}, run="9101.1"), (200, {"schema": 1, "closed": True, "why": "lab_read"}))
        self.assertEqual(self.row("9101.1"), (False, False, "lab_read", "lab_read"))
        self.assertTrue(self.words(anchor, {"power": True}, run="9101.2")[1]["power"])
        self.assertFalse(self.words(anchor, {"power": True}, run="9109.1")[1]["power"], "an attempt nobody opened")

    def short(self, session):
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, TENANT)
            return f"GS-{conn.execute('SELECT short_id FROM session WHERE tenant_id = %s AND id = %s', (TENANT, session)).fetchone()[0]}"

    def test_the_owners_own_work_and_a_session_it_does_not_know_are_never_shown(self):
        anchor, session = self.work(9108)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, TENANT)
            conn.execute("UPDATE session SET audience = 'owners' WHERE tenant_id = %s AND id = %s", (TENANT, session))
        self.assertEqual(self.open(anchor, run="9108.1")["why"], "owners_only")
        self.assertEqual(self.open("github:42#9107", run="9107.1")["why"], "owners_only")

    def test_only_the_broker_and_only_in_its_shape(self):
        anchor, _session = self.work(9102)
        made = {"repo": "app", "ticket": 9102, "facts": GOOD, "powers": [], "took_up": []}
        for body in ({}, {"open": {**made, "ticket": 0}}, {"open": {**made, "facts": {"admin": True}}}, {"open": {**made, "powers": ["root"]}},
                     {"open": {**made, "took_up": ["x"]}}, {"open": {**made, "run": "1.1"}}, {"open": {**made, "repo": "a/b"}}, {"close": "anything"},
                     {"close": "read_lines"}, {"power": False}, {"open": made, "close": "gap"}, {"read": "9101.1"}):
            self.assertEqual(self.words(anchor, body)[0], 400, body)
        self.assertEqual(self.words(anchor, {"open": made}, run=None)[0], 400, "no run named")
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos", "session-anchor": anchor, "session-run": RUN}
        self.assertEqual(self.writer.handle("POST", "/v1/ghost/words", headers, "x", b"{}")[0], 403)

    def test_a_persons_note_clears_both_before_the_run_has_it(self):
        anchor, session = self.begun(9103, "9103.1")
        self.ghost(anchor, "GET", INBOX, run="9103.1")
        self.assertEqual(self.row("9103.1")[:2], (True, True), "an empty inbox changes nothing")
        self.send(session, text="Ask Sam about the invoice.")
        self.assertEqual(self.row("9103.1")[:2], (True, True), "not while it waits")
        self.assertEqual(len(self.ghost(anchor, "GET", INBOX, run="9103.1")[1]["notes"]), 1)
        self.assertEqual(self.row("9103.1"), (False, False, "person", "person"))

    def note(self, anchor, to, run, key="s1"):
        status, answer = self.ghost(anchor, "POST", "/v1/ghost/send", {"key": f"run/{run}/{key}", "to": to, "kind": "note", "text": "the build is green"}, run=run)
        self.assertEqual(status, 200, answer)

    def test_another_runs_note_clears_what_its_writer_lacked(self):
        for n, facts, left in ((9110, {}, (True, False, None, "other_run")), (9120, {"private": False}, (False, False, "other_run", "other_run"))):
            writer, _ = self.work(n)
            self.open(writer, run=f"{n}.1", **facts)
            reader, session = self.begun(n + 1, f"{n + 1}.1")
            self.note(writer, session, f"{n}.1")
            self.assertEqual(len(self.ghost(reader, "GET", INBOX, run=f"{n + 1}.1")[1]["notes"]), 1)
            self.assertEqual(self.row(f"{n + 1}.1"), left)

    def test_what_a_run_could_not_hand_over_has_an_index(self):
        """Every inbox read asks it: at 50,000 notes it took 3.7 ms without one, 0.1 with it (2026-12-23). The two are held to
        each other; which index is used in a test's empty table says nothing."""
        with self.pool.connection() as conn, conn.transaction():
            made = conn.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'message_refused'").fetchone()[0]
        self.assertTrue(made.endswith("(tenant_id, from_session) WHERE (state = 'refused'::text)"), made)
        self.assertIn("m.tenant_id = %s AND m.from_session = %s AND m.from_run = %s AND m.state = 'refused'", self.store.UNDELIVERED)

    def test_a_note_with_lines_in_it_never_reaches_a_run_with_a_power(self):
        source, _ = self.begun(9130, "9130.1")
        writer, _ = self.begun(9131, "9131.1")
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, TENANT)
            self.assertTrue(W.read(conn, TENANT, (9131, 1), (9130, 1), S.datetime.now(S.timezone.utc)))
        holder, session = self.work(9132)
        self.assertTrue(self.open(holder, run="9132.1", powers=["site"])["power"])
        self.note(writer, session, "9131.1")
        self.send(session, text="From a person.")
        got = self.ghost(holder, "GET", INBOX, run="9132.1")[1]["notes"]
        self.assertEqual([n["from"]["kind"] for n in got], ["person"], "the person's arrives, the run's does not")
        # And it doesn't vanish: refused, with why, in the conversation of each; once. The run that wrote it hears it, no other.
        self.assertNotIn("undelivered", self.ghost(holder, "GET", INBOX, run="9132.1")[1])
        self.assertEqual([n["to_short"] for n in self.ghost(writer, "GET", INBOX, run="9131.1")[1]["undelivered"]], [self.short(session)])
        self.assertNotIn("undelivered", self.ghost(writer, "GET", INBOX, run="9131.2")[1])
        ours = S.ids.session_id(TENANT, writer)
        for one in (ours, session):
            (note,) = [n for n in self.store.messages(self.config.tenants["bromigos"], one, 0, True)["messages"] if n["from"]["kind"] == "ghost"]
            self.assertEqual((note["state"], note["reason"]), ("refused", "holds_earlier_runs_lines"))
            with self.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, TENANT)
                said = conn.execute("SELECT payload->>'reason' FROM event WHERE tenant_id = %s AND session_id = %s AND type = 'message.state' "
                                    "AND payload->>'state' = 'refused'", (TENANT, one)).fetchall()
            self.assertEqual(said, [("holds_earlier_runs_lines",)])

    def test_a_note_arrives_whichever_side_was_opened(self):
        """Neither, before the broker opens any words; then one or the other, while it rolls out; then both."""
        for n, sender, reader, left in ((9140, False, False, None), (9142, True, False, None), (9144, False, True, (False, False, "other_run", "other_run")),
                                        (9146, True, True, (True, False, None, "other_run"))):
            with self.subTest(sender=sender, reader=reader):
                (writer, _), (to, session) = self.work(n), self.work(n + 1)
                for anchor, run, opened in ((writer, f"{n}.1", sender), (to, f"{n + 1}.1", reader)):
                    if opened:
                        self.open(anchor, run=run)
                self.note(writer, session, f"{n}.1")
                notes = self.ghost(to, "GET", INBOX, run=f"{n + 1}.1")[1]["notes"]
                self.assertEqual([note["text"] for note in notes], ["the build is green"])
                self.assertEqual(self.row(f"{n + 1}.1"), left)

    def test_a_person_at_the_terminal_clears_both(self):
        anchor, session = self.work(9104)
        self.open(anchor)
        self.ready(anchor)
        taken = self.take(session)[1]
        self.assertTrue(self.row()[1])
        self.assertEqual(self.run_state(anchor, taken["epoch"], "held")[0], 200)
        self.assertEqual(self.row(), (False, False, "terminal", "terminal"))

    def test_a_transcript_with_a_gap_clears_both(self):
        anchor, _session = self.begun(9105, "9105.1")
        self.assertEqual(self.ghost(anchor, "POST", "/v1/ghost/transcript", {"run": "9105.1", "lines": [line(1)]}, run="9105.1")[0], 200)
        self.assertTrue(self.row("9105.1")[1])
        self.assertEqual(self.ghost(anchor, "POST", "/v1/ghost/transcript", {"run": "9105.1", "lines": [line(3, "trimmed", "2 lines were lost here")]}, run="9105.1")[0], 200)
        self.assertEqual(self.row("9105.1"), (False, False, "gap", "gap"))

    def test_a_run_nobody_opened_works_as_before(self):
        anchor, session = self.work(9106)
        self.send(session, text="Skip the docs.")
        self.assertEqual(len(self.ghost(anchor, "GET", INBOX, run="9106.1")[1]["notes"]), 1)
        self.assertIsNone(self.row("9106.1"))


if __name__ == "__main__":
    unittest.main()
