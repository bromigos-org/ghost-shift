"""The shell set a model job runs on, picked by free room (docs/how-it-works.md,
"Which shell set"; EXAMPLE-1228).

On 3 Dec 2026 `arch: any` model jobs asked for a label two shell sets shared,
and GitHub put five on snap's set at its maximum and one on construct's while
six waited. With business.yml's `runners.shells`, the planner picks the set
itself: the one with the most free room that the repository's architecture
may use, counted from the start lines it wrote."""

from __future__ import annotations

import os
import unittest
from unittest import mock

import fake_github as fx
from fake_github import EPOCH, FakeGitHub
from test_act_and_work import TASK, WorkBase

import act
import work
from agentlib import config, lanes, markers, planner, projects

AMD, ARM = "acme-shell", "acme-shell-arm"

REGISTRY = """projects:
  app:
    status: paused
    about: "Builds with x86 tools."
    visibility: private
  web:
    status: paused
    about: "TypeScript only."
    visibility: private
    arch: any
  site:
    status: paused
    about: "TypeScript only."
    visibility: private
    arch: any
  tiny:
    status: paused
    about: "A small one."
    visibility: private
    arch: any
    sandbox: small
"""


def shells_cfg(amd=1, arm=1, extra="") -> config.Config:
    sets = (f"  shells:\n    {AMD}:\n      arch: amd64\n      runners: {amd}\n"
            f"    {ARM}:\n      arch: arm64\n      runners: {arm}\n{extra}")
    text = fx.BUSINESS.replace("runners:\n  lane: acme-lab\n  public: ubuntu-latest\n", "runners:\n  lane: acme-lab\n  public: ubuntu-latest\n" + sets, 1)
    assert text != fx.BUSINESS
    return config.parse(text)


def the_lanes(cfg):
    return lanes.of(cfg, "", projects.parse(REGISTRY))


def plan(gh, cfg):
    return planner.build_plan(cfg, gh, fx.NOW, 2, (), lanes=the_lanes(cfg))


def works(p):
    return [a for a in p["actions"] if a["type"] == "work"]


def start_line(repo, issue, shell):
    return fx.comment(markers.run_marker("start", repo, issue, EPOCH, "new", 1, TASK, run=fx.TICK_RUN, shell=shell) + "\nnote", user=fx.ACTIONS_BOT)


class Config(unittest.TestCase):
    def test_the_sets_in_order(self):
        cfg = shells_cfg(8, 5)
        self.assertEqual(cfg.shell_sets, (config.ShellSet(AMD, "amd64", 8), config.ShellSet(ARM, "arm64", 5)))
        self.assertEqual(fx.cfg().shell_sets, ())

    def test_what_is_refused(self):
        base = fx.BUSINESS.replace("runners:\n  lane: acme-lab\n  public: ubuntu-latest\n", "runners:\n  lane: acme-lab\n  public: ubuntu-latest\n  shells:\n{}", 1)
        for block, said in (("    acme-shell:\n      arch: x86\n      runners: 1\n", "arch"),
                            ("    acme-shell:\n      arch: amd64\n      runners: -1\n", "0 to 64"),
                            ("    acme-shell:\n      arch: amd64\n      runners: 65\n", "0 to 64"),
                            ("    acme-shell:\n      arch: amd64\n", "missing"),
                            ("    acme-shell:\n      arch: amd64\n      runners: 1\n      size: small\n", "unknown"),
                            ("    acme-lab:\n      arch: amd64\n      runners: 1\n", "lane's own label"),
                            ("    acme-lab-amd64:\n      arch: amd64\n      runners: 1\n", "lane's own label")):
            with self.subTest(block=block):
                with self.assertRaises(config.ConfigError) as caught:
                    config.parse(base.format(block))
                self.assertIn(said, str(caught.exception))


