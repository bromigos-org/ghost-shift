"""The copyable company decision record supplies both replay examples."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agentlib import decisions


class DecisionTemplate(unittest.TestCase):
    def test_copyable_record_has_both_historical_pr_fields(self):
        readme = (ROOT / "docs/decisions/README.md").read_text(encoding="utf-8")
        template = readme.split("```markdown\n", 1)[1].split("\n```", 1)[0]
        filename = "20261129-000000-example.md"
        record = decisions.parse(filename, template)
        self.assertIsNotNone(record, "the copyable example must be a valid decision record")

        references = {
            "Should flag": "example-org/first-repo#101",
            "Should pass": "example-org/second-repo#202",
        }
        for label, reference in references.items():
            placeholder = f"{label}: <owner>/<repo>#<PR number>"
            with self.subTest(field=label):
                self.assertIn(placeholder, record["body"].splitlines())
            template = template.replace(placeholder, f"{label}: {reference}")

        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / filename).write_text(template, encoding="utf-8")
            company_records = decisions.read_folder(folder)
        reviewer_block, shown = decisions.sources_block(company_records, [])

        self.assertEqual(shown, [record["id"]])
        for label, reference in references.items():
            with self.subTest(reviewer_field=label):
                self.assertIn(f"{label}: {reference}", reviewer_block)
