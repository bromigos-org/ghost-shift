"""An unfinished forge job log (its end line missing: the job died or is
still running) reads as known, with an empty outcome, and the module's own
text says the same (scripts/agentlib/forgejoblog.py). Its lines
come from a log a real Forgejo 15.0.13 with runner 13.3.0 wrote
(tests/forgejo_logs/failed.log)."""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from agentlib import forgejoblog  # noqa: E402


def unfinished():
    with open(os.path.join(HERE, "forgejo_logs", "failed.log"), encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    kept = [line for line in lines if "Job succeeded" not in line and "Job failed" not in line]
    assert len(kept) < len(lines), "the recorded log has an end line to take away"
    return "\n".join(kept) + "\n"


class Unfinished(unittest.TestCase):
    def test_an_unfinished_log_is_known_with_an_empty_outcome(self):
        found = forgejoblog.read(unfinished())
        self.assertTrue(found.known)
        self.assertEqual(found.outcome, "")
        self.assertEqual(found.failed_step, "")

    def test_the_module_text_says_so(self):
        text = " ".join(forgejoblog.__doc__.split())
        self.assertNotIn("unfinished or unreadable is `known: False`", text)
        self.assertNotIn("absent, unfinished", text)
        self.assertIn("An unfinished log", text)
        self.assertIn("`known: True` with an empty `outcome`", text)


if __name__ == "__main__":
    unittest.main()
