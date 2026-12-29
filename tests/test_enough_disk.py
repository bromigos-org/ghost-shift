"""A test of a whole run on a machine with too little free disk says so
(fake_github.enough_disk; the lab forge's runners, #2862): the engine's own
floor (work.MIN_FREE_DISK_BYTES) stops the run before the model, and the
failure names it. A run stopped for another cause is left to its test."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
import test_act_and_work as W
import test_rounds as R


def small(_path):
    return mock.Mock(free=700 * 1024 * 1024)


class EnoughDisk(unittest.TestCase):
    def failure(self, case):
        result = unittest.TestResult()
        with mock.patch("shutil.disk_usage", small):
            case.run(result)
        ((_test, text),) = result.failures + result.errors
        return text

    def test_a_whole_run_names_the_disk(self):
        for case in (R.KeptWork("test_a_converging_attempt_is_kept_and_the_next_one_carries_on_from_it"),
                     W.WorkRun("test_with_a_media_grant_the_kit_is_installed_and_named")):
            text = self.failure(case)
            self.assertIn("not enough free disk on this machine for a whole run: 700 MB free", text)

    def test_another_cause_or_no_report_is_left_to_the_test(self):
        with tempfile.TemporaryDirectory() as machine:
            fx.enough_disk(self, machine)
            with open(os.path.join(machine, "agent-run.json"), "w", encoding="utf-8") as handle:
                json.dump({"outcome": "not_started", "cause": "network"}, handle)
            fx.enough_disk(self, machine)


if __name__ == "__main__":
    unittest.main()
