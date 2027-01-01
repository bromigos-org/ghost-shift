"""Holds on a path the infrastructure broke (agentlib/infrahold.py): the Runs ledger's refund lines that name a cause hold new
starts on that path, the planner says why, and the shift doctor says what
fixes it. A run on the path that ends well clears it, or the time does.
Against the fake GitHub; no network."""

from __future__ import annotations

import dataclasses
import json
import unittest
from types import SimpleNamespace
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import doctor, infrahold, markers, planner, repotools


def refund(repo, issue, minutes, infra, tool="", run=None, reset=None):
    return fx.comment(markers.run_marker("refund", repo, issue, fx.EPOCH, run=run or 7_000_000 + issue * 10 + minutes, infra=infra, tool=tool,
                                         reset=reset) + "\nnote",
                      user=fx.ACTIONS_BOT, at=fx.ago(minutes=minutes))


def entries(*comments):
    return markers.run_entries(list(comments), fx.ACTIONS_BOT)


class AllowanceHold(unittest.TestCase):
    """2026-12-14 17:53Z: 13 `github_allowance` refunds since the night
    before held every start; past the hold's time one check ran at a time,
    and tickets that failed twice waited a day: 1 start, 0 of 23 slots in
    use, 63 ready. The allowance comes back by itself at GitHub's reset, so
    the hold lasts until then and no later, and then lifts whole."""

    def cut(self, reset_in=None, minutes=(50, 40, 30)):
        reset = (NOW + timedelta(minutes=reset_in)) if reset_in is not None else None
        return entries(*(refund("app", 7 + n, m, "github_allowance", reset=reset) for n, m in enumerate(minutes)),
                       refund("app", 7, 20, "github_allowance", reset=reset))

    def test_held_until_the_reset_github_gave_then_lifted_whole(self):
        lines = self.cut(reset_in=5)
        (hold,) = infrahold.holds(lines, [], NOW)
        self.assertEqual((hold["path"], hold["open"], hold["until"]), ("*", True, NOW + timedelta(minutes=5)))
        self.assertIs(infrahold.hold_for([hold], "app", 99, "", [], set()), hold, "every start waits until the reset")
        after = NOW + timedelta(minutes=6)
        self.assertEqual(infrahold.holds(lines, [], after), [], "past the reset nothing is held")
        in_flight = [("app", "", NOW - timedelta(minutes=1))]
        held = infrahold.holds(lines, [], after)
        for issue in (7, 8, 99):
            self.assertIsNone(infrahold.hold_for(held, "app", issue, "", in_flight, set()),
                              "no check one ticket at a time, and the ticket that failed twice starts too")

    def test_never_held_past_the_hour_github_gives_the_allowance(self):
        lines = self.cut(reset_in=None)
        (hold,) = infrahold.holds(lines, [], NOW)
        self.assertLessEqual(hold["until"], NOW - timedelta(minutes=20) + infrahold.ALLOWANCE_WINDOW)
        self.assertEqual(infrahold.holds(lines, [], hold["until"] + timedelta(seconds=1)), [], "without a reset: lifted at its time, whole")
        late = self.cut(reset_in=300)
        self.assertLessEqual(infrahold.holds(late, [], NOW)[0]["until"], NOW - timedelta(minutes=20) + infrahold.ALLOWANCE_WINDOW,
                             "a reset said later than the hour is held to the hour")

    def test_a_newer_reading_of_github_lifts_it_however_little_is_left(self):
        """In the week to 2026-12-22 every start was held for 19 hours, 2.6 of them with 1,500 or more left at the next
        reading. Act judges each start by the number itself (`allowance_kept`), so the cut holds none."""
        lines = self.cut(reset_in=30, minutes=(3, 2, 1))
        for left in (4510, 1200, 0):
            self.assertEqual(infrahold.holds(lines, [], NOW, allowance={"remaining": left, "limit": 5750, "at": NOW}), [], left)
        other = entries(refund("app", 7, 3, "network"), refund("app", 8, 2, "network"))
        self.assertEqual(len(infrahold.holds(other, [], NOW, allowance={"remaining": 4510, "limit": 5750, "at": NOW})), 1, "only the allowance's hold reads it")

    def test_with_no_reading_it_stays_until_the_reset(self):
        lines = self.cut(reset_in=30, minutes=(3, 2, 1))
        for nothing in (None, {}, {"remaining": None, "limit": None, "at": NOW}, {"remaining": 4510, "limit": 5750, "at": None}):
            (hold,) = infrahold.holds(lines, [], NOW, allowance=nothing)
            self.assertEqual((hold["path"], hold["until"]), ("*", NOW + timedelta(minutes=30)))
        self.assertEqual(infrahold.holds(lines, [], NOW + timedelta(minutes=30)), [])
        ended = [{"repo": "app", "shell": "", "at": NOW - timedelta(seconds=30)}]
        self.assertEqual(infrahold.holds(lines, ended, NOW), [], "or until a run ended well")

    def test_a_reading_older_than_the_last_refund_says_nothing(self):
        lines = self.cut(reset_in=30, minutes=(3, 2, 1))
        for ago, held in ((30, 1), (2, 1), (1, 1), (0.5, 0)):
            reading = {"remaining": 4510, "limit": 5750, "at": NOW - timedelta(minutes=ago)}
            self.assertEqual(len(infrahold.holds(lines, [], NOW, allowance=reading)), held, f"read {ago} minutes ago, the last refund 1 minute ago")

    def test_the_reset_is_on_the_refund_line_only_for_the_allowance(self):
        (line,) = self.cut(reset_in=5, minutes=())
        self.assertEqual(line["reset"], NOW + timedelta(minutes=5) - timedelta(microseconds=(NOW + timedelta(minutes=5)).microsecond))
        with self.assertRaises(ValueError):
            markers.run_marker("refund", "app", 7, fx.EPOCH, run=1, infra="network", reset=NOW)


