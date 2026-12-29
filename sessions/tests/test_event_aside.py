"""An event the store can't write in time is set aside after three tries, kept, tried again each hour, and nothing waits for it
(docs/sessions.md, "Set aside"). 2026-12-24: one such event held every later tick back for hours.

The slow events here are slow in the database itself: a trigger sleeps past the store's own time limit.

Run: SESSIONS_TEST_DSN=... python3 -m unittest discover -s sessions/tests -p test_event_aside.py -v
"""

import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from test_sessions import DatabaseCase, S, fleet_event

import aside

SLOW = """CREATE FUNCTION test_slow() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- A ledger line under 999/, and a state whose key ends in seven f.
    IF (NEW.source_key LIKE '999/%' OR NEW.source_key LIKE 'state/%fffffff%') AND current_setting('app.fixed', true) IS DISTINCT FROM 'yes' THEN PERFORM pg_sleep(5); END IF;
    RETURN NEW;
END $$"""


ROW = ("INSERT INTO event_aside (tenant_id, source_adapter, source_key, digest, session_id, type, person, occurred_at, event, state, tries, why, first_at, last_at, "
       "expires_at) VALUES (%s, 'feed', %s, 'd', 'ses', 'state.changed', false, now(), '{}', 'aside', 3, 'too_slow', now(), now(), %s)")


