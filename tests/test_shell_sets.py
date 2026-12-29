"""The shell set a model job runs on, picked by free room (docs/how-it-works.md,
"Which shell set").

On 3 Dec 2026 `arch: any` model jobs asked for a label two shell sets shared,
and GitHub put five on the arm64 machine's set at its maximum and one on the
amd64 machine's while six waited. With business.yml's `runners.shells`, the planner picks the set
itself: the one with the most free room that the repository's architecture
may use, counted from the start lines it wrote."""

from __future__ import annotations

import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import EPOCH, FakeGitHub
from test_act_and_work import TASK, WorkBase

import act
import work
from agentlib import config, lanes, markers, planner, projects
from agentlib.github import GitHubError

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
        # The amd64 set (2 runners) first, then a tie at one free each: the first listed.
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

    def test_a_run_no_planner_picked_for_gets_a_sets_own_label(self):
        sets = shells_cfg(4, 5).shell_sets
        self.assertEqual(lanes.own_shell(sets, "any", "standard"), ARM)
        self.assertEqual(lanes.own_shell(sets, "amd64", ""), AMD)
        self.assertEqual(lanes.own_shell(shells_cfg(1, 1).shell_sets, "any", "standard"), AMD, "the first listed on a tie")
        self.assertEqual(lanes.own_shell(sets, "any", "small"), "", "a size set keeps its own label")
        self.assertEqual(lanes.own_shell((), "any", "standard"), "")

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


SMALL = "acme-shell-small"
BOTH = f"    {SMALL}:\n      arch: amd64\n      runners: 2\n      sizes: [small, standard]\n"


class Sizes(unittest.TestCase):
    """Two sets that give a run the same machine take each other's sizes
    (2026-12-22: seven small places stood empty while standard runs waited)."""

    def cfg(self, amd=1, arm=1, small=2):
        both = BOTH.replace("runners: 2", f"runners: {small}")
        cfg = shells_cfg(amd, arm, both)
        text = fx.BUSINESS.replace("  public: ubuntu-latest\n", f"  public: ubuntu-latest\n  shells:\n    {AMD}:\n      arch: amd64\n      runners: {amd}\n"
                                   f"      sizes: [standard, small]\n    {ARM}:\n      arch: arm64\n      runners: {arm}\n{both}", 1)
        self.assertEqual(cfg.shell_sets[0].sizes, ("standard",))
        return config.parse(text)

    def test_a_standard_run_takes_the_small_set_when_it_is_freer(self):
        sets = self.cfg().shell_sets
        self.assertEqual(lanes.pick_shell(sets, "amd64", "standard", {}), SMALL)
        self.assertEqual(lanes.pick_shell(sets, "amd64", "standard", {SMALL: 2}), AMD)
        self.assertEqual(lanes.pick_shell(sets, "any", "", {SMALL: 2, AMD: 1}), ARM)

    def test_a_small_run_takes_the_standard_set_when_it_is_freer_and_never_a_set_without_its_size(self):
        sets = self.cfg(arm=9).shell_sets
        self.assertEqual(lanes.pick_shell(sets, "any", "small", {}), SMALL)
        self.assertEqual(lanes.pick_shell(sets, "any", "small", {SMALL: 2}), AMD)
        self.assertEqual(lanes.pick_shell(sets, "any", "large", {}), "")

    def test_a_small_repositorys_runs_count_on_the_small_set(self):
        gh = FakeGitHub()
        for name in ("app", "tiny"):
            gh.add_repo(name)
        gh.add_issue("tiny", 7)
        p = plan(gh, self.cfg())
        (run,) = works(p)
        self.assertEqual(run["shell"], SMALL)
        self.assertEqual(p["active_runs"]["shells"][SMALL], "1/2")
        gh = FakeGitHub()
        for name in ("app", "tiny"):
            gh.add_repo(name)
        gh.add_issue("app", 7)
        gh.runs = [fx.run("work tiny#3 new a1")]
        gh.run_ledger(start_line("tiny", 3, SMALL))
        (run,) = works(plan(gh, self.cfg()))
        self.assertEqual(run["shell"], AMD, "one of the small set's two is taken: a tie, and the first listed")

    def test_a_set_with_no_runners_is_never_picked_however_full_the_rest(self):
        sets = self.cfg(small=0).shell_sets
        self.assertEqual(lanes.pick_shell(sets, "amd64", "small", {AMD: 9}), AMD)
        self.assertEqual(lanes.own_shell(sets, "amd64", "small"), AMD)
        off = self.cfg(amd=0, small=0).shell_sets
        self.assertEqual(lanes.pick_shell(off, "amd64", "small", {}), AMD, "every one off: as before, and the lab's hold still sees its set")

    def test_sizes_that_are_refused(self):
        for value in ("[huge]", "[]", "small", "[small, small]"):
            with self.subTest(value=value), self.assertRaises(config.ConfigError):
                shells_cfg(1, 1, BOTH.replace("[small, standard]", value))