class HeldClass(unittest.TestCase):
    def test_an_infrastructure_hold_is_counted_as_one_not_as_a_read(self):
        """2026-12-14: 32 tickets held on GitHub's allowance read as
        `queued_read` ("a read to try again next tick") in the tick's line."""
        from agentlib import held
        why = "held: GitHub's API allowance ran out, 20 time(s) since 23:01 UTC, on every start; clears when a run there succeeds, or at 19:46 UTC"
        self.assertEqual(held.classify("queued", why), "queued-infra")
        # 2026-12-22: 33 more stood behind "a path the infrastructure broke". The class stays, a store knows it; the words name the cause.
        hold, = infrahold.holds(entries(refund("app", 7, 3, "network"), refund("app", 8, 2, "network")), [], NOW)
        self.assertEqual(held.for_entry("waiting", {"kind": "queued", "why": infrahold.words(hold)})["words"], held.READY_HELD["queued-infra"])
        hold, = infrahold.holds(entries(refund("app", 7, 3, "github_allowance"), refund("app", 8, 2, "github_allowance")), [], NOW)
        self.assertEqual(held.for_entry("waiting", {"kind": "queued", "why": infrahold.words(hold)}), {"class": "queued-infra", "words": held.ALLOWANCE_WORDS, "who": "system"})
        self.assertEqual(held.classify("queued", "a read failed; next tick tries again"), "queued-read")

    def test_the_ready_tickets_line_says_githubs_allowance_by_its_name(self):
        cut, = infrahold.holds(entries(refund("app", 7, 3, "github_allowance"), refund("app", 8, 2, "github_allowance")), [], NOW)
        broken, = infrahold.holds(entries(refund("app", 7, 3, "network"), refund("app", 8, 2, "network")), [], NOW)

        def line(*whys):
            tick = SimpleNamespace(open_issues={"app": {n: {"labels": [{"name": "agent-ready"}]} for n in range(len(whys))}}, trial=[], actions=[], active_work=[],
                                   waiting=[{"repo": "app", "number": n, "kind": "queued", "why": why} for n, why in enumerate(whys)], account_held=set(),
                                   cfg=SimpleNamespace(label=lambda _n: "agent-ready", limit=lambda _n: 24), take_counts={}, direct_counts={}, plane_line="", held_lines=[], stale_dates_line="", forge_line=lambda: "")
            return planner._Planner.ready_held(tick)

        found = line(infrahold.words(cut), infrahold.words(cut), infrahold.words(broken))
        self.assertIn("3 not started: 2 wait for GitHub's allowance", found["line"])
        self.assertIn("1 a path the infrastructure broke", found["line"])
        self.assertEqual(found["held"], {"queued-infra": 3})
        self.assertNotIn("infrastructure broke", line(infrahold.words(cut))["line"])


class PlannerReading(unittest.TestCase):
    def test_the_planners_own_answers_are_such_a_reading(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7)
        cuts = [refund("app", 8 + n, m, "github_allowance") for n, m in enumerate((3, 2, 1))]
        p = planner._Planner.__new__(planner._Planner)
        p.run_lines, p.work_successes, p.forge_successes, p.now, p._infra_holds = entries(*cuts), [], [], NOW, None
        p.gh = type("G", (), {"rate": {}})()
        self.assertEqual(len(p.infra_holds()), 1, "no reading yet: held")
        p._infra_holds, p.gh.rate = None, {"core": {"remaining": 675, "limit": 5750, "reset": 0}}
        self.assertEqual(p.infra_holds(), [], "its answers say what is left: Act judges each start by it")


