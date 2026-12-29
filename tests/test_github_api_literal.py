"""GitHub's API is GitHub's own address (agentlib/github.py `API`), never
GITHUB_API_URL: a job on the lab forge has that variable set to the forge's
API, so a GitHub token would be sent to the forge. This fails when a new use
of it appears in the engine's code; a use that truly means "the server this
job runs on", or a person's own tool, goes on the list below with its reason."""
from __future__ import annotations

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# path -> why it may read GITHUB_API_URL
ALLOWED = {
    "scripts/hub_total.py": "a person's command-line tool, run by hand; its test points it at a local fake",
    "scripts/agentlib/github.py": "names it only to say it is never GitHub's address (beside `API`)",
    "scripts/tested_tree.py": "this run's own workflow runs, in the repository and on the server the run is on (with its own token)",
}


class GitHubApiLiteral(unittest.TestCase):
    def test_no_engine_code_takes_githubs_api_from_the_runner(self):
        found = []
        for top in ("scripts", "broker"):
            for folder, dirs, files in os.walk(os.path.join(ROOT, top)):
                dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__", "node_modules")]
                for name in files:
                    if not name.endswith(".py"):
                        continue
                    path = os.path.relpath(os.path.join(folder, name), ROOT)
                    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
                        if "GITHUB_API_URL" in handle.read() and path not in ALLOWED:
                            found.append(path)
        self.assertEqual(found, [], "use agentlib/github.py `API` (GitHub's own address), never GITHUB_API_URL, "
                                    "which a job on the lab forge has set to the forge's")

    def test_the_constants_are_githubs(self):
        import sys
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        from agentlib import github
        self.assertEqual((github.WEB, github.API), ("https://github.com", "https://api.github.com"))
        from unittest import mock
        with mock.patch.dict(os.environ, {"GITHUB_API_URL": "https://forge.example/api/v1"}):
            self.assertEqual(github.api(), "https://api.github.com", "the runner's variable is never GitHub's address")
        # No environment variable moves it, whatever its name (a step could set one for later steps).
        with mock.patch.dict(os.environ, {"AGENTS_TEST_GITHUB_API": "http://127.0.0.1:9", "GITHUB_API": "http://127.0.0.1:9"}):
            self.assertEqual(github.api(), "https://api.github.com")
        with mock.patch.object(github, "_test_api", "http://127.0.0.1:9"):
            self.assertEqual(github.api(), "http://127.0.0.1:9", "a test's own server, in its own process")


if __name__ == "__main__":
    unittest.main()
