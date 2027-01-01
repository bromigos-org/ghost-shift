"""The shift doctor's `queued_again` check: the same commit put in the merge
queue more than twice (control#3770 on 2026-12-17)."""

import unittest
from types import SimpleNamespace
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW, SHA, SHA2

import doctor as collector
from agentlib import doctor, mergequeue, projects, schedules

QUEUE = "x-merge-queue[bot]"


def again(number=12, times=3, **more):
    return {"repo": "app", "number": number, "title": "One record", "url": f"https://github.com/example/app/pull/{number}", "head_sha": SHA, "times": times,
            "reason": "checks failed on its queue commit 435fedf5: Unit tests=FAILURE", **more}


class Check(unittest.TestCase):
    def test_more_than_twice_is_named_with_why(self):
        (one,) = doctor.check_queued_again({"queued_again": [again(times=9), again(13, 2)]})
        self.assertEqual((one.check, one.action, one.title), ("queued_again", "none", "app#12 was put in the merge queue 9 times at the same commit"))
        self.assertIn("last taken out because checks failed on its queue commit 435fedf5", one.evidence[0])
        self.assertEqual(doctor.check_queued_again({"queued_again": [again(times=2)]}) + doctor.check_queued_again({}), [])

    def test_it_is_listed_wherever_checks_are(self):
        self.assertIn("queued_again", dict(doctor.CHECKS))
        self.assertIn("queued_again", schedules.DOCTOR_CHECKS)


class Collected(unittest.TestCase):
    def test_this_heads_queueings_by_the_engine_the_owner_and_the_queue(self):
        def queued(n, sha=SHA, who=BOT):
            return [fx.comment(mergequeue.record("enqueue", sha=sha), user=who, at=fx.ago(minutes=600 - n * 20), id=2 * n),
                    fx.comment(mergequeue.record("dequeued", sha=sha, reason=f"checks failed: {n}"), user=QUEUE, at=fx.ago(minutes=590 - n * 20), id=2 * n + 1)]

        comments = {12: [c for n in range(3) for c in queued(n)] + queued(5, sha=SHA2) + queued(6, who="mallory"), 13: queued(1), 14: queued(1) * 5}
        pulls = [{"number": n, "title": "t", "html_url": "u", "head": {"sha": SHA}, "updated_at": fx.ago(hours=h)} for n, h in ((12, 1), (13, 1), (14, 30))]
        read = []

        def attempt(_what, fetch, default=None):
            return fetch()

        snapshot = SimpleNamespace(org="x", now=NOW, repos=[{"name": "app"}, {"name": "other"}], open_pulls=lambda name: pulls if name == "app" else self.fail(name),
                                   queue_logins=frozenset({BOT, fx.OWNER, QUEUE}), QUEUED_AGAIN_MOST=40, attempt=attempt,
                                   gh=SimpleNamespace(comments=lambda _org, _name, n: read.append(n) or comments[n]))
        registry = SimpleNamespace(projects=[SimpleNamespace(name="app", merge_queue=True), SimpleNamespace(name="other", merge_queue=False)])
        with mock.patch.object(projects, "load", lambda: registry):
            (row,) = collector.Collector.queued_again(snapshot)
        self.assertEqual((row["number"], row["times"], row["reason"]), (12, 3, "checks failed: 6"))
        self.assertEqual(sorted(read), [12, 13], "14 was not touched today, and the queue does not serve `other`")


if __name__ == "__main__":
    unittest.main()
