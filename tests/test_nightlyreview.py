"""The nightly review that proposes and changes nothing (agentlib/
nightlyreview.py; ticket 2984, from control#3340).

Its inputs are made the way the engine makes them: ledger lines written by
the real writers (markers.run_marker and markers.review_marker, through
fake_github's `started` and `ledger` builders) and read back by the real
readers (markers.run_entries, markers.ledger_entries). Nothing here is a
stand-in for either. Business-neutral: every fixture is made up."""

import json
import os
import socket
import subprocess
import sys
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW, SHA, SHA2, TIP

from agentlib import markers, nightlyreview
from agentlib.github import ACTIONS_BOT

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
STAND_IN = "Stand-in more generous than the real thing"
SWALLOWED = "Swallowed error"


def at(hours):
    return markers.iso(NOW - timedelta(hours=hours))


def runs(*comments):
    return markers.run_entries(list(comments), ACTIONS_BOT)


def reviews(*comments):
    return markers.ledger_entries(list(comments), ACTIONS_BOT)


def finding(issue, heading, hours, verdict="request_changes", risk="high", sha=SHA, error="", repo="agents"):
    return fx.ledger(repo, issue, sha, verdict, risk, error=error, reasons=[f"[new, high] {heading}: `a.py:3` accepts anything."], at=at(hours))


class Records(unittest.TestCase):
    def setUp(self):
        self.runs = runs(
            fx.started("agents", 11, at=at(30), run=501), fx.started("agents", 11, kind="handover", at=at(20), run=502),
            fx.started("agents", 11, mode="fix", at=at(10), run=503),
            fx.started("agents", 12, at=at(5), run=504),
            fx.started("agents", 13, at=at(40), run=505), fx.started("agents", 13, kind="stale", at=at(3), run=506),
        )
        self.reviews = reviews(
            finding(21, STAND_IN, 50), finding(21, STAND_IN, 40, sha=SHA2), finding(22, STAND_IN, 30), finding(23, STAND_IN, 20, verdict="approve", risk="medium"),
            finding(24, SWALLOWED, 10), finding(25, SWALLOWED, 9),
            fx.ledger("agents", 26, TIP, "approve", "low", reasons=["Looks right."], at=at(8)),
        )
        self.assertEqual(len(self.runs), 6, "the real reader kept every line")
        self.assertEqual(len(self.reviews), 7, "the real reader kept every verdict")

    def test_run_records_and_findings_become_proposal_records(self):
        out = nightlyreview.review(self.runs, self.reviews, NOW)
        self.assertEqual([(r["pattern"], r["subject"], r["count"]) for r in out],
                         [("retried", "control#11", 3), ("stuck", "control#13", 1), ("finding", STAND_IN, 3)])
        for record in out:
            self.assertEqual(record["kind"], "proposal")
            self.assertEqual(record["version"], nightlyreview.VERSION)
            self.assertTrue(record["title"] and record["summary"] and record["key"].startswith(record["pattern"] + "-"))
            self.assertEqual(record["window"], {"since": at(24 * 7), "until": at(0)})
        self.assertEqual(json.loads(json.dumps(out)), out, "plain JSON, nothing else")

    def test_each_record_cites_the_ledger_lines_it_came_from(self):
        retried, stuck, common = nightlyreview.review(self.runs, self.reviews, NOW)
        self.assertEqual([(e["ledger"], e["ref"], e["line"], e["run"], e["at"]) for e in retried["evidence"]],
                         [("Runs", "control#11", "start", 501, at(30)), ("Runs", "control#11", "handover", 502, at(20)),
                          ("Runs", "control#11", "start", 503, at(10))])
        self.assertEqual([(e["ledger"], e["ref"], e["line"], e["run"]) for e in stuck["evidence"]],
                         [("Runs", "control#13", "start", 505), ("Runs", "control#13", "stale", 506)])
        # One line per ticket: the first verdict on it that gave the finding.
        self.assertEqual([(e["ledger"], e["ref"], e["line"], e["sha"], e["at"]) for e in common["evidence"]],
                         [("Reviews", "control#21", STAND_IN, SHA, at(50)), ("Reviews", "control#22", STAND_IN, SHA, at(30)),
                          ("Reviews", "control#23", STAND_IN, SHA, at(20))])
        self.assertEqual(common["evidence"][0]["run"], fx.work_run("agents", 21))

    def test_capped_evidence_keeps_the_stale_event(self):
        attempts = [
            fx.started("agents", 13, at=at(n + 2), run=600 + n)
            for n in range(nightlyreview.MAX_EVIDENCE)
        ]
        stale = fx.started("agents", 13, kind="stale", at=at(1), run=699)
        records = nightlyreview.review(runs(*attempts, stale), [], NOW)
        (stuck,) = [record for record in records if record["pattern"] == "stuck"]
        self.assertIn(
            {"ledger": "Runs", "ref": "control#13", "line": "stale", "run": 699, "at": at(1)},
            stuck["evidence"],
        )
        self.assertEqual(len(stuck["evidence"]), nightlyreview.MAX_EVIDENCE)

    def test_below_the_thresholds_nothing_is_proposed(self):
        self.assertEqual(nightlyreview.review(runs(fx.started("agents", 11, at=at(2)), fx.started("agents", 11, at=at(1))),
                                              reviews(finding(24, SWALLOWED, 10), finding(25, SWALLOWED, 9)), NOW), [])
        self.assertEqual(nightlyreview.review([], [], NOW), [])

    def test_a_check_refusal_and_a_clean_approval_are_no_findings(self):
        lines = reviews(*(finding(30 + n, STAND_IN, 5, error="checks") for n in range(3)),
                        *(fx.ledger("agents", 40 + n, TIP, "approve", "low", reasons=[f"{STAND_IN}: fine."], at=at(5)) for n in range(3)))
        self.assertEqual(nightlyreview.review([], lines, NOW), [])

    def test_only_the_window_counts(self):
        old = runs(*(fx.started("agents", 11, at=at(24 * 8 + n), run=600 + n) for n in range(3)))
        self.assertEqual(nightlyreview.review(old, [], NOW), [])
        self.assertEqual([r["subject"] for r in nightlyreview.review(old, [], NOW, days=9)], ["control#11"])

    def test_the_same_pattern_over_the_same_window_keeps_its_key(self):
        first = nightlyreview.review(self.runs, self.reviews, NOW)
        again = nightlyreview.review(list(reversed(self.runs)), list(reversed(self.reviews)), NOW)
        self.assertEqual(first, again)
        later = nightlyreview.review(self.runs, self.reviews, NOW + timedelta(hours=1))
        self.assertNotEqual({r["key"] for r in first}, {r["key"] for r in later}, "another night is another proposal")

    def test_inputs_out_of_shape_are_left_out_and_bad_arguments_refused(self):
        noise = [None, "start", {"kind": "start", "repo": "agents", "issue": 11}, {"kind": "nope", "repo": "agents", "issue": 11, "at": NOW},
                 {"kind": "start", "repo": "agents", "issue": True, "at": NOW - timedelta(hours=1)}]
        self.assertEqual(nightlyreview.review(noise + self.runs, [None, "x"] + self.reviews, NOW), nightlyreview.review(self.runs, self.reviews, NOW))
        with self.assertRaises(ValueError):
            nightlyreview.review([], [], NOW.replace(tzinfo=None))
        for days in (0, 91, True, 1.5):
            with self.assertRaises(ValueError):
                nightlyreview.review([], [], NOW, days=days)


