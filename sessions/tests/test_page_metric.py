"""Pages, the first slice (ticket 2170, re-filed from ticket 310; docs/pages.md):
a page with one aggregate-only metric widget, a `number` over a business's
admin counts read by the broker. It is saved, reopened by its id and by its
name, and shows fresh numbers when the broker reads again. The same widget
over a source whose answers could name people is never read.

The declaration tests run anywhere; the database tests need a Postgres
(SESSIONS_TEST_DSN), as CI's sessions workflow gives them. With
SESSIONS_REQUIRE_DB=1 and no database, this file fails instead of skipping
them, as CI's sessions workflow requires.

    python3 -m unittest discover -s sessions/tests -p test_page_metric.py -v
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import pages as P  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, OWNER, REQUIRE_DB, fleet_event  # noqa: E402

SEND = ("openid", "lab:read", "ghosts:send")
READ = ("openid", "lab:read")

SOURCE = {"name": "admin.comment_counts", "params": {"days": 7}}

# The broker's registry, as `pagereads.registry` sends it (broker/pagereads.py;
# broker/tests/test_pages.py `test_a_query_marked_for_pages`): names and keys,
# never a value. The counts are aggregates for members; the people source is
# marked `people`, so no page may read it.
REGISTRY = [{"name": "admin.comment_counts", "about": "Comments in the window", "params": {"days": [7, 30]},
             "keys": ["comments", "previous", "days"], "every": 300, "audience": "members", "min_group": 0},
            {"name": "admin.commenters", "about": "Who commented", "params": {}, "keys": ["rows", "comments"], "every": 300,
             "people": True, "audience": "members", "min_group": 0}]


def metric(source=SOURCE) -> dict:
    return {"id": "comments", "kind": "number", "title": "Comments this week", "hint": "Comments in the last 7 days, all customers together",
            "source": source, "every": 300, "map": {"value": "comments", "previous": "previous"}, "options": {"format": "count"}}


def page(n: int, name="comments-week", widget=None, **more) -> dict:
    body = {"schema": 1, "key": f"{n:032x}", "name": name, "title": "Comments this week", "audience": "members",
            "widgets": [widget or metric()], "why": "The first metric page"}
    body.update(more)
    return body


def same(text: str) -> str:
    return text


def age_bounds(read_at: datetime, before: datetime, after: datetime) -> tuple:
    """The ages a correct reading taken at `read_at` may report, when the store read its clock between `before` and
    `after` (the test's clock just before and just after it asked): the store's stamps are whole seconds and it
    truncates the age, so the bounds are the truncated ages at either end. A slow runner widens them; it never makes
    a correct age fall outside."""
    stamp = read_at.replace(microsecond=0)  # the broker sends whole seconds (MetricPageTest.read)
    return int((before.replace(microsecond=0) - stamp).total_seconds()), int((after - stamp).total_seconds())


def assert_age(case: unittest.TestCase, age, read_at: datetime, before: datetime, after: datetime) -> None:
    low, high = age_bounds(read_at, before, after)
    case.assertIsNotNone(age)
    case.assertTrue(low <= age <= high, f"age {age}s is not the reading's age, {low}s to {high}s")


class AgeBoundsTest(unittest.TestCase):
    """The refresh test's age check tells a wrong age from a slow runner, with no fixed deadline."""

    READ_AT = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)

    def test_a_quick_runner_allows_only_the_true_age(self):
        before, after = self.READ_AT + timedelta(seconds=3, microseconds=400_000), self.READ_AT + timedelta(seconds=3, microseconds=900_000)
        self.assertEqual(age_bounds(self.READ_AT, before, after), (3, 3))
        assert_age(self, 3, self.READ_AT, before, after)
        for wrong in (0, 2, 4, 60):
            with self.assertRaises(AssertionError, msg=wrong):
                assert_age(self, wrong, self.READ_AT, before, after)

    def test_a_read_time_with_a_fraction_of_a_second_is_aged_from_its_whole_second_stamp(self):
        # Read at 12:00:00.800, stamped 12:00:00 by the broker; the store, asked at 12:00:07.1-.2, says 7 seconds.
        read_at = self.READ_AT + timedelta(microseconds=800_000)
        before, after = self.READ_AT + timedelta(seconds=7, microseconds=100_000), self.READ_AT + timedelta(seconds=7, microseconds=200_000)
        self.assertEqual(age_bounds(read_at, before, after), (7, 7))
        assert_age(self, 7, read_at, before, after)
        with self.assertRaises(AssertionError):
            assert_age(self, 6, read_at, before, after)

    def test_a_stalled_runner_does_not_fail_a_correct_age(self):
        # The runner stalled 40 seconds between asking and hearing back: any age the store could have read is correct.
        before, after = self.READ_AT + timedelta(seconds=3), self.READ_AT + timedelta(seconds=43)
        for correct in (3, 20, 43):
            assert_age(self, correct, self.READ_AT, before, after)
        for wrong in (2, 44, 300, None):
            with self.assertRaises(AssertionError, msg=wrong):
                assert_age(self, wrong, self.READ_AT, before, after)


