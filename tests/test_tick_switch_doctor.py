"""The doctor's word on the switch between GitHub's tick and the forge's
(docs/security.md, "Whose tick counts"; broker/ticks.py)."""

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import doctor, schedules  # noqa: E402

GITHUB = {"taken_at": "2026-12-25T20:00:00Z", "control_repo": "agents"}


def refused(side, why, count=1, first="2026-12-25T19:50:00Z", last="2026-12-25T19:55:00Z", run="41.1") -> dict:
    return {"side": side, "why": why, "count": count, "first_at": first, "last_at": last, "run": run}


def found(**block) -> list:
    base = {"schema": 1, "now": "2026-12-25T20:00:00Z", "since": "2026-12-25T18:00:00Z", "switch": "github", "said": "", "let_in": {}, "refused": []}
    return doctor.check_tick_switch(GITHUB, {"tick_switch": {**base, **block}})


class TickSwitch(unittest.TestCase):
    def test_a_switch_that_matches_says_nothing(self):
        self.assertEqual(found(), [])
        self.assertEqual(found(switch="shadow", let_in={"github": "2026-12-25T19:58:00Z"}), [])
        self.assertEqual(found(switch="forge", let_in={"forge": "2026-12-25T19:58:00Z"}), [])
        self.assertEqual(doctor.check_tick_switch(GITHUB, None), [])
        self.assertEqual(doctor.check_tick_switch(GITHUB, {"tick_switch": {"schema": 2}}), [])

    def test_each_side_is_named(self):
        ticking = {"forge": "2026-12-25T19:58:00Z"}
        (one,) = found(switch="forge", let_in=ticking, refused=[refused("github", "githubs_tick_is_off", 9)])
        self.assertIn("Refused: GitHub's tick, 9 time(s), last at 2026-12-25T19:55:00Z, the last by run 41.1", one.ticket_body)
        self.assertEqual((one.severity, one.lane, one.repo), ("block", "coordinator", "agents"))
        (one,) = found(refused=[refused("forge", "forges_tick_is_off")])
        self.assertIn("Refused: the forge's tick", one.ticket_body)
        self.assertIn("the switch was not turned", one.ticket_body)
        (one,) = found(switch="forge", let_in=ticking, refused=[refused("forge", "started_by_a_job")])
        self.assertIn("a job on the forge started a tick", one.ticket_body)

    def test_the_forges_file_that_does_not_count_is_no_fault(self):
        """The tick and its shadow run on one variable there, and the switch says which counts (2026-12-27: agents' is `forge` days before its switch)."""
        ticking = {"forge": "2026-12-25T19:58:00Z"}
        self.assertEqual(found(switch="shadow", refused=[refused("forge", "forges_tick_is_off", 200)]), [])
        self.assertEqual(found(switch="forge", let_in=ticking, refused=[refused("forge", "forges_shadow_is_off", 20)]), [])
        for switch, why in (("github", "forges_tick_is_off"), ("github", "forges_shadow_is_off"), ("shadow", "forges_shadow_only_reads"), ("shadow", "wrong_actor")):
            self.assertEqual(len(found(switch=switch, refused=[refused("forge", why)])), 1, (switch, why))

    def test_a_first_tick_that_is_still_on_time_is_not_missing(self):
        """The broker lets none in for HANDOVER_SECONDS after a change of sides, and the next comes up to ten minutes later."""
        with open(os.path.join(ROOT, "broker", "ticks.py"), encoding="utf-8") as handle:
            (minutes,) = re.findall(r"(?m)^HANDOVER_SECONDS = ([0-9]+) \* 60$", handle.read())
        self.assertLess(int(minutes) + 10, doctor.TICK_SWITCH_SETTLE_MINUTES)

    def test_a_tick_that_was_running_at_the_switch_is_no_fault(self):
        """The switch is a new start of the broker: what it refuses in its first minutes began before."""
        at = dict(since="2026-12-25T19:30:00Z", switch="forge", let_in={"forge": "2026-12-25T19:58:00Z"})
        self.assertEqual(found(**at, refused=[refused("github", "githubs_tick_is_off", 12, "2026-12-25T19:31:00Z", "2026-12-25T19:33:00Z")]), [])
        self.assertEqual(found(since="2026-12-25T19:30:00Z", refused=[refused("forge", "forges_tick_is_off", 3, "2026-12-25T19:31:00Z", "2026-12-25T19:34:00Z")]), [],
                         "turned back to GitHub")
        self.assertEqual(len(found(**at, refused=[refused("forge", "started_by_a_job", 1, "2026-12-25T19:31:00Z", "2026-12-25T19:31:00Z")])), 1)

    def test_the_side_that_counts_and_does_not_come(self):
        (one,) = found(switch="forge", since="2026-12-25T19:00:00Z")
        self.assertIn("Missing: the forge's tick counts, and none has come since 2026-12-25T19:00:00Z", one.ticket_body)
        (one,) = found(switch="forge", let_in={"forge": "2026-12-25T19:05:00Z"})
        self.assertIn("since 2026-12-25T19:05:00Z", one.ticket_body)
        self.assertEqual(found(switch="forge", since="2026-12-25T19:40:00Z"), [], "just turned")

    def test_a_word_that_was_not_taken(self):
        (one,) = found(said="`tick` is 'Forge', which is none of github, shadow, forge: GitHub's tick counts @here <b>")
        self.assertIn("The switch was not taken: `tick` is 'Forge'", one.ticket_body)
        self.assertNotIn("@here", one.ticket_body)
        self.assertNotIn("<b>", one.ticket_body)

    def test_a_broken_line_is_left_out(self):
        self.assertEqual(found(refused=[None, {}, refused("github", "x y"), refused("nobody", "wrong_actor"), dict(refused("forge", "wrong_actor"), count="1")]), [])

    def test_it_is_registered(self):
        for names in (dict(doctor.CHECKS), doctor.CONTROL_REPO_CHECKS, doctor.LAB_CHECKS, schedules.DOCTOR_CHECKS):
            self.assertIn("tick_switch", names)


if __name__ == "__main__":
    unittest.main()