class SetAside(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        conn = cls.connect()
        try:
            conn.execute(SLOW)
            conn.execute("CREATE TRIGGER test_slow BEFORE INSERT ON event FOR EACH ROW EXECUTE FUNCTION test_slow()")
        finally:
            conn.close()

    def setUp(self):
        self.tenant = self.config.tenants["bromigos"]
        self.fixed = False
        patient = S.connect_factory(self.conninfo, statement_ms=400)

        def connect():
            conn = patient()
            conn.execute("SELECT set_config('app.fixed', %s, false)", ("yes" if self.fixed else "no",))
            return conn
        self.quick = S.Pool(connect)
        self.addCleanup(self.quick.close)
        swap = mock.patch.object(self.store, "pool", self.quick)
        swap.start()
        self.addCleanup(swap.stop)
        self.sql("DELETE FROM event_aside")

    def repair(self):
        """What made it slow is mended: new connections see it."""
        self.fixed = True
        self.quick.close()
        self.quick = S.Pool(lambda: self._fixed())
        self.addCleanup(self.quick.close)
        self.store.pool = self.quick

    def _fixed(self):
        conn = S.connect_factory(self.conninfo, statement_ms=400)()
        conn.execute("SELECT set_config('app.fixed', 'yes', false)")
        return conn

    def sql(self, text, values=()):
        conn = self.connect()
        try:
            found = conn.execute(text, values)
            return found.fetchall() if found.description else found.rowcount
        finally:
            conn.close()

    def rows(self):
        return self.sql("SELECT source_key, state, tries, event IS NOT NULL FROM event_aside ORDER BY source_key, occurred_at")

    def stored(self, key):
        return self.sql("SELECT count(*) FROM event WHERE source_key = %s", (key,))[0][0]

    def an_hour_on(self):
        self.sql("UPDATE event_aside SET last_at = last_at - interval '61 minutes'")

    @staticmethod
    def event(key, n, **more):
        return fleet_event(key=key, anchor=f"github:42#{n}", **more)

    def key(self, n):
        return f"state/{S.ids.session_id(self.tenant.id, f'github:42#{n}')}/{'f' * 64}"

    def state(self, n, phrase, minute):
        return fleet_event("state.changed", anchor=f"github:42#{n}", payload={"lane": "working", "phrase": phrase},
                           actor={"kind": "system", "id": "tick"}, source={"adapter": "feed", "key": self.key(n)}, occurred_at=f"2026-11-28T10:{minute:02}:00Z")

    def test_the_third_try_sets_it_aside_and_the_ones_behind_it_get_in(self):
        batch = [self.event("111/11", 101), self.event("999/12", 102), self.event("111/13", 103)]
        for tries in (1, 2):
            self.assertEqual(self.post(batch)[0], 503)
            self.assertEqual(self.rows(), [("999/12", "tried", tries, True)])
        self.assertEqual([self.stored(k) for k in ("111/11", "999/12", "111/13")], [1, 0, 1], "the rest is there from the first try")
        status, answer = self.post(batch)
        self.assertEqual((status, [r["status"] for r in answer["receipts"]]), (200, ["duplicate", "refused", "duplicate"]))
        self.assertEqual(answer["receipts"][1]["reason"], "set_aside_too_slow")
        self.assertEqual(self.rows(), [("999/12", "aside", 3, True)])
        # Sent again within the hour, it costs no try.
        began = datetime.now(timezone.utc)
        self.assertEqual(self.post(batch)[1]["receipts"][1]["reason"], "set_aside_too_slow")
        self.assertLess((datetime.now(timezone.utc) - began).total_seconds(), 0.4)
        self.assertEqual(self.rows(), [("999/12", "aside", 3, True)])

    def test_it_is_tried_again_each_hour_and_is_stored_once_it_can_be(self):
        batch = [self.event("999/21", 111, evidence=[{"kind": "url", "ref": "https://github.com/bromigos-org/app/pull/3"}])]
        for _ in range(3):
            self.post(batch)
        self.assertEqual(self.store.try_aside_again(self.tenant), 0, "not within the hour")
        self.assertEqual(self.rows()[0][2], 3)
        self.an_hour_on()
        self.assertEqual(self.store.try_aside_again(self.tenant), 0)
        self.assertEqual(self.rows(), [("999/21", "aside", 4, True)], "still slow: it stays")
        self.an_hour_on()
        self.repair()
        self.assertEqual(self.store.try_aside_again(self.tenant), 1)
        self.assertEqual(self.rows(), [("999/21", "stored", 4, False)], "its words are in the log alone now")
        self.assertEqual(self.stored("999/21"), 1)
        self.assertEqual(self.post(batch)[1]["receipts"][0]["status"], "duplicate", "the very event that was sent")

    def test_two_slow_ones_end_a_batch_and_both_get_through_it(self):
        batch = [self.event("999/31", 121), self.event("999/32", 122), self.event("111/33", 123)]
        for _ in range(3):
            self.assertEqual(self.post(batch)[0], 503)
        self.assertEqual(self.stored("111/33"), 0)
        self.assertEqual([r["status"] for r in self.post(batch)[1]["receipts"]], ["refused", "refused", "appended"])

    def test_a_newer_state_under_the_key_replaces_the_one_that_waits(self):
        for _ in range(3):
            self.post([self.state(131, "Working on it", 1)])
        status, answer = self.post([self.state(131, "Waiting for a review", 2)])
        self.assertEqual((status, answer["receipts"][0]["reason"]), (200, "set_aside_too_slow"), "beside the other at once, no try spent")
        self.assertEqual(self.rows(), [(self.key(131), "replaced", 3, False), (self.key(131), "aside", 3, True)])
        self.assertEqual(self.store.try_aside_again(self.tenant), 0, "nor before the other's hour is over")
        self.an_hour_on()
        self.repair()
        self.assertEqual(self.store.try_aside_again(self.tenant), 1)
        self.assertEqual(self.sql("SELECT payload->>'phrase' FROM event WHERE source_key = %s", (self.key(131),)), [("Waiting for a review",)])

    def test_an_older_state_never_goes_in_after_a_newer_one_of_another_key(self):
        """Each state of a session has a key of its own; they speak of the same session."""
        for _ in range(3):
            self.post([self.state(135, "Working on it", 1)])
        newer = self.state(135, "Done", 2)
        newer["source"]["key"] = newer["source"]["key"][:-64] + "a" * 64
        self.assertEqual(self.post([newer])[1]["receipts"][0]["status"], "appended", "a state waits alone")
        self.assertEqual(self.rows(), [(self.key(135), "replaced", 3, False)])

    def test_what_a_key_speaks_of(self):
        a, b = "a" * 64, "b" * 64
        for one, other, same in ((f"tracker/plane/X/item/1/{a}", f"tracker/plane/X/item/1/{b}", True), (f"tracker/plane/X/item/1/{a}", f"tracker/plane/X/item/2/{a}", False),
                                 (f"schedule/doctor/{a}", "schedule/doctor/removed", True), (f"accounts/claude/1/{a}", f"accounts/claude/2/{a}", False),
                                 ("wakes/tick/1", "wakes/tick/2", False), ("release/1/release/v1", "release/1/release/v2", False),
                                 (f"goals/{'a' * 24}/20261224", f"goals/{'b' * 24}/20261225", True)):
            self.assertEqual(aside.about(one) == aside.about(other), same, (one, other))

    def test_what_comes_behind_it_in_its_session_waits_and_goes_in_after_it(self):
        """A run that ended while its start waits: in the log the start comes first, and nothing else waits for either."""
        start, end = self.event("999/201", 191), self.event("111/202", 191, type_="attempt.finished", payload={"repo": "app", "issue": 7, "run_id": 555})
        merged = fleet_event("pr.merged", "x", "github:42#191", payload={"repo": "app", "pr": 9}, source={"adapter": "gh-pr", "key": "pr/42/9/merged"})
        other = self.event("111/203", 192)
        for _ in range(2):
            self.assertEqual(self.post([start, end, other])[0], 503)
            self.assertEqual((self.stored("111/202"), self.stored("111/203")), (0, 1), "not before the one ahead of it is set aside")
        self.assertEqual([r["status"] for r in self.post([start, end, other])[1]["receipts"]], ["refused", "refused", "duplicate"])
        # A later tick, an hour and more on, does not jump the queue.
        self.an_hour_on()
        self.assertEqual(self.post([merged])[1]["receipts"][0]["reason"], "set_aside_too_slow")
        self.assertEqual([(r[0], r[1]) for r in self.rows()], [("111/202", "aside"), ("999/201", "aside"), ("pr/42/9/merged", "aside")])
        self.assertEqual(self.store.try_aside_again(self.tenant), 0)
        self.assertEqual([r[2] for r in self.rows()], [0, 4, 0], "only the first was tried")
        self.an_hour_on()
        self.repair()
        self.assertEqual(self.store.try_aside_again(self.tenant), 3)
        self.assertEqual(self.sql("SELECT type FROM event WHERE source_key IN ('999/201', '111/202', 'pr/42/9/merged') ORDER BY seq"),
                         [("attempt.started",), ("attempt.finished",), ("pr.merged",)])
        self.assertTrue(self.sql("SELECT closed_at IS NOT NULL FROM session WHERE anchor = 'github:42#191'")[0][0], "the late start opens nothing again")

    def test_what_the_log_has_is_answered_as_ever_while_one_waits(self):
        first = self.event("111/211", 211)
        self.post([first])
        for _ in range(3):
            self.post([self.event("999/212", 211)])
        self.assertEqual(self.post([first])[1]["receipts"][0]["status"], "duplicate")
        other = self.event("111/211", 211, payload={"repo": "app", "issue": 7, "mode": "again", "run_id": 555})
        self.assertEqual(self.post([other])[1]["receipts"][0], {**self.post([other])[1]["receipts"][0], "status": "conflict", "reason": "same_key_other_content"})
        self.assertEqual(len(self.rows()), 1, "a refusal is a refusal, whatever waits")

    def test_the_wait_is_no_way_past_a_refusal(self):
        """Other words under a key that got in meanwhile: refused as ever, said, and nothing waits behind it."""
        for _ in range(3):
            self.post([self.event("999/221", 221)])
        self.post([self.event("111/222", 221)])
        self.repair()
        with mock.patch.object(self.store, "_append_one", wraps=self.store._append_one) as wrapped:
            wrapped.side_effect = lambda tenant, event: {"status": "conflict", "reason": "same_key_other_content"} if event.key == "999/221" else mock.DEFAULT
            self.an_hour_on()
            self.assertEqual(self.store.try_aside_again(self.tenant), 1)
        self.assertEqual(self.rows(), [("111/222", "stored", 0, False), ("999/221", "refused", 3, True)])
        self.assertEqual(self.stored("999/221"), 0)
        said = self.store.read_aside(self.tenant)
        self.assertEqual((said["waiting"], said["refused"], said["items"][0]["why"]), (0, 1, "same_key_other_content"))
        self.assertEqual(self.store.try_aside_again(self.tenant), 0, "it isn't tried again")

    def test_a_person_s_words_are_said_apart(self):
        actor = {"kind": "person", "id": "someone"}
        for _ in range(3):
            self.post([self.event("999/231", 231, actor=actor)])
        self.assertEqual((self.store.read_aside(self.tenant)["waiting"], self.store.read_aside(self.tenant)["persons"]), (1, 1))

    def test_a_state_the_tick_sends_again_and_gets_in_ends_the_wait(self):
        for _ in range(3):
            self.post([self.state(141, "Working on it", 1)])
        self.an_hour_on()
        self.repair()
        self.assertEqual(self.post([self.state(141, "Done", 2)])[1]["receipts"][0]["status"], "appended")
        self.assertEqual(self.rows(), [(self.key(141), "replaced", 3, False)])
        self.assertEqual(self.store.try_aside_again(self.tenant), 0, "an old state never comes after a newer one")

    def test_a_turn_another_writer_holds_is_no_try_of_the_event_s(self):
        holder = self.connect()
        self.addCleanup(holder.close)
        with holder.transaction():
            holder.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (self.tenant.id,))
            self.assertEqual(self.post([self.event("111/51", 151)])[0], 503)
        self.assertEqual(self.rows(), [])

    def test_past_the_most_the_tick_waits_as_before(self):
        with mock.patch.object(aside, "MOST", 0):
            for _ in range(4):
                self.assertEqual(self.post([self.event("999/61", 161)])[0], 503)
        self.assertEqual(self.rows(), [("999/61", "tried", 2, True)])

    def test_what_is_kept_holds_no_credential_and_ends_with_its_days(self):
        token = "ghp_" + "a1B2" * 9
        for _ in range(3):
            self.post([self.state(171, f"The token {token} was in it", 1)])
        kept = self.sql("SELECT event::text FROM event_aside")[0][0]
        self.assertNotIn(token, kept)
        self.assertIn("REDACTED", kept)
        self.an_hour_on()
        self.repair()
        self.assertEqual(self.store.try_aside_again(self.tenant), 1, "cleaned twice is the same event")
        self.sql("DELETE FROM event_aside")
        self.fixed = False
        self.sql(ROW, (self.tenant.id, "old", datetime.now(timezone.utc) - timedelta(minutes=1)))
        self.store.try_aside_again(self.tenant)
        self.assertEqual(self.rows(), [("old", "lapsed", 3, False)])

    def test_what_waits_is_read_without_its_words_and_by_the_broker_alone(self):
        ask = lambda who, tenant="bromigos": self.writer.handle("GET", "/v1/aside", {"authorization": f"Bearer {self.tokens[who]}", "session-tenant": tenant}, "x", b"")  # noqa: E731
        status, answer = ask("writer_broker")[:2]
        self.assertIsNotNone(answer.pop("search_index_missing_since"), "this database has no index of the transcript search yet (test_transcript_search.py)")
        self.assertEqual((status, answer), (200, {"schema": 1, "waiting": 0, "refused": 0, "persons": 0, "since": None, "items": []}))
        for _ in range(3):
            self.post([self.event("999/81", 181)])
        status, answer = ask("writer_broker")[:2]
        self.assertEqual((status, answer["waiting"], len(answer["items"])), (200, 1, 1))
        self.assertEqual({k: v for k, v in answer["items"][0].items() if k != "since"},
                         {"type": "attempt.started", "adapter": "gh-ledger", "why": "too_slow", "count": 1, "tries": 3})
        self.assertNotIn("999/81", json.dumps(answer))
        self.assertEqual(ask("writer_broker_one", "example-co")[0], 403, "a company that is not this writer's")
        for who in ("writer_lead_bromigos", "writer_broker_ghosts", "writer_bridge"):
            self.assertIn(ask(who)[0], (401, 403, 404), who)

    def test_one_company_s_never_shows_in_another_s(self):
        with self.quick.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            conn.execute(ROW, (self.tenant.id, "k", datetime.now(timezone.utc) + timedelta(days=9)))
        other = next(t for slug, t in self.config.tenants.items() if slug != "bromigos")
        self.assertEqual(self.store.read_aside(other)["waiting"], 0)
        self.assertEqual(self.store.read_aside(self.tenant)["waiting"], 1)


if __name__ == "__main__":
    unittest.main()