class Pick(unittest.TestCase):
    sets = shells_cfg(2, 1).shell_sets

    def test_two_any_jobs_spread_over_two_sets_by_free_room(self):
        busy: dict = {}
        first = lanes.pick_shell(self.sets, "any", "standard", busy)
        busy[first] = busy.get(first, 0) + 1
        second = lanes.pick_shell(self.sets, "any", "standard", busy)
        # construct (2 runners) first, then a tie at one free each: the first listed.
        self.assertEqual((first, second), (AMD, AMD))
        busy[second] += 1
        self.assertEqual(lanes.pick_shell(self.sets, "any", "standard", busy), ARM)
        even = shells_cfg(1, 1).shell_sets
        self.assertEqual(lanes.pick_shell(even, "any", "standard", {}), AMD)
        self.assertEqual(lanes.pick_shell(even, "any", "standard", {AMD: 1}), ARM)

    def test_a_full_set_is_passed_over(self):
        self.assertEqual(lanes.pick_shell(self.sets, "any", "", {AMD: 2}), ARM)
        self.assertEqual(lanes.pick_shell(self.sets, "any", "", {AMD: 5, ARM: 0}), ARM)
        # Every one full: the least over its room, never a shared label.
        self.assertEqual(lanes.pick_shell(self.sets, "any", "", {AMD: 2, ARM: 3}), AMD)
        self.assertEqual(lanes.shell_room(self.sets, {AMD: 2, ARM: 3}), {AMD: 0, ARM: -2})

    def test_an_amd64_repository_only_ever_gets_an_amd64_set(self):
        for busy in ({}, {AMD: 2}, {AMD: 40}):
            with self.subTest(busy=busy):
                self.assertEqual(lanes.pick_shell(self.sets, "amd64", "standard", busy), AMD)
        only_arm = (config.ShellSet(ARM, "arm64", 5),)
        self.assertEqual(lanes.pick_shell(only_arm, "amd64", "standard", {}), "")

    def test_no_sets_or_another_size_is_the_label_as_before(self):
        self.assertEqual(lanes.pick_shell((), "any", "standard", {}), "")
        self.assertEqual(lanes.pick_shell(self.sets, "any", "small", {}), "")
        self.assertEqual(lanes.pick_shell(self.sets, "amd64", "large", {}), "")

    def test_the_prepare_jobs_check(self):
        self.assertEqual(lanes.check_shell_input(self.sets, "", "amd64"), "")
        self.assertEqual(lanes.check_shell_input(self.sets, ARM, "any"), ARM)
        self.assertEqual(lanes.check_shell_input(self.sets, AMD, "amd64"), AMD)
        for value, arch, said in ((ARM, "amd64", "an arm64 set"), ("acme-lab", "any", "not one of the shell sets"), (AMD, "any", None)):
            with self.subTest(value=value, arch=arch):
                if said is None:
                    self.assertEqual(lanes.check_shell_input(self.sets, value, arch), value)
                    continue
                with self.assertRaises(lanes.LaneError) as caught:
                    lanes.check_shell_input(self.sets, value, arch)
                self.assertIn(said, str(caught.exception))


class Plan(unittest.TestCase):
    def world(self, *issues):
        gh = FakeGitHub()
        for name in ("app", "web", "site", "tiny"):
            gh.add_repo(name)
        for name, number in issues:
            gh.add_issue(name, number)
        return gh

    def test_two_any_runs_in_one_tick_go_to_two_sets(self):
        runs = works(plan(self.world(("web", 7), ("site", 7)), shells_cfg(1, 1)))
        self.assertEqual(sorted((a["repo"], a["shell"]) for a in runs), [("site", ARM), ("web", AMD)] if runs[0]["repo"] == "web" else [("site", AMD), ("web", ARM)])
        self.assertEqual({a["shell"] for a in runs}, {AMD, ARM})

    def test_a_set_full_of_runs_in_flight_is_passed_over(self):
        gh = self.world(("web", 7))
        gh.runs = [fx.run("work site#3 new a1")]
        gh.run_ledger(start_line("site", 3, AMD))
        p = plan(gh, shells_cfg(1, 1))
        (run,) = works(p)
        self.assertEqual(run["shell"], ARM)
        self.assertEqual(p["active_runs"]["shells"], {AMD: "1/1", ARM: "1/1"})

    def test_a_run_no_longer_in_flight_takes_no_room(self):
        gh = self.world(("web", 7))
        gh.runs = [fx.run("work site#3 new a1", status="completed")]
        gh.run_ledger(start_line("site", 3, AMD))
        (run,) = works(plan(gh, shells_cfg(1, 1)))
        self.assertEqual(run["shell"], AMD)

    def test_an_amd64_repository_stays_on_amd64(self):
        gh = self.world(("app", 7))
        gh.runs = [fx.run("work site#3 new a1")]
        gh.run_ledger(start_line("site", 3, AMD))
        (run,) = works(plan(gh, shells_cfg(1, 1)))
        self.assertEqual(run["shell"], AMD)

    def test_a_small_repository_keeps_its_size_set(self):
        (run,) = works(plan(self.world(("tiny", 7)), shells_cfg(1, 1)))
        self.assertNotIn("shell", run)

    def test_without_the_list_the_plan_is_todays(self):
        cfg = fx.cfg()
        p = plan(self.world(("web", 7), ("app", 7)), cfg)
        self.assertEqual(len(works(p)), 2)
        for action in works(p):
            self.assertNotIn("shell", action)
        self.assertNotIn("shells", p["active_runs"])


