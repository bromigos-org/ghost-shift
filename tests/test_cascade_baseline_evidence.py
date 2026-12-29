"""control#6885: docs/dossiers/cascade-baseline-evidence.md is the
dated evidence record for the historical inputs of the 30-ticket cascade
baseline (control#4480). Its narrowed "Done when" asks that the record either
identify the original report, the frozen UTC window and the scoped Runs and
Accounts exports, or record each missing one with the sources checked and the
coverage dates seen. This holds the page to that shape, and to what it cites
in this repository: the files it names exist. No network, no stand-ins."""

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOC = os.path.join(ROOT, "docs", "dossiers", "cascade-baseline-evidence.md")
INPUTS = ("Original 30-ticket report", "Frozen UTC window",
          "Scoped Runs export", "Scoped Accounts export")


class EvidenceRecord(unittest.TestCase):
    def setUp(self):
        with open(DOC, encoding="utf-8") as handle:
            self.text = handle.read()

    def test_dated_and_linked(self):
        self.assertRegex(self.text, r"Recorded: \d{4}-\d{2}-\d{2} \(UTC\)")
        self.assertIn("control#4480", self.text)
        self.assertIn("control#6885", self.text)

    def test_each_input_has_a_status_and_sources(self):
        for name in INPUTS:
            row = re.search(r"^\| " + re.escape(name) + r" \| ([^|]+) \| ([^|]+) \|$",
                            self.text, re.MULTILINE)
            self.assertIsNotNone(row, f"no table row for {name}")
            status, sources = (cell.strip() for cell in row.groups())
            self.assertRegex(status, r"^(found|missing)\b", name)
            self.assertTrue(sources, f"{name} names no source checked")

    def test_coverage_dates_for_both_ledgers(self):
        stamp = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"
        for ledger in ("Runs", "Accounts"):
            self.assertRegex(self.text, rf"(?m)^\| {ledger} \| {stamp} \| {stamp} \|",
                             f"no coverage dates for {ledger}")

    def test_fixtures_not_taken_as_historical(self):
        self.assertIn("has\nnot been run against historical ledgers", self.text)
        self.assertNotIn("Verified 30 tickets", self.text)

    def test_cited_repository_files_exist(self):
        for path in set(re.findall(r"`((?:scripts|tests|docs)/[\w./-]+\.(?:py|md|json))`", self.text)):
            if path in ("docs/dossiers/cheap-drafts-cascade.md", "docs/cascade-baseline.md",
                        "scripts/cascade_sim.py"):
                continue  # named as files that never reached the default branch
            self.assertTrue(os.path.exists(os.path.join(ROOT, path)), path)


if __name__ == "__main__":
    unittest.main()
