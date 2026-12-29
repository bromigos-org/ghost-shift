"""A day of ghost work counted from the ledgers alone (scripts/agentlib/daily.py).

The fixture day's lines are written by the engine's own line writers
(agentlib/markers.py `run_marker`, `merged_marker`, `review_marker`), and
handed over as the session store keeps them (agentlib/ledgerstore.py
`mirror_lines`, the rows the store's copy is made of) and as the mirror's
comments, so the counts are checked against lines of the real shape.

    python3 -m unittest tests.test_daily -v
"""

import os
import socket
import subprocess
import sys
import unittest
import urllib.request
from datetime import date, datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from agentlib import daily, ledgerstore, markers  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

DAY = "2026-12-08"
SHA = "a" * 40
SHA2 = "b" * 40
EPOCH = "20261207T090000Z"
NOVA = {"id": "nova", "assigned_by": "rotation"}
ORBIT = {"id": "orbit", "assigned_by": "pin"}


def comment(cid: int, at: str, body: str, login: str = ACTIONS_BOT, issue: int = 900) -> dict:
    """A ledger line as GitHub returns the mirror's comment."""
    return {"id": cid, "body": body, "user": {"login": login}, "created_at": at, "updated_at": at,
            "issue_url": f"https://api.github.com/repos/acme/control/issues/{issue}"}


def run(kind, repo, issue, **kw):
    return markers.run_marker(kind, repo, issue, kw.pop("epoch", EPOCH), **kw)


# The Runs ledger around the fixture day: the day before, the day, the day after.
RUN_COMMENTS = [
    comment(1, "2026-12-07T23:59:59Z", run("start", "app", 10, mode="new", run=5001, ghost=NOVA)),             # the day before
    comment(2, "2026-12-08T00:00:00Z", run("start", "app", 11, mode="new", run=5002, ghost=NOVA)),             # first second of the day
    comment(3, "2026-12-08T02:10:00Z", run("start", "app", 12, mode="new", run=5003, ghost=ORBIT, family="gpt")),
    comment(4, "2026-12-08T03:00:00Z", run("round", "app", 11, run=5004, round_=2)),
    comment(5, "2026-12-08T04:00:00Z", run("handover", "web", 7, run=5005, ghost=ORBIT)),
    comment(6, "2026-12-08T05:00:00Z", run("start", "web", 8, mode="fix", run=5006, ghost=NOVA, trial=True)),
    comment(7, "2026-12-08T06:00:00Z", run("cancel", "web", 8, run=5007)),
    comment(8, "2026-12-08T07:00:00Z", run("refund", "app", 12, run=5008, infra="tool_missing", tool="node")),
    comment(9, "2026-12-08T08:00:00Z", markers.merged_marker("app", 11, 311, SHA, 5009, "tick", work_run=5002)),
    comment(10, "2026-12-08T09:00:00Z", markers.merged_marker("web", 7, 77, SHA2, 5010, "person")),
    comment(11, "2026-12-08T10:00:00Z", run("start", "app", 13, mode="new", run=5011, ghost=NOVA), login="someone"),  # not the bot: no line
    comment(12, "2026-12-08T11:00:00Z", "<!-- agent-run kind=start repo=app issue=x epoch=bad -->"),           # out of shape
    comment(13, "2026-12-08T23:59:59Z", run("stale", "app", 10, run=5013)),                                     # last second of the day
    comment(14, "2026-12-09T00:00:00Z", run("start", "app", 14, mode="new", run=5014, ghost=ORBIT)),           # the day after
]

REVIEW_COMMENTS = [
    comment(101, "2026-12-07T22:00:00Z", markers.review_marker("approve", "low", SHA, "app", 10, run=6001), issue=901),
    comment(102, "2026-12-08T03:30:00Z", markers.review_marker("request_changes", "medium", SHA, "app", 11, run=6002, round_=1), issue=901),
    comment(103, "2026-12-08T07:30:00Z", markers.review_marker("approve", "low", SHA, "app", 11, run=6003, round_=2), issue=901),
    comment(104, "2026-12-08T08:30:00Z", markers.review_marker("approve", "low", SHA2, "web", 7, run=6004), issue=901),
    comment(105, "2026-12-08T09:30:00Z", markers.review_marker("unavailable", "unknown", SHA, "app", 12, error="gateway", run=6005), issue=901),
    comment(106, "2026-12-08T10:30:00Z", markers.review_marker("request_changes", "unknown", SHA, "app", 12, error="tests", run=6006), issue=901),
    comment(107, "2026-12-08T11:30:00Z", markers.review_marker("approve", "low", SHA, "app", 99, run=6007), login="someone", issue=901),
    comment(108, "2026-12-09T00:00:01Z", markers.review_marker("approve", "low", SHA, "app", 12, run=6008), issue=901),
]