class Act(unittest.TestCase):
    def run_one(self, cfg, **over):
        write, control = FakeGitHub(), FakeGitHub()
        actor = act.Actor(cfg, write, control, "main")
        action = {"type": "work", "repo": "web", "issue": 7, "mode": "new", "pr": "", "attempt": 1, "reason": "", "runner": "acme-lab", "review_runner": "acme-lab",
                  "account": 1, "tries": 1, "timeout_minutes": 90, "label_number": 7, "epoch": EPOCH, "task_hash": TASK, "why": "ready", **over}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": [action]})
        ((_, _, _, inputs),) = control.did("dispatch")
        (line,) = markers.run_entries([{"body": c[3], "user": {"login": fx.ACTIONS_BOT}} for c in control.did("comment")], fx.ACTIONS_BOT)
        return inputs, line

    def test_the_set_is_sent_and_written_on_the_start_line(self):
        inputs, line = self.run_one(shells_cfg(1, 1), shell=ARM)
        self.assertEqual((inputs["shell"], line["shell"]), (ARM, ARM))

    def test_a_label_that_is_not_a_set_is_never_sent(self):
        for cfg in (shells_cfg(1, 1), fx.cfg()):
            with self.subTest(sets=bool(cfg.shell_sets)):
                inputs, line = self.run_one(cfg, shell="acme-lab")
                self.assertEqual((inputs["shell"], line["shell"]), ("", ""))

    def test_only_a_start_line_names_a_set(self):
        with self.assertRaises(ValueError):
            markers.run_marker("handover", "web", 7, EPOCH, "new", 1, TASK, shell=ARM)
        with self.assertRaises(ValueError):
            markers.run_marker("start", "web", 7, EPOCH, "new", 1, TASK, shell="no spaces allowed")


class Prepare(WorkBase):
    """The prepare job takes the planner's set, checked, as the model job's label."""

    def prepare_with(self, cfg, arch="amd64", **env):
        text = REGISTRY if arch != "any" else REGISTRY.replace('about: "Builds with x86 tools."\n    visibility: private\n',
                                                                'about: "Builds with x86 tools."\n    visibility: private\n    arch: any\n', 1)
        reg = projects.parse(text)
        url = self.remote()
        self.env(GH_TOKEN="read-token-value", AGENT_SHELL=AMD, **env)
        with mock.patch.object(work.config, "load", lambda path=None: cfg), mock.patch.object(lanes.projects_mod, "load", lambda path=None: reg), \
                mock.patch.object(work, "remote_url", lambda cfg, repo: url):
            self.assertEqual(work.prepare(), 0)

    def test_an_any_repository_runs_on_the_picked_set(self):
        self.prepare_with(shells_cfg(1, 1), arch="any", IN_SHELL=ARM)
        self.assertEqual((self.outputs["status"], self.outputs["shell"]), ("ready", ARM))

    def test_an_absent_input_is_the_label_as_before(self):
        self.prepare_with(shells_cfg(1, 1), arch="any")
        self.assertEqual(self.outputs["shell"], AMD)

    def test_an_arm64_set_for_an_amd64_repository_stops_prepare(self):
        with self.assertRaises(SystemExit):
            self.prepare_with(shells_cfg(1, 1), IN_SHELL=ARM)
        self.assertNotIn("shell", self.outputs)

    def test_a_label_that_is_not_a_set_stops_at_the_inputs(self):
        self.env(IN_SHELL="acme-lab")
        with self.assertRaises(SystemExit):
            work.read_inputs(shells_cfg(1, 1), 2)
        self.env(IN_SHELL=ARM)
        self.assertEqual(work.read_inputs(shells_cfg(1, 1), 2)["shell"], ARM)
        with self.assertRaises(SystemExit):
            work.read_inputs(fx.cfg(), 2)


if __name__ == "__main__":
    unittest.main()
