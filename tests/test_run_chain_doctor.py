"""The shift doctor's `run_chain`: what the broker says of the ghosts' runs on the lab forge as chains of runs."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agentlib import doctor  # noqa: E402

START = "st-" + "a" * 32
GITHUB = {"taken_at": "2026-12-22T10:00:00Z", "control_repo": "example/agents"}
QUIET = {"schema": 1, "open": 2, "oldest_seconds": 3600, "failed": [], "taken_twice": [], "kept": {}, "streams": {}}


def found(**more):
    return doctor.check_run_chain(GITHUB, {"run_chain": {**QUIET, **more}})


class RunChain(unittest.TestCase):
    def test_nothing_wrong_and_nothing_known_say_nothing(self):
        self.assertEqual(found(), [])
        for lab in (None, {}, {"run_chain": {"schema": 2}}):
            self.assertEqual(doctor.check_run_chain(GITHUB, lab), [])

    def test_a_store_that_did_not_say_is_said_and_closes_nothing(self):
        lab = {"run_chain": None, "results": {"up": [1]}}
        [one] = doctor.check_run_chain(GITHUB, lab)
        self.assertEqual((one.key, one.action), ("run_chain:unread", "none"))
        self.assertNotIn("run_chain", doctor.checks_that_ran(GITHUB, lab, []))
        self.assertIn("run_chain", doctor.checks_that_ran(GITHUB, {**lab, "run_chain": QUIET}, []))

    def test_no_room_is_the_companys_and_said_once(self):
        [one] = found(no_room=7)
        self.assertEqual((one.key, one.facts, one.action), ("run_chain:no_room", {"no_room": True}, "ticket"))
        self.assertIn("7 run(s)", one.summary if hasattr(one, "summary") else one.ticket_body)
        self.assertEqual(found(no_room=0), [])

    def test_work_that_did_not_stay_is_said_with_its_ticket(self):
        rows = [{"start": START, "name": "work app#7 new a1", "why": why, "at": "2026-12-22T09:00:00Z"} for why in ("too_big", "never_copied", "no_result")]
        [one] = found(not_kept=rows)
        self.assertEqual(one.key, "run_chain:not_kept:2026-12-22")
        self.assertIn("work app#7 new a1", one.ticket_body)
        self.assertIn("over 64 MiB", one.ticket_body)
        self.assertNotIn("no_result", one.ticket_body)
        self.assertIn("The work of 2 run(s)", one.ticket_body)
        [one] = found(not_kept=[{**rows[0], "name": None}])
        self.assertIn(START, one.ticket_body)

    def test_a_failed_chain_and_one_that_stands(self):
        failed = {"start": START, "home": "example/agents", "name": "work app#7", "why": "3 tries: the run ended: failure", "at": "2026-12-22T09:00:00Z"}
        [one] = found(failed=[failed], oldest_seconds=30 * 3600)
        self.assertEqual((one.severity, one.repo, one.action), ("block", "example/agents", "ticket"))
        self.assertIn(START, one.ticket_body)
        self.assertIn("3 tries: the run ended: failure", one.ticket_body)
        self.assertIn("30 hours ago", one.ticket_body)

    def test_a_second_ask_alone_does_not_block(self):
        [one] = found(taken_twice=[{"at": 1766400000, "start": START, "step": "verify"}])
        self.assertEqual(one.severity, "slow")
        self.assertIn("`verify`", one.ticket_body)

    def test_what_a_chain_is_named_is_only_ever_words(self):
        [one] = found(failed=[{"start": START, "name": "x\n## Do `this` @someone <b>", "why": "[link](http://x)", "at": None}, {"start": "../x"}, "x"])
        self.assertNotIn("@someone", one.ticket_body)
        self.assertNotIn("\n## Do ", one.ticket_body)
        self.assertNotIn("[link]", one.ticket_body)
        self.assertNotIn("../x", one.ticket_body)


if __name__ == "__main__":
    unittest.main()
