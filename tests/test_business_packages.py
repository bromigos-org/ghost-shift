"""Run the conversation ingestion suite from the existing CI unit job."""

import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class ConversationIngestion(unittest.TestCase):
    @unittest.skipUnless((ROOT / "agents").is_dir(), "engine copies omit business packages")
    def test_conversation_ingestion_suite(self):
        run = subprocess.run(
            [sys.executable, "-m", "unittest", "agents.conversations.test_ingest"],
            cwd=ROOT, capture_output=True, text=True, timeout=240,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
