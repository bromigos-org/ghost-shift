"""What a run may read of earlier runs (sessions/runwords.py, migration 121):
the three words, and the rule that an earlier run's lines and a power never
meet, on an attempt or on its ticket, whichever comes first. The tests need a
Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import itertools
import os
import sys
import threading
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import runwords as W  # noqa: E402
from test_sessions import DSN, DatabaseCase  # noqa: E402

NOW = datetime(2026, 12, 22, 18, 0, tzinfo=timezone.utc)
GOOD = {name: True for name in W.FACTS}
NONE = {"may_read": False, "readable": False, "read_lines": False, "power": False}


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Words(DatabaseCase):
    numbers = itertools.count(1000)

    def setUp(self):
        self.tenant = self.config.tenants["bromigos"].id
        self.repo, self.ticket = "app", next(self.numbers)

    def do(self, call, *args, **kwargs):
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, kwargs.pop("tenant", self.tenant))
            return call(conn, self.tenant, *args, **kwargs)

    def begin(self, took_up=(), powers=(), ticket=None, repo=None, session=None, run=None, **facts) -> tuple:
        who = run or (next(self.numbers), 1)
        self.do(W.open_attempt, who, session or f"ses_{who[0]}", repo or self.repo, ticket or self.ticket, {**GOOD, **facts}, list(powers),
                None if took_up is None else list(took_up), NOW)
        return who

    def of(self, who) -> dict:
        return self.do(lambda conn, tenant: W._words(W._attempts(conn, tenant, [who])[who]))

    def closed(self, who) -> tuple:
        return self.do(lambda conn, tenant: conn.execute("SELECT may_read_closed, readable_closed FROM run_words WHERE tenant_id = %s AND run = %s AND attempt = %s",
                                                         (tenant, *who)).fetchone())

    def read(self, who, whose):
        return self.do(W.read, who, whose, NOW)

    def power(self, who):
        return self.do(W.power, who, NOW)

    def deliver(self, writer, reader, session=None):
        return self.do(W.deliver, writer, session, reader, NOW)

    # -- given, never assumed

    def test_a_clean_authors_run_has_both_and_one_missing_fact_is_neither(self):
        self.assertEqual(self.of(self.begin()), {"may_read": True, "readable": True, "read_lines": False, "power": False})
        for name, why in W.NOT_GIVEN.items():
            for value in (False, None, "yes", 1):
                who = self.begin(ticket=next(self.numbers), **{name: value})
                self.assertEqual((self.of(who), self.closed(who)), (NONE, (why, why)), (name, value))

    def test_words_are_given_once(self):
        who = self.begin(private=False)
        self.begin(run=who)
        self.assertEqual(self.of(who), NONE)

    def test_the_second_attempt_of_one_run_is_judged_by_itself(self):
        first = self.begin(open=False)
        second = self.begin(run=(first[0], 2))
        self.assertEqual((self.of(first)["readable"], self.of(second)["readable"]), (False, True))

    def test_what_it_takes_up_gives_it_no_more_than_that_had(self):
        good, shut = self.begin(), self.begin(private=False)
        self.assertTrue(self.of(self.begin(took_up=[good]))["readable"])
        for took_up in ([shut], [good, shut], [(999_999_999, 1)], None):
            who = self.begin(took_up=took_up)
            self.assertEqual((self.of(who), self.closed(who)), (NONE, ("took_up", "took_up")), took_up)

    # -- the rule, in both orders and by every way

    def reader_of_lines(self, how) -> tuple:
        """An attempt on this ticket that has lines in it, by `how`."""
        source = self.begin(ticket=next(self.numbers))
        who = self.begin()
        self.assertTrue(self.read(who, source))
        if how == "read":
            return who
        if how == "took_up":
            return self.begin(took_up=[who])
        if how == "took_up_without_a_row":
            return self.begin(took_up=[(next(self.numbers), 1)])
        other = self.begin(ticket=next(self.numbers))
        self.assertTrue(self.deliver(who, other))
        return other

    WAYS = ("read", "took_up", "took_up_without_a_row", "a_note")

    def test_lines_first_then_no_power(self):
        for how in self.WAYS:
            with self.subTest(how=how):
                self.setUp()
                who = self.reader_of_lines(how)
                self.assertEqual(self.of(who), {"may_read": how in ("read", "took_up"), "readable": False, "read_lines": True, "power": False})
                self.assertFalse(self.power(who))
                self.assertFalse(self.of(who)["power"])

    def test_no_power_for_a_clean_retry_on_that_ticket_either(self):
        self.reader_of_lines("read")
        clean = self.begin(powers=["site"])
        self.assertEqual(self.of(clean), {"may_read": True, "readable": True, "read_lines": False, "power": False}, "made, without the power")
        self.assertFalse(self.power(clean))
        self.assertFalse(self.do(W.ticket_may_have_power, self.repo, self.ticket), "the lead is not offered to open a file")
        self.assertTrue(self.do(W.ticket_may_have_power, self.repo, next(self.numbers)))

    def test_a_power_first_then_no_lines(self):
        source, reader = self.begin(ticket=next(self.numbers)), self.reader_of_lines("a_note")
        for made in ("with the grant", "later"):
            with self.subTest(made=made):
                self.ticket = next(self.numbers)
                who = self.begin(powers=["lab"] if made == "with the grant" else ())
                if made == "later":
                    self.assertTrue(self.power(who))
                self.assertEqual((self.of(who), self.closed(who)), ({**NONE, "power": True}, ("power", "power")))
                self.assertFalse(self.read(who, source))
                self.assertFalse(self.deliver(reader, who), "a note of one that read lines")
                clean = self.begin()
                self.assertFalse(self.read(clean, source), "nor on its ticket")
                self.assertFalse(self.deliver(reader, clean))
                self.assertFalse(self.of(clean)["read_lines"])

    def test_the_database_itself_refuses_a_row_against_the_rule(self):
        import psycopg

        who = self.begin(powers=["file"])
        for change in ("read_lines = true", "may_read = true, may_read_closed = NULL", "readable = true, readable_closed = NULL"):
            with self.assertRaises(psycopg.errors.CheckViolation):
                self.do(lambda conn, tenant: conn.execute(f"UPDATE run_words SET {change} WHERE tenant_id = %s AND run = %s", (tenant, who[0])))
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.do(lambda conn, tenant: conn.execute("UPDATE run_words_ticket SET read_lines = true WHERE tenant_id = %s AND ticket = %s", (tenant, self.ticket)))

    def test_a_power_and_a_read_at_the_same_moment_never_both(self):
        for _ in range(12):
            source, self.ticket = self.begin(ticket=next(self.numbers)), next(self.numbers)
            asker, retry = self.begin(), self.begin()
            for one, two in ((asker, asker), (asker, retry)):
                gate, got = threading.Barrier(2), {}

                def at_once(name, call):
                    gate.wait()
                    got[name] = call()
                both = [threading.Thread(target=at_once, args=("read", lambda: self.read(one, source))),
                        threading.Thread(target=at_once, args=("power", lambda: self.power(two)))]
                for thread in both:
                    thread.start()
                for thread in both:
                    thread.join()
                self.assertFalse(got["read"] and got["power"], got)
                self.assertTrue(got["read"] or got["power"] or two is retry)

    # -- who is shown to whom

    def test_nothing_is_passed_on_at_second_hand(self):
        a, b, c = self.begin(), self.begin(ticket=next(self.numbers)), self.begin(ticket=next(self.numbers))
        self.assertTrue(self.read(b, a))
        self.assertEqual((self.of(b), self.closed(b)), ({"may_read": True, "readable": False, "read_lines": True, "power": False}, (None, "read_lines")))
        self.assertFalse(self.read(c, b), "B holds A's words")
        d = self.begin(ticket=next(self.numbers))
        self.assertTrue(self.read(b, d), "it can go on reading")

    def test_a_linked_tickets_words_close_readable_alone(self):
        who = self.begin()
        self.assertTrue(self.do(W.close, who, "other_ticket", NOW))
        self.assertEqual((self.of(who), self.closed(who)), ({"may_read": True, "readable": False, "read_lines": False, "power": False}, (None, "other_ticket")))

    def test_each_reason_closes_both_and_the_first_one_stays(self):
        source = self.begin(ticket=next(self.numbers))
        for why in W.CLEARED:
            with self.subTest(why=why):
                who = self.begin(ticket=next(self.numbers))
                self.assertTrue(self.do(W.close, who, why, NOW))
                self.assertFalse(self.of(who)["readable"])
                if why not in W.READABLE_ONLY:
                    self.assertFalse(self.of(who)["may_read"])
                    self.assertFalse(self.read(who, source))
                self.assertTrue(self.do(W.close, who, "person" if why != "person" else "gap", NOW))
                self.assertEqual(self.closed(who)[1], why)
        with self.assertRaises(ValueError):
            self.do(W.close, source, "anything", NOW)
        self.assertFalse(self.do(W.close, (999_999_998, 1), "person", NOW))

    def test_only_a_readable_run_of_the_same_repository_and_company_is_read(self):
        who = self.begin()
        self.assertFalse(self.read(who, self.begin(repo="other", ticket=next(self.numbers))))
        self.assertFalse(self.read(who, (999_999_997, 1)))
        self.assertFalse(self.read(who, who))
        self.assertFalse(self.read((999_999_996, 1), self.begin(ticket=next(self.numbers))), "one with no row reads nothing")
        self.assertFalse(self.of(who)["read_lines"])
        other = next(t.id for slug, t in self.config.tenants.items() if slug != "bromigos")
        self.assertEqual(self.do(lambda conn, tenant: conn.execute("SELECT count(*) FROM run_words").fetchone()[0], tenant=other), 0)

    def test_a_note_carries_what_its_writer_may(self):
        good, shut, away = self.begin(), self.begin(private=False), self.begin(repo="other")
        for writer, may_read in ((good, True), (shut, False), (away, False)):
            reader = self.begin(ticket=next(self.numbers))
            self.assertTrue(self.deliver(writer, reader))
            self.assertEqual(self.of(reader), {"may_read": may_read, "readable": False, "read_lines": False, "power": False})
        self.assertTrue(self.deliver(good, good))

    def test_a_note_is_judged_by_the_attempt_that_wrote_it(self):
        first = self.begin()
        self.assertTrue(self.read(first, self.begin(ticket=next(self.numbers))))
        self.begin(run=(first[0], 2))
        holder = self.begin(ticket=next(self.numbers), powers=["site"])
        self.assertFalse(self.deliver(first, holder))

    def test_a_writer_or_a_reader_from_before_the_words(self):
        old = (next(self.numbers), 1)
        holder = self.begin(powers=["site"])
        self.assertTrue(self.deliver(old, holder, session="ses_never_opened"), "no attempt of its session was ever opened, so no lines came to it")
        self.assertTrue(self.of(holder)["power"])
        self.assertFalse(self.deliver(old, holder), "nothing is known of it")
        self.ticket = next(self.numbers)
        reader = self.reader_of_lines("a_note")
        self.assertFalse(self.deliver(reader, old), "it may hold a power nobody wrote down")
        self.assertFalse(self.deliver(old, holder, session=f"ses_{reader[0]}"), "lines were read on its session's ticket")
        self.assertTrue(self.of(holder)["power"])
        self.assertTrue(self.deliver(self.begin(ticket=next(self.numbers)), old))

    def test_a_retry_of_a_run_from_before_can_still_have_its_sign_in(self):
        who = self.begin(took_up=[(next(self.numbers), 1)], powers=["site"])
        self.assertEqual(self.of(who), {**NONE, "power": True})

    def test_it_takes_up_only_its_own_tickets_attempts(self):
        with self.assertRaises(ValueError):
            self.begin(took_up=[self.begin(ticket=next(self.numbers))])


if __name__ == "__main__":
    unittest.main()
