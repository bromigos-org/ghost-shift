"""The routing rules as one versioned file (ticket 1886, control#2224;
agentlib/routingrules.py, scripts/agentlib/routing.yml).

Done when: routing choices are read from one versioned, validated file,
each routing decision records the rule that fired, and a bad file is
rejected at startup.

    python3 -m unittest discover -s tests -p test_routing_rules.py -v
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import labroute, markers, routingrules, writerfallback, writerpick

with open(routingrules.PATH, encoding="utf-8") as _handle:
    GOOD = _handle.read()
SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(routingrules.__file__)))


class TheFile(unittest.TestCase):
    def test_the_committed_file_is_version_1_and_explains_every_start_code(self):
        self.assertEqual(routingrules.RULES["version"], 1)
        self.assertEqual(set(routingrules.RULES["writer_rules"]), {*markers.WHY_CODES, "lane"},
                         "every why= a start line may carry is a rule of the file, and no more")

    def test_the_routing_code_reads_its_values_from_the_file(self):
        rules = routingrules.RULES
        self.assertEqual(writerpick.MODELS_CLAUDE, rules["writer_choice"]["claude_models"])
        self.assertEqual(writerpick.EFFORTS_CLAUDE, rules["writer_choice"]["claude_efforts"])
        self.assertEqual(writerpick.EFFORTS_CODEX, rules["writer_choice"]["codex_efforts"])
        self.assertEqual(labroute.DEFAULT, rules["lab_routes"]["default"])
        self.assertEqual((labroute.MIN_STARTS, labroute.LAB_SPM_LINE, labroute.DAYS),
                         (rules["lab_routes"]["min_starts"], rules["lab_routes"]["starts_per_merge"], rules["lab_routes"]["days"]))
        self.assertEqual(writerfallback.MAX_FALLBACKS, rules["gpt_fallback"]["max_fallbacks"])

    def test_a_change_to_the_file_changes_the_routing(self):
        changed = routingrules.parse(GOOD.replace("default: [docs.s, config.s, tests.s]", "default: [docs.s]"))
        self.assertEqual(changed["lab_routes"]["default"], ("docs.s",))


class ABadFile(unittest.TestCase):
    def refused(self, text: str, words: str):
        with self.assertRaises(routingrules.RulesError) as caught:
            routingrules.parse(text)
        self.assertIn(words, str(caught.exception))

    def test_each_kind_of_mistake_is_named(self):
        self.refused(GOOD.replace("version: 1", "version: 2"), "this engine reads version 1 only")
        self.refused(GOOD.replace("version: 1\n", ""), "missing version")
        self.refused(GOOD + "\nextra: 1\n", "unknown extra")
        self.refused(GOOD.replace("  only_ready:", "  only_one:"), "writer_rules: missing only_ready; unknown only_one")
        self.refused(GOOD.replace("min_starts: 5", "min_starts: five"), "lab_routes.min_starts must be a whole number")
        self.refused(GOOD.replace("min_starts: 5", "min_starts: true"), "lab_routes.min_starts must be a whole number")
        self.refused(GOOD.replace("default: [docs.s, config.s, tests.s]", "default: [docs.small]"), "lab_routes.default: 'docs.small'")
        self.refused(GOOD.replace("default: [docs.s, config.s, tests.s]", "default: [docs.s, docs.s]"), "names an item twice")
        self.refused(GOOD.replace("claude_models: [opus, sonnet, haiku]", "claude_models: []"), "claude_models must be a list")
        self.refused(GOOD.replace("max_fallbacks: 2", "max_fallbacks: 9"), "gpt_fallback.max_fallbacks must be a whole number from 0 to 5")
        self.refused(GOOD.replace("version: 1", "version: 1\n\tbad"), "routing.yml does not parse")
        tests_kind = GOOD.index("    tests:\n")
        docs_kind = GOOD.index("    docs:\n")
        config_kind = GOOD.index("    config:\n")
        reordered = GOOD[:tests_kind] + GOOD[docs_kind:config_kind] + GOOD[tests_kind:docs_kind] + GOOD[config_kind:]
        self.refused(reordered, "lab_routes.kinds must be in the order tests, docs, config")

    def test_a_missing_file_is_refused(self):
        with self.assertRaises(routingrules.RulesError):
            routingrules.load(os.path.join(tempfile.gettempdir(), "no-such-dir-1886", "routing.yml"))

    def test_a_bad_file_stops_the_engine_when_it_starts(self):
        """A copy of agentlib with a broken routing.yml: importing the code
        that routes work fails, saying what is wrong."""
        with tempfile.TemporaryDirectory() as root:
            shutil.copytree(os.path.join(SCRIPTS, "agentlib"), os.path.join(root, "agentlib"),
                            ignore=shutil.ignore_patterns("__pycache__"))
            with open(os.path.join(root, "agentlib", "routing.yml"), "w", encoding="utf-8") as handle:
                handle.write(GOOD.replace("version: 1", "version: 7"))
            for module in ("writerpick", "labroute", "writerfallback"):
                done = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, sys.argv[1]); import agentlib.{module}", root],
                                      cwd=root, capture_output=True, text=True, timeout=60)
                self.assertNotEqual(done.returncode, 0, module)
                self.assertIn("RulesError: routing.yml is version 7; this engine reads version 1 only", done.stderr, module)


class TheRuleThatFired(unittest.TestCase):
    def test_a_lab_route_decision_names_its_rule(self):
        table = {"routes": {"code.m": {"lab": [10, 0], "claude": [10, 5]}, "docs.m": {"lab": [6, 3]}}}
        self.assertEqual(labroute.decide(table, "docs.s")[::2], (True, "lab_default"))
        self.assertEqual(labroute.decide(table, "code.l")[::2], (False, "lab_unproven"))
        self.assertEqual(labroute.decide(table, "docs.m")[::2], (True, "lab_merges"))
        self.assertEqual(labroute.decide(table, "code.m")[::2], (False, "lab_shut"))
        ok, why = labroute.allowed(table, "code.m")
        self.assertFalse(ok)
        self.assertTrue(why.endswith("; rule lab_shut, routing v1"), why)
        self.assertIn("(routing v1)", labroute.words(table))

    def test_a_writer_choice_names_its_rule(self):
        class Cfg:
            agent_model = ""
            work_gpt_model = "gpt-x"
            work_gpt_fallback_models = ()
            work_gpt_harness = "codex"
        self.assertEqual(writerpick.pick_rule(Cfg, "claude", ["model:opus", "effort:high"]), ({"model": "opus", "effort": "high"}, "ticket_model"))
        self.assertEqual(writerpick.pick_rule(Cfg, "claude", ["effort:low"]), ({"effort": "low"}, "ticket_effort"))
        self.assertEqual(writerpick.pick_rule(Cfg, "gpt", ["model:opus"]), ({}, "default"))
        self.assertEqual(writerpick.pick(Cfg, "claude", ["model:opus"]), {"model": "opus"})

    def test_the_start_line_names_the_rules_that_fired(self):
        from agentlib import markers
        self.assertEqual(markers.ROUTE_RULES, routingrules.LAB_RULES)
        self.assertEqual(markers.PICK_RULES, routingrules.CHOICE_RULES)
        line = markers.run_marker("start", "app", 7, "20261201T000000Z", "new", 1, "a" * 32, run=5, rule="lab_shut", pick="ticket_model")
        self.assertIn(" rule=lab_shut pick=ticket_model", line)
        (entry,) = markers.run_entries([{"body": line, "created_at": "2026-12-01T00:00:00Z", "user": {"login": "bot"}}], "bot")
        self.assertEqual((entry["rule"], entry["pick"]), ("lab_shut", "ticket_model"))
        for bad in ({"rule": "made_up"}, {"pick": "lab_shut"}):
            with self.assertRaises(ValueError):
                markers.run_marker("start", "app", 7, "20261201T000000Z", "new", 1, "a" * 32, **bad)
        with self.assertRaises(ValueError):
            markers.run_marker("refund", "app", 7, "20261201T000000Z", "new", 1, "a" * 32, pick="default")

    def test_every_rule_has_a_label(self):
        for rule in routingrules.rule_ids():
            self.assertEqual(routingrules.label(rule), f"rule {rule}, routing v1")
        self.assertEqual(routingrules.label("lane:docs"), "rule lane:docs, routing v1")
        with self.assertRaises(ValueError):
            routingrules.label("made_up")


if __name__ == "__main__":
    unittest.main()
