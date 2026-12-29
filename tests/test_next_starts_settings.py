"""The last plan's next starts are held back only by a change to what a start
depends on (config.py `start_settings`, `START_FREE`; scripts/next_starts.py
`same_settings`). 2026-12-24: business.yml, policy.yml and projects.yml
changed 17 times in a day, a comment, a ledger's place or the review gate's
budget among them, and each held every start back until the next full Plan:
in 6 of 13 rounds looked at, none was taken.

    python3 -m unittest tests/test_next_starts_settings.py
"""

import os
import re
import tempfile
import unittest
from unittest import mock

import fake_github  # noqa: F401 - puts scripts/ on the path
import next_starts
from agentlib import config

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BUSINESS = """business: acme
# the business's own words
limits:
  max_parallel_work: 4
scope:
  include_public: true
  open_web: false
review:
  lab_thinking_budget: 2000
  vision_fallback_models: [a]
  gate_model: x
ledger_sources:
  runs: store
public_guard:
  compare_code: false
  engine_copies: [x]
  sites: [a]
writers:
  weights:
    claude: 1
people:
  bob:
    plane: Bob
accounts:
  source: broker
existing_tests: owner
"""
POLICY = """start_alone:
  feature: true
limits:
  starts_per_day: 10
"""
PROJECTS = """projects:
  app:
    status: active
    home: github
    test: make test
    targeted_test: make quick
    test_minutes: 20
    about: An app for things
    words: [parser]
"""


class Settings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.write(BUSINESS, POLICY, PROJECTS)
        self.before = config.start_settings(self.dir.name)

    def write(self, business=None, policy=None, projects=None):
        for name, text in (("business.yml", business), ("policy.yml", policy), ("projects.yml", projects)):
            if text is not None:
                with open(os.path.join(self.dir.name, name), "w", encoding="utf-8") as handle:
                    handle.write(text)

    def check(self, **files) -> str:
        """'' when the last plan's starts may go after this change, else the line next_starts says."""
        self.write(**files)
        plan = {"settings": "old", "settings_parts": self.before}
        with mock.patch.object(config, "repo_root", lambda: self.dir.name):
            try:
                next_starts.same_settings(plan)
                return ""
            except next_starts.Nothing as stopped:
                return str(stopped)

    def test_a_comment_or_the_layout_keeps_the_starts(self):
        self.assertEqual(self.check(business=BUSINESS.replace("# the business's own words", "# other words\n\n# and more")), "")
        self.assertEqual(self.check(policy="# a note\n" + POLICY), "")

    def test_each_listed_part_keeps_the_starts(self):
        for before, after in (("  runs: store", "  runs: github"), ("  lab_thinking_budget: 2000", "  lab_thinking_budget: 4000"),
                              ("  vision_fallback_models: [a]", "  vision_fallback_models: [b]"), ("  compare_code: false", "  compare_code: true"),
                              ("  engine_copies: [x]", "  engine_copies: [y]"), ("  open_web: false", "  open_web: true")):
            with self.subTest(after=after):
                self.assertEqual(self.check(business=BUSINESS.replace(before, after)), "")
        for before, after in (("    test: make test", "    test: make check"), ("    targeted_test: make quick", "    targeted_test: make q"),
                              ("    test_minutes: 20", "    test_minutes: 30"), ("    about: An app for things", "    about: An app for more things")):
            with self.subTest(after=after):
                self.write(business=BUSINESS)
                self.assertEqual(self.check(projects=PROJECTS.replace(before, after)), "")

    def test_each_counted_group_stops_them_and_the_line_names_it(self):
        for name, text, before, after, part in (
                ("business", BUSINESS, "  max_parallel_work: 4", "  max_parallel_work: 2", "business.yml:limits"),
                ("business", BUSINESS, "  include_public: true", "  include_public: false", "business.yml:scope"),
                ("business", BUSINESS, "    plane: Bob", "    plane: Robert", "business.yml:people"),
                ("business", BUSINESS, "    claude: 1", "    claude: 0", "business.yml:writers"),
                ("business", BUSINESS, "  source: broker", "  source: github-secrets", "business.yml:accounts"),
                ("business", BUSINESS, "  gate_model: x", "  gate_model: y", "business.yml:review"),
                ("business", BUSINESS, "  sites: [a]", "  sites: [b]", "business.yml:public_guard"),
                ("business", BUSINESS, "existing_tests: owner", "existing_tests: judged", "business.yml:existing_tests"),
                ("policy", POLICY, "  feature: true", "  feature: false", "policy.yml:start_alone"),
                ("policy", POLICY, "  starts_per_day: 10", "  starts_per_day: 5", "policy.yml:limits"),
                ("projects", PROJECTS, "    status: active", "    status: paused", "projects.yml:projects.app"),
                ("projects", PROJECTS, "    home: github", "    home: forge", "projects.yml:projects.app"),
                ("projects", PROJECTS, "    words: [parser]", "    words: [lexer]", "projects.yml:projects.app")):
            with self.subTest(part=part, after=after):
                self.write(BUSINESS, POLICY, PROJECTS)
                said = self.check(**{name: text.replace(before, after)})
                self.assertEqual(said, f"what a start depends on changed since the last plan: {part}")

    def test_an_unknown_key_stops_them(self):
        self.assertEqual(self.check(business=BUSINESS + "a_new_key: 1\n"), "what a start depends on changed since the last plan: business.yml:a_new_key")
        self.write(business=BUSINESS)
        self.assertIn("business.yml:scope", self.check(business=BUSINESS.replace("  open_web: false", "  open_web: false\n  read_anywhere: true")),
                      "a new key beside a listed one counts")

    def test_a_file_that_does_not_parse_stops_them(self):
        self.assertRegex(self.check(policy="start_alone:\n  feature: [true\n"), r"\Apolicy\.yml does not parse \(\w+\): nothing of the last plan is used\Z")

    def test_a_plan_from_before_the_parts_goes_by_the_files_bytes(self):
        with mock.patch.object(config, "repo_root", lambda: self.dir.name):
            plan = {"settings": config.settings_digest()}
            self.assertIs(next_starts.same_settings(plan), plan)
            self.write(business=BUSINESS + "# a comment\n")
            with self.assertRaisesRegex(next_starts.Nothing, "changed since the last plan"):
                next_starts.same_settings(plan)

    def test_each_part_is_named_by_its_file_and_key(self):
        self.assertEqual(sorted(self.before), ["business.yml:accounts", "business.yml:business", "business.yml:existing_tests", "business.yml:limits",
                                               "business.yml:people", "business.yml:public_guard", "business.yml:review", "business.yml:scope",
                                               "business.yml:writers", "policy.yml:limits", "policy.yml:start_alone", "projects.yml:projects.app"],
                         "ledger_sources is free whole: no part of it")