class ShortestWait(unittest.TestCase):
    """With no free room anywhere, a run goes where the wait is likely shortest (2026-12-22, 23:18 Pacific: seven runs
    waited for the GPU machine's one place, up to 28 minutes, while the small set opened five)."""
    SHELL, SPARK, SMALL, SINGLE = (f"example-agents-shell{end}" for end in ("", "-spark", "-small", "-single"))
    BOTH = ("standard", "small")
    # As business.yml lists them.
    sets = (config.ShellSet(SHELL, "amd64", 1, sizes=BOTH), config.ShellSet(SPARK, "arm64", 10, places=5),
            config.ShellSet(SMALL, "amd64", 2, sizes=BOTH), config.ShellSet(SINGLE, "amd64", 1, sizes=BOTH))
    WAITS = {SINGLE: 7, SHELL: 4, SPARK: 1}

    def fill(self, starts, arch="amd64", places=None, used=None, waits=None, sent=None, busy=None):
        """The sets that many starts of one round get, each counted as the planner does (`take_place`)."""
        places, sent, busy = places or {}, sent or {}, dict(busy or {})
        free = {label: most - (used or places)[label] - sent.get(label, 0) for label, most in places.items()}
        picked = []
        for _ in range(starts):
            label = lanes.pick_shell(self.sets, arch, "standard", busy, waits=waits, free=free, places=places)
            picked.append(label)
            busy[label] = busy.get(label, 0) + 1
            if label in free:
                free[label] -= 1
        return picked

    def test_a_set_with_room_still_wins_and_then_the_shortest_wait(self):
        # 23:18: one place for the GPU machine, two for shell, three of small's five in use, spark's four taken.
        places, used = {self.SINGLE: 1, self.SHELL: 2, self.SMALL: 5, self.SPARK: 4}, {self.SINGLE: 1, self.SHELL: 2, self.SMALL: 3, self.SPARK: 4}
        self.assertEqual(self.fill(2, "any", places, used, self.WAITS), [self.SMALL] * 2, "its two free places first")
        # Full now: small (0 + 1) / 5, spark (1 + 1) / 4, shell (4 + 1) / 2, the GPU machine (7 + 1) / 1.
        self.assertEqual(self.fill(12, "amd64", places, places, self.WAITS), [self.SMALL] * 12, "(12 + 0) / 5 is still under shell's 5 / 2")
        full = self.fill(6, "any", places, places, self.WAITS)
        self.assertEqual((full[:2], full.count(self.SMALL), full.count(self.SPARK)), ([self.SMALL] * 2, 4, 2))
        # Spark offers three to four: the order holds with three.
        self.assertEqual(self.fill(1, "any", {**places, self.SPARK: 3}, {**places, self.SPARK: 3}, {**self.WAITS, self.SMALL: 4}), [self.SPARK])

    def test_the_round_that_sent_four_of_seven_to_the_one_place(self):
        # Run 51267921473, 22:46: every place taken, and the round before had sent 5, 5, 4 and 9 that hadn't asked yet.
        places = {self.SHELL: 1, self.SINGLE: 1, self.SMALL: 3, self.SPARK: 4}
        picked = self.fill(7, "amd64", places, places, sent={self.SHELL: 5, self.SMALL: 5, self.SINGLE: 4, self.SPARK: 9})
        self.assertEqual((picked.count(self.SMALL), picked.count(self.SINGLE), picked.count(self.SHELL)), (7, 0, 0), picked)

    def test_what_a_round_sends_lengthens_the_line_that_waits(self):
        # The lab's word: runs waiting and runs just sent are two groups. The file's count holds both already.
        room = lambda **more: lanes.shell_room(self.sets[:1], **more)[self.SHELL]  # noqa: E731
        self.assertEqual(room(busy={}, waits={self.SHELL: 4}, free={self.SHELL: 0}), -4)
        self.assertEqual(room(busy={}, waits={self.SHELL: 4}, free={self.SHELL: -2}), -6)
        self.assertEqual(room(busy={}, waits={self.SHELL: 4}, free={self.SHELL: 3}), -4, "runs wait: it has no room")
        self.assertEqual(room(busy={self.SHELL: 7}, waits={self.SHELL: 4}), -6)

    def test_without_the_labs_word_the_files_places_count_not_twice_them(self):
        # Spark lists 10 and holds 5: with two in line on each, (2 + 1) / 5 is longer than small's (0 + 1) / 2, shorter than (1 + 1) / 2.
        busy = {self.SHELL: 5, self.SINGLE: 8, self.SPARK: 12}
        self.assertEqual(self.fill(1, "any", busy={**busy, self.SMALL: 2}), [self.SMALL])
        self.assertEqual(self.fill(1, "any", busy={**busy, self.SMALL: 3}), [self.SPARK])
        self.assertEqual(self.fill(1, "any", busy={**busy, self.SPARK: 14, self.SMALL: 3}), [self.SMALL], "by its 10 it would be spark")

    def test_a_set_the_lab_offers_no_place_in_comes_last(self):
        places = {self.SHELL: 0, self.SINGLE: 1, self.SMALL: 0, self.SPARK: 0}
        self.assertEqual(self.fill(1, "any", places, places, {self.SINGLE: 7}), [self.SINGLE])
        none = dict.fromkeys(places, 0)
        self.assertEqual(self.fill(1, "amd64", none, none, self.WAITS), [self.SMALL], "no place anywhere: the shortest line")

    def test_the_planner_gives_the_pick_the_labs_places(self):
        for amd, arm, picked in (((1, 1), (4, 4), ARM), ((4, 4), (1, 1), AMD)):
            gh = FakeGitHub()
            for name in ("web", "site"):
                gh.add_repo(name)
            gh.add_issue("web", 7)
            with self.subTest(picked=picked):
                p = planner.build_plan(shells_cfg(1, 1), gh, fx.NOW, 2, (), lanes=the_lanes(shells_cfg(1, 1)), shell_places={AMD: amd, ARM: arm})
                self.assertEqual([a["shell"] for a in works(p)], [picked])

    def test_the_setting(self):
        self.assertEqual([s.holds for s in shells_cfg(2, 10, "      places: 5\n").shell_sets], [2, 5])
        for value in ("0", "65", "true", "many"):
            with self.subTest(value=value), self.assertRaises(config.ConfigError):
                shells_cfg(2, 10, f"      places: {value}\n")


