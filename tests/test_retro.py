"""The weekly retro (scripts/agentlib/retro.py; docs/schedules.md "The
retro"): numbers computed by code from the ledgers and the agents' pull
requests, put above the model's summary by the file job, never written by
the model.

    python3 -m unittest discover -s tests -v
"""

import json
import os
import sys
import tempfile
import unittest
from fake_github import own_business, own_policy  # noqa: F401  (this repository's files, for what any business's hold)
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import schedule  # noqa: E402
from agentlib import config, handoff, retro, schedules  # noqa: E402

NOW = datetime(2026, 12, 4, 23, 0, tzinfo=timezone.utc)
BOT = "acme-agents[bot]"


def ago(**kwargs) -> datetime:
    return NOW - timedelta(**kwargs)


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def run(kind, repo, issue, at):
    return {"kind": kind, "repo": repo, "issue": issue, "at": at}


def review(verdict, reasons=(), at=None, error=""):
    return SimpleNamespace(verdict=verdict, reasons=list(reasons), at=at or ago(days=1), error=error)


RUNS = [run("start", "app", 1, ago(days=3)), run("handover", "app", 1, ago(days=2)), run("start", "app", 1, ago(days=1)),
        run("start", "app", 2, ago(days=2)), run("stale", "app", 2, ago(days=1)), run("start", "app", 9, ago(days=30))]
REVIEWS = [review("approve"), review("reject", ["Tests are missing for `parse()` in src/a.py"]), review("reject", ["tests are missing for 'x'"]),
           review("reject", ["Scope: touches 3 files outside the ticket"]), review("", error="gateway down"), review("approve", at=ago(days=20))]
REPOS = {"app": {
    "closed_in_last_14_days": [
        {"number": 10, "title": "Fix the parser", "author": BOT, "created_at": iso(ago(days=3)), "closed_at": iso(ago(days=2)), "merged_at": iso(ago(days=2))},
        {"number": 11, "title": "Revert \"Fix the parser\"", "author": BOT, "created_at": iso(ago(hours=30)), "closed_at": iso(ago(hours=20)),
         "merged_at": iso(ago(hours=20))},
        {"number": 12, "title": "Add a cache", "author": BOT, "created_at": iso(ago(days=4)), "closed_at": iso(ago(days=3)), "merged_at": None},
        {"number": 13, "title": "A person's change", "author": "nick", "created_at": iso(ago(days=4)), "closed_at": iso(ago(days=3)), "merged_at": iso(ago(days=3))},
        {"number": 14, "title": "Closed issue from a ghost", "author": BOT, "labels": ["from:app#10"], "created_at": iso(ago(days=2)), "closed_at": iso(ago(days=1))},
    ],
    "open_issues": [{"number": 15, "title": "Follow-up", "author": BOT, "labels": ["agent-filed", "from:app#10"], "created_at": iso(ago(days=1))}],
    "open_pull_requests": [{"number": 16, "title": "Slow one", "author": BOT, "draft": False, "created_at": iso(ago(days=5))},
                           {"number": 17, "title": "New one", "author": BOT, "draft": False, "created_at": iso(ago(days=1))}],
}}


GOOD = {"title": "Stop the parser from dropping a file's last line", "why": "The parser stops one line early when a file has no newline at the end.",
        "kind": "fix", "repo": "app", "acceptance": "A file without a final newline parses all its lines.", "size": 30, "evidence": ["src/parser.py:41"],
        "what": "The parser reads the files people upload.", "if_accepted": "A ghost fixes the parser and adds a test for it.",
        "if_declined": "Files without a final newline keep losing a line.", "risk": "Small: about 30 lines, low risk."}


def quality_inputs():
    """Five new tickets of one run: one that passed as filed, one rewritten,
    one refused for its style, one never filed for another reason, one from
    before the week; and the lead's decisions."""
    from agentlib import ghosttickets
    items = [GOOD, {**GOOD, "title": "Speed up the parser's reads", "rewritten": True}, {**GOOD, "title": "Fix parse() in src/parser.py", "what": ""},
             {**GOOD, "title": "Make the parser faster on big files"}, {**GOOD, "title": "Keep the parser's old behaviour as it was"}]
    key = lambda n: ghosttickets.key(4000, "author", n)  # noqa: E731

    def line(n, outcome, rule, at, lane=""):
        return {"key": key(n), "outcome": outcome, "rule": rule, "at": at, "block": {"lane": lane} if lane else {}}

    lines = [line(1, "propose", "size", ago(days=2), "owner"), line(2, "propose", "ghost.starts_per_day", ago(days=3), "queued"),
             line(3, "never", "style", ago(days=1)), line(4, "never", "duplicate", ago(days=1)), line(5, "propose", "size", ago(days=12), "lead")]
    requests = [{"run": 4000, "source": "author", "items": items}]
    decisions = [{"decision": "accept", "at": ago(days=1)}, {"decision": "decline", "at": ago(days=2)}, {"decision": "owner", "at": ago(days=3)},
                 {"decision": "accept", "at": ago(days=20)}]
    return lines, requests, decisions