# What the fixture day must count, worked out by hand from the lines above.
EXPECTED = {
    "day": "2026-12-08",
    "totals": {
        "starts": 3,            # 2, 3, 6 (1 the day before, 11 a person's, 12 out of shape, 14 the day after)
        "handovers": 1,         # 5
        "rounds": 1,            # 4
        "cancels": 1,           # 7
        "refunds": 1,           # 8
        "stale": 1,             # 13
        "trials": 1,            # 6
        "reviews": 4,           # 102, 103, 104, 105 (106 is a pre-gate refusal, 107 a person's, 101 and 108 off the day)
        "approved": 2,          # 103, 104
        "changes_requested": 1,  # 102
        "unavailable": 1,       # 105
        "pre_gate_refusals": 1,  # 106
        "merged": 2,            # 9, 10
        "merged_by_tick": 1,    # 9
        "tickets": 5,           # app#10 (stale), app#11, app#12, web#7, web#8
    },
    "starts_by_family": {"claude": 2, "gpt": 1},
    "repos": {
        "app": {"starts": 2, "handovers": 0, "rounds": 1, "reviews": 3, "approved": 1, "merged": 1, "tickets": 3},
        "web": {"starts": 1, "handovers": 1, "rounds": 0, "reviews": 1, "approved": 1, "merged": 1, "tickets": 2},
    },
    "ghosts": {
        "nova": {"starts": 2, "handovers": 0, "tickets": 2},
        "orbit": {"starts": 1, "handovers": 1, "tickets": 2},
    },
}


def store_rows(comments: list) -> list:
    """The lines as the session store keeps them: what the store's copy is made of."""
    return ledgerstore.mirror_lines([c for c in comments if c["user"]["login"] == ACTIONS_BOT])


class FixtureDay(unittest.TestCase):
    def test_fixture_day_counts(self):
        """The store's rows of a fixture day give exactly the hand-counted numbers."""
        self.assertEqual(daily.compute(DAY, store_rows(RUN_COMMENTS), store_rows(REVIEW_COMMENTS)), EXPECTED)

    def test_the_mirrors_comments_count_the_same(self):
        """Read from the mirror's comments instead, a person's lines among them, the numbers are the same."""
        self.assertEqual(daily.compute(DAY, RUN_COMMENTS, REVIEW_COMMENTS), EXPECTED)

    def test_a_line_in_both_the_store_and_the_mirror_counts_once(self):
        runs = store_rows(RUN_COMMENTS) + RUN_COMMENTS
        reviews = REVIEW_COMMENTS + store_rows(REVIEW_COMMENTS)
        self.assertEqual(daily.compute(DAY, runs, reviews), EXPECTED)

    def test_the_day_is_utc_whatever_form_it_is_named_in(self):
        from datetime import timedelta
        late_evening_west = datetime(2026, 12, 7, 20, 0, tzinfo=timezone(timedelta(hours=-5)))  # 01:00 UTC on the 8th
        for day in (date(2026, 12, 8), datetime(2026, 12, 8, 15, tzinfo=timezone.utc), late_evening_west):
            self.assertEqual(daily.compute(day, RUN_COMMENTS, REVIEW_COMMENTS), EXPECTED)

    def test_an_other_day_counts_only_its_own_lines(self):
        before = daily.compute("2026-12-07", RUN_COMMENTS, REVIEW_COMMENTS)
        self.assertEqual(before["totals"]["starts"], 1)
        self.assertEqual(before["totals"]["approved"], 1)
        self.assertEqual(before["ghosts"], {"nova": {"starts": 1, "handovers": 0, "tickets": 1}})
        after = daily.compute("2026-12-09", RUN_COMMENTS, REVIEW_COMMENTS)
        self.assertEqual((after["totals"]["starts"], after["totals"]["reviews"], after["totals"]["tickets"]), (1, 1, 2))

    def test_a_quiet_day_is_all_zero(self):
        quiet = daily.compute("2026-11-01", RUN_COMMENTS, REVIEW_COMMENTS)
        self.assertEqual(set(quiet["totals"].values()), {0})
        self.assertEqual((quiet["repos"], quiet["ghosts"], quiet["starts_by_family"]), ({}, {}, {}))

    def test_a_store_row_out_of_shape_is_left_out(self):
        rows = store_rows(RUN_COMMENTS)
        broken = [dict(rows[1], at="yesterday"), dict(rows[2], comment_id="3"), "not a row"]
        out = daily.compute(DAY, broken + rows[3:], [])
        self.assertEqual(out["totals"]["starts"], 1)  # only line 6 of the starts is left

    def test_a_naive_datetime_is_refused_whatever_the_hosts_zone(self):
        """A datetime with no zone names no UTC day: refused, never read in the host's zone."""
        with self.assertRaises(ValueError):
            daily.compute(datetime(2026, 12, 8, 1, 0), RUN_COMMENTS, REVIEW_COMMENTS)

    def test_a_malformed_copy_never_hides_a_good_copy_of_the_same_line(self):
        """Whichever copy comes first, a broken copy of a line (out of shape, or
        another author's) is passed over and the good copy of the same id counts."""
        good_runs, good_reviews = store_rows(RUN_COMMENTS), store_rows(REVIEW_COMMENTS)
        broken_runs = [dict(c, body="<!-- agent-run kind=start repo=app issue=x epoch=bad -->") for c in RUN_COMMENTS]
        broken_reviews = [dict(c, user={"login": "someone"}) for c in REVIEW_COMMENTS]
        for runs, reviews in ((broken_runs + good_runs, broken_reviews + good_reviews),
                              (good_runs + broken_runs, good_reviews + broken_reviews)):
            self.assertEqual(daily.compute(DAY, runs, reviews), EXPECTED)

    def test_only_the_bots_lines_count_and_no_caller_can_name_another_author(self):
        with self.assertRaises(TypeError):
            daily.compute(DAY, RUN_COMMENTS, REVIEW_COMMENTS, author="someone")
        person = [dict(c, user={"login": "someone"}) for c in RUN_COMMENTS]
        self.assertEqual(daily.compute(DAY, person, [])["totals"]["starts"], 0)

    def test_a_day_that_is_no_day_is_refused(self):
        with self.assertRaises(ValueError):
            daily.compute("2026-13-01", [], [])
        with self.assertRaises(TypeError):
            daily.compute(20261208, [], [])


