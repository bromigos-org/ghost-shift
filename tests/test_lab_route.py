"""Where the lab's model may write: the route table learned from the Runs
ledger (agentlib/labroute.py; docs/how-it-works.md, "Where the lab's model
writes"). From 2 to 9 Dec 2026 the lab's model took 95 starts for 1 merge
(the pipeline audit, control#2149): it was the first writer of the quick and
research lanes, and the writer work fell to when the plans were spent. Now
it writes only the routes it merges: small docs, config and tests until its
own record says otherwise."""

from __future__ import annotations

import unittest
from datetime import timedelta

import fake_github as fx
from fake_github import NOW

import plan as plan_mod
from agentlib import config, labroute, markers
from test_lab_when_plans_out import OUT
from test_writer_lanes import Base, cfg

DAY = NOW.replace(hour=0, minute=0, second=0, microsecond=0)
LANES = {
    "docs": {"families": ["claude", "gpt"], "labels": ["docs"], "words": ["readme"], "paths": ["docs/*"]},
    "quick": {"families": ["lab", "claude", "gpt"], "labels": ["quick", "small"], "words": ["typo"]},
    "research": {"families": ["lab", "gpt"], "labels": ["research"], "words": ["investigate"]},
}
SMALL = "### Size and risk\n\nSmall: about 20 lines. Low risk."


def start(issue, route, family="claude", at=None, trial=False, repo="app"):
    return {"kind": "start", "repo": repo, "issue": issue, "epoch": "0", "family": family, "route": route, "trial": trial,
            "at": at or DAY - timedelta(days=2)}


def merged(issue, at=None, repo="app"):
    return {"repo": repo, "issue": issue, "at": at or DAY - timedelta(days=1)}


class Routes(unittest.TestCase):
    def test_kind_by_paths_then_title_then_lane(self):
        lanes = config.parse_lanes(LANES, "gpt-6.2-sol", "hive")
        cases = {
            "docs": {"title": "Explain the flag", "body": "agent-may-edit: docs/setup.md"},
            "tests": {"title": "Cover the parser", "body": "agent-may-edit: tests/test_parser.py"},
            "config": {"title": "Raise the limit", "body": "agent-may-edit: business.yml"},
            "research": {"title": "Investigate the slow tick", "body": ""},
            "code": {"title": "Count the open items once", "body": "Change scripts/agentlib/planner.py and docs/how-it-works.md."},
        }
        for kind, item in cases.items():
            with self.subTest(kind=kind):
                self.assertEqual(labroute.kind_of(item, lanes), kind)
        self.assertEqual(labroute.kind_of({"title": "Add tests for the store"}, lanes), "tests", "by its title when it names no path")

    def test_size_from_its_own_size_and_risk(self):
        self.assertEqual(labroute.size_of({"body": SMALL}), "s")
        self.assertEqual(labroute.size_of({"body": "### Size and risk\n\nM, about 300 lines"}), "m")
        self.assertEqual(labroute.size_of({"body": "Size and risk. Large: a new service."}), "l")
        self.assertEqual(labroute.size_of({"body": "### Size and risk\n\nSmall to medium"}), "u")
        self.assertEqual(labroute.size_of({"body": ""}), "u")
        self.assertEqual(labroute.route_of({"title": "Fix the README", "body": "agent-may-edit: README.md\n\n" + SMALL}), "docs.s")

    def test_a_start_line_carries_its_route_and_reads_back(self):
        line = markers.run_marker("start", "app", 4, "0", "new", 1, "a" * 32, route="docs.s")
        self.assertIn(" route=docs.s", line)
        read = markers.run_entries([fx.comment(line, user=fx.ACTIONS_BOT, at=markers.iso(NOW))], fx.ACTIONS_BOT)
        self.assertEqual(read[0]["route"], "docs.s")
        with self.assertRaises(ValueError):
            markers.run_marker("start", "app", 4, "0", "new", 1, "a" * 32, route="docs small")
        with self.assertRaises(ValueError):
            markers.run_marker("cancel", "app", 4, "0", route="docs.s")