class TicketQuality(unittest.TestCase):
    """docs/ticket-style.md: the weekly check of new tickets against the
    standard, and who decided them (docs/lead.md, "Triage")."""

    def test_the_weeks_new_tickets_against_the_standard(self):
        t = retro.ticket_quality(*quality_inputs(), NOW)
        self.assertEqual((t["new"], t["checked"], t["passed_as_filed"], t["rewritten"], t["refused"]), (4, 3, 1, 1, 1))
        self.assertEqual(t["pass_rate"], 0.33)
        self.assertFalse([r for r in t["refused_why"] if any(c.isdigit() for c in r["problem"])], "a count or a grade is not part of the reason")
        self.assertIn("the title has a file name", [r["problem"] for r in t["refused_why"]])
        self.assertEqual((t["queued"], t["coordinator"], t["lead_accepted"], t["lead_declined"], t["reached_owner"]), (1, 0, 1, 1, 2))

    def test_one_short_block_in_the_numbers(self):
        text = retro.render(retro.compute(RUNS, REVIEWS, REPOS, BOT, NOW, tickets=retro.ticket_quality(*quality_inputs(), NOW)))
        self.assertIn("| New tickets this week (the ghosts' and the jobs') | 4: 1 of 3 passed the ticket standard as filed (33%), 1 rewritten, "
                      "1 refused for style |", text)
        self.assertIn("| Who decided them | 1 queued, 0 to the coordinator, the lead accepted 1 and declined 1, 2 reached the owner |", text)
        self.assertIn("Refused for style, most often:", text)
        self.assertNotIn("New tickets this week", retro.render(retro.compute(RUNS, REVIEWS, REPOS, BOT, NOW)), "a retro from before it")
        empty = retro.render(retro.compute([], [], {}, BOT, NOW, tickets=retro.ticket_quality([], [], [], NOW)))
        self.assertIn("0: 0 of 0 passed the ticket standard as filed (n/a)", empty)


class Numbers(unittest.TestCase):
    def test_the_numbers_from_the_ledgers_and_the_pull_requests(self):
        n = retro.compute(RUNS, REVIEWS, REPOS, BOT, NOW)
        self.assertEqual(n["window"], {"since": "2026-11-20", "until": "2026-12-04", "days": 14})
        self.assertEqual((n["started"], n["attempts"]), (2, 4), "the start a month ago is outside the window")
        self.assertEqual(n["retried"], [{"ref": "app#1", "attempts": 3}])
        self.assertEqual((n["stuck_count"], n["stuck"]), (1, [{"ref": "app#2", "at": "2026-12-03"}]))
        self.assertEqual(n["reviews"], {"approve": 1, "reject": 3, "error": 1, "total": 5})
        self.assertEqual(n["rejections_by_reason"][0]["count"], 2, "the same complaint counts once, whatever path or quote it names")
        self.assertEqual((n["merged"], n["closed_unmerged"], n["merge_rate"]), (2, 1, 0.67), "a person's pull request is not counted")
        self.assertEqual(n["hours_to_merge_median"], 17.0)
        self.assertEqual((n["reverts"], n["revert_rate"]), (["app#11"], 0.5))
        self.assertEqual((sorted(n["follow_ups"]), n["follow_up_rate"]), (["app#14", "app#15"], 1.0))
        self.assertEqual(n["waiting_for_review"], [{"ref": "app#16", "days": 5}])

    def test_a_request_changes_ledger_line_counts_as_rejected(self):
        """ticket 619: the Reviews ledger writes `request_changes`, never
        `reject` (markers.VERDICTS). A line built by markers.review_marker and
        read back by markers.ledger_entries, as the retro's prepare job reads
        it, counts as one rejected review, and its reason is listed."""
        from agentlib import markers
        sha, base = "a" * 40, "b" * 40

        def line(verdict, n, reason):
            body = "\n".join([markers.review_marker(verdict, "medium" if verdict == "request_changes" else "low", sha, repo="app", issue=7, base=base,
                                                     run=1000 + n),
                               f"app, issue #7, commit {sha[:12]}: {verdict} (engine gate)", f"- {reason}"])
            return {"id": n, "user": {"login": BOT}, "body": body, "created_at": iso(ago(days=1)), "updated_at": iso(ago(days=1))}

        entries = markers.ledger_entries([line("request_changes", 1, "Tests are missing for the parser"), line("approve", 2, "fine")], BOT)
        self.assertEqual([e.verdict for e in entries], ["request_changes", "approve"], "both lines are read back from the ledger")
        n = retro.compute([], entries, {}, BOT, NOW)
        self.assertEqual(n["reviews"], {"approve": 1, "reject": 1, "error": 0, "total": 2})
        self.assertEqual(n["rejections_by_reason"], [{"reason": "tests are missing for", "count": 1}])
        self.assertIn("| Reviews | 1 approved, 1 rejected, 0 failed |", retro.render(n))

    def test_changes_to_gated_engine_paths_are_counted_apart(self):
        """The stricter path's pull requests (label agent-gated-path),
        merged by a person, are counted on a line of their own."""
        repos = {"engine": {
            "closed_in_last_14_days": [
                {"number": 30, "title": "Planner: x", "author": BOT, "labels": ["agent", "agent-gated-path"], "created_at": iso(ago(days=3)),
                 "closed_at": iso(ago(days=2)), "merged_at": iso(ago(days=2))},
                {"number": 31, "title": "Policy: y", "author": BOT, "labels": ["agent-gated-path"], "created_at": iso(ago(days=3)),
                 "closed_at": iso(ago(days=2)), "merged_at": None},
                {"number": 32, "title": "Docs", "author": BOT, "labels": ["agent"], "created_at": iso(ago(days=3)), "closed_at": iso(ago(days=2)),
                 "merged_at": iso(ago(days=2))}],
            "open_pull_requests": [{"number": 33, "title": "Review: z", "author": BOT, "labels": ["agent-gated-path"], "created_at": iso(ago(days=1))},
                                   {"number": 34, "title": "A person's", "author": "nick", "labels": ["agent-gated-path"], "created_at": iso(ago(days=1))}]}}
        n = retro.compute([], [], repos, BOT, NOW)
        self.assertEqual(n["gated"], {"merged": ["engine#30"], "closed_unmerged": ["engine#31"], "open": ["engine#33"]})
        self.assertEqual(n["merged"], 2, "and inside the totals")
        self.assertIn("| Changes to gated engine paths (a person merges) | 1 merged, 1 closed without a merge, 1 open |", retro.render(n))

    def test_no_activity_is_said_not_divided(self):
        n = retro.compute([], [], {}, BOT, NOW)
        self.assertEqual((n["merge_rate"], n["revert_rate"], n["hours_to_merge_median"]), (None, None, None))
        self.assertIn("| Merge rate | n/a |", retro.render(n))

    def test_the_rendering_is_fixed_and_complete(self):
        text = retro.render(retro.compute(RUNS, REVIEWS, REPOS, BOT, NOW))
        for words in ("## The numbers (2026-11-20 to 2026-12-04, computed from the ledgers)", "| Merge rate | 67% |", "| Reverts | 1 (50%) |",
                      "- 2 x tests are missing for", "- app#1: 3 attempts", "- app#2 (since 2026-12-03)", "- app#16: 5 days"):
            self.assertIn(words, text)