# What counts as reaching outside the process, as CPython's audit events name
# it (the table of audit events in the Python library reference; the names
# used here are shown firing by test_the_guard_refuses_each_kind_of_outside_call
# below): any socket, any new process, any URL opened.
OUTSIDE = ("socket.", "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn",
           "os.spawn", "os.fork", "os.startfile", "urllib.Request", "http.client.connect")
_WATCH: dict = {"seen": None}


def _audit(event: str, _args) -> None:
    seen = _WATCH["seen"]
    if seen is not None and event.startswith(OUTSIDE):
        seen.append(event)
        raise RuntimeError(f"reached outside the process: {event}")


sys.addaudithook(_audit)


def outside_calls(build) -> list:
    """Run `build()` under the guard and return every outside call it tried.

    The guard is an audit hook, so it sees the interpreter's own events (not a
    stand-in at a place the test chose), refuses each one, and records it even
    when the code it runs swallows the refusal."""
    _WATCH["seen"] = seen = []
    try:
        build()
    except RuntimeError:
        pass
    finally:
        _WATCH["seen"] = None
    return seen


class NoOutsideCall(unittest.TestCase):
    """The summary is built by code alone: building it opens no socket, starts
    no process and opens no URL, so no model (nor anything else) is called."""

    def test_compute_opens_no_socket_process_or_url(self):
        out = {}

        def build():
            out.update(daily.compute(DAY, store_rows(RUN_COMMENTS) + RUN_COMMENTS,
                                     store_rows(REVIEW_COMMENTS) + REVIEW_COMMENTS))

        self.assertEqual(outside_calls(build), [])
        self.assertGreater(out["totals"]["starts"], 0)  # the guard watched a compute that counted

    def test_a_compute_that_starts_a_process_fails_under_the_guard(self):
        """Even a compute that swallows the refusal is caught: the hook records it."""
        real = ledgerstore.as_comments

        def reaching(lines):
            try:
                subprocess.run(["true"], check=False)
            except Exception:  # noqa: BLE001 - a careless caller, on purpose
                pass
            return real(lines)

        with mock.patch.object(daily.ledgerstore, "as_comments", side_effect=reaching):
            seen = outside_calls(lambda: daily.compute(DAY, store_rows(RUN_COMMENTS), []))
        self.assertIn("subprocess.Popen", seen)

    def test_the_guard_refuses_each_kind_of_outside_call(self):
        """The guard trips on the real standard library calls, one of each kind."""
        cases = {
            "socket.__new__": lambda: socket.socket(),
            "socket.getaddrinfo": lambda: socket.getaddrinfo("localhost", 9),
            "subprocess.Popen": lambda: subprocess.run(["true"], check=False),
            "os.system": lambda: os.system("true"),
            "urllib.Request": lambda: urllib.request.urlopen("http://127.0.0.1:9/", timeout=1),
        }
        for event, call in cases.items():
            with self.subTest(event=event):
                self.assertEqual(outside_calls(call), [event])


if __name__ == "__main__":
    unittest.main()