class ListedPartsHaveNoReaderOnAStartsPath(unittest.TestCase):
    """Each part in START_FREE is read only by the run itself (or by steps that start nothing): no reader in the
    planner, Act, next_starts or the start's checks (starts.py). A part that gets one there comes off the list."""

    READERS = {("business.yml", "ledger_sources"): [r"\bledger_sources\b"],
               ("business.yml", "review", "lab_thinking_budget"): [r"review_lab_thinking_budget", r"lab_thinking"],
               ("business.yml", "review", "vision_fallback_models"): [r"vision_fallback"],
               ("business.yml", "public_guard", "compare_code"): [r"public_compare_code", r"compare_code"],
               ("business.yml", "public_guard", "engine_copies"): [r"public_engine_copies", r"engine_copies"],
               ("business.yml", "scope", "open_web"): [r"\bopen_web\b", r"\bopenweb\b"],
               ("projects.yml", "projects", "*", "test"): [r"\.test\(", r"\[\"test\"\]", r"get\(\"test\"\)"],
               ("projects.yml", "projects", "*", "targeted_test"): [r"targeted_test"],
               ("projects.yml", "projects", "*", "test_minutes"): [r"test_minutes"],
               ("projects.yml", "projects", "*", "about"): [r"\.about\b"]}     # a project's, by the registry (planner.py's ["about"] is a ghost message's)
    START_PATH = ("scripts/agentlib/planner.py", "scripts/act.py", "scripts/next_starts.py", "scripts/agentlib/starts.py", "scripts/plan.py")

    def test_every_listed_part_has_its_why_and_no_reader_there(self):
        self.assertEqual(set(config.START_FREE), set(self.READERS))
        for path in self.START_PATH:
            with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
                text = handle.read()
            for part, patterns in self.READERS.items():
                self.assertTrue(config.START_FREE[part].strip(), part)
                for pattern in patterns:
                    with self.subTest(path=path, part=part, pattern=pattern):
                        self.assertIsNone(re.search(pattern, text), f"{path} reads {part}: it comes off START_FREE")

    def test_money_pauses_limits_people_scope_homes_writers_and_start_rules_are_never_listed(self):
        for part in config.START_FREE:
            self.assertNotIn(part[:2], {("business.yml", "limits"), ("business.yml", "people"), ("business.yml", "writers"),
                                        ("business.yml", "accounts"), ("policy.yml", "start_alone"), ("policy.yml", "limits")}, part)
            if part[:2] == ("business.yml", "scope"):
                self.assertEqual(part, ("business.yml", "scope", "open_web"))
            if part[:2] == ("projects.yml", "projects"):
                self.assertNotIn(part[-1], ("status", "home", "words", "visibility"), part)


if __name__ == "__main__":
    unittest.main()
