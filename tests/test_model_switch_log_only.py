"""The model-switch report is log-only: no engine code imports
it, so live routing (planner.py, the writer choice) and cross-family review
never read its counts. Only its own CLI, scripts/model_switch_report.py, may."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_model_switch_report import SINCE, UNTIL, markers, sample

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def imports_report(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(
            alias.name.split(".")[-1] == "modelswitch" for alias in node.names
        ):
            return True
        if isinstance(node, ast.ImportFrom) and (
            (node.module or "").split(".")[-1] == "modelswitch"
            or any(alias.name == "modelswitch" for alias in node.names)
        ):
            return True
    return False


class LogOnly(unittest.TestCase):
    def test_cli_reports_from_local_exports_without_changing_them(self):
        ledgers = sample()
        with tempfile.TemporaryDirectory() as folder:
            runs = Path(folder) / "runs.json"
            accounts = Path(folder) / "accounts.json"
            exports = {runs: json.dumps(ledgers.runs), accounts: json.dumps(ledgers.accounts)}
            for path, contents in exports.items():
                path.write_text(contents, encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-B", str(SCRIPTS / "model_switch_report.py"),
                 "--runs", str(runs), "--accounts", str(accounts),
                 "--since", markers.iso(SINCE), "--until", markers.iso(UNTIL), "--json"],
                cwd=folder, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["totals"]["avoidable"]["excess"], 450_000)
            self.assertEqual(set(Path(folder).iterdir()), set(exports))
            for path, contents in exports.items():
                self.assertEqual(path.read_text(encoding="utf-8"), contents)

    def test_no_engine_code_imports_the_report(self):
        readers = {
            path.relative_to(SCRIPTS).as_posix()
            for path in SCRIPTS.rglob("*.py")
            if imports_report(ast.parse(path.read_bytes(), filename=str(path)))
        }
        self.assertEqual(readers, {"model_switch_report.py"}, "only the log-only CLI should import the report")


if __name__ == "__main__":
    unittest.main()
