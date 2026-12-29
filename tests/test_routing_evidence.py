"""The shift doctor's weekly `routing_evidence` check (agentlib/routingwatch.py;
the Dossier "Which model for which job (16 Dec)"): our own Runs and Reviews
ledgers, by writer family, review seat, reviewer model and prompt cache, and
a ticket when they clearly beat a routing choice."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx  # noqa: F401 - puts scripts/ on the path

from agentlib import doctor, markers, routingwatch, schedules

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)  # a Monday
BOT = "github-actions[bot]"
FAMILIES = {"hive": "lab", "qwen3.8-flash-next": "lab", "copilot-gemini-4-neon": "gemini"}


def at(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def comment(body: str, hours_ago: float) -> dict:
    return {"user": {"login": BOT}, "body": body, "created_at": at(hours_ago), "updated_at": at(hours_ago)}


def start(repo: str, issue: int, family: str, hours_ago: float) -> dict:
    text = markers.run_marker("start", repo, issue, "20261214T000000Z", mode="new", account=1, run=1, **({"family": family} if family != "claude" else {}))
    return comment(text, hours_ago)


def round_(repo: str, issue: int, family: str, hours_ago: float) -> dict:
    text = markers.run_marker("round", repo, issue, "20261214T000000Z", mode="new", account=1, run=1, round_=2, **({"family": family} if family != "claude" else {}))
    return comment(text, hours_ago)


def merged(repo: str, issue: int, hours_ago: float) -> dict:
    return comment(f"<!-- agent-run kind=merged repo={repo} issue={issue} epoch=0 pr={issue + 1000} sha={'a' * 40} run=5 by=person -->", hours_ago)


def review(repo: str, issue: int, seat: str, model: str, verdict: str, hours_ago: float, tokens: str = "", gate: str = "") -> dict:
    tokens += f" gatemodel={gate} context=fresh" if gate else ""
    risk = "low" if verdict == "approve" else "high"
    words = "Approved" if verdict == "approve" else "Changes requested"
    head = f"<!-- agent-review repo={repo} issue={issue} verdict={verdict} risk={risk} sha={'b' * 40} run=7 round=1 model={model}{tokens} -->"
    return comment(f"{head}\n{repo}, issue #{issue}, commit bbbbbbbbbbbb: {words} (engine {seat})", hours_ago)


def measured(runs: list, reviews: list) -> dict:
    return routingwatch.measure(markers.run_entries(runs, BOT), markers.merged_entries(runs, BOT), markers.ledger_entries(reviews, BOT), FAMILIES, NOW)


def week(found) -> dict:
    return {"routing_evidence": found, "control_repo": "control", "taken_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ")}


class Measure(unittest.TestCase):
    def ledgers(self, gpt_merged=20, claude_merged=20, gpt_rounds=0, claude_rounds=0, lab_gate=True, same_family=True):
        runs, reviews = [], []
        for i in range(40):
            runs.append(start("app", 100 + i, "claude", 100))
            runs.append(start("app", 200 + i, "gpt", 100))
            if i < claude_merged:
                runs.append(merged("app", 100 + i, 50))
            if i < gpt_merged:
                runs.append(merged("app", 200 + i, 50))
            if i < claude_rounds:
                runs.append(round_("app", 100 + i, "claude", 80))
            if i < gpt_rounds:
                runs.append(round_("app", 200 + i, "gpt", 80))
            reviews.append(review("app", 100 + i, "gate", "gpt-6.2-sol", "approve" if i % 2 else "request_changes", 60,
                                  " input=30000 output=1000 cached=0"))
            reviews.append(review("app", 200 + i, "gate", "hive" if lab_gate else "copilot-gemini-4-neon", "approve", 60))
            reviews.append(review("app", 200 + i, "second", "gpt-6.2-sol" if same_family else "copilot-gemini-4-neon",
                                  "request_changes" if i % 3 else "approve", 59))
        return runs, reviews

    def test_the_numbers_by_writer_and_seat(self):
        found = measured(*self.ledgers())
        self.assertEqual(found["writers"]["claude"]["tickets"], 40)
        self.assertEqual(found["writers"]["gpt"]["merged"], 20)
        self.assertEqual(found["seats"]["gate:gpt"]["by_family"]["lab"]["reviews"], 40)
        self.assertEqual(found["seats"]["second:gpt"]["reviews"], 40)
        self.assertEqual(found["cache"]["gpt-6.2-sol"], {"input": 1_200_000, "cached": 0, "reviews": 40})

    def test_each_beaten_choice_is_named(self):
        kinds = {item["kind"] for item in routingwatch.beaten(measured(*self.ledgers()))}
        self.assertEqual(kinds, {"same_family", "lab_gate", "cache"})

    def test_a_writer_that_merges_clearly_less_or_needs_more_rounds(self):
        lost = routingwatch.beaten(measured(*self.ledgers(gpt_merged=10, claude_merged=30, claude_rounds=30, gpt_rounds=5)))
        said = {item["kind"]: item["said"] for item in lost}
        self.assertIn("gpt-written tickets merged 25%", said["writer_merge"])
        self.assertIn("claude-written tickets took 0.75 fix rounds", said["writer_rounds"])

    def test_a_close_week_names_nothing(self):
        runs, reviews = self.ledgers(gpt_merged=18, claude_merged=21, lab_gate=False, same_family=False)
        reviews = [r for r in reviews if "cached=0" not in r["body"]]
        self.assertEqual(routingwatch.beaten(measured(runs, reviews)), [])

    def test_too_few_tickets_judge_nothing(self):
        runs = [start("app", 1, "gpt", 10), start("app", 2, "claude", 10), merged("app", 2, 5)]
        self.assertFalse([i for i in routingwatch.beaten(measured(runs, [])) if i["kind"].startswith("writer")])

    def test_a_gate_that_passed_a_change_on_is_counted_as_approving_it(self):
        """The ledger keeps one line a review: the second seat's, naming the gate. Until 2026-12-16 those approvals were not counted."""
        runs = [start("app", n, "gpt", 100) for n in range(1, 21)]
        reviews = [review("app", n, "second", "gpt-6.2-sol", "request_changes" if n <= 10 else "approve", 60, gate="hive") for n in range(1, 17)]
        reviews += [review("app", n, "gate", "hive", "request_changes", 60) for n in range(17, 21)]
        found = measured(runs, reviews)
        self.assertEqual(found["seats"]["gate:gpt"]["by_family"]["lab"], {"reviews": 20, "approve": 16})
        self.assertEqual(found["seats"]["second:gpt"]["reviews"], 16)
        said = {item["kind"]: item["said"] for item in routingwatch.beaten(found)}
        self.assertIn("approving 16 of 20", said["lab_gate"])

    def test_old_lines_are_out_of_the_window(self):
        runs = [start("app", 1, "gpt", 24 * 20)]
        self.assertEqual(measured(runs, [])["writers"], {})


