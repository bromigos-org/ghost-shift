"""The weekly report of ticket requirements the lead's brief lost before a
ghost started (ticket 4235; agentlib/briefdrift.py, scripts/brief_drift_report.py).

The ledgers here are written with the system's own line writers
(markers.run_marker for the Runs ledger, verdict.render_ledger_comment for
the Reviews ledger, unstick.comment for VECTOR's narrowings) and read back
with the planner's readers, so the report reads what the ledgers really
hold. The issue bodies are built the way the system files them: the
tracker's with "The item as it was filed:" (agentlib/groom.py
`restructure`), the lead's with its footer (agentlib/leadtickets.py
`ticket_body`). The fixture files the acceptance check runs on are the same
builder's output, and a test holds them to it. No network."""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)

import brief_drift_report
from agentlib import briefdrift, leadtickets, markers, refusals, unstick, verdict

BOT = "github-actions[bot]"
UNTIL = datetime(2026, 12, 21, tzinfo=timezone.utc)
FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "brief_drift"


def tracker_body(brief: str, item: str) -> str:
    """An issue a tracker item became, as groom.restructure and the tracker footer write it."""
    return (f"{brief}\n\n### Details for whoever does the work\n\nRepository: agents\n\nThe item as it was filed:\n\n{item}"
            "\n\n---\nFiled for a ghost from Plane.\nPlane item: ticket 1")


def lead_body(brief: str, words: str) -> str:
    """An issue the lead filed from a person's message, as leadtickets.ticket_body writes it."""
    request = {"title": "A ticket", "body": brief, "kind": "fix", "paths": ["scripts/x.py"], "size": 40, "request_id": "r" * 8,
               "source": {"provenance": "telegram", "intake_id": "m1", "quote": words}}
    body, _hidden = leadtickets.ticket_body(request, "start", "small_fix", "the owner", "agent-ready")
    return body


ISSUES = {
    # A tracker item whose read-only constraint the lead's brief left out.
    101: ("Report the drift", tracker_body(
        "### What this is\n\nA weekly report.\n\nDone when: the report lists every dropped constraint.",
        "A weekly report.\n\nRead-only: briefs and the lead's behaviour stay unchanged in this step.\n\n"
        "- Done when: the report lists every dropped constraint.")),
    # A person's words the lead's brief kept word for word.
    102: ("Fix the parser", lead_body(
        "The parser must return an empty list for empty input. Never change the existing tests.",
        "The parser must return an empty list for empty input. Never change the existing tests.")),
    # A tracker item whose Done when the brief changed (7 days became 30).
    103: ("Weekly drift", tracker_body(
        "### What this is\n\nA count.\n\nDone when: a weekly report lists drops for the last 30 days of ghost runs.",
        "A count.\n\nDone when: a weekly report lists drops for the last 7 days of ghost runs.")),
    # A ticket VECTOR narrowed before the run: what it left out is the lead's decision.
    104: ("Narrowed one", tracker_body(
        "### What this is\n\nA report.\n\nDone when: the report and the marker both change.",
        "A report. It must also change the markers module.\n\nDone when: the report and the marker both change.")),
    # Edited after the run started: the run's task= no longer matches.
    105: ("Edited", tracker_body("Done when: one thing.", "Done when: one thing. Never two.")),
    # An issue a person wrote by hand: no ticket quoted, nothing to compare.
    107: ("By hand", "Fix the thing. Do not touch the tests."),
}


def at(day: int, hour: int = 10) -> datetime:
    return datetime(2026, 12, day, hour, tzinfo=timezone.utc)


def comment(body: str, when: datetime, cid: int, author: str = BOT) -> dict:
    stamp = markers.iso(when)
    return {"id": cid, "user": {"login": author}, "body": body, "created_at": stamp, "updated_at": stamp}