class Learn(unittest.TestCase):
    def test_merges_go_to_the_last_family_before_the_merge(self):
        lines = [start(1, "code.m", "lab", DAY - timedelta(days=3)), start(1, "code.m", "gpt", DAY - timedelta(days=2)),
                 start(2, "docs.s", "lab"), start(3, "docs.s", "lab")]
        table = labroute.learn(lines, [merged(1), merged(2)], NOW)
        self.assertEqual(table["day"], DAY.date().isoformat())
        self.assertEqual(table["routes"], {"code.m": {"lab": [1, 0], "gpt": [1, 1]}, "docs.s": {"lab": [2, 1]}})

    def test_once_a_day_and_thirty_days_back_and_no_trials(self):
        lines = [start(1, "docs.s", "lab", NOW - timedelta(minutes=5)),            # today: tomorrow's table
                 start(2, "docs.s", "lab", DAY - timedelta(days=31)),              # too old
                 start(3, "docs.s", "lab", trial=True),                            # a trial repository's
                 start(4, "docs.s", "lab"), {**start(5, "", "lab")}]                # no route: older than the field
        table = labroute.learn(lines, [], NOW)
        self.assertEqual(table["routes"], {"docs.s": {"lab": [1, 0]}})
        self.assertEqual(labroute.learn(lines, [], NOW + timedelta(hours=3)), table, "every tick of one day learns the same")


