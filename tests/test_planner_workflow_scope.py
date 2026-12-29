"""Which of a commit's workflow runs count (planner `_in_scope`): a workflow file is what
controlpaths.workflow_file says, in any of the folders a forge reads (.github, .forgejo,
.gitea), never `.github/workflows/` alone."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import planner  # noqa: E402


class WorkflowScope(unittest.TestCase):
    def test_a_retired_workflow_of_the_forge_no_longer_counts(self):
        runs = [{"path": f"{folder}/{name}.yml", "check_suite_id": n}
                for n, (folder, name) in enumerate(((".forgejo/workflows", "ci"), (".forgejo/workflows", "old"), (".gitea/workflows", "old")))]
        checks, kept = planner._in_scope([{"name": "x", "check_suite": {"id": n}} for n in range(3)], runs, planner.CheckScope({".forgejo/workflows/ci.yml"}))
        self.assertEqual((len(checks), [run["check_suite_id"] for run in kept]), (1, [0]))


if __name__ == "__main__":
    unittest.main()
