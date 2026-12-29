"""One synthetic weekly correction through agentlib/corrections.py, end to
end (ticket 2822, control#3836): a week of Reviews-ledger lines, the
snapshot's closed pull requests and one decision record go in, and the
whole `_corrections.json` the weekly job writes (scripts/schedule.py, the
`corrections` kind) is checked against the expected value.

Nothing here is a hand-made stand-in for what the job reads: the ledger
lines are written with the engine's own `markers.review_marker` and read
back with `markers.ledger_entries` (as the job does, scripts/schedule.py
`corrections`), the snapshot's items are made from GitHub-shaped issues by
the snapshot's own `_item`, and the record is parsed by `decisions.parse`.
No real data is read and no deployment wiring is touched."""

from __future__ import annotations

import json
import re
import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path, as for every test here)

from agentlib import corrections, decisions, markers
from agentlib.github import ACTIONS_BOT

import schedule as schedule_script

NOW = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
LEDGER_BOT = ACTIONS_BOT  # the ledger's author, as the job reads it (scripts/schedule.py `corrections`)
GHOST = "acme-agent[bot]"
CLOSED = f"closed_in_last_{schedule_script.SNAPSHOT_DAYS}_days"

RECORD = """# 20261210-090000 — Migrations keep their indexes

Status: accepted (the coordinator, 2026-12-10)

Migrations keep the indexes they touch.

A migration may drop an index only when it recreates it in the same change.

Where it lives: docs/migrations.md.
"""

MIGRATION = "The migration drops the index users_email_idx and never recreates it."
MIGRATION_AGAIN = "The migration drops the index users_email_idx without recreating it."


def ledger_line(repo, issue, sha, verdict, reasons, days_ago, engine="gate", error="", round_=0):
    """One comment of the Reviews ledger, as the engine writes it: the hidden
    marker, the visible row naming the engine, one `- ` line a reason."""
    body = markers.review_marker(verdict, "medium", sha, repo=repo, issue=issue, error=error, round_=round_)
    body += f"\nVerdict: {verdict} (engine {engine})\n" + "".join(f"- {reason}\n" for reason in reasons)
    at = markers.iso(NOW - timedelta(days=days_ago))
    return {"user": {"login": LEDGER_BOT}, "body": body, "created_at": at, "updated_at": at}


def pull(number, title, author, merged_days_ago, closed_days_ago=None):
    """A closed pull request as GitHub's issues API lists it (the snapshot's input)."""
    merged = markers.iso(NOW - timedelta(days=merged_days_ago)) if merged_days_ago is not None else None
    closed = markers.iso(NOW - timedelta(days=merged_days_ago if closed_days_ago is None else closed_days_ago))
    return {"number": number, "title": title, "user": {"login": author}, "labels": [], "created_at": closed, "updated_at": closed,
            "closed_at": closed, "html_url": f"https://github.invalid/pull/{number}", "assignees": [], "comments": 0,
            "body": "", "draft": False, "pull_request": {"merged_at": merged}}


def the_week():
    comments = [
        # In the window: the same finding on two tickets (a repeat), each also a request for changes.
        ledger_line("site", 9, "b" * 40, "request_changes", [MIGRATION], days_ago=3, engine="second"),
        ledger_line("app", 7, "a" * 40, "request_changes",
                    ["[new] " + MIGRATION_AGAIN, "Add a test for the rollback.", "[20261210-090000.2 misled] The record said nothing about recreating."],
                    days_ago=2, round_=1),
        # An approval: no signal, but its clause mark counts.
        ledger_line("app", 8, "c" * 40, "approve", ["[20261210-090000.1 helped] Kept the index."], days_ago=1),
        # Exactly at the window's start: still in.
        ledger_line("app", 13, "f" * 40, "request_changes", ["Edge of the week."], days_ago=7),
        # Before the window: neither a signal nor part of the repeat, and its mark is not counted.
        ledger_line("app", 10, "d" * 40, "request_changes", [MIGRATION_AGAIN, "[20261210-090000.2 misled] old"], days_ago=8),
        # A system error's verdict (the checks failed): not a correction, its mark not counted.
        ledger_line("app", 11, "e" * 40, "request_changes", [MIGRATION, "[20261210-090000.3 misled] checks"], days_ago=1, engine="checks", error="checks"),
    ]
    snapshot = {
        "app": {CLOSED: [schedule_script._item(p, trusted=True) for p in (
            pull(30, 'Revert "Fast path"', GHOST, merged_days_ago=2),
            pull(31, "Revert the docs move", "dana", merged_days_ago=1),
            pull(32, "Revert an old thing", GHOST, merged_days_ago=10),
            pull(33, "Revert never merged", GHOST, merged_days_ago=None, closed_days_ago=1),
            pull(34, "Fix the fast path", GHOST, merged_days_ago=1),
        )]},
        "site": {CLOSED: []},
    }
    return markers.ledger_entries(comments, LEDGER_BOT), snapshot, [decisions.parse("20261210-090000-migrations.md", RECORD)]