class Holds(unittest.TestCase):
    def test_two_of_one_cause_on_one_repository_hold_it_and_name_the_fix(self):
        lines = entries(refund("brodec", 3, 40, "tool_missing", "flutter"), refund("brodec", 4, 10, "tool_missing", "flutter"))
        (hold,) = infrahold.holds(lines, [], NOW)
        self.assertEqual((hold["cause"], hold["path"], hold["failures"], hold["tool"]), ("tool_missing", "repo:brodec", 2, "flutter"))
        self.assertIn("the shell has no `flutter`", hold["fix"])
        self.assertEqual(hold["until"], NOW - timedelta(minutes=10) + infrahold.TTL)
        self.assertTrue(infrahold.covers(hold["path"], "brodec", ""))
        self.assertFalse(infrahold.covers(hold["path"], "app", ""), "other repositories go on")
        self.assertIn("held: a tool the tests need is not installed on the runner (`flutter`), 2 time(s)", infrahold.words(hold))

    def test_one_failure_holds_nothing(self):
        self.assertEqual(infrahold.holds(entries(refund("brodec", 3, 10, "lane_mismatch")), [], NOW), [])

    def test_one_missing_tool_holds_its_ticket_not_the_path(self):
        """The throughput analysis of 2026-12-12: a ticket that failed on a
        missing tool is not started again on the same shell; the others go on."""
        (hold,) = infrahold.holds(entries(refund("brodec", 3, 10, "tool_missing", "flutter")), [], NOW)
        self.assertEqual((hold["tool"], hold["open"], hold["items_only"]), ("flutter", False, True))
        self.assertTrue(infrahold.holds_item(hold, "brodec", 3))
        self.assertFalse(infrahold.holds_item(hold, "brodec", 4))
        checks: set = set()
        self.assertIs(infrahold.hold_for([hold], "brodec", 3, "", [], checks), hold)
        self.assertIsNone(infrahold.hold_for([hold], "brodec", 4, "", [], checks))
        self.assertIsNone(infrahold.hold_for([hold], "brodec", 5, "", [], checks), "no check one at a time: the path is not held")
        self.assertIn("this ticket failed on it already", infrahold.words(hold))
        self.assertEqual(infrahold.holds(entries(refund("brodec", 3, 10, "tool_missing", "flutter")),
                                         [{"repo": "brodec", "issue": 3, "shell": "", "at": NOW - timedelta(minutes=5)}], NOW), [], "its own success ends it")

    def test_a_run_that_never_called_the_tool_says_nothing_of_it(self):
        """lab-infra#2078, 2026-12-26: every good run of the repository freed it, and it was started 16 times in 32 hours."""
        lines = entries(refund("lab", 3, 40, "tool_missing", "ansible-playbook"), refund("lab", 4, 30, "tool_missing", "ansible-playbook"),
                        refund("lab", 6, 20, "tool_missing", "helm"))

        def after(issue):
            return {h["tool"]: h for h in infrahold.holds(lines, [{"repo": "Lab", "issue": issue, "shell": "", "at": NOW - timedelta(minutes=5)}], NOW)}

        held = after(9)
        self.assertEqual({tool: (h["open"], infrahold.holds_item(h, "lab", 3)) for tool, h in held.items()}, {"ansible-playbook": (False, True), "helm": (False, False)})
        self.assertIsNone(infrahold.hold_for(list(held.values()), "lab", 9, "", [], set()), "work that does not call it goes on, not one at a time")
        self.assertEqual(set(after(4)), {"helm"}, "a ticket that had failed on it got past it: the shell has it")
        self.assertEqual(set(after(6)), {"ansible-playbook"}, "each tool for itself")

    def test_a_shell_that_got_the_tool_since_frees_it_at_once(self):
        lines, asked = entries(refund("lab", 3, 40, "tool_missing", "ansible-playbook"), refund("app", 4, 30, "network"), refund("app", 5, 20, "network")), []

        def got(tool, since):
            asked.append((tool, since))
            return got.said

        for got.said, causes in ((False, ["network", "tool_missing"]), (True, ["network"])):
            self.assertEqual(sorted(h["cause"] for h in infrahold.holds(lines, [], NOW, shell_got=got)), causes)
        self.assertEqual(asked, [("ansible-playbook", NOW - timedelta(minutes=40))] * 2, "asked of a missing tool alone")

    def test_a_success_on_the_path_or_the_time_clears_it(self):
        lines = entries(refund("brodec", 3, 40, "tool_missing"), refund("brodec", 4, 30, "tool_missing"))
        self.assertEqual(infrahold.holds(lines, [{"repo": "brodec", "shell": "", "at": NOW - timedelta(minutes=5)}], NOW), [])
        self.assertTrue(infrahold.holds(lines, [{"repo": "app", "shell": "", "at": NOW - timedelta(minutes=5)}], NOW), "a success elsewhere clears nothing")
        self.assertTrue(infrahold.holds(lines, [{"repo": "brodec", "shell": "", "at": NOW - timedelta(minutes=35)}], NOW), "a success before the last failure neither")
        (later,) = infrahold.holds(lines, [], NOW + infrahold.TTL)
        self.assertFalse(later["open"], "it opens by itself to the tickets that have not failed there")
        self.assertEqual(infrahold.holds(lines, [], NOW + infrahold.ITEM_TTL), [], "and ends for those that did")

    def test_paths(self):
        start = fx.comment(markers.run_marker("start", "app", 5, fx.EPOCH, "new", 1, shell="example-shell-big") + "\nnote", user=fx.ACTIONS_BOT, at=fx.ago(minutes=50))
        lines = entries(start, refund("app", 5, 20, "network"), refund("app", 5, 10, "network"),
                        refund("app", 6, 20, "github_allowance"), refund("x", 1, 10, "github_allowance"),
                        refund("app", 7, 20, "account_held"), refund("app", 8, 10, "account_held"))
        paths = {(h["cause"], h["path"]) for h in infrahold.holds(lines, [], NOW)}
        self.assertEqual(paths, {("network", "shell:example-shell-big"), ("github_allowance", "*")}, "account holds are the broker's")

    def test_the_tool_is_held_to_its_shape(self):
        line = markers.run_marker("refund", "app", 3, fx.EPOCH, run=9, infra="tool_missing", tool="flutter")
        self.assertIn("tool=flutter", line)
        for infra, tool in (("network", "flutter"), ("tool_missing", "./x.sh"), ("tool_missing", "a b")):
            with self.subTest(tool=tool), self.assertRaises(ValueError):
                markers.run_marker("refund", "app", 3, fx.EPOCH, run=9, infra=infra, tool=tool)


