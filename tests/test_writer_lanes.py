"""Each kind of work goes to the writers that suit it (business.yml
`writers.lanes`; docs/how-it-works.md, "Which model writes"): the
lane a ticket is, the first family of its chain with room, the share inside a
lane that lists both families, the reason on the start, and the prompt each
family gets. Against the fake GitHub; no network."""

from __future__ import annotations

import dataclasses
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

import work
from agentlib import config, markers, planner, prompts

LANES = {
    "docs": {"families": ["claude", "gpt"], "labels": ["docs"], "words": ["readme", "docs"], "paths": ["docs/*"]},
    "ui": {"families": ["claude", "gpt"], "labels": ["ui"], "words": ["screen", "layout"]},
    "quick": {"families": ["lab", "claude", "gpt"], "labels": ["quick"], "words": ["typo"]},
    "backend": {"families": ["gpt", "claude"], "share": True, "labels": ["backend"], "words": ["parser"]},
}


def cfg(lanes=LANES, **over):
    base = dict(work_gpt_model="gpt-6.2-sol", work_local_model="hive", writers_weights={"claude": 7, "gpt": 3},
                writers_lanes=config.parse_lanes(lanes, "gpt-6.2-sol", "hive"))
    base.update(over)
    return dataclasses.replace(fx.cfg(), **base)


class Base(unittest.TestCase):
    # These tests are of the lanes and the lab's own rules, not of its route
    # table (agentlib/labroute.py, tests/test_lab_route.py): every route is
    # the lab's here unless a class says otherwise.
    lab_routes_open = True

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        if self.lab_routes_open:
            patch = mock.patch.object(planner._Planner, "lab_route_ok", lambda _self, _repo, _issue, plans_out=False: (True, ""))
            patch.start()
            self.addCleanup(patch.stop)

    def add(self, number, title="Do the thing", labels=("agent-ready",), body=""):
        item = fx.issue(number, labels, title=title)
        item["body"] = body
        self.gh.items.setdefault("app", []).append(item)
        self.gh.events[("app", number)] = [fx.labeled(label, fx.OWNER, None) for label in labels]

    def planner_for(self, c=None, accounts=2):
        p = planner._Planner(c or cfg(), self.gh, NOW, accounts, ())
        p.load_runs()
        p.load_repos()
        p.load_ledgers()
        p.open_issues.setdefault("app", {}).update({i["number"]: i for i in self.gh.items.get("app", [])})
        return p

    def works(self, c=None):
        return {a["issue"]: a for a in planner.build_plan(c or cfg(), self.gh, NOW, 2)["actions"] if a["type"] == "work"}


class Settings(unittest.TestCase):
    def test_the_file_order_and_each_field(self):
        lanes = config.parse_lanes(LANES, "gpt-6.2-sol", "hive")
        self.assertEqual([lane.name for lane in lanes], ["docs", "ui", "quick", "backend"])
        self.assertEqual((lanes[3].families, lanes[3].share), (("gpt", "claude"), True))
        self.assertEqual(config.parse_lanes(None, "", ""), ())

    def test_refused(self):
        for lanes, words in (({"UI": {"families": ["claude"], "labels": ["ui"]}}, "lower case"),
                             ({"ui": {"families": ["gemini"], "labels": ["ui"]}}, "writer families"),
                             ({"ui": {"families": ["claude", "claude"], "labels": ["ui"]}}, "each once"),
                             ({"ui": {"families": ["claude"]}}, "needs labels, words or paths"),
                             ({"ui": {"families": ["claude"], "labels": ["ui"], "model": "x"}}, "model"),
                             ({"ui": {"families": ["claude"], "labels": ["ui"], "share": "yes"}}, "share")):
            with self.assertRaises(config.ConfigError) as caught:
                config.parse_lanes(lanes, "gpt-6.2-sol", "hive")
            self.assertIn(words, str(caught.exception), lanes)
        with self.assertRaises(config.ConfigError) as caught:
            config.parse_lanes({"ui": {"families": ["gpt"], "labels": ["ui"]}}, "", "hive")
        self.assertIn("no `work_gpt`", str(caught.exception))
        with self.assertRaises(config.ConfigError) as caught:
            config.parse_lanes({"quick": {"families": ["lab"], "labels": ["quick"]}}, "gpt-6.2-sol", "")
        self.assertIn("no `work_local`", str(caught.exception))

    def test_this_business_file_loads(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "business.yml"), encoding="utf-8") as handle:
            loaded = config.parse(handle.read(), need_timezone=False)
        # Its lanes are its own choice (agents' are in tests/test_this_business.py): any business's parse.
        self.assertTrue(all(lane.name and lane.families for lane in loaded.writers_lanes))


class WhichLane(Base):
    def test_a_label_a_title_word_and_a_path(self):
        self.add(1, labels=("agent-ready", "ui"))
        self.add(2, title="Fix the typo in the footer")
        self.add(3, body="agent-may-edit: docs/setup.md")
        self.add(4, title="Make the screens faster")       # "screens" is not the whole word "screen"
        self.add(5, title="Speed up the parser and the screen layout")
        p = self.planner_for()
        got = {n: (p.lane_for(p.open_issues["app"][n]) or config.Lane("", ())).name for n in range(1, 6)}
        self.assertEqual(got, {1: "ui", 2: "quick", 3: "docs", 4: "", 5: "ui"}, "the first lane in the file's order wins")

    def test_no_lanes_is_the_old_rule(self):
        self.add(1, labels=("agent-ready", "ui"))
        work_ = self.works(cfg(lanes=None, writers_lanes=()))[1]
        self.assertIn(work_["why_code"], ("weights",))


