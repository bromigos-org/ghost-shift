"""The lab writes when the plans are out (ticket 1541; business.yml
`work_local.when_plans_out` and `max_running`; docs/how-it-works.md, "The lab
writes when the plans are out"): with no Claude account and no GPT plan with
room, a ticket the lab may write starts on the lab's model instead of
waiting; the rest wait as before; and no more lab writers run at once than
`max_running`. Against the fake GitHub; no network."""

from __future__ import annotations

import dataclasses
import unittest
from datetime import timedelta

import fake_github as fx
from fake_github import NOW

from agentlib import config
from test_writer_lanes import Base, cfg

OUT = dict(work_local_when_out=True, work_local_out_skip_labels=("deep", "lore"), work_local_out_skip_lanes=("ui",))


class LabWhenPlansOut(Base):
    def planner_out(self, c=None, accounts=0):
        p = self.planner_for(c or cfg(**OUT), accounts=accounts)
        p.gpt_until = NOW + timedelta(hours=30)
        return p

    def test_a_ticket_with_no_lane_starts_on_the_lab(self):
        self.add(1, title="Count the open items once")
        p = self.planner_out()
        family, account, waits = p.writer_for("app", 1)
        self.assertEqual((family, waits, p.choice_code), ("lab", "", "plan_room"))
        self.assertIsNotNone(account)
        self.assertIn("written by the lab's model, reviewed by another family", p.choice)

    def test_a_docs_or_backend_lane_ticket_falls_to_the_lab_too(self):
        self.add(2, title="Explain the setup in the README")
        self.add(3, labels=("agent-ready", "backend"))
        p = self.planner_out()
        self.assertEqual(p.writer_for("app", 2)[0::2], ("lab", ""))
        self.assertEqual(p.writer_for("app", 3)[0::2], ("lab", ""))

    def test_skipped_labels_lanes_and_high_risk_paths_wait(self):
        self.add(1, labels=("agent-ready", "deep"))
        self.add(2, labels=("agent-ready", "ui"))
        self.add(3, body="agent-may-edit: src/auth/login.py")
        self.add(4, labels=("agent-ready", "lore"))
        p = self.planner_out()
        for number in (1, 2, 3, 4):
            with self.subTest(number=number):
                family, account, waits = p.writer_for("app", number)
                self.assertNotEqual(family, "lab")
                self.assertIsNone(account)
                self.assertIn("lore" if number == 4 else "GPT has no room", waits)

    def test_accounts_over_their_pace_line_overflow_to_the_lab(self):
        # ticket 1544's pacing and this: both accounts under their week's cap but over
        # their pace line, GPT at its limit: the lab writes instead of waiting.
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.60, resets=NOW + timedelta(days=6)), fx.usage(2, 0.60, resets=NOW + timedelta(days=6))])
        self.add(1, title="Count the open items once")
        p = self.planner_out(accounts=2)
        family, account, waits = p.writer_for("app", 1)
        self.assertEqual((family, waits), ("lab", ""))
        self.assertEqual(sorted(p.paced_out), [1, 2])
        self.assertIn("over its pace line", p.choice)

    def test_off_without_the_setting(self):
        self.add(1, title="Count the open items once")
        p = self.planner_out(cfg())
        family, account, _waits = p.writer_for("app", 1)
        self.assertEqual((family, account), ("claude", None), "lab never chosen for room without when_plans_out")

    def test_a_frontier_writer_with_room_still_writes(self):
        self.add(1, title="Count the open items once")
        p = self.planner_for(cfg(**OUT), accounts=2)
        p.gpt_until = NOW + timedelta(hours=30)
        self.assertEqual(p.writer_for("app", 1)[0], "claude")
        p = self.planner_for(cfg(**OUT), accounts=0)
        self.assertEqual(p.writer_for("app", 1)[0], "gpt")

    def test_a_second_try_whose_family_is_out_starts_on_the_lab(self):
        # 2026-12-07: six tickets waited a day and more for a Claude account
        # because their GPT attempt had failed, while the lab sat idle.
        self.add(1, title="Count the open items once")
        p = self.planner_for(cfg(**OUT), accounts=0)
        family, account, waits = p.writer_for("app", 1, second_try="claude")
        self.assertEqual((family, waits, p.choice_code), ("lab", "", "plan_room"))
        self.assertIsNotNone(account)
        p = self.planner_out(accounts=2)
        p.limited = {1, 2}
        self.assertEqual(p.writer_for("app", 1, second_try="gpt")[0::2], ("lab", ""))

    def test_a_second_try_with_room_keeps_its_family(self):
        self.add(1, title="Count the open items once")
        p = self.planner_for(cfg(**OUT), accounts=2)
        self.assertEqual(p.writer_for("app", 1, second_try="claude")[0], "claude")
        p = self.planner_for(cfg(**OUT), accounts=0)
        self.assertEqual(p.writer_for("app", 1, second_try="gpt")[0], "gpt")

    def test_a_second_try_whose_family_is_out_goes_back_to_the_other_with_room(self):
        # 2026-12-10: 16 second tries waited for a resting ChatGPT plan while
        # three Claude accounts had room and 2 of 18 slots were in use.
        self.add(1, title="Count the open items once")
        p = self.planner_for(cfg(), accounts=2)
        p.gpt_until = NOW + timedelta(hours=8)
        family, account, waits = p.writer_for("app", 1, second_try="gpt")
        self.assertEqual((family, waits, p.choice_code), ("claude", "", "plan_room"))
        self.assertIsNotNone(account)
        self.assertIn("its second try would go to GPT, but GPT has no room until", p.choice)
        p = self.planner_for(cfg(), accounts=0)
        family, account, waits = p.writer_for("app", 1, second_try="claude")
        self.assertEqual((family, waits, p.choice_code), ("gpt", "", "plan_room"))
        self.assertIsNotNone(account)

    def test_a_second_try_takes_the_lab_first_then_the_other_family_when_the_lab_is_busy(self):
        self.add(1, title="Count the open items once")
        p = self.planner_for(cfg(**OUT), accounts=2)
        p.gpt_until = NOW + timedelta(hours=8)
        self.assertEqual(p.writer_for("app", 1, second_try="gpt")[0::2], ("lab", ""))
        p = self.planner_for(cfg(**OUT, work_local_max_running=1), accounts=2)
        p.gpt_until = NOW + timedelta(hours=8)
        p.lab_started = 1
        family, account, waits = p.writer_for("app", 1, second_try="gpt")
        self.assertEqual((family, waits), ("claude", ""))
        self.assertIsNotNone(account)

    def test_a_second_try_with_no_room_anywhere_waits_for_its_family(self):
        self.add(1, title="Count the open items once")
        p = self.planner_out(cfg(), accounts=0)
        family, account, waits = p.writer_for("app", 1, second_try="gpt")
        self.assertEqual((family, account), ("gpt", None))
        self.assertIn("GPT has no room", waits)

    def test_a_second_try_still_waits_for_a_label_lore_or_a_quick_hand_off(self):
        self.add(1, labels=("agent-ready", "model:claude"))
        self.add(2, labels=("agent-ready", "lore"))
        self.add(3, labels=("agent-ready", "quick"))
        p = self.planner_for(cfg(**OUT), accounts=0)
        for number in (1, 2, 3):
            with self.subTest(number=number):
                family, account, waits = p.writer_for("app", number, second_try="claude")
                self.assertEqual((family, account), ("claude", None))
                self.assertIn("no Claude account", waits)

    def test_a_second_try_never_goes_to_the_lab_without_the_setting(self):
        # Without when_plans_out the lab never takes it: GPT with room does,
        # and with GPT out too it waits for Claude.
        self.add(1, title="Count the open items once")
        p = self.planner_for(cfg(), accounts=0)
        self.assertEqual(p.writer_for("app", 1, second_try="claude")[0], "gpt")
        p = self.planner_out(cfg(), accounts=0)
        self.assertEqual(p.writer_for("app", 1, second_try="claude")[0:2], ("claude", None))

    def test_kept_work_carried_on_starts_on_the_lab_but_a_fix_round_waits(self):
        self.add(1, title="Count the open items once")
        p = self.planner_for(cfg(**OUT), accounts=0)
        self.assertEqual(p.writer_for("app", 1, keep="claude")[0::2], ("lab", ""))
        p = self.planner_for(cfg(**OUT), accounts=0)
        p.limited = set()
        family, account, waits = p.writer_for("app", 1, keep="gpt", fix=True)
        self.assertEqual(family, "gpt")
        p = self.planner_out(accounts=0)
        family, account, waits = p.writer_for("app", 1, keep="gpt", fix=True)
        self.assertEqual((family, account), ("gpt", None))
        self.assertIn("GPT has no room", waits)

    def test_max_running_counts_lab_writers_in_flight_and_this_ticks(self):
        for number in (1, 2, 3):
            self.add(number, title=f"Count the open items once more {number}")
        p = self.planner_out(cfg(work_local_max_running=2, **OUT))
        p.active_work.add(("app", 9))
        p.run_lines = list(p.run_lines or []) + [{"kind": "start", "repo": "app", "issue": 9, "family": "lab"}]
        self.assertEqual(p.writer_for("app", 1)[0::2], ("lab", ""))
        p.lab_started += 1
        family, account, waits = p.writer_for("app", 2)
        self.assertEqual((family, account), ("lab", None))
        self.assertIn("the lab's writers are all busy (2 of 2 at once, work_local.max_running)", waits)

    def test_max_running_holds_for_a_labelled_lab_ticket_too(self):
        self.add(1, labels=("agent-ready", "model:lab"))
        p = self.planner_for(cfg(work_local_max_running=1))
        p.lab_started = 1
        family, account, waits = p.writer_for("app", 1)
        self.assertEqual((family, account), ("lab", None))
        self.assertIn("all busy", waits)