class Allowed(unittest.TestCase):
    def test_default_routes_until_the_record_says_otherwise(self):
        for route in labroute.DEFAULT:
            self.assertTrue(labroute.allowed({}, route)[0], route)
        ok, why = labroute.allowed({}, "code.u")
        self.assertFalse(ok)
        self.assertIn("has not shown it can write a code.u ticket", why)

    def test_a_route_on_trial_gets_five_starts_and_then_its_record_decides(self):
        trial = ("code.s", "docs.u")
        self.assertEqual(labroute.decide({}, "code.s")[::2], (False, "lab_unproven"), "a business that names none has none")
        self.assertEqual(labroute.decide({}, "code.s", trial)[::2], (True, "lab_trial"))
        used = {"routes": {"code.s": {"lab": [3, 0]}}}
        self.assertEqual(labroute.decide(used, "code.s", trial, 1)[::2], (True, "lab_trial"))
        self.assertEqual(labroute.decide(used, "code.s", trial, 2)[::2], (False, "lab_unproven"), "today's starts count")
        self.assertEqual(labroute.decide({"routes": {"code.s": {"lab": [5, 0]}}}, "code.s", trial)[2], "lab_shut")
        self.assertEqual(labroute.decide({"routes": {"code.s": {"lab": [5, 2]}}}, "code.s", trial)[2], "lab_merges")
        self.assertIn("On trial while the plans are out: docs.u.", labroute.words({"routes": {"code.s": {"lab": [5, 0]}}}, trial))
        self.assertNotIn("On trial", labroute.words({}))

    def test_trial_routes_are_the_businesss_own_setting(self):
        base = fx.BUSINESS + "work_local:\n  model: hive\n  when_plans_out:\n    skip_lanes: [ui]\n"
        self.assertEqual(config.parse(base).work_local_out_trial_routes, ())
        self.assertEqual(config.parse(base + "    trial_routes: [code.s]\n").work_local_out_trial_routes, ("code.s",))
        for bad in ("[code]", "[code.x]", "[code.s, code.s]", "code.s"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(base + f"    trial_routes: {bad}\n")

    def test_the_lab_loses_a_route_it_does_not_merge(self):
        table = {"routes": {"docs.s": {"lab": [8, 0], "gpt": [6, 3]}}}
        ok, why = labroute.allowed(table, "docs.s")
        self.assertFalse(ok)
        self.assertIn("does not merge docs.s tickets (0 merged of 8 lab starts", why)

    def test_the_lab_earns_a_route_it_merges(self):
        self.assertTrue(labroute.allowed({"routes": {"research.m": {"lab": [6, 2], "gpt": [10, 5]}}}, "research.m")[0])
        # Twice the frontier's starts per merge on that route, when that is looser than the line.
        self.assertTrue(labroute.allowed({"routes": {"code.l": {"lab": [10, 1], "gpt": [30, 6]}}}, "code.l")[0])
        self.assertFalse(labroute.allowed({"routes": {"code.l": {"lab": [11, 1], "gpt": [30, 6]}}}, "code.l")[0])

    def test_the_summary_line(self):
        line = labroute.words({"day": "2026-11-27", "routes": {"code.u": {"lab": [9, 0]}, "docs.s": {"lab": [2, 1]}}})
        self.assertIn("the lab's model writes config.s, docs.s, tests.s; not code.u", line)
        self.assertIn("Its record: 1 merged of 11 starts with a route", line)


class Planner(Base):
    lab_routes_open = False

    def config(self, **over):
        return cfg(lanes=LANES, writers_lanes=config.parse_lanes(LANES, "gpt-6.2-sol", "hive"), **over)

    def test_a_quick_ticket_not_on_a_lab_route_goes_to_claude_or_gpt(self):
        self.add(1, title="Fix a typo in the parser", body="agent-may-edit: src/parser.py")
        self.add(2, title="Fix a typo", body="agent-may-edit: README.md\n\n" + SMALL)
        p = self.planner_for(self.config())
        family, _account, _waits = p.writer_for("app", 1)
        self.assertIn(family, ("claude", "gpt"))
        self.assertEqual(p.choice_code, "lane:quick")
        self.assertEqual(p.writer_for("app", 2)[0::2], ("lab", ""), "a small docs ticket is one of the lab's routes")

    def test_research_goes_to_gpt_unless_the_lab_has_earned_it(self):
        self.add(1, title="Investigate the slow tick")
        p = self.planner_for(self.config())
        self.assertEqual(p.writer_for("app", 1)[0], "gpt")
        p.lab_routes = {"day": "x", "routes": {"research.u": {"lab": [6, 3]}}}
        self.assertEqual(p.writer_for("app", 1)[0], "lab")

    def test_plans_out_a_ticket_off_the_lab_routes_waits_for_its_writers(self):
        self.add(1, title="Count the open items once")
        self.add(2, title="Cover the store", body="agent-may-edit: tests/test_store.py\n\n" + SMALL)
        p = self.planner_for(self.config(**OUT), accounts=0)
        p.gpt_until = NOW + timedelta(hours=30)
        family, account, waits = p.writer_for("app", 1)
        self.assertNotEqual(family, "lab")
        self.assertIsNone(account)
        self.assertIn("GPT has no room", waits)
        self.assertEqual(p.writer_for("app", 2)[0::2], ("lab", ""), "a small tests ticket still falls to the lab")

    def test_a_label_still_chooses_the_lab_by_name(self):
        self.add(1, labels=("agent-ready", "model:lab"), title="Count the open items once")
        p = self.planner_for(self.config())
        self.assertEqual(p.writer_for("app", 1)[0::2], ("lab", ""))

    def test_the_table_is_learned_each_tick_from_the_runs_ledger(self):
        p = self.planner_for(self.config())
        p.run_lines = [start(1, "docs.s", "lab"), start(2, "docs.s", "lab")]
        p.merged_lines = [merged(1)]
        p.lab_route_check()
        self.assertEqual(p.lab_routes["routes"], {"docs.s": {"lab": [2, 1]}})
        p.run_lines += [{**start(n, "code.s", "lab"), "at": NOW} for n in range(3, 7)]
        p.actions.append({"type": "work", "family": "lab", "route": "code.s"})
        self.assertEqual((p.lab_starts_today("code.s"), p.lab_starts_today("docs.u")), (5, 0))
        self.assertIn("the lab's model writes config.s, docs.s, tests.s", p.lab_route_report)

    def test_a_route_on_trial_opens_only_while_the_plans_are_out_and_only_where_the_business_says(self):
        self.add(1, title="Count the open items once", body="agent-may-edit: src/parser.py\n\n" + SMALL)
        trial = {**OUT, "work_local_out_trial_routes": ("quick.s",)}
        def family(over, out):
            p = self.planner_for(self.config(**over), accounts=0 if out else 2)
            p.gpt_until = NOW + timedelta(hours=30) if out else None
            return p, p.writer_for("app", 1)[0]
        self.assertNotEqual(family(OUT, True)[1], "lab", "a business that names none: it waits")
        self.assertNotEqual(family(trial, False)[1], "lab", "a plan has room")
        p, wrote = family(trial, True)
        self.assertEqual((wrote, p.route_rules[("app", 1)]), ("lab", "lab_trial"))
        p.run_lines = [{**start(n, "quick.s", "lab"), "at": NOW} for n in range(3, 8)]
        self.assertNotEqual(p.writer_for("app", 1)[0], "lab", "five starts today are the trial")

    def test_the_start_carries_the_route_and_the_summary_says_where_the_lab_writes(self):
        self.add(1, title="Fix a typo in the parser", body="agent-may-edit: src/parser.py")
        built = fx_plan(self.gh, self.config())
        work = [a for a in built["actions"] if a["type"] == "work" and a["issue"] == 1]
        self.assertEqual(work[0]["route"], "quick.u")
        self.assertNotEqual(work[0]["family"], "lab")
        self.assertEqual(work[0]["route_rule"], "lab_unproven", "the lab route's rule that fired, for the start line's rule=")
        self.assertIn("### Where the lab's model writes", plan_mod.render_summary(built))


def fx_plan(gh, c):
    from agentlib import planner
    return planner.build_plan(c, gh, NOW, 2)


if __name__ == "__main__":
    unittest.main()
