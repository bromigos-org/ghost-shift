"""The tick's question before it acts (scripts/tick_turn.py; docs/security.md, "Whose tick counts")."""

import http.client
import os
import re
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "broker"))

import tick_turn  # noqa: E402
import ticks  # noqa: E402  (the broker's side of it)
from agentlib import brokerclient, config  # noqa: E402

FORGE = {"AGENT_RUN_PLACE": "forge"}
YES = {"schema": 1, "turn": True, "side": "github", "switch": "github"}


class Turn(unittest.TestCase):
    def turn(self, answer, says="counts", env=None, broker="http://broker:8080"):
        def post(_broker, path, bearer, body, wait_for):
            self.assertEqual((path, body), (ticks.TURN_ROUTE, {}))
            self.assertTrue(callable(bearer), "a fresh identity for each try")
            if isinstance(answer, Exception):
                raise answer
            return answer

        with mock.patch.dict(os.environ, env or {}), mock.patch.object(tick_turn.lead_tick, "_broker", return_value=broker):
            return tick_turn.turn(mock.Mock(github_tick=says), post)

    def test_a_clear_word_counts_whatever_the_file_says(self):
        for says in ("counts", "asks"):
            self.assertTrue(self.turn((200, YES), says)[0])
            self.assertTrue(self.turn((200, dict(YES, switch="shadow")), says)[0])
            self.assertTrue(self.turn((200, dict(YES, side="forge", switch="forge")), says, FORGE)[0])
            for side, switch, env in (("github", "forge", None), ("forge", "github", FORGE), ("forge", "shadow", FORGE)):
                yes, words = self.turn((403, {"error": "forbidden", "reason": "x", "side": side, "switch": switch}), says, env)
                self.assertFalse(yes)
                self.assertIn(tick_turn.SIDES[side], words)
                self.assertIn(f"`{switch}`", words)

    def test_no_clear_word(self):
        """As always while business.yml says `counts`; no act once it says `asks`, nor ever on the forge."""
        for answer in ((404, {}), (405, {}), (403, {"error": "forbidden"}), (403, {}), (403, {"side": "github", "switch": "both"}), (500, {}), (200, {}),
                       (503, {"error": "restarting"}), (200, {"schema": 1, "turn": "yes", "side": "github", "switch": "github"}), (200, dict(YES, switch="x")),
                       (200, {"schema": 1, "turn": True, "switch": "github"}), brokerclient.NoToken("did not answer"), http.client.IncompleteRead(b""), ConnectionResetError(), (200, dict(YES, schema=True)), (200, dict(YES, schema=1.0)), tick_turn.lead_tick.NotDone("x")):
            self.assertTrue(self.turn(answer)[0], answer)
            self.assertFalse(self.turn(answer, "asks")[0], answer)
            for says in ("counts", "asks"):
                self.assertFalse(self.turn(answer, says, FORGE)[0], answer)

    def test_the_other_side_s_yes_is_no_word_for_this_one(self):
        self.assertFalse(self.turn((200, dict(YES, side="forge", switch="forge")), "asks")[0])
        self.assertFalse(self.turn((200, YES), "counts", FORGE)[0])

    def test_a_yes_that_does_not_fit_its_switch_is_no_word(self):
        self.assertFalse(self.turn((200, dict(YES, switch="forge")), "asks")[0])
        for switch in ("github", "shadow"):
            self.assertFalse(self.turn((200, dict(YES, side="forge", switch=switch)), "asks", FORGE)[0])
        for side, switches in tick_turn.ACTS.items():
            for switch in ticks.SWITCHES:
                self.assertEqual(ticks.allows(switch, side, "tick", ticks.TURN_ROUTE) == "", switch in switches, (side, switch))

    def test_a_no_that_does_not_fit_its_switch_is_no_word(self):
        for switch in ("github", "shadow"):
            self.assertTrue(self.turn((403, {"side": "github", "switch": switch}))[0])
            self.assertFalse(self.turn((403, {"side": "github", "switch": switch}), "asks")[0])

    def test_the_pause_after_a_change_of_sides_is_a_no_whatever_business_yml_says(self):
        self.assertEqual(tick_turn.HANDOVER, ticks.HANDOVER)
        yes, words = self.turn((403, {"error": "forbidden", "reason": ticks.HANDOVER, "side": "github", "switch": "github"}), "counts")
        self.assertFalse(yes)
        self.assertIn("just changed sides", words)

    def test_an_answer_that_never_comes_ends_in_time_for_the_step(self):
        """The step is stopped after four minutes: what silence means is said before."""
        self.assertLess(tick_turn.DEADLINE_SECONDS, 4 * 60 - 30)
        for says, said in (("counts", "yes"), ("asks", "no")):
            with tempfile.NamedTemporaryFile("r") as out, mock.patch.dict(os.environ, {"GITHUB_OUTPUT": out.name}), redirect_stdout(StringIO()), \
                    mock.patch.object(tick_turn, "DEADLINE_SECONDS", 1), mock.patch.object(tick_turn.config, "load", return_value=mock.Mock(github_tick=says)), \
                    mock.patch.object(tick_turn.lead_tick, "_broker", return_value="http://broker:8080"), \
                    mock.patch.object(tick_turn.turn, "__defaults__", (lambda *_a, **_k: time.sleep(30),)):
                self.assertEqual(tick_turn.main([]), 0)
                self.assertEqual(out.read(), f"turn={said}\n")

    def test_no_broker_at_all(self):
        self.assertTrue(self.turn(None, broker=None)[0])
        self.assertFalse(self.turn(None, "asks", broker=None)[0])

    def test_a_switch_the_file_does_not_know_of_is_said(self):
        self.assertIn("github_tick: asks", self.turn((200, dict(YES, switch="shadow")))[1])
        self.assertNotIn("github_tick", self.turn((200, dict(YES, switch="shadow")), "asks")[1])
        self.assertNotIn("github_tick", self.turn((200, YES))[1])

    def test_the_broker_s_refusal_has_the_words_this_reads(self):
        self.assertEqual(tick_turn.SWITCHES, ticks.SWITCHES)
        self.assertEqual(ticks.allows("forge", "github", "tick", ticks.TURN_ROUTE), "githubs_tick_is_off")
        self.assertEqual(ticks.allows("shadow", "forge", "tick_shadow", ticks.TURN_ROUTE), "forges_shadow_only_reads", "a shadow never acts")

    def test_a_shadow_ends_only_on_the_brokers_clear_no(self):
        def shadow(answer):
            def post(_broker, path, bearer, body, wait_for):
                self.assertEqual((path, body), (tick_turn.SHADOW_ROUTE, {}))
                if isinstance(answer, Exception):
                    raise answer
                return answer

            with mock.patch.object(tick_turn.lead_tick, "_broker", return_value="http://broker:8080"):
                return tick_turn.shadow(mock.Mock(), post)[0]

        self.assertIn(tick_turn.SHADOW_ROUTE, ticks.SHADOW_READS)
        for switch in ticks.SWITCHES:
            why = ticks.allows(switch, "forge", "tick_shadow", tick_turn.SHADOW_ROUTE)
            self.assertEqual(shadow((403, {"error": "forbidden", "reason": why, "side": "forge", "switch": switch}) if why else (400, {"error": "bad request"})), switch == "shadow", switch)
        for other in ((403, {"error": "forbidden"}), (503, {}), (403, {"reason": tick_turn.SHADOW_OFF, "switch": "shadow"}), brokerclient.NoToken("did not answer")):
            self.assertTrue(shadow(other), other)
        with tempfile.NamedTemporaryFile("r") as out, mock.patch.dict(os.environ, {"GITHUB_OUTPUT": out.name}), redirect_stdout(StringIO()), \
                mock.patch.object(tick_turn.config, "load"), mock.patch.object(tick_turn, "shadow", return_value=(False, "x")):
            self.assertEqual(tick_turn.main(["--shadow"]), 0)
            self.assertEqual(out.read(), "turn=no\n")

    def test_the_step_s_output(self):
        for outcome, said in (((True, "x"), "yes"), ((False, "x"), "no"), (RuntimeError("x"), "no"), (tick_turn.runtime.Stop(1), "no")):
            with tempfile.NamedTemporaryFile("r") as out, mock.patch.dict(os.environ, {"GITHUB_OUTPUT": out.name}), redirect_stdout(StringIO()), \
                    mock.patch.object(tick_turn.config, "load"), \
                    mock.patch.object(tick_turn, "turn", **({"side_effect": outcome} if isinstance(outcome, BaseException) else {"return_value": outcome})):
                self.assertEqual(tick_turn.main([]), 0)
                self.assertEqual(out.read(), f"turn={said}\n")


class TheFile(unittest.TestCase):
    def test_github_tick(self):
        with open(os.path.join(ROOT, "business.yml"), encoding="utf-8") as handle:
            text = handle.read()
        # Any business's file, with or without the line (a copy may leave it out: it counts).
        found = re.search(r"(?m)^github_tick: (counts|asks)\n", text)
        base = (text.replace(found.group(), "") if found else text).rstrip("\n") + "\n"
        for says in ("counts", "asks"):
            self.assertEqual(config.parse(base + f"github_tick: {says}\n").github_tick, says)
        self.assertEqual(config.parse(base).github_tick, "counts")
        for wrong in ("no", "ask", "[asks]", ""):
            with self.assertRaises(config.ConfigError):
                config.parse(base + f"github_tick: {wrong}\n")


if __name__ == "__main__":
    unittest.main()
