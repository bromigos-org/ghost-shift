"""Reporting OpenCode's step limit in the work runner."""

import io
import json
from dataclasses import replace
from pathlib import Path
from unittest import mock

import test_act_and_work as fixtures
from test_opencode_cli import STANDIN


class WorkTurnLimit(fixtures.WorkBase):
    def setUp(self):
        super().setUp()
        self.remote()
        self.clone(checkout=False)
        root = Path(self.tmp.name)
        area = root / "agent-area"
        (area / "prompt.md").write_text("the prompt", encoding="utf-8")
        binary = root / "opencode"
        # The existing OpenCode fixture emits two steps. The real adapter
        # classifies them against the configured limit (test_opencode_cli.TurnLimit).
        binary.write_text(STANDIN, encoding="utf-8")
        binary.chmod(0o755)
        cfg = replace(fixtures.fx.cfg(), work_local_model="hive", work_local_layer="none")
        self.enterContext(mock.patch.object(fixtures.work.config, "load", return_value=cfg))
        self.enterContext(mock.patch.object(fixtures.work.opencode_cli, "ensure_cli", return_value=str(binary)))
        self.env(IN_FAMILY="lab", WORK_GATEWAY_KEY="x")

    def run_with_limit(self, max_turns):
        root = Path(self.tmp.name)
        (root / "agent-area" / fixtures.work.TICKET_FILE).write_text(
            json.dumps({"max_turns": max_turns}), encoding="utf-8"
        )
        output = io.StringIO()
        with mock.patch("sys.stdout", output), mock.patch.object(fixtures.runtime, "summary") as summary:
            code = fixtures.work.run()
        report = json.loads((root / "agent-run.json").read_text(encoding="utf-8"))
        return code, report, output.getvalue(), [call.args[0] for call in summary.call_args_list]

    def test_cutoff_message(self):
        _, _, log, summary = self.run_with_limit(2)
        self.assertNotIn(": finished (turns 2", log)
        self.assertIn("Round ran out of turns", log)
        self.assertIn("Round ran out of turns", "\n".join(summary))

    def test_cutoff_report(self):
        code, report, _, _ = self.run_with_limit(2)
        self.assertEqual(code, 0)
        self.assertEqual((report["harness"], report["subtype"], report["turns"]), ("opencode", "error_max_turns", "2"))
        self.assertEqual(report["outcome"], "failure")

    def test_completion_below_the_limit(self):
        code, report, log, _ = self.run_with_limit(3)
        self.assertEqual(code, 0)
        self.assertEqual((report["subtype"], report["outcome"]), ("success", "success"))
        self.assertIn(": finished (turns 2", log)