def build() -> dict:
    """The four files: runs, reviews, unstick (as GitHub lists the ledgers' comments) and issues."""
    tasks = {n: markers.task_hash(title, body) for n, (title, body) in ISSUES.items()}
    tasks[105] = markers.task_hash("Edited", "the text as it was when the run started")
    tasks[106] = tasks[101]
    starts = [(101, at(15), 9101), (102, at(16), 9102), (103, at(17), 9103), (104, at(18), 9104), (105, at(18, 12), 9105),
              (106, at(10), 9106), (107, at(19), 9107)]
    runs = [comment(markers.run_marker("start", "agents", n, markers.epoch_of(when - timedelta(minutes=5)), mode="new", account=1, task=tasks[n], run=run),
                    when, run) for n, when, run in starts]
    # A line someone else wrote never counts.
    runs.append(comment(markers.run_marker("start", "agents", 102, "20261216T090000Z", mode="new", account=1, task=tasks[102], run=1), at(16, 11), 1,
                        author="someone"))

    def review(n, verdict_, error, engine, when, cid):
        result = {"verdict": verdict_, "risk": "low" if verdict_ == "approve" else "medium", "error": error, "reasons": ["a reason"]}
        return comment(verdict.render_ledger_comment(result, "agents", n, f"{n:040d}", engine, run=cid), when, cid)

    reviews = [review(101, "request_changes", "", "gate", at(15, 12), 501),
               review(102, "approve", "", "gate", at(16, 12), 502),
               review(103, "request_changes", "checks", "none", at(17, 11), 503),     # the system's checks, not a reviewer
               review(103, "approve", "", "gate", at(17, 13), 504),
               review(104, "request_changes", "", "second", at(18, 13), 505)]
    narrow = unstick.comment(("agents", 104), "review_cap", "narrow", True, "issue", 0, "b" * 32, 7001,
                             {"why": "The marker change is outside what the ticket asks.", "done_when": "the report changes, the marker does not.",
                              "title": "Narrowed one", "task_hash": tasks[104]}, None)
    unstick_ = [comment(narrow, at(17, 20), 601)]
    issues = [{"repo": "agents", "number": n, "title": title, "body": body} for n, (title, body) in ISSUES.items()]
    return {"runs": runs, "reviews": reviews, "unstick": unstick_, "issues": issues}


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.files = build()
        self.found = briefdrift.report(self.files["runs"], self.files["reviews"], self.files["issues"], UNTIL,
                                       unstick_comments=self.files["unstick"])
        self.rows = {row["issue"]: row for row in self.found["briefs"]}

    def test_the_fixture_ledgers_read_back_with_the_planners_readers(self):
        self.assertEqual(len([e for e in markers.run_entries(self.files["runs"], BOT) if e["kind"] == "start"]), 7)
        self.assertEqual(len(markers.ledger_entries(self.files["reviews"], BOT)), 5)
        self.assertEqual([line["move"] for line in unstick.lines(self.files["unstick"], BOT)], ["narrow"])

    def test_a_constraint_the_brief_left_out_is_dropped(self):
        row = self.rows["control#101"]
        self.assertEqual((row["dropped"], row["altered"], row["kept"]), (1, 0, 1))
        self.assertEqual(row["lost"][0]["text"], "Read-only: briefs and the lead's behaviour stay unchanged in this step.")
        self.assertTrue(row["sent_back"])

    def test_a_persons_words_kept_word_for_word_lose_nothing(self):
        row = self.rows["control#102"]
        self.assertEqual(row["source"], "lead")
        self.assertEqual((row["requirements"], row["kept"], row["lost"]), (2, 2, []))
        self.assertTrue(row["reviewed"])
        self.assertFalse(row["sent_back"])

    def test_a_changed_done_when_is_altered_and_names_what_the_brief_says(self):
        row = self.rows["control#103"]
        self.assertEqual(row["altered"], 1)
        self.assertEqual(row["lost"][0]["kind"], "acceptance")
        self.assertIn("30 days", row["lost"][0]["now"])
        # The system's own checks sent it back, then the gate approved: no review send-back.
        self.assertTrue(row["reviewed"])
        self.assertFalse(row["sent_back"])

    def test_a_narrowing_before_the_run_is_counted_apart_from_drift(self):
        row = self.rows["control#104"]
        self.assertTrue(row["narrowing"])
        self.assertEqual((row["dropped"], row["altered"], row["narrowed"]), (0, 0, 2))
        self.assertEqual(self.found["narrowed_runs"], {"runs": 1, "reviewed": 1, "sent_back": 1, "rate": 1.0})

    def test_send_back_rate_with_and_without_a_drop(self):
        self.assertEqual(self.found["with_drop"], {"runs": 2, "reviewed": 2, "sent_back": 1, "rate": 0.5})
        self.assertEqual(self.found["without_drop"], {"runs": 1, "reviewed": 1, "sent_back": 0, "rate": 0.0})
        self.assertEqual((self.found["dropped"], self.found["altered"]), (1, 1))

    def test_runs_it_cannot_compare_are_named_never_counted(self):
        unread = {row["issue"]: row["why"] for row in self.found["unread"]}
        self.assertIn("no longer reads as the run's task=", unread["control#105"])
        self.assertIn("quotes no ticket", unread["control#107"])
        self.assertNotIn("control#106", unread)               # started before the window
        self.assertNotIn("control#106", self.rows)
        self.assertEqual(set(self.rows), {"control#101", "control#102", "control#103", "control#104"})

    def test_an_issue_missing_from_the_files_given_is_named(self):
        issues = [item for item in self.files["issues"] if item["number"] != 102]
        found = briefdrift.report(self.files["runs"], self.files["reviews"], issues, UNTIL, unstick_comments=self.files["unstick"])
        self.assertIn({"run": 9102, "issue": "control#102", "why": "the issue was not in the issues given"}, found["unread"])

    def test_without_the_unstick_ledger_the_narrowed_run_reads_as_drift(self):
        found = briefdrift.report(self.files["runs"], self.files["reviews"], self.files["issues"], UNTIL)
        row = {r["issue"]: r for r in found["briefs"]}["control#104"]
        self.assertFalse(row["narrowing"])
        self.assertEqual(row["dropped"] + row["altered"], 1)

    def test_a_narrowing_for_another_task_does_not_hold(self):
        lines = unstick.lines(self.files["unstick"], BOT)
        self.assertIsNotNone(briefdrift.narrowing_for(lines, "agents", 104, at(18), lines[0]["task_hash"]))
        self.assertIsNone(briefdrift.narrowing_for(lines, "agents", 104, at(18), "d" * 32))
        self.assertIsNone(briefdrift.narrowing_for(lines, "agents", 104, at(17, 19), lines[0]["task_hash"]))


