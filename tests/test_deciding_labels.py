"""Every label the engine gives a meaning is on the one list of those that decide something (agentlib/decidinglabels.py)."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import fake_github  # noqa: E402
from agentlib import batchreads, builderprs, config, controlpaths, decidinglabels, desk, envfit, founderq, mergequeue, ownerlane, planner, quicktrial, schedroute, trackers, triage, writerpick  # noqa: E402
import work  # noqa: E402


class DecidingLabels(unittest.TestCase):
    def test_what_the_code_names(self):
        named = [batchreads.PROOF_LABEL, batchreads.CREATE_LABEL, controlpaths.GATED_LABEL, desk.LABEL, founderq.REASK_LABEL, mergequeue.LABEL, mergequeue.LAB_LABEL, mergequeue.SHIPPED_LABEL,
                 planner.CREATE_LABEL, planner.PROOF_LABEL, planner.IMPORTANT_LABEL, quicktrial.SMALL_LABEL, schedroute.LAB_LABEL, triage.MOVED_LABEL, work.DONE_LABEL, work.LAB_LABEL,
                 *planner.TRIAL_LABELS, *triage.LABELS.values(), *ownerlane.COORDINATOR_LABELS, *config.OPTIONAL_LABELS.values(), "agent-may-merge", "stop:ci", "handoff", builderprs.Builders(()).label,
                 *(name for names in config.FOUNDER_LABEL_KEYS.values() for name in names), *(prefix + "x" for prefix in (writerpick.MODEL_PREFIX, writerpick.EFFORT_PREFIX, envfit.LABEL_PREFIX))]
        self.assertEqual([name for name in named if not decidinglabels.decides(name)], [])
        self.assertTrue(decidinglabels.decides(" Agent-Ready"))
        for name in ("bug", "docs", "nice", "good first issue"):
            self.assertFalse(decidinglabels.decides(name), name)

    def test_what_a_business_names(self):
        cfg = fake_github.own_business()
        more = decidinglabels.of(cfg)
        for name in (*cfg.labels.values(), *([cfg.builders.label] if cfg.builders else []), *cfg.work_gpt_claude_labels, *(name for lane in cfg.writers_lanes for name in lane.labels)):
            self.assertTrue(decidinglabels.decides(name, more), name)

    def test_small_letters(self):
        self.assertEqual([name for name in (*decidinglabels.NAMES, *decidinglabels.PREFIXES) if name != name.lower()], [])


if __name__ == "__main__":
    unittest.main()
