"""A company's own rule for agents' pull requests (ticket 461,
agentlib/orgrule.py; docs/how-it-works.md, "A company's own rule for pull
requests"). NORTHWIND's organisation refuses any agent pull request over 1,000
changed lines (lock files left out, generated and golden files counted) and
any that touches workflows, instruction files or a migrations folder; the
engine did not know, and published changes that rule fails for good."""

import dataclasses
import unittest

import fake_github as fx
from fake_github import FakeGitHub, NOW

from agentlib import config, orgrule, planner, preflight

RULE = """org_pr_rule:
  name: "the organisation's rule for agent pull requests"
  changed_by: "the owner, in the organisation's rulesets"
  max_changed_lines: 1000
  leaves_out: ["*.lock", "package-lock.json", "pnpm-lock.yaml"]
  protected_paths: [".github/**", "CLAUDE.md", "AGENTS.md", "**/migrations/**"]
"""
TREE = ["src/parser.py", "tests/test_parser.py", "CLAUDE.md", "supabase/migrations/001_init.sql"]


def rule_cfg(text=RULE):
    return config.parse(fx.BUSINESS + text)


class Settings(unittest.TestCase):
    def test_declared_in_business_yml(self):
        rule = rule_cfg().org_pr_rule
        self.assertEqual((rule.name, rule.changed_by, rule.max_changed_lines), ("the organisation's rule for agent pull requests",
                                                                                "the owner, in the organisation's rulesets", 1000))
        self.assertEqual(rule.protected_paths, (".github/**", "CLAUDE.md", "AGENTS.md", "**/migrations/**"))
        self.assertIsNone(fx.cfg().org_pr_rule, "a company without one: nothing changes")

    def test_a_wrong_block_stops_the_configuration(self):
        for bad in ('org_pr_rule:\n  name: "x"\n  changed_by: "the owner"\n  max_changed_lines: 1000\n',
                    'org_pr_rule:\n  name: "the rule"\n  max_changed_lines: 1000\n',
                    'org_pr_rule:\n  name: "the rule"\n  changed_by: "the owner"\n',
                    'org_pr_rule:\n  name: "the rule"\n  changed_by: "the owner"\n  max_changed_lines: 5\n',
                    'org_pr_rule:\n  name: "the rule"\n  changed_by: "the owner"\n  protected_paths: ["../x"]\n',
                    'org_pr_rule:\n  name: "the rule"\n  changed_by: "the owner"\n  max_changed_lines: 1000\n  colour: red\n'):
            with self.assertRaises(config.ConfigError, msg=bad):
                rule_cfg(bad)

    def test_the_size_check_estimates_against_the_stricter_limit(self):
        self.assertEqual(fx.cfg().max_lines(), 1000)
        self.assertEqual(rule_cfg(RULE.replace("max_changed_lines: 1000", "max_changed_lines: 400")).max_lines(), 400)
        self.assertEqual(rule_cfg(RULE.replace("max_changed_lines: 1000", "max_changed_lines: 4000")).max_lines(), 1000, "the engine's own is stricter")
        self.assertEqual(rule_cfg(RULE.replace("  max_changed_lines: 1000\n", "")).max_lines(), 1000, "a rule with no line limit")