class MirrorAway(unittest.TestCase):
    """Public work that could not be compared with private code (docs/security.md, "Private code")."""

    def test_one_run_alone_is_reported_after_an_hour_and_holds_nobody(self):
        self.assertEqual(infrahold.holds(entries(refund("app", 3, 50, "mirror_down")), [], NOW), [], "not yet an hour")
        (hold,) = infrahold.holds(entries(refund("app", 3, 70, "mirror_down")), [], NOW)
        self.assertEqual((hold["path"], hold["failures"], hold["open"]), ("repo:app", 1, False))
        for issue in (3, 4):
            self.assertIsNone(infrahold.hold_for([hold], "app", issue, "", [], set()), "its own next start is what finds the mirror back")
        self.assertEqual(infrahold.holds(entries(refund("app", 3, 70, "mirror_down")), [{"repo": "app", "shell": "", "at": NOW - timedelta(minutes=5)}], NOW), [])

    def test_no_other_cause_is_reported_for_one_run(self):
        for cause in ("network", "lane_mismatch", "broker_down"):
            self.assertEqual(infrahold.holds(entries(refund("app", 3, 70, cause)), [], NOW), [], cause)

    def test_a_ticket_that_failed_twice_checks_the_mirror_itself(self):
        """It may be the only one on its repository: it must not wait a day for another to end well."""
        lines = entries(refund("app", 3, 110, "mirror_down"), refund("app", 3, 60, "mirror_down"))
        (hold,) = infrahold.holds(lines, [], NOW)
        self.assertFalse(hold["open"])
        self.assertIsNone(infrahold.hold_for([hold], "app", 3, "", [], set()))
        (fresh,) = infrahold.holds(entries(refund("app", 3, 40, "mirror_down"), refund("app", 3, 10, "mirror_down")), [], NOW)
        self.assertIsNotNone(infrahold.hold_for([fresh], "app", 3, "", [], set()), "and not again within the hold")

    def test_the_doctor_files_one_ticket_for_every_repository(self):
        def hold(repo, failures, waiting):
            return {"cause": "mirror_down", "path": f"repo:{repo}", "failures": failures, "first": f"2026-12-03T0{failures}:19:00Z",
                    "until": "2026-12-03T03:30:00Z", "tool": "", "fix": infrahold.FIXES["mirror_down"], "waiting": waiting}
        (found,) = doctor.check_infra_holds({"infra_holds": [hold("site", 2, 2), hold("app", 1, 1)], "control_repo": "control", "taken_at": "2026-12-03T03:00:00Z"})
        self.assertEqual((found.action, found.repo, found.lane), ("ticket", "control", "lead"))
        self.assertIn("Finished work on app, site is not published: since 2026-12-03T01:19:00Z", found.summary)
        self.assertEqual(found.facts["waiting"], 3)
        self.assertIn("look at its pod", found.ticket_body.lower())