class WhoWrites(Base):
    def test_a_ui_ticket_starts_on_the_lanes_first_model_and_says_so(self):
        self.add(1, labels=("agent-ready", "ui"))
        w = self.works()[1]
        self.assertEqual((w["family"], w["why_code"]), ("claude", "lane:ui"))
        self.assertIn("written by Claude: a ui ticket goes to Claude, then GPT first", w["why"])

    def test_a_docs_ticket_on_the_docs_lane(self):
        self.add(2, title="Explain the setup in the README")
        w = self.works()[2]
        self.assertEqual((w["family"], w["why_code"], w["plan"]), ("claude", "lane:docs", w["plan"]))
        self.assertTrue(w["plan"].startswith("claude-account-"))

    def test_a_quick_fix_goes_to_the_lab_first(self):
        self.add(3, title="Fix a typo")
        p = self.planner_for()
        family, _account, waits = p.writer_for("app", 3)
        self.assertEqual((family, waits, p.choice_code), ("lab", "", "lane:quick"))

    def test_the_next_family_when_the_first_has_no_room(self):
        self.add(1, labels=("agent-ready", "ui"))
        p = self.planner_for(accounts=0)
        family, _account, waits = p.writer_for("app", 1)
        self.assertEqual((family, waits), ("gpt", ""))
        self.assertIn("(the first had no room)", p.choice)

    def test_nothing_ready_waits_for_the_first_and_says_why(self):
        self.add(1, labels=("agent-ready", "ui"))
        p = self.planner_for(accounts=0)
        p.gpt_until = NOW + timedelta(hours=2)
        family, account, waits = p.writer_for("app", 1)
        self.assertEqual((family, account), ("claude", None))
        self.assertIn("the ui lane's writers have no room", waits)

    def test_the_share_orders_claude_and_gpt_inside_a_lane(self):
        p = self.planner_for()
        gpt_issue = next(n for n in range(1, 60) if p.share_family("app", n) == "gpt")
        claude_issue = next(n for n in range(1, 60) if p.share_family("app", n) == "claude")
        self.add(gpt_issue, labels=("agent-ready", "backend"))
        self.add(claude_issue, labels=("agent-ready", "backend"))
        works = self.works()
        self.assertEqual((works[gpt_issue]["family"], works[claude_issue]["family"]), ("gpt", "claude"))
        self.assertEqual({works[gpt_issue]["why_code"], works[claude_issue]["why_code"]}, {"lane:backend"})

    def test_a_label_lore_a_second_try_and_the_project_still_come_first(self):
        self.add(1, labels=("agent-ready", "ui", "model:gpt"))
        self.add(2, title="Paint the lore screen", labels=("agent-ready", "ui", "lore"))
        works = self.works()
        self.assertEqual((works[1]["family"], works[1]["why_code"]), ("gpt", "label"))
        self.assertEqual(works[2]["why_code"], "lore")


class Codes(unittest.TestCase):
    def test_a_lanes_code_on_the_start_line_reads_back(self):
        line = markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, run=fx.TICK_RUN, family="claude", why="lane:ui", plan="claude-account-1")
        self.assertIn("why=lane:ui", line)
        (read,) = markers.run_entries([fx.comment(line + "\nnote", user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)
        self.assertEqual((read["why"], read["plan"]), ("lane:ui", "claude-account-1"))
        self.assertTrue(markers.why_code("lane:backend"))
        self.assertFalse(markers.why_code("lane:Back End"))
        with self.assertRaises(ValueError):
            markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, run=fx.TICK_RUN, why="lane:")


class Prompts(unittest.TestCase):
    def test_each_family_gets_its_own(self):
        self.assertEqual(work.new_work_template("gpt"), "work-new.gpt.md")
        self.assertEqual(work.new_work_template("claude"), "work-new.md")
        self.assertEqual(work.new_work_template("lab"), "work-new.md")
        self.assertEqual(work.family_preamble("claude"), "")
        self.assertIn("1. Write `OUT/acceptance.md`", work.family_preamble("lab"))

    def test_the_gpt_prompt_takes_the_same_values_and_names_the_same_outputs(self):
        values = {k: "x" for k in ("BOT", "BUSINESS", "ORG", "REPO", "ISSUE", "BRANCH", "DEFAULT_BRANCH", "DEPTH", "TAG", "BUDGET",
                                   "OPENED", "LEFTOVER")}
        claude = prompts.render(prompts.load_template("work-new.md"), values)
        gpt = prompts.render(prompts.load_template("work-new.gpt.md"), values)
        for output in ("OUT/acceptance.md", "OUT/pr-title.txt", "OUT/pr-body.md", "OUT/receipt.json", "OUT/tickets.json", "OUT/blocked.md",
                       "OUT/done-already.md", "OUT/no-pr.md", "also_settles", "check_it_yourself", "not_verified", ".github/workflows/",
                       # The contract's shape and escalation, in both.
                       "Affected:", "check:", "pass:", "do:", 'prints "<text>"', "OUT/escalate.md", "hand-off ladder", "Q-n"):
            self.assertIn(output, claude, output)
            self.assertIn(output, gpt, output)
        self.assertLess(len(gpt), len(claude), "a goal with principles, not the mechanics again")


if __name__ == "__main__":
    unittest.main()