class Settings(unittest.TestCase):
    def parse(self, extra: str):
        return config.parse(fx.BUSINESS + "\nwork_local:\n  model: hive\n" + extra)

    def test_parsed(self):
        c = self.parse("  max_running: 6\n  when_plans_out:\n    skip_labels: [Deep]\n")
        self.assertEqual((c.work_local_max_running, c.work_local_when_out, c.work_local_out_skip_labels), (6, True, ("deep",)))
        c = self.parse("")
        self.assertEqual((c.work_local_max_running, c.work_local_when_out), (0, False))

    def test_a_lane_the_business_does_not_have_skips_nothing(self):
        # A copy of the engine for another business keeps these settings without our lanes (tests/make_copy.py).
        self.assertEqual(self.parse("  when_plans_out:\n    skip_lanes: [nowhere]\n").work_local_out_skip_lanes, ("nowhere",))

    def test_refused(self):
        for extra in ("  max_running: -1\n", "  max_running: 65\n", "  max_running: many\n",
                      "  when_plans_out: yes\n", "  when_plans_out:\n    skip_lanes: [bad name]\n",
                      "  when_plans_out:\n    other: [x]\n"):
            with self.subTest(extra=extra), self.assertRaises(config.ConfigError):
                self.parse(extra)


if __name__ == "__main__":
    unittest.main()
