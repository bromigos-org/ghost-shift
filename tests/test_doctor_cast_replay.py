"""Replay the start cited by control#3807 through the shift doctor's cast check.

The issue supplies repo, issue, run and ghost ID, not the original comment
or timestamp. This is a reconstructed ledger marker, not a live recording.
Its format and author boundary are defined by agentlib/markers.py run_entries;
only the ledger read is replaced, with no GitHub service stand-in.
"""

import json
from pathlib import Path
import unittest
from datetime import datetime, timezone
from unittest import mock

import fake_github  # noqa: F401 (adds scripts/ to the import path)
import doctor as collector_module
from agentlib import doctor


ROOT = Path(__file__).resolve().parents[1]
TAKEN = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
START = (
    "<!-- agent-run kind=start repo=agents issue=2146 "
    "epoch=20261210T100000Z mode=new account=1 run=48283942751"
)


class CastReplay(unittest.TestCase):
    def replay(self, ghost, *, kind="start", at="2026-12-10T10:00:00Z",
               author="github-actions[bot]"):
        fields = f" ghost={ghost} ghostby=registry" if ghost is not None else ""
        comment = {"body": START.replace("kind=start", f"kind={kind}") + fields + " -->",
                   "created_at": at, "user": {"login": author}}
        collector = collector_module.Collector(None, "acme", [], TAKEN, control_repo="agents")
        with mock.patch.object(collector, "ledger", return_value=[comment]):
            lines = collector.nameless_ghost_lines()
        findings = doctor.check_nameless_ghosts({
            "nameless_ghosts": lines, "taken_at": "2026-12-10T12:00:00Z", "control_repo": "agents",
        })
        return lines, findings

    def assert_flagged(self, ghost):
        lines, findings = self.replay(ghost)
        self.assertEqual(lines, [{"repo": "agents", "issue": 2146, "run": 48283942751,
                                  "kind": "start", "ghost": ghost or "", "at": "2026-12-10T10:00:00Z"}])
        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertEqual((finding.check, finding.action, finding.repo), ("nameless_ghosts", "ticket", "agents"))
        self.assertIn("1 start line(s)", finding.summary)
        self.assertIn(f"control#2146: run 48283942751, start line, ghost {ghost or 'none'}", finding.ticket_body)

    def test_governor_voss_is_legacy_not_a_current_cast_id(self):
        with (ROOT / "ghosts/cast.json").open(encoding="utf-8") as handle:
            cast = json.load(handle)
        self.assertEqual(cast["legacy"]["governor_voss"], "release")
        self.assertNotIn("governor_voss", [g["id"] for g in cast["ghosts"]])
        self.assert_flagged("governor_voss")

    def test_recognized_cast_id_does_not_file_a_ticket(self):
        self.assertEqual(self.replay("release"), ([], []))

    def test_unknown_id_is_preserved_in_the_finding(self):
        self.assert_flagged("unknown_cast_member")

    def test_missing_id_is_reported_as_none(self):
        self.assert_flagged(None)

    def test_handover_is_checked_too(self):
        for ghost, count in (("release", 0), ("governor_voss", 1), (None, 1)):
            with self.subTest(ghost=ghost):
                lines, findings = self.replay(ghost, kind="handover")
                self.assertEqual(len(lines), count)
                self.assertEqual(len(findings), count)
                if count:
                    self.assertEqual(lines[0]["kind"], "handover")

    def test_old_untrusted_and_non_start_lines_do_not_file_tickets(self):
        for options in ({"at": "2026-12-09T11:59:59Z"},
                        {"author": "someone-else"}, {"kind": "cancel"}):
            with self.subTest(options=options):
                self.assertEqual(self.replay("governor_voss", **options), ([], []))


if __name__ == "__main__":
    unittest.main()
