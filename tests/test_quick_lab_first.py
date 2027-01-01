"""Quick tickets on the lab first, with a clean hand-off (ticket 1552;
business.yml `work_local.quick_first`; agentlib/quicktrial.py;
docs/how-it-works.md "Quick tickets on the lab first"): the lab run's limits,
the hand-off reasons and the frontier start after them, and the trial's
measurement and decision. Against the fake GitHub; no network."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import timedelta

import fake_github as fx
from fake_github import NOW

import work
from agentlib import config, markers, quicktrial
from test_writer_lanes import LANES, Base, cfg

QUICK = {"max_turns": 40, "max_minutes": 30, "trial_tickets": 2, "keep_within_pct": 20}
EPOCH = "20261127T100000Z"


def start(issue, family="lab", mode="new", why="lane:quick", at=None, handoff=""):
    return {"kind": "start", "repo": "app", "issue": issue, "epoch": EPOCH, "mode": mode, "family": family, "why": why,
            "at": at or NOW - timedelta(days=5), "trial": False, "handoff": handoff, "account": 1, "task": ""}


class Limits(unittest.TestCase):
    def test_only_a_lab_run_of_the_quick_lane_with_the_setting(self):
        c = cfg(work_local_quick_first=QUICK)
        item = {"title": "Fix a typo", "labels": [], "body": "agent-may-edit: src/a.py, src/b.py"}
        self.assertEqual(quicktrial.lab_limits(c, "lab", item), {"max_turns": 40, "max_minutes": 30, "scope": ["src/a.py", "src/b.py"]})
        self.assertIsNone(quicktrial.lab_limits(c, "claude", item))
        self.assertIsNone(quicktrial.lab_limits(c, "lab", {"title": "Rework the parser", "labels": []}))
        self.assertIsNone(quicktrial.lab_limits(cfg(), "lab", item))

    def test_outside_the_agent_may_edit_files(self):
        self.assertEqual(quicktrial.outside(["src/b.py", "docs/x/y.md", "README.md"], ["src/b.py", "docs/x"]), ["README.md"])
        self.assertEqual(quicktrial.outside(["web/a.css"], ["web/*.css"]), [])

    def test_the_run_step_reads_its_turn_limit_from_the_ticket_file(self):
        with tempfile.TemporaryDirectory() as area:
            with open(os.path.join(area, work.TICKET_FILE), "w") as handle:
                json.dump({"max_turns": 40}, handle)
            self.assertEqual((work.quick_turns(area, True), work.quick_turns(area, False)), (40, 0))

    def test_reasons_from_the_handoff_note(self):
        cases = {"The lab's model (hive, OpenCode) hit the 40-turn limit": "limit", "the run hit the 30-minute limit": "limit",
                 f"no pull request (the agent's commits were not published: a change {quicktrial.OUTSIDE_WORDS} (a quick ticket the lab writes): x)": "outside",
                 "no pull request (the agent stopped without committing anything)": "no_commit", "something else": "failed"}
        for ended, reason in cases.items():
            with self.subTest(ended=ended):
                self.assertEqual(quicktrial.reason_of({"ended": ended, "work": "unknown"}), reason)

    def test_the_start_line_carries_the_reason(self):
        body = markers.run_marker("start", "app", 1, EPOCH, "new", 1, "a" * 32, run=5, family="gpt", why="second_try", handoff="checks")
        line = markers.run_entries([{"user": {"login": fx.ACTIONS_BOT}, "body": body, "created_at": "2026-11-27T10:00:00Z"}], fx.ACTIONS_BOT)[0]
        self.assertEqual(line["handoff"], "checks")
        with self.assertRaises(ValueError):
            markers.run_marker("cancel", "app", 1, EPOCH, handoff="checks")


# The quick lane as business.yml has it: the label `small` is one of its labels.
SMALL_LANES = {**LANES, "quick": {"families": ["lab", "claude", "gpt"], "labels": ["quick", "small"], "words": ["typo"]}}


class StatedSize(Base):
    """A groomed ticket says its size in its own "Size and risk" (Plane's
    labels never reach the issue): "Small" there counts as the label `small`."""

    def test_what_counts_as_small(self):
        small = ["### Size and risk\n\nSmall: about 40 lines. Low risk.", "### Size and risk\n\nS, about 60 lines across two files",
                 "### Size and risk\n\nSmall: one file.", "What this is. A fix. Size and risk. Small: a typo. Done when. It works.",
                 "### Size and risk\n\nSmall: one line in the README", "Size and risk. S, a rename across the docs"]
        not_small = ["### Size and risk\n\nSmall to medium: about 250 lines", "### Size and risk\n\nM, about 1,000 lines",
                     "### Size and risk\n\nNot known until a ghost reads the code", "Size and risk. Small for you: one choice",
                     "Size and risk. Usually small: one upgrade", "### Size and risk\n\nSmallish", "A small fix", "",
                     "### Size and risk\n\nSmall.", "Size and risk. Small: a few minutes.", "### Size and risk\n\nSmall: about 61 lines",
                     "### Size and risk\n\nSmall: about 200 lines in one file"]
        # 2026-12-07: the first five quick lab attempts, each "Small", each at its limit with no file changed.
        not_small += ["### Size and risk\n\nSmall: about 200 lines", "### Size and risk\n\nS, about 300 lines across sessions/ and harness/",
                      "### Size and risk\n\nSmall: about 150 lines", "### Size and risk\n\nSmall: one page on each site",
                      "### Size and risk\n\nSmall: about 200 lines in the shared core"]
        for body in small:
            self.assertTrue(quicktrial.stated_small({"body": body}), body)
        for body in not_small:
            self.assertFalse(quicktrial.stated_small({"body": body}), body)

    def test_the_lead_section_wins_over_the_text_as_filed(self):
        body = "### Size and risk\n\nNot known until a ghost reads the code.\n\nThe item as it was filed:\n\nSize and risk. Small: one line."
        self.assertFalse(quicktrial.stated_small({"body": body}))

    def test_a_small_ticket_is_quick_and_starts_on_the_lab(self):
        self.add(1, title="Record who stopped each turn", body="### Size and risk\n\nSmall: about 40 lines. Low risk.")
        self.add(2, title="Record who stopped each turn", body="### Size and risk\n\nSmall to medium: about 250 lines.")
        self.add(3, title="Explain it in the README", body="### Size and risk\n\nSmall: one line.")
        self.add(4, title="Record who stopped each turn", body="### Size and risk\n\nSmall: about 150 lines. Low risk.")
        p = self.planner_for(cfg(lanes=SMALL_LANES, writers_lanes=config.parse_lanes(SMALL_LANES, "gpt-6.2-sol", "hive")))
        got = {n: (p.lane_for(p.open_issues["app"][n]) or config.Lane("", ())).name for n in (1, 2, 3, 4)}
        self.assertEqual(got, {1: "quick", 2: "", 3: "docs", 4: ""}, "an earlier lane in the file's order still wins; 150 lines is not quick")
        family, _account, waits = p.writer_for("app", 1)
        self.assertEqual((family, waits, p.choice_code), ("lab", "", "lane:quick"))

    def test_only_where_the_quick_lane_names_the_label(self):
        self.add(1, title="Record who stopped each turn", body="### Size and risk\n\nSmall: about 40 lines.")
        p = self.planner_for(cfg())
        self.assertIsNone(p.lane_for(p.open_issues["app"][1]))


class SkipLabels(Base):
    """A label that keeps a ticket off the lab when the plans are out (business.yml `when_plans_out.skip_labels`)
    keeps a quick ticket off it too (control#4123): until 2026-12-18 only the overflow asked."""

    def first(self, *labels, **changes):
        self.add(1, title="Fix a typo", labels=("agent-ready", *labels))
        p = self.planner_for(cfg(work_local_quick_first=QUICK, work_local_out_skip_labels=("security", "deep"), **changes))
        family, _account, waits = p.writer_for("app", 1)
        return family, waits, p.choice_code

    def test_a_skip_label_goes_before_the_quick_lanes_lab_first(self):
        family, waits, code = self.first("security")
        self.assertIn(family, ("claude", "gpt"))
        self.assertEqual((waits, code), ("", "lane:quick"), "still the quick lane, its next writer")

    def test_its_case_does_not_matter(self):
        self.assertIn(self.first("Deep")[0], ("claude", "gpt"))

    def test_any_other_label_still_starts_on_the_lab(self):
        self.assertEqual(self.first("documentation"), ("lab", "", "lane:quick"))


class HandOff(Base):
    def test_after_the_lab_attempt_a_clean_frontier_start_never_the_lab(self):
        self.add(1, title="Fix a typo")
        p = self.planner_for(cfg(work_local_quick_first=QUICK))
        self.assertEqual(p.second_try_family("app", 1, EPOCH), "", "no attempt yet: the lane decides, the lab first")
        p.run_lines = [start(1)]
        family = p.second_try_family("app", 1, EPOCH)
        self.assertIn(family, ("claude", "gpt"))
        self.assertEqual(p.quick_handoff[("app", 1)], "failed")
        p.run_lines = [start(1), start(1, family=family, why="second_try")]
        self.assertEqual(p.second_try_family("app", 1, EPOCH), {"claude": "gpt", "gpt": "claude"}[family], "then the other frontier family")

    def test_a_lab_try_in_an_earlier_label_period_still_hands_off(self):
        """2026-12-07: a person took `agent-stuck` off four quick tickets the lab
        had failed; the new label period sent each to the lab again."""
        self.add(1, title="Fix a typo")
        p = self.planner_for(cfg(work_local_quick_first=QUICK))
        p.run_lines = [dict(start(1), epoch="20261207T152632Z")]
        self.assertIn(p.second_try_family("app", 1, EPOCH), ("claude", "gpt"))
        p.quick_handoff.clear()
        p.run_lines = [dict(start(1), epoch="20261207T152632Z"), dict(start(1, family="claude", why="second_try"), epoch="20261207T160000Z")]
        self.assertEqual(p.second_try_family("app", 1, EPOCH), "", "the last earlier try was a frontier one: the lane decides")

    def test_off_the_lab_attempt_gets_no_handoff(self):
        self.add(1, title="Fix a typo")
        p = self.planner_for(cfg())
        p.run_lines = [start(1)]
        self.assertEqual(p.second_try_family("app", 1, EPOCH), "")

    def test_checks_failed_twice_and_a_high_risk_verdict(self):
        self.add(1, title="Fix a typo")
        p = self.planner_for(cfg(work_local_quick_first=QUICK))
        pull = {"head": {"sha": "b" * 40}}
        self.assertEqual(p.quick_lab_handoff("app", 1, pull, [start(1)], 0, "checks"), "", "the first red checks get a fix round")
        self.assertEqual(p.quick_lab_handoff("app", 1, pull, [start(1), start(1, mode="fix")], 1, "checks"), "checks")
        p.review_lines = [markers.ReviewEntry("app", 1, "b" * 40, "request_changes", "high", "", [], NOW, "", 1)]
        self.assertEqual(p.quick_lab_handoff("app", 1, pull, [start(1)], 0, "review"), "high_risk")
        self.assertEqual(p.quick_lab_handoff("app", 1, pull, [start(1, family="claude")], 1, "checks"), "", "a frontier attempt is not handed off")

    def test_the_lab_start_has_the_quick_time_limit(self):
        self.add(1, title="Fix a typo")
        c = cfg(work_local_quick_first=QUICK)
        plan = __import__("agentlib.planner", fromlist=["build_plan"]).build_plan(c, self.gh, NOW, 2)
        w = [a for a in plan["actions"] if a["type"] == "work"][0]
        self.assertEqual((w["family"], w["why_code"], w["timeout_minutes"]), ("lab", "lane:quick", 30))
        self.assertEqual([a["event"] for a in plan["actions"] if a["type"] == "quick_trial"], ["begin"])
        self.assertIn("trial running", plan["quick_trial"])


class Trial(Base):
    def trial_lines(self, since, baseline):
        return [{"event": "begin", "run": 1, "data": {"since": markers.iso(since), "baseline": baseline}, "at": markers.iso(since)}]

    def test_measure_and_verdict(self):
        since = NOW - timedelta(days=10)
        lines = [start(1, at=since + timedelta(hours=1)), start(2, at=since + timedelta(hours=2)),
                 start(2, family="claude", why="second_try", at=since + timedelta(hours=3), handoff="limit"),
                 start(3, at=since - timedelta(days=2))]
        merged = [{"repo": "app", "issue": 1, "at": since + timedelta(hours=2)}, {"repo": "app", "issue": 2, "at": since + timedelta(hours=5)}]
        m = quicktrial.measure(lines, merged, since, None, NOW)
        self.assertEqual((m["tickets"], m["merged"], m["starts"], m["starts_per_merge"], m["lab_solved"], m["handoffs"], m["median_minutes"], m["settled"]),
                         (2, 2, 3, 1.5, 1, {"limit": 1}, 180, True))
        self.assertEqual(quicktrial.verdict(m, {"starts_per_merge": 1.3}, 20), "keep")
        self.assertEqual(quicktrial.verdict(m, {"starts_per_merge": 1.2}, 20), "stop")
        self.assertEqual(quicktrial.verdict({"starts_per_merge": None}, {}, 20), "stop")
        line = quicktrial.line("stop", 7, {"trial": m})
        self.assertEqual(quicktrial.lines([{"user": {"login": fx.ACTIONS_BOT}, "body": line, "created_at": "x"}], fx.ACTIONS_BOT)[0]["event"], "stop")

    def test_over_the_baseline_the_lab_stops_being_first(self):
        self.add(5, title="Fix a typo")
        p = self.planner_for(cfg(work_local_quick_first=QUICK))
        since = NOW - timedelta(days=10)
        p.quick_lines = self.trial_lines(since, {"starts_per_merge": 1.0})
        p.run_lines = [start(1, at=since + timedelta(hours=1)), start(1, family="gpt", why="second_try", at=since + timedelta(hours=2)),
                       start(2, at=since + timedelta(hours=3)), start(2, family="claude", why="second_try", at=since + timedelta(hours=4))]
        p.merged_lines = [{"repo": "app", "issue": 1, "at": since + timedelta(hours=5)}, {"repo": "app", "issue": 2, "at": since + timedelta(hours=6)}]
        p.quick_trial_check()
        self.assertFalse(p.quick_lab_first)
        self.assertEqual([(a["type"], a["event"]) for a in p.actions], [("quick_trial", "stop")])
        self.assertIn("STOPPED", p.quick_report)
        family, _account, _waits = p.writer_for("app", 5)
        self.assertNotEqual(family, "lab")
        self.assertEqual(p.choice_code, "lane:quick")

    def test_a_written_decision_is_applied_not_decided_again(self):
        p = self.planner_for(cfg(work_local_quick_first=QUICK))
        p.quick_lines = self.trial_lines(NOW - timedelta(days=40), {}) + [{"event": "keep", "run": 2, "data": {"trial": {}}, "at": "x"}]
        p.quick_trial_check()
        self.assertTrue(p.quick_lab_first)
        self.assertEqual(p.actions, [])
        self.assertIn("kept after the trial", p.quick_report)


class Settings(unittest.TestCase):
    def parse(self, extra: str):
        return config.parse(fx.BUSINESS + "\nwork_local:\n  model: hive\n" + extra)

    def test_parsed_with_defaults_and_off_when_absent(self):
        self.assertEqual(self.parse("  quick_first:\n    max_turns: 30\n").work_local_quick_first,
                         {"max_turns": 30, "max_minutes": 30, "trial_tickets": 30, "keep_within_pct": 20})
        self.assertIsNone(self.parse("").work_local_quick_first)

    def test_refused(self):
        for extra in ("  quick_first: yes\n", "  quick_first:\n    max_turns: 2\n", "  quick_first:\n    other: 1\n"):
            with self.subTest(extra=extra), self.assertRaises(config.ConfigError):
                self.parse(extra)


if __name__ == "__main__":
    unittest.main()
