"""Which Claude model a frontier schedule asks for."""
import pathlib
import sys
import types
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import schedule  # noqa: E402


def cfg(schedule_model="", agent_model=""):
    return types.SimpleNamespace(schedule_model=schedule_model, agent_model=agent_model)


class FrontierModel(unittest.TestCase):
    def test_a_claude_schedule_model_wins(self):
        self.assertEqual(schedule.frontier_model(cfg("sonnet", "opus")), "sonnet")

    def test_local_is_never_passed_to_the_cli_and_the_ghosts_model_is_used(self):
        self.assertEqual(schedule.frontier_model(cfg("local", "opus")), "opus")
        self.assertEqual(schedule.frontier_model(cfg("frontier", "claude-opus-5-5")), "claude-opus-5-5")

    def test_with_neither_it_is_the_subscriptions_default(self):
        self.assertEqual(schedule.frontier_model(cfg("local", "")), "")
        self.assertEqual(schedule.frontier_model(cfg("", "hive")), "")

    def test_no_name_the_cli_would_refuse_gets_through(self):
        for name in ("local", "frontier", "hive", "gpt-6.2-sol", "qwen3.8-flash-next"):
            self.assertEqual(schedule.frontier_model(cfg(name, name)), "", name)


if __name__ == "__main__":
    unittest.main()