class Check(unittest.TestCase):
    def test_a_beaten_week_files_one_ticket_in_the_control_repository(self):
        (finding,) = doctor.check_routing_evidence(week(measured(*Measure.ledgers(Measure()))))
        year, number, _ = NOW.isocalendar()
        self.assertEqual((finding.key, finding.severity, finding.action, finding.repo), (f"routing_evidence:{year}w{number:02d}", "slow", "ticket", "control"))
        self.assertIn("review.gpt_gate: frontier_first", finding.ticket_body)
        self.assertIn("## Done when", finding.ticket_body)

    def test_a_good_week_is_info_only(self):
        runs, reviews = Measure.ledgers(Measure(), lab_gate=False, same_family=False)
        reviews = [r for r in reviews if "cached=0" not in r["body"]]
        (finding,) = doctor.check_routing_evidence(week(measured(runs, reviews)))
        self.assertEqual((finding.severity, finding.action), ("info", "none"))

    def test_no_measure_no_finding(self):
        self.assertEqual(doctor.check_routing_evidence(week(None)), [])

    def test_it_is_registered_everywhere(self):
        self.assertIn("routing_evidence", schedules.DOCTOR_CHECKS)
        self.assertIn("routing_evidence", [name for name, _ in doctor.CHECKS])
        self.assertIn("routing_evidence", doctor.CONTROL_REPO_CHECKS)


if __name__ == "__main__":
    unittest.main()