class OncePerTicket(unittest.TestCase):
    """Past its open time a hold keeps off only the tickets that failed
    there, and lets the others through one at a time as the path's check."""

    def held(self, *refunds, successes=()):
        return infrahold.holds(entries(*refunds), list(successes), NOW)

    def test_after_the_open_time_a_ticket_that_failed_twice_stays_held(self):
        (hold,) = self.held(refund("app", 3, 130, "tool_missing", run=81), refund("app", 3, 100, "tool_missing", run=82), refund("app", 4, 60, "tool_missing"))
        self.assertFalse(hold["open"])
        self.assertEqual(hold["items"], {("app", 3): 2, ("app", 4): 1})
        self.assertEqual(hold["items_until"], NOW - timedelta(minutes=60) + infrahold.ITEM_TTL)
        self.assertTrue(infrahold.holds_item(hold, "App", 3), "twice, the repository's name in any case")
        self.assertTrue(infrahold.holds_item(hold, "app", 4), "once is enough for a missing tool: the shell lacks it next time too")
        self.assertFalse(infrahold.holds_item(hold, "app", 7))
        self.assertIn("this ticket failed on it already", infrahold.words(hold))
        (other,) = self.held(refund("app", 3, 130, "lane_mismatch", run=81), refund("app", 3, 100, "lane_mismatch", run=82), refund("app", 4, 60, "lane_mismatch"))
        self.assertTrue(infrahold.holds_item(other, "app", 3))
        self.assertFalse(infrahold.holds_item(other, "app", 4), "another cause: once, it may be the check")
        self.assertIn("this ticket failed there twice already", infrahold.words(other))

    def test_one_check_at_a_time(self):
        held = self.held(refund("app", 3, 130, "tool_missing", run=81), refund("app", 3, 100, "tool_missing", run=82), refund("app", 4, 60, "tool_missing"))
        checks: set = set()
        self.assertIsNotNone(infrahold.hold_for(held, "app", 3, "", [], checks), "a ticket that failed there twice")
        self.assertIsNone(infrahold.hold_for(held, "app", 7, "", [], checks), "the first other ticket is the check")
        second = infrahold.hold_for(held, "app", 8, "", [], checks)
        self.assertTrue(second["checking"], "one check a tick")
        self.assertIn("another ticket is checking the path now", infrahold.words(second))
        self.assertIsNone(infrahold.hold_for(held, "other", 9, "", [], checks), "another repository goes on")
        # Next tick: the check still runs, so nobody else starts; once it has ended, the next one may.
        running = [("app", "", NOW - timedelta(minutes=10))]
        self.assertTrue(infrahold.hold_for(held, "app", 8, "", running, set())["checking"])
        older = [("app", "", NOW - timedelta(minutes=70))]
        self.assertIsNone(infrahold.hold_for(held, "app", 8, "", older, set()), "a run that started before the last failure checks nothing")

    def test_a_ticket_another_hold_keeps_off_is_no_check(self):
        held = self.held(refund("app", 3, 100, "broker_down"), refund("site", 4, 60, "broker_down"),
                         refund("brodec", 5, 30, "tool_missing", run=81), refund("brodec", 5, 20, "tool_missing", run=82))
        checks: set = set()
        self.assertEqual(infrahold.hold_for(held, "brodec", 5, "", [], checks)["path"], "repo:brodec")
        self.assertEqual(checks, set(), "brodec's own hold kept it off, so it checks nothing")
        self.assertIsNone(infrahold.hold_for(held, "app", 7, "", [], checks))
        self.assertEqual(checks, {("broker_down", "*")})

    def test_a_failed_check_holds_the_path_again_at_once(self):
        (hold,) = self.held(refund("app", 3, 600, "tool_missing"), refund("app", 4, 570, "tool_missing"), refund("app", 7, 5, "tool_missing"))
        self.assertTrue(hold["open"], "one failure on a path that tripped in the last day")
        self.assertEqual((hold["failures"], hold["items"]), (3, {("app", 3): 1, ("app", 4): 1, ("app", 7): 1}))
        self.assertIsNotNone(infrahold.hold_for([hold], "app", 8, "", [], set()))

    def test_a_success_or_a_day_ends_it(self):
        lines = (refund("app", 3, 100, "tool_missing"), refund("app", 4, 60, "tool_missing"))
        self.assertEqual(self.held(*lines, successes=[{"repo": "app", "shell": "", "at": NOW - timedelta(minutes=5)}]), [])
        self.assertEqual(self.held(refund("app", 3, 25 * 60, "tool_missing"), refund("app", 4, 24 * 60 + 5, "tool_missing")), [])
        self.assertEqual(self.held(refund("app", 3, 300, "lane_mismatch"), refund("app", 4, 100, "lane_mismatch")), [],
                         "two failures further apart than the window trip nothing")
        (apart,) = self.held(refund("app", 3, 300, "tool_missing"), refund("app", 4, 100, "tool_missing"))
        self.assertTrue(apart["items_only"], "a missing tool still holds the two tickets that failed on it, not the path")