class PartsTest(unittest.TestCase):
    def test_tracker_and_lead_quotes_are_split_from_the_brief(self):
        ticket, brief, source = briefdrift.ticket_and_brief(ISSUES[101][1])
        self.assertEqual(source, "tracker")
        self.assertNotIn("Filed for a ghost", ticket)
        self.assertNotIn("Read-only", brief)
        ticket, brief, source = briefdrift.ticket_and_brief(ISSUES[102][1])
        self.assertEqual((source, ticket), ("lead", "The parser must return an empty list for empty input. Never change the existing tests."))
        self.assertNotIn(leadtickets.FOOTER_START, brief)

    def test_requirements_are_the_done_when_and_the_sentences_that_limit(self):
        found = briefdrift.requirements("It reads past runs. It must not write.\n\n**Done when:** a report exists.\n- Never post anything.")
        self.assertEqual(found, [{"kind": "constraint", "text": "It must not write."}, {"kind": "acceptance", "text": "a report exists."},
                                 {"kind": "constraint", "text": "Never post anything."}])


class CommandTest(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = brief_drift_report.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def fixture_args(self):
        return ["--runs", str(FIXTURES / "runs.json"), "--reviews", str(FIXTURES / "reviews.json"), "--issues", str(FIXTURES / "issues.json"),
                "--unstick", str(FIXTURES / "unstick.json"), "--until", "2026-12-21T00:00:00Z"]

    def test_the_kept_fixture_files_read_back_with_the_systems_readers(self):
        # The files the command (and the acceptance check) reads, read by the engine's own readers, not by the builder:
        # a fixture the real readers would refuse or read otherwise fails here.
        def load(name):
            with open(FIXTURES / f"{name}.json", encoding="utf-8") as handle:
                return json.load(handle)
        starts = [e for e in markers.run_entries(load("runs"), BOT) if e["kind"] == "start"]
        self.assertEqual(sorted((e["issue"], e["run"]) for e in starts),
                         [(101, 9101), (102, 9102), (103, 9103), (104, 9104), (105, 9105), (106, 9106), (107, 9107)])
        reviews = markers.ledger_entries(load("reviews"), BOT)
        self.assertEqual([(e.issue, e.verdict) for e in reviews],
                         [(101, "request_changes"), (102, "approve"), (103, "request_changes"), (103, "approve"), (104, "request_changes")])
        self.assertEqual([refusals.cause(e) for e in reviews if e.verdict != "approve"], ["gate", "checks", "second"])
        lines = unstick.lines(load("unstick"), BOT)
        self.assertEqual([(line["issue"], line["move"], line["done_when"]) for line in lines],
                         [(104, "narrow", "the report changes, the marker does not.")])
        issues = {item["number"]: item for item in load("issues")}
        for entry in starts:
            issue = issues.get(entry["issue"])
            if issue is None:
                continue
            same = markers.task_hash(issue["title"], issue["body"]) == entry["task"]
            self.assertEqual(same, entry["issue"] != 105, entry["issue"])   # only #105 was edited after its run started

    def test_it_prints_the_rates_and_each_lost_requirement(self):
        code, out, _err = self.run_cli(*self.fixture_args())
        self.assertEqual(code, 0)
        self.assertIn("Sent back by review, runs with a drop: 1 of 2 reviewed (50%; 2 runs).", out)
        self.assertIn("Sent back by review, runs without a drop: 0 of 1 reviewed (0%; 1 runs).", out)
        self.assertIn("  - dropped constraint: Read-only: briefs and the lead's behaviour stay unchanged in this step.", out)
        self.assertIn("control#105 run 9105:", out)

    def test_json_output(self):
        code, out, _err = self.run_cli(*self.fixture_args(), "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["with_drop"]["rate"], 0.5)

    def test_unreadable_input_and_bad_window_exit_2(self):
        with tempfile.TemporaryDirectory() as folder:
            bad = os.path.join(folder, "bad.json")
            with open(bad, "w", encoding="utf-8") as handle:
                handle.write("{not json")
            args = self.fixture_args()
            args[1] = bad
            self.assertEqual(self.run_cli(*args)[0], 2)
        self.assertEqual(self.run_cli(*self.fixture_args()[:-2], "--until", "yesterday")[0], 2)
        self.assertEqual(self.run_cli(*self.fixture_args(), "--days", "0")[0], 2)


if __name__ == "__main__":
    unittest.main()
