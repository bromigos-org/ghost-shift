"""The owned harness's tool-traits spec (scripts/agentlib/harness-tool-traits.json,
agentlib/tooltraits.py): three required boolean traits, a
registry that refuses a tool missing one, and the spec's own examples of a
read-only job, a destructive call and parallel dispatch. No network."""

from __future__ import annotations

import copy
import os
import unittest

import fake_github  # noqa: F401 - puts scripts/ on the path
from agentlib import tooltraits

SPEC = tooltraits.load_spec()
EXAMPLES = SPEC["examples"]
REQUIRED_TRAITS = ("read_only", "destructive", "parallel_safe")


def _registry():
    return tooltraits.check_registry(copy.deepcopy(EXAMPLES["registry"]))


def _entry(**traits):
    return {"name": "t", "traits": traits}


class SpecTest(unittest.TestCase):
    def test_the_spec_names_the_three_traits(self):
        self.assertCountEqual(SPEC["traits"], REQUIRED_TRAITS)
        self.assertCountEqual(tooltraits.TRAITS, REQUIRED_TRAITS)

    def test_the_spec_registry_is_accepted(self):
        registry = _registry()
        self.assertEqual(set(registry), {e["name"] for e in EXAMPLES["registry"]})

    def test_the_spec_ships_with_the_engine(self):
        # A copy for another business carries only the engine's files
        # (scripts/engine.py); a spec in a business's own place (data/) is
        # missing there, and the checker could not load it.
        import engine

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        relative = os.path.relpath(os.path.realpath(tooltraits.SPEC_PATH), root).replace(os.sep, "/")
        self.assertTrue(any(relative.startswith(d + "/") for d in engine.ENGINE_DIRS), relative)
        self.assertFalse(any(relative.startswith(b) for b in engine.BUSINESS_TOP + engine.BUSINESS), relative)


class RegistryTest(unittest.TestCase):
    def test_each_missing_trait_is_refused(self):
        for trait in REQUIRED_TRAITS:
            traits = dict.fromkeys(REQUIRED_TRAITS, False)
            del traits[trait]
            with self.subTest(trait=trait), self.assertRaisesRegex(tooltraits.TraitError, f"missing {trait}"):
                tooltraits.check_registry([_entry(**traits)])

    def test_no_traits_at_all_is_refused(self):
        with self.assertRaisesRegex(tooltraits.TraitError, "no traits"):
            tooltraits.check_registry([{"name": "t"}])

    def test_a_trait_that_is_not_a_boolean_is_refused(self):
        for value in (0, 1, "false", None):
            with self.subTest(value=value), self.assertRaisesRegex(tooltraits.TraitError, "not a boolean: parallel_safe"):
                tooltraits.check_registry([_entry(read_only=True, destructive=False, parallel_safe=value)])

    def test_an_unknown_trait_is_refused(self):
        with self.assertRaisesRegex(tooltraits.TraitError, "unknown readonly"):
            tooltraits.check_registry([_entry(read_only=True, destructive=False, parallel_safe=True, readonly=True)])

    def test_read_only_and_destructive_at_once_is_refused(self):
        with self.assertRaisesRegex(tooltraits.TraitError, "read_only and destructive"):
            tooltraits.check_registry([_entry(read_only=True, destructive=True, parallel_safe=False)])

    def test_a_tool_registered_twice_or_without_a_name_is_refused(self):
        good = {"read_only": True, "destructive": False, "parallel_safe": True}
        with self.assertRaisesRegex(tooltraits.TraitError, "registered twice"):
            tooltraits.check_registry([{"name": "a", "traits": good}, {"name": "a", "traits": good}])
        with self.assertRaisesRegex(tooltraits.TraitError, "no name"):
            tooltraits.check_registry([{"traits": good}])

    def test_every_wrong_entry_is_named_not_only_the_first(self):
        with self.assertRaises(tooltraits.TraitError) as caught:
            tooltraits.check_registry([{"name": "a"}, _entry(read_only=True)])
        self.assertIn("a: no traits", str(caught.exception))
        self.assertIn("t: missing destructive, parallel_safe", str(caught.exception))


class ReadOnlyJobTest(unittest.TestCase):
    def test_a_read_only_job_is_offered_only_read_only_tools(self):
        example = EXAMPLES["read_only_job"]
        self.assertEqual(tooltraits.offered(_registry(), example["read_only"]), example["offered"])

    def test_a_writing_job_is_offered_every_tool(self):
        self.assertEqual(tooltraits.offered(_registry(), False), sorted(e["name"] for e in EXAMPLES["registry"]))


class DestructiveCallTest(unittest.TestCase):
    def setUp(self):
        self.registry = _registry()
        self.tool = EXAMPLES["destructive_call"]["tool"]

    def test_confirm_runs_only_with_a_yes(self):
        self.assertFalse(tooltraits.destructive_gate(self.registry, self.tool, "confirm"))
        self.assertTrue(tooltraits.destructive_gate(self.registry, self.tool, "confirm", confirmed=True))

    def test_log_runs_only_once_the_line_is_written(self):
        lines = []
        self.assertTrue(tooltraits.destructive_gate(self.registry, self.tool, "log", log=lines.append))
        self.assertEqual(lines, [f"destructive call: {self.tool}"])
        self.assertFalse(tooltraits.destructive_gate(self.registry, self.tool, "log"))

    def test_a_failed_log_write_refuses_the_call(self):
        def broken(_line):
            raise OSError("disk full")
        self.assertFalse(tooltraits.destructive_gate(self.registry, self.tool, "log", log=broken))

    def test_a_tool_that_is_not_destructive_runs_unasked(self):
        self.assertTrue(tooltraits.destructive_gate(self.registry, "add_comment", "confirm"))

    def test_an_unregistered_tool_or_unknown_policy_is_refused(self):
        with self.assertRaisesRegex(tooltraits.TraitError, "not registered"):
            tooltraits.destructive_gate(self.registry, "rm_rf", "confirm", confirmed=True)
        with self.assertRaisesRegex(tooltraits.TraitError, "no such destructive-call policy"):
            tooltraits.destructive_gate(self.registry, self.tool, "allow")


class DispatchTest(unittest.TestCase):
    def test_the_spec_dispatch_example(self):
        example = EXAMPLES["dispatch"]
        self.assertEqual(tooltraits.batches(_registry(), example["calls"]), example["batches"])

    def test_calls_that_are_not_parallel_safe_never_share_a_batch(self):
        registry = _registry()
        for batch in tooltraits.batches(registry, ["write_file", "add_comment", "shell", "grep"]):
            if len(batch) > 1:
                self.assertTrue(all(registry[t]["parallel_safe"] for t in batch))
        self.assertEqual(tooltraits.batches(registry, ["write_file", "add_comment"]), [["write_file"], ["add_comment"]])

    def test_an_unregistered_call_is_refused(self):
        with self.assertRaisesRegex(tooltraits.TraitError, "not registered"):
            tooltraits.batches(_registry(), ["read_file", "fetch_url"])


if __name__ == "__main__":
    unittest.main()