class TheShellsImage(unittest.TestCase):
    """The planner: did the lab pin a new image of the shell since, with the tool?"""

    def got(self, pins, tools, tool="ansible-playbook", failed=300, lab="lab"):
        """`pins`: [(minutes ago, the commit its image was built from)], the oldest first; `tools`: {that commit: what its image has}."""
        gh = FakeGitHub()
        commits = [(fx.ago(minutes=m), f"{n}" * 40) for n, (m, _built) in enumerate(pins, 1)]
        for (_at, sha), (_m, built) in zip(commits, pins):
            gh.contents[(lab, sha, repotools.SHELL_PIN_FILE)] = f"  image: ghcr.io/x/agent-shell:sha-{built}@sha256:{'0' * 64}\n"
        for built, has in tools.items():
            gh.contents[(lab, built, repotools.SHELL_TOOLS_FILE)] = json.dumps({"tools": {name: {"arch": ["amd64"]} for name in has}})

        def request(method, path, query):
            self.assertEqual((method, path, query["path"]), ("GET", f"repos/{fx.cfg().org}/{lab}/commits", repotools.SHELL_PIN_FILE))
            return [{"sha": sha} for at, sha in reversed(commits) if at <= query["until"]][:1]

        gh.request = request
        p = planner._Planner(fx.cfg(), gh, NOW, 1, [])
        with mock.patch.object(p, "lab_repo", lambda: lab):
            return p.shell_got(tool, NOW - timedelta(minutes=failed))

    OLD, NEW = "a" * 40, "b" * 40
    TOOLS = {OLD: ["helm"], NEW: ["helm", "ansible-playbook"]}

    def test_a_new_image_with_the_tool(self):
        self.assertTrue(self.got([(9000, self.OLD), (60, self.NEW)], self.TOOLS))
        self.assertTrue(self.got([(9000, self.OLD), (60, self.NEW)], self.TOOLS, failed=45), "it failed on the old image, 15 minutes after the new pin")

    def test_no_new_image_or_one_without_it(self):
        self.assertFalse(self.got([(9000, self.OLD)], self.TOOLS))
        self.assertFalse(self.got([(9000, self.OLD), (60, self.NEW)], {self.OLD: ["helm"], self.NEW: ["helm"]}))
        self.assertFalse(self.got([(9000, self.OLD), (10, self.NEW)], self.TOOLS), "not on every machine yet")
        self.assertFalse(self.got([(9000, self.OLD), (400, self.NEW)], self.TOOLS), "it failed on the new image, whatever its list says")
        self.assertFalse(self.got([(9000, self.OLD), (60, self.OLD)], self.TOOLS), "the values changed, the image did not")

    def test_what_cannot_be_read_is_no(self):
        self.assertFalse(self.got([(9000, self.OLD), (60, self.NEW)], {}))
        self.assertFalse(self.got([], self.TOOLS))
        self.assertFalse(self.got([(9000, self.OLD), (60, self.NEW)], self.TOOLS, lab=""))


