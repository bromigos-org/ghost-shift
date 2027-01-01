"""The export review checklist (docs/lead-eval-export-checklist.md, ticket 3057
as narrowed on 2026-12-22): what must be recorded before the lead's intake
log becomes an evaluation set. It covers the approved source, the approval
reference, labels for both intake readings, de-identification and the
internal destination; it keeps the export inside the company (CR-16, CR-61);
its record is empty, and it holds no intake data. The intents it labels with
must be the lead's own. No network."""

from __future__ import annotations

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "lead"))

import lead  # noqa: E402

DOC = os.path.join(ROOT, "docs", "lead-eval-export-checklist.md")
LEAD_DOC = os.path.join(ROOT, "docs", "lead.md")


def read(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def section(text: str, heading: str) -> str:
    """The body of a `## ` section, up to the next one."""
    found = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if found is None:
        raise AssertionError(f"no section {heading!r}")
    return found.group(1)


def rows(body: str) -> list[str]:
    """The first cell of each table row, header and rule left out."""
    cells = []
    for line in body.splitlines():
        if line.startswith("| ") and not line.startswith("| ---"):
            cells.append(line.split("|")[1].strip())
    return cells[1:] if cells else []


def record(text: str) -> dict:
    block = re.search(r"^## 6\. The record\n.*?```text\n(.*?)```", text, re.M | re.S)
    if block is None:
        raise AssertionError("no record block")
    fields = {}
    for line in block.group(1).splitlines()[1:]:
        name, sep, value = line.partition(":")
        if not sep:
            raise AssertionError(f"record line without a field: {line!r}")
        fields[name.strip()] = value.strip()
    return fields


class Covers(unittest.TestCase):
    def setUp(self):
        self.text = read(DOC)

    def test_every_part_the_ticket_names_has_its_section_and_lines(self):
        for heading, ids in (("1. Approved source", ["S1", "S2", "S3", "S4", "S5", "S6"]),
                             ("2. Approval reference", ["A1", "A2", "A3", "A4"]),
                             ("4. De-identification checks", ["D1", "D2", "D3", "D4", "D5", "D6", "D7"]),
                             ("5. Internal destination", ["T1", "T2", "T3", "T4"])):
            self.assertEqual(rows(section(self.text, heading)), ids, heading)

    def test_both_readings_are_labelled_against_one_persons_label(self):
        body = section(self.text, "3. Labels for both intake readings")
        fields = rows(body)
        for field in ("`expected.intent`", "`local.intent`, `frontier.intent`", "`local.correct`, `frontier.correct`", "`agreed`", "`labelled_by`"):
            self.assertIn(field, fields)
        self.assertIn("L4", fields)
        self.assertIn("trust-baseline", body, "fixtures are never baseline evidence")

    def test_the_intents_are_the_leads_own(self):
        line = re.search(r"^Intents: (.*)\.$", section(self.text, "3. Labels for both intake readings"), re.M)
        self.assertIsNotNone(line)
        self.assertEqual(tuple(re.findall(r"`([a-z]+)`", line.group(1))), lead.INTENTS)

    def test_it_keeps_the_export_inside_the_company(self):
        for rule in ("CR-16", "CR-61", "CR-8"):
            self.assertIn(rule, self.text)
        destination = section(self.text, "5. Internal destination")
        self.assertIn("never a public repository", destination)
        self.assertIn("Nothing leaves the company", destination)

    def test_raw_intake_text_is_refused(self):
        self.assertIn("carries no raw intake text", section(self.text, "4. De-identification checks"))


class Empty(unittest.TestCase):
    def setUp(self):
        self.text = read(DOC)

    def test_every_record_field_is_empty(self):
        fields = record(self.text)
        self.assertGreaterEqual(len(fields), 15)
        for name in ("approved by", "approval reference", "destination", "source sha256", "labelled by", "de-identification checked by"):
            self.assertIn(name, fields)
        self.assertEqual({k: v for k, v in fields.items() if v}, {}, "nothing is recorded until a founder approves an export")

    def test_no_intake_data_is_in_it(self):
        for pattern in (r'"event":\s*"(intake|outcome|resolution)"', r'intake_id"?\s*[:=]\s*"?[0-9a-f]{6,}', r'request_id"?\s*[:=]\s*"?[0-9a-f]{6,}',
                        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", r"\b\d{1,3}(\.\d{1,3}){3}\b", r"[\w.+-]+@[\w-]+\.[\w.]+"):
            self.assertIsNone(re.search(pattern, self.text), pattern)

    def test_the_leads_page_points_to_it(self):
        self.assertIn("(lead-eval-export-checklist.md)", read(LEAD_DOC))


class Helpers(unittest.TestCase):
    """The helpers refuse what they should, so the checks above are not hollow."""

    def test_a_filled_field_is_seen(self):
        filled = "## 6. The record\n\n```text\nExport review record\nbusiness: Acme\napproved by:\n```\n"
        self.assertEqual(record(filled), {"business": "Acme", "approved by": ""})

    def test_a_missing_section_fails(self):
        with self.assertRaises(AssertionError):
            section("## 1. Approved source\n", "5. Internal destination")


if __name__ == "__main__":
    unittest.main()