class Kind(unittest.TestCase):
    TEXT = "---\nname: Retro\nwhen: fri 15:00\ntools: [github-read]\nkind: retro\nmay_file: 3\nfile_to: tracker\n---\nThe engine's weekly retro, in short.\n"

    def test_what_a_retro_may_be(self):
        job = schedules.parse("retro", self.TEXT)
        self.assertEqual((job.kind, job.file_to), ("retro", "tracker"))
        for change in (("[github-read]", "[web]"), ("[github-read]", "[github-read, web]"), ("file_to: tracker\n", "file_to: tracker\nvisibility: public\n")):
            with self.assertRaises(schedules.ScheduleError, msg=change):
                schedules.parse("retro", self.TEXT.replace(*change))

    def test_this_repositorys_retro_loads(self):
        job = schedules.load_one(os.path.join(os.path.dirname(HERE), "schedules"), "retro") if os.path.exists(
            os.path.join(os.path.dirname(HERE), "schedules", "retro.md")) else None
        if job is None:
            self.skipTest("a copy without the retro")
        self.assertEqual((job.kind, job.may_file, job.file_to), ("retro", 3, "tracker"))

    def test_the_file_job_puts_the_numbers_above_the_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = os.path.join(tmp, "area")
            os.makedirs(os.path.join(area, "data"))
            with open(os.path.join(area, "data", retro.FILE), "w") as handle:
                json.dump(retro.compute(RUNS, REVIEWS, REPOS, BOT, NOW), handle)
            os.makedirs(os.path.join(tmp, "doctor-tar"))
            tar = os.path.join(tmp, "doctor-tar", "schedule-in.tar")
            handoff.pack(area, tar)
            with mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp, "IN_SHA256": handoff.sha256(tar)}):
                digest, notes = schedule.retro_top("The summary the model wrote.", [])
                self.assertTrue(digest.startswith("## The numbers ("))
                self.assertTrue(digest.endswith("The summary the model wrote."))
                self.assertEqual(notes, [])
            with mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp, "IN_SHA256": "0" * 64}):
                digest, notes = schedule.retro_top("The summary.", [])
                self.assertTrue(digest.startswith("**The numbers could not be read"))
                self.assertEqual(len(notes), 1)

    def test_the_prompt_says_the_numbers_are_not_the_models(self):
        cfg = own_business()
        text, _ = schedule.build_prompt(cfg, schedules.parse("retro", self.TEXT), [], NOW)
        self.assertIn("do not repeat the table or change a number", text)


if __name__ == "__main__":
    unittest.main()