class Replay(unittest.TestCase):
    """ticket 1543's check: 3 December 2026 replayed through the holds, a tick
    every 10 minutes from 01:00 to 23:00 UTC. What broke that day (the
    runs' logs; docs/how-it-works.md, "When a run fails on infrastructure"):
    GitHub's allowance, spent from 02:00 to 03:00; `flutter` missing on the
    shell for brodec's tests all day; the egress proxy's name not resolving
    on the amd64 machine's shell set from 04:00 to 05:30. A run fails 20 minutes in
    on a broken path (a refund line naming the cause) and ends well after 40
    otherwise. Pass: no ticket fails three times on one cause (started more
    than once again on the same broken path),
    every ticket on a path that mends is done, and the hold names its path."""

    START = NOW.replace(hour=1, minute=0, second=0, microsecond=0)
    SHELLS = ("example-agents-shell", "example-agents-shell-spark")

    def broken(self, repo, shell, at):
        minutes = (at - self.START).total_seconds() / 60
        if 60 <= minutes < 120:
            return "github_allowance"
        if repo == "brodec":
            return "tool_missing"
        if shell == "example-agents-shell" and 180 <= minutes < 270:
            return "network"
        return ""

    def test_no_ticket_restarts_more_than_once_on_the_same_cause(self):
        tickets = [(repo, n) for repo in ("brodec", "app", "site", "docs") for n in range(1, 7)]
        lines, successes, running, done = [], [], {}, set()
        starts: dict = {}
        failed: dict = {}
        tool_hold_named = False
        for tick in range(0, 22 * 60, 10):
            now = self.START + timedelta(minutes=tick)
            for key, (shell, began, cause) in list(running.items()):
                if cause and now >= began + timedelta(minutes=20):
                    lines.append({"kind": "refund", "repo": key[0], "issue": key[1], "infra": cause, "tool": "flutter" if cause == "tool_missing" else "",
                                  "at": began + timedelta(minutes=20)})
                    failed[(key, cause)] = failed.get((key, cause), 0) + 1
                    del running[key]
                elif not cause and now >= began + timedelta(minutes=40):
                    successes.append({"repo": key[0], "shell": shell, "at": began + timedelta(minutes=40)})
                    done.add(key)
                    del running[key]
            held = infrahold.holds(lines, successes, now)
            tool_hold_named |= any(h["path"] == "repo:brodec" and h["cause"] == "tool_missing" and "flutter" in h["fix"] for h in held)
            checks: set = set()
            slots = 9 - len(running)
            for key in tickets:
                if slots <= 0:
                    break
                if key in done or key in running:
                    continue
                # The planner's pick: the shell set with more room (agentlib/lanes.pick_shell).
                busy = {s: sum(1 for v in running.values() if v[0] == s) for s in self.SHELLS}
                shell = max(self.SHELLS, key=lambda s: ((4, 5)[self.SHELLS.index(s)] - busy[s], -self.SHELLS.index(s)))
                last_shell = next((line["shell"] for line in reversed(lines) if line["kind"] == "start" and (line["repo"], line["issue"]) == key), shell)
                if infrahold.hold_for(held, key[0], key[1], last_shell, [(r, s, b) for (r, _), (s, b, _) in running.items()], checks):
                    continue
                cause = self.broken(key[0], shell, now)
                lines.append({"kind": "start", "repo": key[0], "issue": key[1], "shell": shell, "at": now})
                running[key] = (shell, now, cause)
                slots -= 1
                starts[key] = starts.get(key, 0) + 1
        # Started again more than once on the same broken path: a third failure of one cause.
        again = {k: n for k, n in failed.items() if n > 2}
        self.assertEqual(again, {}, "a ticket started again more than once on the same infrastructure failure")
        # A missing tool fails a ticket once (2026-12-12): it is not the
        # path's check after that, it waits for the shell to have the tool.
        self.assertTrue(any(c == "tool_missing" for (_k, c) in failed), "brodec's tickets met the missing tool")
        self.assertEqual({k: n for k, n in failed.items() if k[1] == "tool_missing" and n > 1}, {}, "a missing tool fails a ticket once")
        self.assertLess(sum(failed.values()), 2 * len(tickets), "the holds keep failures to a few per path")
        self.assertTrue(tool_hold_named, "the hold names brodec's path and the missing tool")
        self.assertEqual({k for k in tickets if k[0] != "brodec"} - done, set(), "every ticket on a path that mended is done")
        self.assertEqual({k for k in tickets if k[0] == "brodec"} & done, set())


