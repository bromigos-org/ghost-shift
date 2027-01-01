"""Path matching in the standalone per-file lookup (control#2781).

A finding's recorded `path` and a touched path name the same file when they
are equal once a leading `./` is dropped from each; nothing else is removed,
so a dotted name (`.env`, `.github/...`) or a parent step (`../`) is kept.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from agentlib.file_review_history import matching_findings


class PathMatchingTests(unittest.TestCase):
    def test_leading_dot_slash_is_dropped_on_both_sides(self):
        recorded = {"path": "./scripts/work.py", "reason": "r1"}
        plain = {"path": "scripts/work.py", "reason": "r2"}
        twice = {"path": "././scripts/work.py", "reason": "r3"}
        findings = [recorded, plain, twice]
        self.assertEqual(matching_findings(["scripts/work.py"], findings), findings)
        self.assertEqual(matching_findings(["./scripts/work.py"], findings), findings)

    def test_dockerfile_at_the_root(self):
        root = {"path": "./Dockerfile", "reason": "r1"}
        bare = {"path": "Dockerfile", "reason": "r2"}
        nested = {"path": "docker/Dockerfile", "reason": "r3"}
        variant = {"path": "Dockerfile.dev", "reason": "r4"}
        findings = [root, nested, bare, variant]
        self.assertEqual(matching_findings(["Dockerfile"], findings), [root, bare])
        self.assertEqual(matching_findings(["./Dockerfile"], findings), [root, bare])

    def test_unrelated_paths_do_not_match(self):
        findings = [
            {"path": "vendor/scripts/work.py"},
            {"path": "scripts/work.py.bak"},
            {"path": "work.py"},
            {"path": "./work.py"},
            {"path": "scripts/work"},
            {"path": "./"},
            {"path": "."},
            {"path": None},
            {"path": 12},
        ]
        self.assertEqual(matching_findings(["scripts/work.py", "./"], findings), [])

    def test_leading_dot_slash_preserves_interior_segments(self):
        recorded = {"path": "./docker/Dockerfile"}
        interior_dot = {"path": "docker/./Dockerfile"}
        interior_parent = {"path": "docker/../docker/Dockerfile"}
        findings = [interior_dot, recorded, interior_parent]

        self.assertEqual(matching_findings(["docker/Dockerfile"], findings), [recorded])

    def test_dotted_prefixes_are_kept(self):
        env = {"path": ".env"}
        dotted_env = {"path": "./.env"}
        github = {"path": "./.github/workflows/ci.yml"}
        findings = [{"path": "env"}, env, dotted_env, {"path": "github/workflows/ci.yml"}, github,
                    {"path": "../Dockerfile"}, {"path": ".Dockerfile"}, {"path": "..Dockerfile"}]
        self.assertEqual(matching_findings([".env"], findings), [env, dotted_env])
        self.assertEqual(matching_findings([".github/workflows/ci.yml"], findings), [github])
        self.assertEqual(matching_findings(["Dockerfile"], findings), [])
        self.assertEqual(matching_findings(["env", "github/workflows/ci.yml"], findings),
                         [{"path": "env"}, {"path": "github/workflows/ci.yml"}])


if __name__ == "__main__":
    unittest.main()
