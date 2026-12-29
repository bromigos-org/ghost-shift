"""A start whose carried work changes a file the ticket does not open
starts no model, and is counted as a start that failed, never a success
: from 2026-12-20, 28 of the lab model's 30 starts were
control#4190 and #4370 stopped so, each reported `outcome: success`, and the
lab's model looked busy while it did nothing for three days."""

from __future__ import annotations

import dataclasses
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import fake_github as fx
import test_act_and_work as W

from agentlib import preflight, yieldwatch

import work  # scripts/work.py


def cfg():
    return dataclasses.replace(fx.cfg(), work_gpt_model="gpt-6.2-sol", work_local_model="hive")


class NoModelIsNoSuccess(W.WorkBase):
    def test_the_report_says_not_started(self):
        self.remote()
        dest, _base, _ = self.clone()
        W.agent(dest, "tests/test_new.py")
        root = Path(self.tmp.name)
        (root / "agent-area" / "prompt.md").write_text("Repair the file.")
        (root / "agent-area" / work.OPENED_FILE).write_text(json.dumps({"opened": [], "behaviour": False, "published": False}))

        def not_open(cfg, inputs, area, checkout, unsure=None, used=None, default=""):
            unsure.append("tests/test_new.py")    # could not be compared: no repair, so the run stops before its model
            return ["tests/test_new.py"]
        self.env(IN_FAMILY="lab", WORK_GATEWAY_KEY="fixture-key")
        with mock.patch.object(work.config, "load", return_value=cfg()), mock.patch.object(work, "not_open", not_open), \
                mock.patch.object(work.opencode_cli, "ensure_cli") as ensure:
            self.assertEqual(work.run(), 0)
        ensure.assert_not_called()
        report = json.loads((root / "agent-run.json").read_text())
        self.assertEqual((report["outcome"], report["subtype"], report["turns"]), ("not_started", "file_not_open", 0), report)


class KeptToThePublishStep(W.WorkBase):
    def test_the_subtype_survives_the_handoff(self):
        self.remote()
        _dest, base, _ = self.clone()
        os.makedirs(os.path.join(self.tmp.name, "agent-out"))
        with open(os.path.join(self.tmp.name, "agent-run.json"), "w") as handle:
            json.dump({"outcome": "not_started", "turns": 0, "subtype": "file_not_open", "limited": False}, handle)
        self.env(BASE_SHA=base, HANDOFF_TAR=os.path.join(self.tmp.name, "agent-out.tar"))
        self.assertEqual(work.collect(), 0)
        _taken, run = work.take_handoff(fx.cfg(), os.path.join(self.tmp.name, "taken"))[:2]
        self.assertEqual((run["outcome"], run["subtype"]), ("not_started", "file_not_open"))


class ItsOwnEnding(unittest.TestCase):
    # check_bundle's own refusal of the carried work (work.py, a closed engine path), word for word as it begins.
    REFUSAL = ("the agent's commits were not published: it changes scripts/agentlib/verdict.py, which decides what a ghost may do or reach "
               "(`scripts/agentlib/verdict.py`): closed to ghosts in the control repository")

    def test_it_stands_behind_a_refusal_and_in_front_without_one(self):
        """2026-12-26, on review: ownstops reads the engine's own refusals by how the ending begins (`free_own_stops`, the starts
        given back), so the sentence goes behind a refusal, and in front only when there is none."""
        why = work.file_not_open_why(self.REFUSAL)
        self.assertTrue(why.startswith(self.REFUSAL), why)
        self.assertTrue(why.endswith(work.FILE_NOT_OPEN_WHY))
        ended = f"no pull request ({why})"
        self.assertTrue(ended.startswith(work.ownstops.REFUSED))
        self.assertEqual(yieldwatch.ending(ended), "file_not_open")
        self.assertEqual(preflight.refused_paths([ended]), ["scripts/agentlib/verdict.py"], "the file is still found and asked for")
        self.assertLess(len(ended), work.handoffnote.MAX_SYSTEM, "the note keeps it whole: a 300-character refusal still fits")
        long_why = work.file_not_open_why("the agent's commits were not published: " + "x" * 300)
        self.assertLess(len(f"no pull request ({long_why})"), work.handoffnote.MAX_SYSTEM)
        plain = work.file_not_open_why("the run stopped before Claude started, or reported nothing; see the run log")
        self.assertTrue(plain.startswith(work.FILE_NOT_OPEN_WHY))

    def test_a_queue_refusal_on_such_a_run_is_still_the_queues(self):
        from agentlib import mergequeue, ownstops
        queue = (f"the agent's commits were not published: a commit is not authored and committed as the agent's bot identity (it says author "
                 f"\"x\", committer \"{mergequeue.FORGE_LANE_NAME} <lane@example>\")")
        note = {"stop": "checks", "ended": f"no pull request ({work.file_not_open_why(queue)})"}
        self.assertEqual(ownstops.cause(note), "queue")

    def test_the_yield_count_reads_it_before_the_checks_refusal(self):
        ended = f"{work.FILE_NOT_OPEN_WHY}; the agent's commits were not published: it changes scripts/work.py, which this ticket does not open"
        self.assertEqual(yieldwatch.ending(ended), "file_not_open")
        self.assertEqual(yieldwatch.ending(f"no pull request ({work.file_not_open_why('the agent' + chr(39) + 's commits were not published: it changes scripts/work.py')})"),
                         "file_not_open")
        self.assertEqual(yieldwatch.ending("the agent's commits were not published: it changes scripts/work.py"), "checks_refused")
        self.assertEqual(yieldwatch.ending(f"{work.SCOPE_UNREADABLE_WHY}, so the writer was not started"), "other")


if __name__ == "__main__":
    unittest.main()