class TheRule(unittest.TestCase):
    def setUp(self):
        self.rule = rule_cfg().org_pr_rule

    def test_what_it_protects(self):
        for path in (".github/workflows/ci.yml", ".github/CODEOWNERS", "CLAUDE.md", "AGENTS.md", "supabase/migrations/002_add.sql", "db/migrations/x.sql"):
            self.assertTrue(orgrule.protected(self.rule, path), path)
        for path in ("src/parser.py", "docs/migrations.md", "src/CLAUDE.md.bak"):
            self.assertEqual(orgrule.protected(self.rule, path), "", path)
        self.assertEqual(orgrule.protected(None, "CLAUDE.md"), "")

    def test_it_counts_every_line_but_what_it_leaves_out(self):
        per_file = [("src/api.gen.go", 900), ("tests/golden/out.json", 200), ("package-lock.json", 5000), ("web/yarn.lock", 300), ("src/a.py", 20)]
        self.assertEqual(orgrule.counted_lines(self.rule, per_file), 1120, "generated and golden files count; lock files do not")
        lines, why = orgrule.too_large(self.rule, per_file)
        self.assertEqual(lines, 1120)
        self.assertIn("too large: split the task (1120 changed lines; the limit is 1000, set by the organisation's rule for agent pull requests", why)
        self.assertIn("the owner, in the organisation's rulesets can change that rule", why)
        self.assertTrue(preflight.is_too_large(why), "the pre-start check reads it back like the engine's own")
        self.assertEqual(orgrule.too_large(self.rule, per_file[2:])[1], "")
        self.assertEqual(orgrule.too_large(None, per_file), (0, ""))

    def test_a_refusal_names_the_organisation_s_rule_and_the_pre_start_check_reads_it_back(self):
        reason = orgrule.refusal(self.rule, "supabase/migrations/002_add.sql", "**/migrations/**")
        self.assertIn("which the organisation's rule for agent pull requests protects", reason)
        self.assertNotIn("agent-may-edit", reason)
        self.assertEqual(preflight.refused_paths([reason]), ["supabase/migrations/002_add.sql"])
        self.assertTrue(preflight.is_stop(reason))


class BeforeAStart(unittest.TestCase):
    def setUp(self):
        self.rule = rule_cfg().org_pr_rule
        self.exists = lambda path: path in TREE  # noqa: E731

    def test_guarded_names_the_rule_and_no_line_opens_it(self):
        why, openable = preflight.guarded("CLAUDE.md", "app", fx.CONTROL, self.rule)
        self.assertFalse(openable)
        self.assertIn("the organisation's rule for agent pull requests protects it", why)
        self.assertIn("the owner, in the organisation's rulesets can change that rule", why)
        self.assertEqual(preflight.guarded("src/parser.py", "app", fx.CONTROL, self.rule), ("", False))
        self.assertTrue(preflight.guarded("CLAUDE.md", "app", fx.CONTROL)[1], "without the rule: a steering file a line opens, as before")

    def test_a_ticket_naming_a_protected_path_is_held_even_for_a_new_file(self):
        text = "Add supabase/migrations/002_add_plan.sql for the new column, and read it in src/parser.py."
        (held,) = preflight.named(text, "app", fx.CONTROL, self.exists, org_rule=self.rule)
        self.assertEqual((held["path"], held["openable"]), ("supabase/migrations/002_add_plan.sql", False))
        self.assertEqual(preflight.named(text, "app", fx.CONTROL, self.exists), [], "without the rule a new file is free")
        self.assertEqual(preflight.named(text, "app", fx.CONTROL, self.exists, opened=("supabase/migrations/002_add_plan.sql",), org_rule=self.rule)[0]["path"],
                         "supabase/migrations/002_add_plan.sql", "no line opens it")

    def test_the_planner_holds_it_with_one_card_naming_the_rule(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.trees = {"app": TREE}
        gh.add_issue("app", 7, labels=("agent-ready",))
        gh.items["app"][-1].update(title="Add the plan column", body="Add supabase/migrations/002_add_plan.sql and read it in src/parser.py.")
        cfg = dataclasses.replace(fx.cfg(), org_pr_rule=self.rule)
        p = planner.build_plan(cfg, gh, NOW, 2)
        self.assertEqual([a for a in p["actions"] if a["type"] == "work"], [], "no run is spent on a change the organisation refuses")
        (wait,) = [w for w in p["waiting"] if w.get("number") == 7]
        self.assertIn("the organisation's rule for agent pull requests protects it", wait["why"])
        self.assertIn("can change that rule", wait["why"])
        # Without the rule it starts as before.
        self.assertEqual([a["issue"] for a in planner.build_plan(fx.cfg(), gh, NOW, 2)["actions"] if a["type"] == "work"], [7])


if __name__ == "__main__":
    unittest.main()