class Planner(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo("other")

    def plan(self):
        c = dataclasses.replace(fx.cfg(), limits={**fx.cfg().limits, "max_new_work_per_tick": 10, "max_parallel_work": 10})
        return planner.build_plan(c, self.gh, NOW, 2)

    def test_a_held_path_starts_nothing_and_says_why(self):
        self.gh.add_issue("app", 7, labels=("agent-ready",))
        self.gh.add_issue("other", 8, labels=("agent-ready",))
        self.gh.run_ledger(refund("app", 3, 40, "tool_missing", "flutter"), refund("app", 4, 10, "tool_missing", "flutter"))
        p = self.plan()
        works = {(a["repo"], a["issue"]) for a in p["actions"] if a["type"] == "work"}
        self.assertNotIn(("app", 7), works)
        self.assertIn(("other", 8), works, "another repository goes on")
        (wait,) = [w for w in p["waiting"] if (w["repo"], w["number"]) == ("app", 7)]
        self.assertIn("held: a tool the tests need is not installed on the runner (`flutter`)", wait["why"])
        (hold,) = p["infra_holds"]
        self.assertEqual((hold["path"], hold["tool"]), ("repo:app", "flutter"))
        self.assertIn("the shell has no `flutter`", hold["fix"])

    def test_past_its_open_time_one_other_ticket_checks_the_path(self):
        for n in (3, 7, 8):
            self.gh.add_issue("app", n, labels=("agent-ready",))
        self.gh.run_ledger(refund("app", 3, 130, "tool_missing", "flutter", run=81), refund("app", 3, 100, "tool_missing", "flutter", run=82),
                           refund("app", 4, 60, "tool_missing", "flutter"))
        p = self.plan()
        works = {(a["repo"], a["issue"]) for a in p["actions"] if a["type"] == "work"}
        self.assertEqual(works & {("app", 3), ("app", 7), ("app", 8)}, {("app", 7)})
        why = {w["number"]: w["why"] for w in p["waiting"] if w["repo"] == "app"}
        self.assertIn("this ticket failed on it already", why[3])
        self.assertIn("another ticket is checking the path now", why[8])
        (hold,) = p["infra_holds"]
        self.assertFalse(hold["open"])
        self.assertTrue(hold["tickets_until"])

    def test_a_check_that_does_not_start_gives_the_check_to_the_next_ticket(self):
        # 2026-12-14: the first ticket let through as a held path's check
        # waited (for a review), and every other ready ticket waited on that
        # check that never ran: 47 held, 0 started for 13 h.
        for n in (3, 7, 8, 9):
            self.gh.add_issue("app", n, labels=("agent-ready",))
        self.gh.run_ledger(refund("app", 3, 130, "tool_missing", "flutter", run=81), refund("app", 3, 100, "tool_missing", "flutter", run=82),
                           refund("app", 4, 60, "tool_missing", "flutter"))
        real = planner._Planner.closed_elsewhere

        def elsewhere(planner_self, name, number):
            if (name, number) == ("app", 7):
                planner_self.wait(name, number, "has-pr", "pull request #70 is open for it")
                return True
            return real(planner_self, name, number)

        with mock.patch.object(planner._Planner, "closed_elsewhere", elsewhere):
            p = self.plan()
        works = {(a["repo"], a["issue"]) for a in p["actions"] if a["type"] == "work"}
        self.assertEqual(works & {("app", 3), ("app", 7), ("app", 8), ("app", 9)}, {("app", 8)}, "the next ticket is the check")
        why = {w["number"]: w["why"] for w in p["waiting"] if w["repo"] == "app"}
        self.assertIn("another ticket is checking the path now", why[9], "still one check a tick")
        self.assertEqual(why[7], "pull request #70 is open for it")

    def test_a_run_there_that_ended_well_clears_it(self):
        self.gh.add_issue("app", 7, labels=("agent-ready",))
        self.gh.run_ledger(refund("app", 3, 40, "tool_missing"), refund("app", 4, 10, "tool_missing"))
        run = fx.register(2_900_001, "work.yml", "work app#5 new a1", created=fx.ago(minutes=8), updated=fx.ago(minutes=2))
        self.gh.runs.append(dict(fx.RUN_INFOS[run], conclusion="success"))
        p = self.plan()
        self.assertIn(("app", 7), {(a["repo"], a["issue"]) for a in p["actions"] if a["type"] == "work"})
        self.assertNotIn("infra_holds", p)


class Doctor(unittest.TestCase):
    def test_the_doctor_names_the_hold_and_its_fix(self):
        hold = {"cause": "tool_missing", "path": "repo:brodec", "failures": 3, "first": "2026-12-03T02:19:00Z", "until": "2026-12-03T03:30:00Z",
                "tool": "flutter", "fix": infrahold.FIXES["tool_missing"].replace("{tool}", "flutter")}
        (finding,) = doctor.check_infra_holds({"infra_holds": [hold], "control_repo": "control", "taken_at": "2026-12-03T03:00:00Z"})
        self.assertEqual((finding.check, finding.action, finding.repo), ("infra_holds", "ticket", "control"))
        self.assertIn("The ghosts' shell has no `flutter`", finding.summary)
        self.assertIn("## What fixes it", finding.ticket_body)
        self.assertIn("images/agent-shell", finding.ticket_body)
        self.assertEqual(finding.ticket_title, "The ghosts' shell has no `flutter`: add it to the shell image")

    def test_one_ticket_per_missing_tool_for_the_lab(self):
        """Not one per repository and day: one per program while it is missing."""
        def hold(path, tool, failures=2):
            return {"cause": "tool_missing", "path": path, "failures": failures, "first": "2026-12-03T02:19:00Z", "until": "2026-12-03T03:30:00Z",
                    "tool": tool, "fix": infrahold.FIXES["tool_missing"].replace("{tool}", tool)}
        data = {"infra_holds": [hold("repo:brodec", "flutter"), hold("repo:lab-infra", "helm"), hold("repo:bromigOS", "helm", 1),
                                {"cause": "network", "path": "shell:x", "failures": 2, "first": "a", "until": "b", "fix": "f"}],
                "control_repo": "control", "lab_repo": "lab-infra", "taken_at": "2026-12-03T03:00:00Z"}
        found = {f.key: f for f in doctor.check_infra_holds(data)}
        self.assertEqual(sorted(found), ["infra_holds:network:shell:x:2026-12-03", "infra_holds:tool_missing:flutter", "infra_holds:tool_missing:helm"])
        helm = found["infra_holds:tool_missing:helm"]
        self.assertEqual((helm.repo, helm.facts), ("lab-infra", {"cause": "tool_missing", "tool": "helm"}))
        self.assertIn("bromigOS, lab-infra", helm.title)
        self.assertIn("3 run(s)", helm.summary)
        later = doctor.check_infra_holds({**data, "infra_holds": [hold("repo:agents", "helm")], "taken_at": "2026-12-05T03:00:00Z"})
        self.assertEqual(later[0].fingerprint, helm.fingerprint, "the same ticket on another day and repository")
        self.assertEqual(doctor.check_infra_holds({"infra_holds": []}), [])


if __name__ == "__main__":
    unittest.main()
