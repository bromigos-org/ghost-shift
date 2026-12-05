"""`kind_scopes` in policy.yml (docs/lead.md, "policy.yml"): a kind that
starts by itself only in its repositories and only for its paths (a theme
template for one tool). No network."""

import unittest

import fake_github as fx
from fake_github import NOW

from agentlib import policy as policies
from test_ghost_tickets import POLICY

SCOPED = POLICY.replace("kinds: [fix, test, docs, chore, ci-fix, research]", "kinds: [fix, test, docs, chore, ci-fix, research, theme]") + """
kind_scopes:
  theme:
    repos: [app]
    paths: ["theme/templates/*.tpl", "docs/theming.md", "tests/theme_*.rs"]
"""


def request(repo="app", paths=("theme/templates/foot.ini.tpl", "tests/theme_foot.rs", "docs/theming.md"), kind="theme"):
    return {"request_id": "a" * 32, "business": "acme", "kind": kind, "repo": repo, "title": "Theme foot from the active world", "body": "Why.",
            "paths": list(paths), "size": 60, "source": {"intake_id": "b" * 32, "provenance": "schedule_filed", "quote": "Why."},
            "agreement": "agreed", "decided_at": "2026-11-30T00:00:00Z"}


def counters():
    return policies.Counters(autostart=True, today=NOW.date(), repo_in_scope=True, repo_has_checks=True, repo_private=True)


class KindScopes(unittest.TestCase):
    def setUp(self):
        self.policy = policies.parse(SCOPED.replace("provenance: [owner_verified, ghost_filed]", "provenance: [owner_verified, ghost_filed, schedule_filed]"))

    def test_inside_its_scope_it_starts(self):
        self.assertEqual(policies.check(request(), fx.cfg(), self.policy, counters()), ("start", "start_alone.theme"))

    def test_another_repository_or_a_path_outside_proposes(self):
        self.assertEqual(policies.check(request(repo="site"), fx.cfg(), self.policy, counters()), ("propose", "kind_scopes.theme"))
        self.assertEqual(policies.check(request(paths=("theme/templates/foot.ini.tpl", "src/main.rs")), fx.cfg(), self.policy, counters()),
                         ("propose", "kind_scopes.theme"))
        self.assertEqual(policies.check(request(kind="fix", paths=("src/main.rs",)), fx.cfg(), self.policy, counters())[0], "start",
                         "other kinds are not held to it")

    def test_the_section_is_strict(self):
        for bad in ("kind_scopes:\n  theme:\n    repos: [app]\n", "kind_scopes:\n  theme:\n    repos: [app]\n    paths: []\n",
                    "kind_scopes:\n  theme:\n    repos: [app]\n    paths: [x]\n    extra: 1\n", "kind_scopes:\n  Theme!:\n    repos: [app]\n    paths: [x]\n"):
            with self.assertRaises(policies.PolicyError, msg=bad):
                policies.parse(POLICY + bad)


if __name__ == "__main__":
    unittest.main()
