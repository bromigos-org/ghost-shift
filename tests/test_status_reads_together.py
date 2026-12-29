"""The Status step's own reads, four at a time (agentlib/feed.py `read_together`): the same feed as when they
were read one by one, the same warnings in the same order, and never more than four reads at once."""

import threading
import time
import unittest
from unittest import mock

import fake_github as fx
from fake_github import FakeGitHub
from test_status import SCHEDULES, fleet, plan_of

from agentlib import feed
from agentlib.github import GitHubError


def serial_pool(*_a, **_k):
    """A pool that runs each read on submit, in order: the old one-by-one reading."""
    class Done:
        def __init__(self, value):
            self.value = value

        def result(self):
            return self.value

    class Pool:
        def __enter__(self):
            return self

        def __exit__(self, *_e):
            return False

        def submit(self, fn, *args):
            return Done(fn(*args))
    return Pool()


class Together(unittest.TestCase):
    def build(self, gh, plan, pool=None):
        with mock.patch.object(feed, "ThreadPoolExecutor", pool) if pool else mock.patch.object(feed, "READS_AT_ONCE", feed.READS_AT_ONCE):
            return feed.build(fx.cfg(), gh, plan, SCHEDULES, fx.NOW, True, 7)

    def test_the_same_feed_as_one_by_one(self):
        gh = fleet()
        plan = plan_of(gh)
        self.assertEqual(self.build(gh, plan), self.build(gh, plan, serial_pool))

    def test_the_same_warnings_in_the_same_order_when_reads_fail(self):
        gh = fleet()
        plan = plan_of(gh)
        gh.fail["workflow_runs"] = GitHubError(502, "GET", "/runs", "down")
        gh.fail["issues"] = GitHubError(503, "GET", "/issues", "down")
        together, serial = self.build(gh, plan), self.build(gh, plan, serial_pool)
        self.assertEqual(together, serial)
        said = [w.split(" could")[0] for w in together["warnings"] if "could not be read (" in w]
        order = ["the workflow runs", "the run ledger", "the review ledger", "the schedule runs", "the digests"]
        self.assertEqual(said[0], "the workflow runs")
        self.assertIn("the digests", said)
        self.assertEqual([w for w in said if w in order], sorted((w for w in said if w in order), key=order.index), "in the order they are listed")

    def test_anything_else_is_raised_as_before(self):
        gh = fleet()
        plan = plan_of(gh)
        with mock.patch.object(FakeGitHub, "issues", side_effect=KeyError("broken")), self.assertRaises(KeyError):
            self.build(gh, plan)

    def test_four_at_a_time_and_no_more(self):
        # No stopwatch: on a busy machine five reads took 1.37 s where 1 s was allowed (2026-12-26). Every read waits until
        # as many as may are in, which one after the other never happens.
        gh, lock, now, most, full = fleet(), threading.Lock(), [0], [0], threading.Event()
        plan = plan_of(gh)

        def slow(real):
            def call(*a, **k):
                with lock:
                    now[0] += 1
                    most[0] = max(most[0], now[0])
                    if now[0] >= feed.READS_AT_ONCE:
                        full.set()
                full.wait(30)
                time.sleep(0.2)            # time for one too many to come in
                with lock:
                    now[0] -= 1
                return real(*a, **k)
            return call
        with mock.patch.object(gh, "workflow_runs", slow(gh.workflow_runs)), mock.patch.object(gh, "workflow_runs_since", slow(gh.workflow_runs_since)), \
                mock.patch.object(gh, "issues", slow(gh.issues)), mock.patch.object(feed.ledgerread, "comments", slow(feed.ledgerread.comments)):
            self.build(gh, plan)
        self.assertTrue(full.is_set(), "never as many at once as may be")
        self.assertEqual(most[0], feed.READS_AT_ONCE)


if __name__ == "__main__":
    unittest.main()
