"""CLI tests for the normalized input contract in docs/lead.md."""

from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


LEAD = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).with_name("fixtures") / "notebook"


class CompileNotebookTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.records = self.directory / "consolidation.jsonl"
        self.corrections = self.directory / "corrections.jsonl"
        self.output = self.directory / "notebook.md"
        for path in (self.records, self.corrections):
            path.write_bytes((FIXTURE / path.name).read_bytes())

    def compile(self, output=None):
        return subprocess.run(
            [
                sys.executable, str(LEAD / "compile_notebook.py"),
                "--consolidation", str(self.records),
                "--corrections", str(self.corrections),
                "--output", str(output or self.output),
            ],
            capture_output=True,
            text=True,
        )

    def assert_compiles(self):
        result = self.compile()
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.output.read_text(encoding="utf-8")

    def test_versioned_notebook_from_fixture(self):
        notebook = self.assert_compiles()
        lines = notebook.splitlines()
        self.assertTrue(190 <= len(lines) <= 210, len(lines))
        self.assertRegex(lines[2], r"^Version: v1-[0-9a-f]{64}$")
        sections = re.split(r"^## ", notebook, flags=re.MULTILINE)[1:]
        self.assertEqual(len(sections), 4)
        for section, heading, text in zip(
            sections,
            ("Owner profile", "Standing orders", "Policy summary", "Open commitments index"),
            ("Prefers a weekly Archive summary", "Review Archive changes before release",
             "Archive changes require a review", "Prepare the next Archive brief"),
        ):
            self.assertTrue(section.startswith(heading + "\n"))
            self.assertIn(f"- {text}\n", section)
        self.assertNotIn("prefers written updates for Archive", notebook)
        self.assertNotIn("Confirm the Archive review date", notebook)
        self.assertEqual(self.assert_compiles(), notebook)

        with self.corrections.open("a", encoding="utf-8") as corrections:
            corrections.write('{"id":"owner_profile-1","text":"Prefers monthly summaries"}\n')
        changed = self.assert_compiles()
        self.assertNotEqual(changed.splitlines()[2], lines[2])
        self.assertIn("- Prefers monthly summaries\n", changed)
        self.assertNotIn("Prefers a weekly Archive summary", changed)

    def test_rejects_out_of_budget_without_replacing_notebook(self):
        notebook = self.assert_compiles()
        records = self.records.read_text(encoding="utf-8").splitlines(keepends=True)
        extra = [
            f'{{"id":"extra-{i}","section":"standing_order","text":"Keep the review current"}}\n'
            for i in range(20)
        ]
        for rows in (records[:10], records + extra):
            with self.subTest(rows=len(rows)):
                self.records.write_text("".join(rows), encoding="utf-8")
                self.corrections.write_text("", encoding="utf-8")
                result = self.compile()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("190-210 lines", result.stderr)
                self.assertEqual(self.output.read_text(encoding="utf-8"), notebook)

    def test_rejects_invalid_normalized_records(self):
        for row, error in (
            ('{"id":"extra","section":"chat","text":"Ignored"}', "unknown section"),
            ('{"id":"extra","section":"owner_profile","text":7}', "single-line text"),
            ('{"id":"extra","section":"owner_profile","text":"a\\nb"}', "single-line text"),
            ('{"id":"extra","section":"owner_profile","text":"x","source":"chat"}', "fields"),
            ('{"id":"extra","section":"owner_profile"}', "fields"),
            ('{"id":"extra","id":"another","section":"owner_profile","text":"x"}', "duplicate field"),
            ('{"id":"owner_profile-1","section":"owner_profile","text":"x"}', "duplicate record"),
        ):
            with self.subTest(row=row):
                self.records.write_bytes((FIXTURE / self.records.name).read_bytes())
                with self.records.open("a", encoding="utf-8") as records:
                    records.write(row + "\n")
                result = self.compile()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)
                self.assertFalse(self.output.exists())

    def test_rejects_unknown_correction_target(self):
        self.corrections.write_text('{"id":"missing","text":null}\n', encoding="utf-8")
        result = self.compile()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown record", result.stderr)
        self.assertFalse(self.output.exists())

    def test_output_cannot_replace_an_input(self):
        original = self.records.read_bytes()
        result = self.compile(self.records)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("output must differ", result.stderr)
        self.assertEqual(self.records.read_bytes(), original)