class HeldOut(unittest.TestCase):
    def setUp(self):
        self.runs = runs(*(fx.started("agents", 11, at=at(n + 1), run=700 + n) for n in range(3)))

    def test_held_out_defaults_to_not_measured(self):
        (record,) = nightlyreview.review(self.runs, [], NOW)
        self.assertEqual(record["held_out"], "not measured")
        self.assertEqual(nightlyreview.NOT_MEASURED, "not measured")

    def test_held_out_result_given_for_the_key_is_kept(self):
        (record,) = nightlyreview.review(self.runs, [], NOW)
        (measured,) = nightlyreview.review(self.runs, [], NOW, held_out={record["key"]: "  2 of 9 held-out runs  retried  "})
        self.assertEqual(measured["held_out"], "2 of 9 held-out runs retried")

    def test_held_out_result_unusable_or_for_another_key_stays_not_measured(self):
        (record,) = nightlyreview.review(self.runs, [], NOW)
        for value in ("", "   ", None, 3, {"result": "x"}, "x" * 201):
            (again,) = nightlyreview.review(self.runs, [], NOW, held_out={record["key"]: value})
            self.assertEqual(again["held_out"], "not measured", value)
        (other,) = nightlyreview.review(self.runs, [], NOW, held_out={"retried-0000": "measured"})
        self.assertEqual(other["held_out"], "not measured")


class ChangesNothing(unittest.TestCase):
    def test_no_tracker_github_scheduler_or_network_module_is_loaded(self):
        # A fresh interpreter: this test process has the GitHub client loaded already (fake_github).
        code = ("import sys, json; sys.path.insert(0, sys.argv[1]); from datetime import datetime, timezone; "
                "from agentlib import nightlyreview; nightlyreview.review([], [], datetime.now(timezone.utc)); "
                "print(json.dumps(sorted(sys.modules)))")
        done = subprocess.run([sys.executable, "-I", "-c", code, SCRIPTS], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        loaded = set(json.loads(done.stdout))
        forbidden = {"schedule", "agentlib.github", "agentlib.trackeritems", "agentlib.trackers", "agentlib.planeitem", "agentlib.planetickets",
                     "agentlib.trackerclose", "agentlib.lineargroom", "agentlib.proposalfiling", "agentlib.proposalgate",
                     "http.client", "urllib.request", "socket", "ssl"}
        self.assertEqual(loaded & forbidden, set())

    def test_no_tracker_write_and_no_connection_while_reviewing(self):
        lines = runs(*(fx.started("agents", 11, at=at(n + 1), run=700 + n) for n in range(3)))
        refused = mock.Mock(side_effect=AssertionError("the review opened a connection"))
        with mock.patch.object(socket, "socket", refused), mock.patch.object(socket, "create_connection", refused), \
                mock.patch("builtins.open", mock.Mock(side_effect=AssertionError("the review opened a file"))):
            out = nightlyreview.review(lines, [], NOW)
        self.assertEqual(len(out), 1)
        refused.assert_not_called()
        self.assertEqual({r["kind"] for r in out}, {"proposal"}, "only proposal records come out")
        # A record is not a tracker item: no ticket, no repository to file into, no tracker key.
        self.assertFalse({"ticket", "repo", "labels", "assignee", "ref"} & set(out[0]))


if __name__ == "__main__":
    unittest.main()