EXPECTED_SIGNALS = [
    {"kind": "repeat", "finding": MIGRATION, "tickets": ["app#7", "site#9"], "count": 2},
    {"id": "revert:app#30", "kind": "revert", "repo": "app", "pr": 30, "title": 'Revert "Fast path"', "by_bot": True, "at": "2026-12-16"},
    {"id": "revert:app#31", "kind": "revert", "repo": "app", "pr": 31, "title": "Revert the docs move", "by_bot": False, "at": "2026-12-17"},
    {"id": "rc:app#13:" + "f" * 12, "kind": "request_changes", "repo": "app", "issue": 13, "sha": "f" * 40, "by": "gate", "round": 0,
     "at": "2026-12-11", "finding": "Edge of the week.", "more": []},
    {"id": "rc:site#9:" + "b" * 12, "kind": "request_changes", "repo": "site", "issue": 9, "sha": "b" * 40, "by": "second", "round": 0,
     "at": "2026-12-15", "finding": MIGRATION, "more": []},
    {"id": "rc:app#7:" + "a" * 12, "kind": "request_changes", "repo": "app", "issue": 7, "sha": "a" * 40, "by": "gate", "round": 1,
     "at": "2026-12-16", "finding": MIGRATION_AGAIN,
     "more": ["Add a test for the rollback.", "[20261210-090000.2 misled] The record said nothing about recreating."]},
]


class WeeklyCorrection(unittest.TestCase):
    def test_one_synthetic_week_gives_the_expected_corrections(self):
        reviews, snapshot, records = the_week()
        found = corrections.collect(reviews, snapshot, GHOST, NOW, records=records)
        # As the job writes it (`write_json`): it survives JSON unchanged.
        self.assertEqual(json.loads(json.dumps(found)), found)
        repeat_id = found["signals"][0].pop("id")
        self.assertRegex(repeat_id, re.compile(r"^repeat:[0-9a-f]{10}$"))
        self.assertEqual(found, {
            "window": {"since": "2026-12-11", "until": "2026-12-18", "days": 7},
            "signals": EXPECTED_SIGNALS,
            "counts": {"repeat": 1, "revert": 2, "request_changes": 3},
            "more": 0,
            "attributions": ["knowledge_gap", "procedure_flaw", "ambiguity", "model_error"],
            "clauses": [
                {"id": "20261210-090000.2", "helped": 0, "misled": 1,
                 "text": "A migration may drop an index only when it recreates it in the same change."},
                {"id": "20261210-090000.1", "helped": 1, "misled": 0, "text": "Migrations keep the indexes they touch."},
            ],
        })

    def test_the_same_week_without_the_records_has_no_clauses(self):
        reviews, snapshot, _records = the_week()
        found = corrections.collect(reviews, snapshot, GHOST, NOW)
        self.assertNotIn("clauses", found)
        self.assertEqual(found["counts"], {"repeat": 1, "revert": 2, "request_changes": 3})

    def test_a_week_later_the_corrections_are_gone(self):
        reviews, snapshot, records = the_week()
        found = corrections.collect(reviews, snapshot, GHOST, NOW + timedelta(days=8), records=records)
        self.assertEqual((found["signals"], found["counts"], found["clauses"]), ([], {"repeat": 0, "revert": 0, "request_changes": 0}, []))


if __name__ == "__main__":
    unittest.main()