class MetricDeclarationTest(unittest.TestCase):
    """The schema for the slice: one `number` widget over an admin aggregate."""

    def test_a_metric_page_is_one_number_over_an_aggregate(self):
        save = P.check_save(page(1), same)
        [widget] = save["declaration"]["widgets"]
        self.assertEqual((widget["kind"], widget["source"]["name"], widget["source"]["params"], widget["every"]),
                         ("number", "admin.comment_counts", {"days": 7}, 300))
        self.assertEqual(widget["map"], {"value": "comments", "previous": "previous"})
        self.assertEqual(save["audience"], "members")
        # An aggregate answer becomes the figure and its change.
        self.assertEqual(P.apply_map(widget, {"comments": 41, "previous": 35, "days": 7}), {"value": 41, "previous": 35, "delta": 6})
        # A metric needs a source, and its map only the fields a number has.
        for bad, reason in (({**metric(), "source": None}, "widget_comments_needs_a_source"),
                            ({**metric(), "map": {"value": "comments", "rows": "x"}}, None)):
            with self.assertRaises(P.Invalid, msg=bad) as caught:
                P.check_save(page(2, widget=bad), same)
            if reason:
                self.assertEqual(caught.exception.reason, reason)


@unittest.skipUnless(REQUIRE_DB and not DSN, "only when a database is required")
class MetricPageNeedsADatabaseTest(unittest.TestCase):
    """The save, reopen and refresh test must run where a database is required, never be skipped."""

    def test_the_database_tests_ran(self):
        self.fail("SESSIONS_REQUIRE_DB=1 but SESSIONS_TEST_DSN is not set: the metric page's database tests did not run")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class MetricPageTest(T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        status, answer = cls.post(cls, [fleet_event(key="9101/1", anchor="github:42#9101")])
        assert status == 200, answer

    def send(self, method, path, body=None, scp=SEND):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=OWNER, scp=scp)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def broker(self, path, body):
        """The broker's writers' port, as broker/pagereads.py calls it."""
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        answer = self.writer.handle("POST", path, headers, "192.0.2.5", json.dumps(body).encode())
        return answer[0], answer[1]

    def read(self, data, as_of, source=SOURCE):
        return self.broker("/v1/pages/readings", {"schema": 1, "registry": REGISTRY, "readings": [
            {"source": source["name"], "params": source["params"], "state": "ok", "data": data, "as_of": as_of.strftime("%Y-%m-%dT%H:%M:%SZ"), "ms": 120}]})

    def live(self, pid):
        status, shown = self.send("GET", f"/v1/t/bromigos/pages/{pid}/live", scp=READ)
        self.assertEqual(status, 200, shown)
        [widget] = shown["widgets"]
        return widget["reading"]

    def wanted(self):
        status, due = self.broker("/v1/pages/wanted", {})
        self.assertEqual(status, 200, due)
        return [(d["source"], d["params"]) for d in due["due"]]

    def test_saved_reopened_and_refreshed_with_fresh_numbers(self):
        # Saved.
        status, made = self.send("POST", "/v1/t/bromigos/pages", page(10))
        self.assertEqual((status, made["status"], made["version"]), (200, "saved", 1), made)
        pid = made["page_id"]

        # Reopened by its id: the declaration as it was saved.
        status, opened = self.send("GET", f"/v1/t/bromigos/pages/{pid}", scp=READ)
        self.assertEqual(status, 200, opened)
        self.assertEqual(opened["page"]["title"], "Comments this week")
        status, first = self.send("GET", f"/v1/t/bromigos/pages/{pid}/versions/1", scp=READ)
        self.assertEqual(status, 200, first)
        [widget] = first["declaration"]["widgets"]
        self.assertEqual((widget["kind"], widget["source"]["name"], widget["map"]), ("number", "admin.comment_counts",
                                                                                     {"value": "comments", "previous": "previous"}))
        # Saved again by its name: the same page, its next version.
        status, again = self.send("POST", "/v1/t/bromigos/pages", page(11, title="Comments, last 7 days"))
        self.assertEqual((status, again["page_id"], again["version"]), (200, pid, 2), again)

        # Reopened by its name: the company's list names one page so, the same page, and its declaration is intact.
        status, listed = self.send("GET", "/v1/t/bromigos/pages", scp=READ)
        self.assertEqual(status, 200, listed)
        [named] = [p for p in listed["pages"] if p["name"] == "comments-week"]
        self.assertEqual((named["page_id"], named["version"]), (pid, 2), named)
        status, reopened = self.send("GET", f"/v1/t/bromigos/pages/{named['page_id']}", scp=READ)
        self.assertEqual(status, 200, reopened)
        self.assertEqual((reopened["page"]["page_id"], reopened["version"], reopened["page"]["name"],
                          reopened["declaration"]["title"]), (pid, 2, "comments-week", "Comments, last 7 days"), reopened)
        [widget] = reopened["declaration"]["widgets"]
        self.assertEqual(widget, first["declaration"]["widgets"][0])

        # Before the broker lists the source, nothing is read; once it does, the page wants it.
        self.assertIn(self.live(pid)["state"], ("not_listed", "waiting"))
        self.assertEqual(self.broker("/v1/pages/readings", {"schema": 1, "registry": REGISTRY, "readings": []})[0], 200)
        self.assertIn((SOURCE["name"], SOURCE["params"]), self.wanted())
        self.assertEqual(self.live(pid)["state"], "waiting")

        # The first reading, a few seconds ago (the broker's stamps are whole seconds).
        now = datetime.now(timezone.utc).replace(microsecond=0)
        status, taken = self.read({"comments": 41, "previous": 35, "days": 7}, now - timedelta(seconds=3))
        self.assertEqual((status, taken["results"][0]["result"]), (200, "changed"), taken)
        reading = self.live(pid)
        self.assertEqual((reading["state"], reading["data"]), ("ok", {"value": 41, "previous": 35, "delta": 6}))
        first_as_of = reading["as_of"]
        # Read once for the company: not due again within its interval.
        self.assertNotIn((SOURCE["name"], SOURCE["params"]), self.wanted())

        # Refreshed: the broker's next reading has new numbers, and the page shows them.
        # Its stamp is newer than the first and never in the future.
        status, taken = self.read({"comments": 44, "previous": 41, "days": 7}, now)
        self.assertEqual((status, taken["results"][0]["result"]), (200, "changed"), taken)
        before = datetime.now(timezone.utc)
        reading = self.live(pid)
        after = datetime.now(timezone.utc)
        self.assertEqual((reading["state"], reading["data"]), ("ok", {"value": 44, "previous": 41, "delta": 3}))
        self.assertNotEqual(reading["as_of"], first_as_of)
        self.assertFalse(reading["stale"])
        # Its age is the time since `now` by the store's clock, however long the runner took to ask: measured from the
        # broker's stamp, and within the window the test's own clock allows (exactly the true age on a quick runner).
        self.assertEqual(reading["as_of"], now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertGreaterEqual(reading["age_s"], 0)
        assert_age(self, reading["age_s"], now, before, after)

    def test_a_stalled_runner_does_not_fail_a_correctly_aged_reading(self):
        # Its own window (30 days), so its reading is not the refresh test's.
        month = {"name": SOURCE["name"], "params": {"days": 30}}
        status, made = self.send("POST", "/v1/t/bromigos/pages", page(12, name="comments-stalled", widget=metric(month)))
        self.assertEqual(status, 200, made)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        status, taken = self.read({"comments": 41, "previous": 35, "days": 30}, now - timedelta(seconds=3), month)
        self.assertEqual((status, taken["results"][0]["result"]), (200, "changed"), taken)

        # A controlled stall: the runner is 30 seconds late to ask, so the store's clock (and the test's) has moved on.
        stall = timedelta(seconds=30)

        class Stalled(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + stall

        before = Stalled.now(timezone.utc)
        with mock.patch.object(S, "datetime", Stalled):
            reading = self.live(made["page_id"])
        after = Stalled.now(timezone.utc)
        self.assertEqual(reading["state"], "ok", reading)
        # The age is measured from the broker's own stamp, as the store reports it, and lies within the clock's window.
        self.assertEqual(reading["as_of"], (now - timedelta(seconds=3)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        assert_age(self, reading["age_s"], now - timedelta(seconds=3), before, after)
        # The same age checked against a wrong read time fails: a wrong age is still caught. The wrong time is off by
        # more than the window is wide, so a runner that stalls inside the window cannot make it fit.
        with self.assertRaises(AssertionError):
            assert_age(self, reading["age_s"], now - timedelta(seconds=13) - (after - before), before, after)

    def test_a_source_that_could_name_people_is_never_read(self):
        people = {"name": "admin.commenters", "params": {}}
        widget = {**metric(people), "map": {"value": "comments"}}
        status, made = self.send("POST", "/v1/t/bromigos/pages", page(20, name="commenters", widget=widget))
        self.assertEqual(status, 200, made)
        self.assertEqual(self.broker("/v1/pages/readings", {"schema": 1, "registry": REGISTRY, "readings": []})[0], 200)
        self.assertEqual(self.live(made["page_id"])["state"], "not_allowed")
        self.assertNotIn("admin.commenters", [source for source, _params in self.wanted()])


if __name__ == "__main__":
    unittest.main()