class Seated(unittest.TestCase):
    """A free place that only recently sent runs hide: those that have their sandbox are in the lab's count already.
    2026-12-22, 23:21 Pacific: the lab said 3 of the small set's 4 places were taken; lab-infra#1971 and bromigos.org#163,
    sent there 13 and 10 minutes before, had had theirs since 23:12 and 23:16, and were taken off the one place left."""
    COUNTED = fx.NOW - timedelta(seconds=10)

    def job(self, name="Agent", status="in_progress", runner="small-1", ago=300, label=AMD):
        return {"id": 1, "name": name, "status": status, "runner_name": runner, "labels": [label], "steps": [],
                "started_at": markers.iso(fx.NOW - timedelta(seconds=ago))}

    def world(self, *jobs, waiting=True, issue=False):
        """The runs sent lately to the small set (AMD here), each with its jobs (an error: unreadable), and one that waits for the full one."""
        gh = FakeGitHub()
        for name in ("web", "site", "app"):
            gh.add_repo(name)
        if issue:
            gh.add_issue("web", 7)
        lines, self.asked = [], []
        for n, run_jobs in enumerate(jobs):
            at = fx.ago(minutes=10 + n)
            gh.runs.append({**fx.run(f"work app#{20 + n} new a1", status="in_progress"), "id": 9000 + n, "created_at": at, "updated_at": at})
            gh.jobs[9000 + n] = run_jobs
            lines.append(start_line("app", 20 + n, AMD))
        if waiting:
            gh.runs.append({**fx.run("work site#3 new a1", status="queued", created=fx.ago(minutes=40)), "id": 7000, "updated_at": fx.ago(minutes=28)})
            gh.jobs[7000] = [self.job(status="queued", runner="", label=ARM)]
            lines.append(start_line("site", 3, ARM))
        gh.run_ledger(*lines)
        read = gh.run_jobs

        def run_jobs(owner, name, run_id):
            if run_id >= 9000:
                self.asked.append(run_id)
                if isinstance(gh.jobs[run_id], Exception):
                    raise gh.jobs[run_id]
            return read(owner, name, run_id)
        gh.run_jobs = run_jobs
        return gh

    def plan(self, gh, small=(4, 3), full=(1, 1), at=COUNTED):
        cfg = shells_cfg(2, 1)
        return planner.build_plan(cfg, gh, fx.NOW, 2, (), lanes=the_lanes(cfg), shell_places={AMD: small, ARM: full}, shell_places_at=at)

    def moves(self, p):
        return [(a["repo"], a["issue"], a["to"]) for a in p["actions"] if a["type"] == "move_run"]

    def test_the_place_free_at_2321_is_seen_by_the_move_and_by_the_pick(self):
        seated = ([self.job(ago=530)], [self.job(ago=297)])   # 23:12 and 23:16 of 23:21
        self.assertEqual(self.moves(self.plan(self.world(*seated))), [("site", 3, AMD)])
        self.assertEqual(self.asked, [9000, 9001], "one call a run")
        # The pick, with one of them (two runs fill this business's slots): with the place hidden, the larger set's line is shorter.
        for at, shell in ((self.COUNTED, AMD), (None, ARM)):
            (run,) = works(self.plan(self.world(seated[1], waiting=False, issue=True), small=(2, 1), full=(9, 9), at=at))
            self.assertEqual(run["shell"], shell)
        self.assertEqual(self.moves(self.plan(self.world(*seated), at=None)), [], "no time of the count: as before")

    def test_a_run_not_plainly_seated_still_takes_the_place(self):
        lane = {"id": 1, "name": "Prepare", "status": "queued", "runner_name": "", "labels": ["acme-lab"], "steps": []}
        for name, jobs in (("its first job waits for the lane's machine", [lane]), ("no job yet", []),
                           ("its Agent job waits", [self.job(status="queued", runner="")]),
                           ("its tests wait for a sandbox", [self.job(status="completed"), self.job("Tests (sandbox, no credentials)", "queued", "")]),
                           ("seated after the lab counted", [self.job(ago=5)]), ("within one gathering of the count", [self.job(ago=25)]),
                           ("no start time", [{**self.job(), "started_at": None}]), ("unreadable", GitHubError(502, "GET", "jobs", "Bad Gateway"))):
            with self.subTest(name):
                p = self.plan(self.world(jobs))
                self.assertEqual((self.moves(p), self.asked), ([], [9000]))
                self.assertEqual(bool([w for w in p["warnings"] if "app#20 (502)" in w]), name == "unreadable")
        # One seated, one not: of two free places one is left.
        self.assertEqual(self.moves(self.plan(self.world([self.job()], [lane]), small=(4, 2))), [("site", 3, AMD)])

    def test_jobs_are_read_only_where_a_free_place_is_hidden(self):
        seated = [self.job()]
        for name, small, full, asked in (("the lab has none free", (4, 4), (1, 1), []), ("one is left anyway", (6, 3), (1, 1), []),
                                         ("more taken than offered", (2, 3), (1, 1), [])):
            with self.subTest(name):
                self.plan(self.world(seated, seated), small=small, full=full)
                self.assertEqual(self.asked, asked)
        # Once those without a sandbox fill the free place, the rest need no reading.
        self.plan(self.world([], seated, seated))
        self.assertEqual(self.asked, [9000])

    def test_a_forge_run_is_not_asked_for_and_takes_none_of_these_places(self):
        gh = self.world([self.job()])
        del gh.runs[0]["id"]
        gh.runs[0]["forge_start"] = "x"
        self.assertEqual((self.moves(self.plan(gh)), self.asked), ([("site", 3, AMD)], []))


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

    def older(self):
        """A run that waits for the amd64 set, older than the newest 100 runs."""
        gh = self.world(("web", 7))
        newer = [{**fx.run(f"work app#{n} new a1", status="completed"), "id": 5000 + n} for n in range(100)]
        gh.runs = newer + [{**fx.run("work site#3 new a1", status="queued"), "id": 4000}]
        gh.run_ledger(start_line("site", 3, AMD))
        return gh

    def test_a_run_older_than_the_newest_hundred_still_takes_its_room(self):
        # 2026-12-22: the 100 reached back 16 minutes, and runs waited 66 for construct.
        p = plan(self.older(), shells_cfg(1, 1))
        (run,) = works(p)
        self.assertEqual(run["shell"], ARM)
        self.assertEqual(p["active_runs"]["shells"], {AMD: "1/1", ARM: "1/1"})
        self.assertEqual([w for w in p["warnings"] if "older work runs" in w], [])

    def test_when_the_older_runs_cannot_be_read_the_plan_says_so_and_goes_on(self):
        gh = self.older()
        gh.fail["unfinished_runs"] = GitHubError(502, "GET", "runs", "Bad Gateway")
        p = plan(gh, shells_cfg(1, 1))
        (run,) = works(p)
        self.assertEqual(run["shell"], AMD, "counted from the 100")
        self.assertTrue([w for w in p["warnings"] if "older work runs" in w and "502" in w], p["warnings"])

    def test_the_older_runs_are_asked_for_only_when_the_list_is_full(self):
        gh = self.world(("web", 7))
        gh.fail["unfinished_runs"] = GitHubError(502, "GET", "runs", "Bad Gateway")
        p = plan(gh, shells_cfg(1, 1))
        self.assertEqual([w for w in p["warnings"] if "older work runs" in w], [])

    def waiting(self, gh, *runs, minutes=20):
        """Work runs that wait for a machine: (repo, issue, set) each, their Agent job queued."""
        for n, (repo, issue, shell) in enumerate(runs):
            run_id = 7000 + n
            gh.runs = [*gh.runs, {**fx.run(f"work {repo}#{issue} new a1", status="queued", created=fx.ago(minutes=minutes + 10)),
                                  "id": run_id, "updated_at": fx.ago(minutes=minutes)}]
            gh.jobs[run_id] = [{"id": 1, "name": "Prepare", "status": "completed", "conclusion": "success", "runner_name": "x", "steps": [{"name": "s"}]},
                               {"id": 2, "name": "Agent", "status": "queued", "runner_name": "", "steps": []}]
        gh.run_ledger(*[start_line(repo, issue, shell) for repo, issue, shell in runs if shell])
        return gh

    def moves(self, p):
        return [(a["repo"], a["issue"], a["run"], a["to"]) for a in p["actions"] if a["type"] == "move_run"]

    def test_a_set_runs_wait_for_has_no_room_whatever_its_number(self):
        gh = self.waiting(self.world(("web", 7)), ("app", 3, AMD))
        (run,) = works(plan(gh, shells_cfg(9, 1)))
        self.assertEqual(run["shell"], ARM)

    def test_a_run_that_waits_goes_to_the_set_with_room(self):
        gh = self.waiting(self.world(), ("site", 3, AMD))
        self.assertEqual(self.moves(plan(gh, shells_cfg(1, 1))), [("site", 3, 7000, ARM)])

    def test_a_run_that_cannot_go_elsewhere_or_whose_model_worked_stays(self):
        for name, gh, cfg in (
                ("amd64 only", self.waiting(self.world(), ("app", 3, AMD)), shells_cfg(1, 1)),
                ("not long enough", self.waiting(self.world(), ("site", 3, AMD), minutes=7), shells_cfg(1, 1)),
                ("the other set is off", self.waiting(self.world(), ("site", 3, AMD)), shells_cfg(1, 0)),
                ("runs wait there too", self.waiting(self.world(), ("site", 3, AMD), ("web", 4, ARM), minutes=11), shells_cfg(1, 5)),
                ("a size of its own", self.waiting(self.world(), ("tiny", 3, "")), shells_cfg(1, 1))):
            with self.subTest(name):
                self.assertEqual(self.moves(plan(gh, cfg)), [])
        gh = self.waiting(self.world(), ("site", 3, AMD))
        gh.jobs[7000][1] = {"id": 2, "name": "Agent", "status": "completed", "conclusion": "success", "runner_name": "x", "steps": [{"name": "s"}]}
        gh.jobs[7000].append({"id": 3, "name": "Tests (sandbox, no credentials)", "status": "queued", "runner_name": "", "steps": []})
        self.assertEqual(self.moves(plan(gh, shells_cfg(1, 1))), [], "its tests wait: the model's work is kept")

    def test_jobs_that_cannot_be_read_leave_the_run_where_it_is(self):
        gh = self.waiting(self.world(), ("site", 3, AMD))
        gh.fail["run_jobs"] = GitHubError(502, "GET", "jobs", "Bad Gateway")
        p = plan(gh, shells_cfg(1, 1))
        self.assertEqual(self.moves(p), [])
        self.assertTrue([w for w in p["warnings"] if "site#3" in w and "502" in w], p["warnings"])

    def told(self, gh, cfg, **places):
        return planner.build_plan(cfg, gh, fx.NOW, 2, (), lanes=the_lanes(cfg), shell_places={AMD: places["amd"], ARM: places["arm"]})

    def test_the_labs_own_word_on_the_places_counts_before_the_files_number(self):
        # The file promises 9 on amd64; the lab offers 2 there and both are taken, and one of 3 on arm64 is.
        p = self.told(self.world(("web", 7)), shells_cfg(9, 1), amd=(2, 2), arm=(3, 1))
        self.assertEqual([a["shell"] for a in works(p)], [ARM])
        self.assertEqual(p["active_runs"]["shell_places"], {AMD: "2/2", ARM: "1/3"})
        self.assertNotIn("shell_places", plan(self.world(("web", 7)), shells_cfg(9, 1))["active_runs"])

    def test_two_starts_in_one_tick_take_two_of_the_labs_places(self):
        runs = works(self.told(self.world(("web", 7), ("site", 7)), shells_cfg(1, 1), amd=(3, 2), arm=(1, 0)))
        self.assertEqual({a["shell"] for a in runs}, {AMD, ARM})

    def test_a_run_started_so_lately_that_the_lab_may_not_count_it_takes_a_place(self):
        for minutes, shell in ((5, ARM), (60, AMD)):   # an hour old: in the lab's count, or done with its sandbox
            gh = self.world(("web", 7))
            at = (fx.NOW - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
            gh.runs = [{**fx.run("work site#3 new a1", status="in_progress"), "created_at": at, "updated_at": at}]
            gh.run_ledger(start_line("site", 3, AMD))
            with self.subTest(minutes=minutes):
                self.assertEqual([a["shell"] for a in works(self.told(gh, shells_cfg(1, 1), amd=(2, 0), arm=(2, 1) if minutes == 60 else (2, 0)))], [shell])

    def test_a_set_the_lab_said_nothing_of_counts_from_the_file(self):
        cfg = shells_cfg(2, 1)
        p = planner.build_plan(cfg, self.world(("web", 7)), fx.NOW, 2, (), lanes=the_lanes(cfg), shell_places={ARM: (1, 0)})
        self.assertEqual([a["shell"] for a in works(p)], [AMD])

    def test_a_waiting_run_moves_only_where_the_lab_has_a_place(self):
        for arm, moved in (((3, 1), 1), ((3, 3), 0)):
            gh = self.world()
            self.waiting(gh, ("site", 3, AMD))
            with self.subTest(arm=arm):
                self.assertEqual(len(self.moves(self.told(gh, shells_cfg(1, 5), amd=(1, 1), arm=arm))), moved)

    def test_moves_fill_only_the_room_there_is(self):
        gh = self.waiting(self.world(), ("site", 3, AMD), ("web", 4, AMD), ("site", 5, AMD))
        self.assertEqual(len(self.moves(plan(gh, shells_cfg(1, 2)))), 2)

    def test_a_ticket_waits_in_the_line_when_two_runs_wait_for_every_set_it_may_use(self):
        gh = self.waiting(self.world(("app", 7), ("web", 7)), ("app", 3, AMD), ("app", 4, AMD))
        p = plan(gh, shells_cfg(5, 5))
        self.assertEqual([(a["repo"], a["shell"]) for a in works(p)], [("web", ARM)])
        self.assertTrue([w for w in p["waiting"] if w["repo"] == "app" and "every sandbox it may use is taken" in w["why"]], p["waiting"])
        # A size no set takes: its own runs are counted.
        gh = self.waiting(self.world(("tiny", 7)), ("tiny", 3, ""), ("tiny", 4, ""))
        self.assertEqual(works(plan(gh, shells_cfg(5, 5))), [])
        gh = self.waiting(self.world(("tiny", 7)), ("tiny", 3, ""))
        self.assertEqual(len(works(plan(gh, shells_cfg(5, 5)))), 1)

    def test_a_run_that_waits_for_a_sandbox_holds_no_work_slot_and_every_other_does(self):
        limit = shells_cfg().limit("max_parallel_work")
        gh = self.waiting(self.world(("web", 7)), ("app", 3, AMD))
        gh.runs += [{**fx.run(f"work site#{n} new a1"), "id": 8000 + n} for n in range(limit - 1)]
        self.assertEqual(len(works(plan(gh, shells_cfg(60, 60)))), 1)
        gh.runs += [{**fx.run("work site#90 new a1"), "id": 8090}]
        self.assertEqual(works(plan(gh, shells_cfg(60, 60))), [])

    def test_a_run_is_moved_once_an_attempt(self):
        def world(*lines):
            gh = self.waiting(self.world(), ("site", 3, AMD))
            gh.run_ledger(*lines)
            return gh
        refund = lambda epoch=EPOCH, **more: fx.comment(markers.run_marker("refund", "site", 3, epoch, run=6000, waited=True, **more) + "\nnote", user=fx.ACTIONS_BOT)  # noqa: E731
        start = start_line("site", 3, AMD)
        for name, lines, moved in (("moved here before", [start_line("site", 3, ARM), refund(), start], 0), ("waited for GitHub's allowance", [start, refund(infra="github_allowance"), start], 1),
                                   ("another attempt's", [refund("20260101T000000Z"), start], 1)):
            with self.subTest(name):
                self.assertEqual(len(self.moves(plan(world(*lines), shells_cfg(1, 1)))), moved)

    def test_a_run_on_the_forge_is_not_moved_and_takes_nothing_of_githubs_sets(self):
        """It waits for a place of the forge's own; one of its runs has a `forge_start` and no `id`."""
        gh = self.waiting(self.world(("web", 7)), ("site", 3, AMD), ("site", 4, AMD))
        self.assertEqual(works(plan(gh, shells_cfg(1, 0))), [], "at GitHub two in line hold the set")
        for run in gh.runs[-2:]:
            del run["id"]
            run["forge_start"] = "x"
        for amd, arm in ((1, 5), (1, 0)):
            p = plan(gh, shells_cfg(amd, arm))
            self.assertEqual((self.moves(p), [w for w in p["warnings"] if "forge" in w], [a["issue"] for a in works(p)]), ([], [], [7]))
        self.assertEqual(p["active_runs"]["shells"], {AMD: "1/1", ARM: "0/0"}, "the one just started, and none of the forge's")

    def test_a_forge_run_holds_no_slot_only_while_it_waits_for_a_machine(self):
        limit = shells_cfg().limit("max_parallel_work")
        for status, started in (("queued", 1), ("in_progress", 0), ("approval", 0)):
            with self.subTest(status):
                gh = self.world(("web", 7))
                gh.runs += [{**fx.run(f"work site#{n} new a1"), "id": 8000 + n} for n in range(limit - 1)]
                run = {**fx.run("work app#3 new a1", status=status, created=fx.ago(minutes=30)), "updated_at": fx.ago(minutes=20), "forge_start": "x"}
                run.pop("id", None)
                gh.runs.append(run)
                gh.run_ledger(start_line("app", 3, AMD))
                self.assertEqual(len(works(plan(gh, shells_cfg(60, 60)))), started)

    def test_a_label_is_not_stale_while_its_run_is_older_than_the_newest_hundred(self):
        gh = self.older()
        gh.add_issue("site", 3, labels=("agent-ready", "agent-working"), labeled_at=fx.ago(hours=9))
        self.assertEqual([a for a in plan(gh, shells_cfg(1, 1))["actions"] if a["type"] in ("clear_working", "stuck")], [])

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

    def test_a_waiting_run_is_cancelled_only_if_its_sandbox_still_has_not_come(self):
        waits = [{"name": "Agent", "status": "queued", "runner_name": "", "steps": []}]
        for jobs, fail, cancelled in ((waits, {}, True), ([{"name": "Agent", "status": "in_progress", "runner_name": "x", "steps": []}], {}, False),
                                      ([{"name": "Agent", "status": "queued", "runner_name": "x"}], {}, False), ([], {}, False),
                                      (waits, {"cancel_run": GitHubError(409, "POST", "cancel", "already completed")}, False)):
            with self.subTest(jobs=jobs, fail=bool(fail)):
                control = FakeGitHub()
                control.jobs, control.fail = {77: jobs}, fail
                actor = act.Actor(shells_cfg(1, 1), None, control, "main")
                actor.run({"actions": [{"type": "move_run", "repo": "web", "issue": 7, "run": 77, "to": ARM, "why": "room"}]})
                self.assertEqual(bool(control.did("cancel_run")), cancelled)
                self.assertFalse(actor.failed)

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
        self.summaries = []
        with mock.patch.object(work.config, "load", lambda path=None: cfg), mock.patch.object(lanes.projects_mod, "load", lambda path=None: reg), \
                mock.patch.object(work, "remote_url", lambda cfg, repo: url), mock.patch.object(work.runtime, "summary", self.summaries.append):
            self.assertEqual(work.prepare(), 0)

    def summary_text(self):
        return "".join(self.summaries)

    def test_an_any_repository_runs_on_the_picked_set(self):
        self.prepare_with(shells_cfg(1, 1), arch="any", IN_SHELL=ARM)
        self.assertEqual((self.outputs["status"], self.outputs["shell"]), ("ready", ARM))

    def test_a_picked_set_of_another_size_that_takes_this_one_is_used(self):
        self.prepare_with(shells_cfg(1, 1, BOTH), IN_SHELL=SMALL, AGENT_SHELL_SIZES=SMALL)
        self.assertEqual(self.outputs["shell"], SMALL)

    def test_a_picked_set_without_the_runs_size_is_not_used(self):
        self.prepare_with(shells_cfg(1, 1, BOTH), IN_SHELL=SMALL, IN_SANDBOX="large", AGENT_SHELL_SIZES=f"{SMALL} {AMD}-large")
        self.assertEqual(self.outputs["shell"], AMD + "-large")

    def test_an_absent_input_is_the_label_as_before(self):
        self.prepare_with(shells_cfg(1, 1), arch="any")
        self.assertEqual(self.outputs["shell"], AMD)

    def test_an_absent_input_never_asks_for_a_label_sets_share(self):
        # A run started by hand: the wide label would let GitHub choose the set.
        self.prepare_with(shells_cfg(1, 3), arch="any", AGENT_SHELL_ANY=AMD + "-any")
        self.assertEqual(self.outputs["shell"], ARM, "the set with the most runners it may use, by its own label")
        self.assertIn("the planner picked no set for this run", self.summary_text())

    def test_an_absent_input_for_an_amd64_repository_is_the_amd64_set(self):
        self.prepare_with(shells_cfg(1, 3), AGENT_SHELL_ANY=AMD + "-any")
        self.assertEqual(self.outputs["shell"], AMD)
        self.assertNotIn("the planner picked no set", self.summary_text())

    def test_without_the_list_an_absent_input_is_the_wide_label_as_before(self):
        self.prepare_with(fx.cfg(), arch="any", AGENT_SHELL_ANY=AMD + "-any")
        self.assertEqual(self.outputs["shell"], AMD + "-any")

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
