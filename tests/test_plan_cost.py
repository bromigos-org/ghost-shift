"""What the tick's Plan step cost (agentlib/plancost.py, scripts/plan_cost.py;
docs/how-it-works.md, "What Plan cost").

The planner is a gated path, so the first test is the one that matters: the
same inputs give byte-for-byte the same plan with the clock as without it,
for a tick that starts work, starts a fix round and merges.
"""

import contextlib
import dataclasses
import io
import json
import os
import re
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from unittest import mock

import fake_github as fx
from fake_github import NOW, SHA, FakeGitHub

import plan as plan_script

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import plan_cost
import ticklimits
from agentlib import feed, ledgerread, markers, plancost, planner
from agentlib.github import ACTIONS_BOT, GitHub, GitHubError


def busy_org() -> FakeGitHub:
    """`app#7` ready (a start), `lib#12` with a failed check (a fix round),
    `web#12` green and approved (a merge)."""
    gh = FakeGitHub()
    for name in ("app", "lib", "web"):
        gh.add_repo(name)
    gh.add_issue("app", 7)
    gh.add_pull("lib", 12, 7)
    gh.checks[("lib", SHA)] = [fx.check("build"), fx.check("lint", conclusion="failure")]
    gh.add_pull("web", 12, 7)
    gh.checks[("web", SHA)] = [fx.check()]
    gh.state_issue("Reviews", 2, [fx.ledger("web", 7, SHA, "approve", "low")])
    return gh


class Ticking:
    """A clock that moves one second each time it is read."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 1.0
        return self.t


def build(clock=None, facts=None) -> tuple[str, FakeGitHub]:
    gh = busy_org()
    made = planner.build_plan(fx.cfg(), gh, NOW, 2, (), facts=facts, clock=clock(gh) if clock else None)
    return json.dumps(made, sort_keys=True), gh


class NoBehaviourChange(unittest.TestCase):
    def test_the_same_inputs_give_the_same_plan_with_and_without_the_clock(self):
        without, gh_without = build()
        with_clock, gh_with = build(lambda gh: plancost.Clock(gh, now=Ticking()))
        self.assertEqual(with_clock, without)
        # And the same reads, in the same number.
        self.assertEqual(gh_with.calls, gh_without.calls)
        decided = sorted((a["type"], a.get("mode", ""), a["repo"]) for a in json.loads(without)["actions"])
        self.assertEqual(decided, [("merge", "", "web"), ("work", "fix", "lib"), ("work", "new", "app")])

    def test_with_the_status_feeds_reads_too(self):
        without, _ = build(facts=feed.collect)
        with_clock, _ = build(lambda gh: plancost.Clock(gh, now=Ticking()), facts=feed.collect)
        self.assertEqual(with_clock, without)


class OutOfTime(unittest.TestCase):
    """2026-12-12: Plans of 830 s ran into the tick job's 15 minutes and were
    cancelled, so nothing was planned at all. Past PLAN_SOFT_SECONDS the
    phases after the starts are left for the next tick, said by name; the
    starts, the fix rounds, the merges and the scheduled jobs still go."""

    def test_past_the_deadline_the_starts_still_go_and_the_rest_waits(self):
        class Slow(Ticking):
            def __call__(self):
                self.t += 60.0      # a minute each read: past 420 s within the reads
                return self.t
        clocks = []

        def make(gh):
            clocks.append(plancost.Clock(gh, now=Slow()))
            return clocks[-1]
        made, _ = build(make)
        plan = json.loads(made)
        decided = sorted((a["type"], a.get("mode", ""), a["repo"]) for a in plan["actions"])
        self.assertEqual(decided, [("merge", "", "web"), ("work", "fix", "lib"), ("work", "new", "app")])
        self.assertIn("person_merges", plan["skipped_phases"])
        self.assertIn("handle_keep", plan["skipped_phases"])
        for kept in ("handle_schedules", "handle_lead", "start_new_work", "report"):
            self.assertIn(kept, clocks[0].phases, kept)
            self.assertNotIn(kept, plan["skipped_phases"])
        self.assertNotIn("person_merges", clocks[0].phases)
        self.assertTrue(any(w.startswith(f"Plan ran past {planner.PLAN_SOFT_SECONDS} s") and "person_merges" in w for w in plan["warnings"]))

    def test_between_the_soft_line_and_the_decisions_line_the_decisions_still_go(self):
        """2026-12-19, 04:00 to 10:00 PT: every Plan passed 420 s before VECTOR's moves, choices and acts, so none ran and
        186 cards waited on the lead. They are cheap and nothing else carries them out: they go up to 480 s."""
        clocks = []

        class Late(Ticking):
            def __call__(self):
                # Once the starts are done, the clock stands 10 s past the soft line: well before the decisions' line.
                if clocks and "start_new_work" in clocks[0].phases:
                    return planner.PLAN_SOFT_SECONDS + 10 + 1.0
                self.t += 1.0
                return min(self.t, 100.0)

        def make(gh):
            clocks.append(plancost.Clock(gh, now=Late()))
            return clocks[-1]
        plan = json.loads(build(make)[0])
        for phase in planner.DECISION_PHASES:
            self.assertIn(phase, clocks[0].phases, phase)
            self.assertNotIn(phase, plan["skipped_phases"])
        self.assertIn("handle_keep", plan["skipped_phases"], "the rest waits as before")
        self.assertIn("person_merges", plan["skipped_phases"])
        self.assertLessEqual(planner.PLAN_DECISIONS_SECONDS + 128 + 20, plan_script.PLAN_HARD_SECONDS,
                             "the report's longest time (128 s, 2026-12-19) and room to spare are left before the hard stop")
        self.assertLess(planner.PLAN_SOFT_SECONDS, planner.PLAN_DECISIONS_SECONDS)

    def test_what_the_lead_decided_is_told_when_the_rest_of_the_ghosts_tickets_waits(self):
        """2026-12-23: that phase was left out of every whole Plan for two hours. No decision of the lead's reached its
        ticket, and its list of what waits for it was empty."""
        for past, goes in ((planner.PLAN_LEAD_SECONDS - 10, True), (planner.PLAN_LEAD_SECONDS + 10, False)):
            clocks = []

            class Late(Ticking):
                def __call__(self):
                    if clocks and "start_new_work" in clocks[0].phases:
                        return past + 1.0
                    self.t += 1.0
                    return min(self.t, 100.0)

            def make(gh):
                clocks.append(plancost.Clock(gh, now=Late()))
                return clocks[-1]
            with mock.patch.object(planner._Planner, "announce_triage") as told, mock.patch.object(planner._Planner, "triage_queue") as listed:
                plan = json.loads(build(make)[0])
            self.assertIn("ghost_tickets", plan["skipped_phases"])
            self.assertEqual((told.call_count, listed.call_count), (int(goes), int(goes)))
            self.assertEqual("lead_decisions" in plan["skipped_phases"], not goes)
        self.assertLessEqual(planner.PLAN_LEAD_SECONDS + 10 + 31 + 60, plan_script.PLAN_HARD_SECONDS, "the report has its time and spare before the hard stop")

    def test_plan_with_its_alarm_fits_the_job_and_the_settle_window(self):
        from agentlib import incremental
        longest = plan_script.PLAN_HARD_SECONDS + plan_script.PLAN_ALARM_MARGIN
        self.assertLessEqual(longest, incremental.SETTLE, "the incremental Plan's settle window holds a whole Plan")
        with open(os.path.join(ROOT, ".github", "workflows", "tick.yml"), encoding="utf-8") as handle:
            text = handle.read()
        minutes = ticklimits.of_file()[0]       # a tick's own: a run that moves tickets has no Plan
        step = text.split("      - name: Plan\n", 1)[1].split("\n      - name: ", 1)[0]
        plan_minutes = int(re.search(r"(?m)^        timeout-minutes: (\d+)$", step).group(1))
        # Enforced: the Plan step's own timeout holds Plan with its alarm, and leaves the job time for Act.
        self.assertGreaterEqual(plan_minutes * 60, longest, "the step's timeout never cuts a Plan its alarm would end")
        self.assertLessEqual(plan_minutes * 60, longest + 120, "and is not much over it")
        # About 2 minutes before Plan and, on 2026-12-19's ticks, under 2 after it: 5 spare minutes at least.
        self.assertLessEqual(120 + plan_minutes * 60 + 120 + 300, minutes * 60, "Plan, the steps around it and spare time fit the job")
        # A Plan its deadline cut after its last decision is acted on (tests/test_plan_stands.py): the most that went before and
        # after Plan on 2026-12-27, together, and the 25 s Plan still computes past its deadline. The alarm's plan is acted on by nobody.
        self.assertLessEqual(plan_script.JOB_BEFORE_SECONDS + plan_script.PLAN_HARD_SECONDS + 25 + plan_script.JOB_AFTER_SECONDS, minutes * 60,
                             "the longest day's steps fit around a Plan that used all its time")
        self.assertLessEqual(plan_script.JOB_BEFORE_SECONDS + longest + plan_script.JOB_AFTER_SECONDS, minutes * 60, "and around one that its alarm ends")
        self.assertGreaterEqual(plan_script.PLAN_ALARM_MARGIN, 2 * 25, "twice what a Plan still computes past its deadline")

    def test_in_time_nothing_is_skipped(self):
        plan = json.loads(build(lambda gh: plancost.Clock(gh, now=Ticking()))[0])
        self.assertEqual(plan["skipped_phases"], [])
        self.assertFalse(any(w.startswith("Plan ran past") for w in plan["warnings"]))


class CallSites(unittest.TestCase):
    """2026-12-12: to cut a Plan's ~680 calls, the cost line names which code
    asked for them (agentlib/github.py `call_site`), past the client and the
    modules that only pass its reads on."""

    def test_the_calls_are_counted_by_who_asked(self):
        gh = GitHub("no-token", api="https://api.github.com")

        class Answer:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b"{}"

        class Opener:
            def open(self, request, timeout=None):
                return Answer()

        def handle_issue():
            gh.get("repos/acme/app/issues/7")
            gh.get("repos/acme/app/issues/8")

        with mock.patch("urllib.request.build_opener", lambda *a: Opener()):
            handle_issue()
        self.assertEqual(gh.site_calls, {"issues/N <- test_plan_cost.handle_issue": 2})
        cost = plancost.with_allowance(plancost.snapshot("ok", 1.0, 2, 0, 0.0, {}), gh)
        self.assertEqual(cost["sites"], {"issues/N <- test_plan_cost.handle_issue": 2})
        self.assertIn("Plan calls by who asked: issues/N <- test_plan_cost.handle_issue 2", plancost.summary_lines(cost))
        # Past Plan's memory too, which passes reads on (it stood as the asker of half the calls until 2026-12-23).
        memory = {"__name__": "agentlib.incremental"}
        exec("def read(ask):\n    return ask('repos/acme/app/issues/9')", memory)

        def handle_pull():
            memory["read"](gh.get)
        with mock.patch("urllib.request.build_opener", lambda *a: Opener()):
            handle_pull()
        self.assertEqual(gh.site_calls["issues/N <- test_plan_cost.handle_pull"], 1)


class Phases(unittest.TestCase):
    def test_every_phase_is_named_and_the_parts_add_up(self):
        clocks = []

        def make(gh):
            clocks.append(plancost.Clock(gh, now=Ticking()))
            return clocks[-1]
        _, gh = build(make, facts=feed.collect)
        clock = clocks[0]
        for name in ("load_runs", "load_repos", "load_ledgers", "open_items", "handle_pull", "handle_issue", "start_new_work",
                     "handle_schedules", "handle_tickets", "handle_keep", "person_merges", "report", "facts"):
            self.assertIn(name, clock.phases, name)
        cost = clock.snapshot("ok", run=42, at=NOW)
        self.assertEqual(sum(row["calls"] for row in cost["phases"].values()) + cost["groups"]["other"]["calls"], cost["calls"])
        self.assertEqual(sum(g["calls"] for g in cost["groups"].values()), cost["calls"])
        self.assertAlmostEqual(sum(g["seconds"] for g in cost["groups"].values()), cost["seconds"], delta=0.5)
        self.assertGreater(cost["groups"]["read"]["calls"], 0)
        self.assertGreater(cost["groups"]["display"]["seconds"], 0)

    def test_a_phase_inside_another_counts_apart(self):
        gh = FakeGitHub()
        clock = plancost.Clock(gh, now=Ticking())
        with clock.phase("handle_tickets"):
            gh.calls += 2
            with clock.phase("groom"):
                gh.calls += 5
            gh.calls += 1
        cost = clock.snapshot()
        self.assertEqual((cost["phases"]["handle_tickets"]["calls"], cost["phases"]["groom"]["calls"]), (3, 5))
        self.assertEqual((cost["groups"]["decide"]["calls"], cost["groups"]["groom"]["calls"]), (3, 5))

    def test_the_phase_a_failure_left_is_named(self):
        gh = FakeGitHub()
        clock = plancost.Clock(gh, now=Ticking())
        error = GitHubError(502, "GET", "x", "bad gateway")
        with self.assertRaises(GitHubError):
            with clock.phase("load_ledgers"):
                with clock.phase("inner"):
                    raise error
        cost = clock.snapshot("failed", error)
        self.assertEqual(cost["stopped_in"], "inner")
        self.assertEqual(plancost.snapshot("failed", 1.0, 0, 0, 0.0, {})["stopped_in"], "")

    def test_graphql_calls_are_counted_apart(self):
        gh = GitHub("no-token", api="https://api.github.com")

        class Answer:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b"{}"

        class Opener:
            def open(self, request, timeout=None):
                return Answer()
        with mock.patch("urllib.request.build_opener", lambda *a: Opener()):
            gh.request("POST", "graphql", body={"query": "{}"})
            gh.get("repos/acme/app")
        self.assertEqual((gh.calls, gh.graphql_calls), (2, 1))
        self.assertGreaterEqual(gh.wait_seconds, 0.0)


class Headers(dict):
    """An answer's headers, as urllib gives them (case-blind `get`)."""

    def get(self, name, default=None):
        return next((v for k, v in self.items() if k.lower() == name.lower()), default)


def answering(*answers):
    """An opener that gives `answers` in turn: (status, headers, body)."""
    queue = list(answers)

    class Answer(io.BytesIO):
        def __init__(self, status, headers, body):
            super().__init__(body)
            self.status, self.headers = status, Headers(headers)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class Opener:
        def open(self, request, timeout=None):
            status, headers, body = queue.pop(0)
            if status >= 400:
                raise urllib.error.HTTPError(request.full_url, status, "no", Headers(headers), io.BytesIO(body))
            return Answer(status, headers, body)
    return lambda *a: Opener()


def limits(remaining, resource="core", limit=5000, reset=1796145600):
    return {"X-RateLimit-Remaining": str(remaining), "X-RateLimit-Limit": str(limit), "X-RateLimit-Reset": str(reset),
            "X-RateLimit-Resource": resource}


class Allowance(unittest.TestCase):
    """What is left of the token's allowance: from the answers' headers, at
    no call; `GET /rate_limit` only when no answer said it."""

    def test_the_last_answers_headers_say_it_without_a_call(self):
        gh = GitHub("no-token", api="https://api.github.com")
        with mock.patch("urllib.request.build_opener", answering((200, limits(4100), b"{}"), (200, limits(4099), b"{}"),
                                                                  (200, limits(4950, "graphql"), b"{}"))):
            gh.get("repos/acme/app")
            gh.get("repos/acme/lib")
            gh.request("POST", "graphql", body={"query": "{}"})
            self.assertEqual(gh.rate_allowance(), {"core": {"remaining": 4099, "limit": 5000, "reset": 1796145600},
                                                   "graphql": {"remaining": 4950, "limit": 5000, "reset": 1796145600}})
        self.assertEqual(gh.calls, 3)

    def test_a_refusal_says_it_too(self):
        gh = GitHub("no-token", api="https://api.github.com")
        refused = (403, limits(0), b'{"message": "API rate limit exceeded for installation ID 1"}')
        with mock.patch("urllib.request.build_opener", answering(refused)):
            with self.assertRaises(GitHubError):
                gh.get("repos/acme/control/issues")
        self.assertEqual(gh.rate_allowance(ask=False)["core"]["remaining"], 0)

    def test_rate_limit_is_asked_only_when_no_answer_said_it(self):
        gh = GitHub("no-token", api="https://api.github.com")
        body = json.dumps({"resources": {"core": {"limit": 5000, "remaining": 12, "reset": 1796145600, "used": 4988},
                                         "graphql": {"limit": 5000, "remaining": 4999, "reset": 1796145601, "used": 1},
                                         "search": {"limit": 30, "remaining": 30, "reset": 1796145600}}}).encode()
        with mock.patch("urllib.request.build_opener", answering((200, {}, body))):
            self.assertEqual(gh.rate_allowance(), {"core": {"remaining": 12, "limit": 5000, "reset": 1796145600},
                                                   "graphql": {"remaining": 4999, "limit": 5000, "reset": 1796145601}})
        self.assertEqual(gh.calls, 1)
        with mock.patch("urllib.request.build_opener", answering()):
            gh.rate_allowance()         # said now: no second call
        self.assertEqual(gh.calls, 1)
        quiet = GitHub("no-token", api="https://api.github.com")
        with mock.patch("urllib.request.build_opener", answering((502, {}, b"{}"), (502, {}, b"{}"), (502, {}, b"{}"), (502, {}, b"{}"))), \
                mock.patch("time.sleep", lambda s: None):
            self.assertEqual(quiet.rate_allowance(), {})

    def test_the_calls_are_counted_by_request_with_nothing_of_whose(self):
        gh = GitHub("no-token", api="https://api.github.com")
        with mock.patch("urllib.request.build_opener", answering(*[(200, {}, b"[]")] * 5)):
            gh.get("repos/acme/app/issues/7/events")
            gh.get("repos/acme/lib/issues/12/events")
            gh.get(f"repos/acme/app/commits/{SHA}/check-runs")
            gh.get("repos/acme/app/contents/helm/secret-name/values.yaml")
            gh.request("POST", "graphql", body={"query": "{}"})
        self.assertEqual(gh.endpoint_calls, {"issues/N/events": 2, "commits/S/check-runs": 1, "contents/X": 1, "graphql": 1})
        self.assertEqual(sum(gh.endpoint_calls.values()), gh.calls)

    def test_a_graphql_query_is_counted_under_the_method_that_asked_it(self):
        gh = GitHub("no-token", api="https://api.github.com")
        body = json.dumps({"data": {"repository": {"issue": {"userContentEdits": {"totalCount": 0, "nodes": []}}}}}).encode()
        with mock.patch("urllib.request.build_opener", answering((200, {}, body))):
            self.assertEqual(gh.issue_edits("acme", "app", 7), [])
        self.assertEqual(gh.endpoint_calls, {"graphql:issue_edits": 1})
        self.assertEqual(gh.graphql_calls, 1)
        with mock.patch("urllib.request.build_opener", answering((200, {}, b"{}"))):
            gh.request("POST", "graphql", body={"query": "{}"})
        self.assertEqual(gh.endpoint_calls["graphql"], 1, "a query asked directly is plain graphql, as before")

    def test_with_allowance_keeps_the_two_and_never_raises(self):
        gh = FakeGitHub()
        gh.rate = {"core": {"remaining": 900, "limit": 5000, "reset": 1796145600}, "search": {"remaining": 1, "limit": 30, "reset": 1}}
        gh.endpoint_calls = {"issues/N/events": 3}
        self.assertEqual(plancost.with_allowance({"a": 1}, gh), {"a": 1, "rate": {"core": {"remaining": 900, "limit": 5000, "reset": 1796145600}},
                                                                 "endpoints": {"issues/N/events": 3}, "not_modified": 0, "kept_runs": 0, "kept_pages": 0, "kept_issues": 0, "kept_compares": 0})

        class Broken:
            def rate_allowance(self):
                raise RuntimeError("no")
        self.assertEqual(plancost.with_allowance({}, Broken()), {"rate": {}, "endpoints": {}, "not_modified": 0, "kept_runs": 0, "kept_pages": 0, "kept_issues": 0, "kept_compares": 0})
        gh.rate = {"core": {"remaining": "lots", "limit": 5000, "reset": 1}}
        self.assertEqual(plancost.with_allowance({}, gh)["rate"], {})


SAMPLE = plancost.snapshot("ok", 312.44, 1843, 53, 280.1, {
    "load_ledgers": {"seconds": 40.0, "calls": 300, "graphql": 0, "github_seconds": 38.0},
    "open_items": {"seconds": 120.0, "calls": 900, "graphql": 0, "github_seconds": 110.0},
    "groom": {"seconds": 61.0, "calls": 210, "graphql": 3, "github_seconds": 55.0},
    "facts": {"seconds": 30.2, "calls": 120, "graphql": 0, "github_seconds": 29.0},
    "handle_pull": {"seconds": 50.0, "calls": 300, "graphql": 50, "github_seconds": 45.0},
}, "", 46681041093, datetime(2026, 12, 1, 15, 45, 2, tzinfo=timezone.utc))


class Line(unittest.TestCase):
    def test_the_ledger_line_and_its_reading_agree(self):
        line = plancost.ledger_line(SAMPLE)
        self.assertTrue(line.startswith("<!-- agent-plan-cost run=46681041093 at=20261201T154502Z outcome=ok seconds=312.4 calls=1843 rest=1790 graphql=53 "
                                        "github_s=280.1 read=160.0/1200 groom=61.0/210 display=30.2/120 decide=50.0/300 other=11.2/13 stopped_in=- "
                                        "phases=facts:30.2/120,groom:61.0/210,"), line)
        self.assertNotIn("\n", line)
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": line}, {"user": {"login": "mallory"}, "body": line}], ACTIONS_BOT)
        self.assertEqual((entry["run"], entry["outcome"], entry["seconds"], entry["calls"], entry["graphql"], entry["read"], entry["groom"]),
                         (46681041093, "ok", 312.4, 1843, 53, (160.0, 1200), (61.0, 210)))
        self.assertEqual(entry["phases"]["open_items"], (120.0, 900))
        self.assertEqual(entry["at"], datetime(2026, 12, 1, 15, 45, 2, tzinfo=timezone.utc))

    def test_the_allowance_left_is_on_the_line(self):
        rate = {"core": {"remaining": 1203, "limit": 5000, "reset": 1796145600}, "graphql": {"remaining": 4871, "limit": 5000, "reset": 1796145660}}
        line = plancost.ledger_line({**SAMPLE, "rate": rate})
        self.assertTrue(line.endswith(" remaining=1203 limit=5000 reset=20261201T172000Z graphql_remaining=4871 graphql_limit=5000 "
                                      "graphql_reset=20261201T172100Z -->"), line)
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": line}], ACTIONS_BOT)
        self.assertEqual(entry["rate"]["core"], {"remaining": 1203, "limit": 5000, "reset": datetime(2026, 12, 1, 17, 20, tzinfo=timezone.utc)})
        self.assertEqual(entry["rate"]["graphql"]["remaining"], 4871)
        # No GraphQL used: only the core three. Not known: dashes.
        only = plancost.ledger_line({**SAMPLE, "rate": {"core": rate["core"]}})
        self.assertNotIn("graphql_", only)
        self.assertTrue(plancost.ledger_line(SAMPLE).endswith(" remaining=- limit=- reset=- -->"))
        self.assertEqual(plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": plancost.ledger_line(SAMPLE)}], ACTIONS_BOT)[0]["rate"], {})
        with self.assertRaises(ValueError):
            plancost.ledger_line({**SAMPLE, "rate": {"core": {"remaining": -1, "limit": 5000, "reset": 1}}})
        head, _ = plancost.summary_lines({**SAMPLE, "rate": rate})
        self.assertTrue(head.endswith("outside the phases 11.2 s (13 calls). Allowance left: REST 1203 of 5000 (resets 17:20 UTC), "
                                      "GraphQL 4871 of 5000 (resets 17:21 UTC)."), head)

    def test_the_calls_by_request_are_on_the_line(self):
        endpoints = {f"kind{n:02d}": n for n in range(1, 26)}
        endpoints["issues/N/events"] = 120
        line = plancost.ledger_line({**SAMPLE, "endpoints": endpoints})
        self.assertIn(" endpoints=issues/N/events:120,kind25:25,kind24:24,", line)
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": line}], ACTIONS_BOT)
        self.assertEqual(len(entry["endpoints"]), plancost.MOST_ENDPOINTS)
        self.assertEqual(entry["endpoints"]["issues/N/events"], 120)
        self.assertNotIn("kind06", entry["endpoints"])
        with self.assertRaises(ValueError):
            plancost.ledger_line({**SAMPLE, "endpoints": {"a b -->": 1}})
        # ticket 1581: the GraphQL queries named by their method (agents #1356)
        # made every line fail from 2026-12-03, and the pace never saw the allowance.
        named = plancost.ledger_line({**SAMPLE, "endpoints": {"graphql:issue_edits": 29, "graphql:issue_trust": 25, "pulls": 31}})
        self.assertIn(" endpoints=pulls:31,graphql:issue_edits:29,graphql:issue_trust:25", named)
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": named}], ACTIONS_BOT)
        self.assertEqual(entry["endpoints"], {"pulls": 31, "graphql:issue_edits": 29, "graphql:issue_trust": 25})
        self.assertEqual(entry["rate"], {}, "and the line is read back whole")
        for bad in ("graphql:a b", "graphql:x:y", "graphql:Issue-Edits"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                plancost.ledger_line({**SAMPLE, "endpoints": {bad: 1}})
        _, _, by, purposes = plancost.summary_lines({**SAMPLE, "endpoints": {"issues/N/events": 120, "pulls": 30}})
        self.assertEqual(by, "Plan calls by request: issues/N/events 120, pulls 30")
        self.assertEqual(purposes, "Plan calls by what they are for: ticket state in issues 120, pull requests and checks 30")
        text = "\n".join(plan_cost.summary_text(plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": line}], ACTIONS_BOT)))
        self.assertIn("    issues/N/events                             120.0    120.0", text)

    def test_the_calls_are_counted_by_what_they_are_for(self):
        # The tick of 2026-12-12 14:38Z (run 48985419017), its 678 calls by request.
        tick = {"pulls": 118, "issues": 95, "graphql:issue_trust": 94, "issues/N/comments": 60, "issues/N": 52, "issues/N/events": 42,
                "graphql:issue_edits": 38, "pulls/N": 20, "graphql:issue_reads": 16, "search/issues": 15, "issues/comments": 13,
                "repositories/N/issues/comments": 11, "repositories/N/commits/S/check-runs": 9, "commits": 8, "git/trees/X": 8, "pulls/N/files": 8,
                "graphql:labelled_issue_numbers_graphql": 7, "repositories/N/issues": 6, "actions/runs/N": 5, "commits/main/check-runs": 5,
                "commits/main/status": 5, "actions/runs": 4, "actions/workflows/X/runs": 3, "commits/S/check-runs": 3, "commits/S/status": 3,
                "compare/X": 3, "contents/X": 3, "graphql:comments_many": 3, "releases": 3, "branches/X": 2, "commits/main": 2,
                "graphql:closed_issues_many": 2, "graphql:labelled_issues_graphql": 2, "repo": 2, "repositories/N/issues/N/comments": 2,
                "rules/branches/X": 2, "commits/master/check-runs": 1, "commits/master/status": 1, "installation/repositories": 1, "issues/comments/N": 1}
        self.assertEqual(sum(tick.values()), 678)
        self.assertEqual(plancost.by_purpose(tick), {"tickets": 459, "prs": 169, "code": 35, "actions": 12, "other": 3})
        for name, purpose in (("pulls/N/files", "code"), ("pulls/N/reviews", "prs"), ("commits/S", "code"), ("commits/S/status", "prs"),
                              ("issues/N/labels/agent-ready", "tickets"), ("actions/workflows/X/dispatches", "actions"), ("repo", "other"),
                              ("graphql:issue_trust", "tickets"), ("graphql", "other"), ("", "other")):
            with self.subTest(name=name):
                self.assertEqual(plancost.purpose_of(name), purpose)
        self.assertEqual(plancost.by_purpose({"pulls": 0, "issues": True, "x": "3"}), {}, "only counts")
        # On the line from every request, not only the ones named; read back.
        endpoints = {f"kind{n:02d}": 1 for n in range(1, 26)} | {"issues": 40, "pulls": 30}
        line = plancost.ledger_line({**SAMPLE, "endpoints": endpoints})
        self.assertIn(" purposes=tickets:40,prs:30,other:25", line)
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": line}], ACTIONS_BOT)
        self.assertEqual(entry["purposes"], {"tickets": 40, "prs": 30, "other": 25})
        self.assertEqual(plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": plancost.ledger_line(SAMPLE)}], ACTIONS_BOT)[0]["purposes"], {})

    def test_the_leads_basis_reads_are_on_the_line_apart_from_plans(self):
        # docs/lead.md, "Answering a ghost": the egress App's calls, counted here too.
        cost = plancost.with_basis(SAMPLE, {"calls": 12, "since": "2026-12-02T00:20:00Z"})
        line = plancost.ledger_line(cost)
        self.assertIn(" lead_basis=12", line)
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": line}], ACTIONS_BOT)
        self.assertEqual((entry["lead_basis"], entry["calls"]), (12, SAMPLE["calls"]), "apart from Plan's own calls")
        self.assertIn("The lead's basis reads since the broker began: 12 GitHub calls", "\n".join(plancost.summary_lines(cost)))
        for bad in (None, {}, {"calls": -1}, {"calls": True}, {"calls": "12"}):
            self.assertNotIn("lead_basis_calls", plancost.with_basis(SAMPLE, bad), bad)
        import lead_tick
        self.assertEqual(lead_tick.basis_calls({"calls": 3, "since": "2026-12-02T00:20:00Z"}), {"calls": 3, "since": "2026-12-02T00:20:00Z"})
        for bad in (None, {"calls": 3}, {"calls": 3, "since": "soon"}, {"calls": -1, "since": "2026-12-02T00:20:00Z"}):
            self.assertIsNone(lead_tick.basis_calls(bad), bad)

    def test_a_line_from_before_the_allowance_still_reads(self):
        old = plancost.ledger_line(SAMPLE).replace(" remaining=- limit=- reset=-", "")
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": old}], ACTIONS_BOT)
        self.assertEqual((entry["calls"], entry["rate"], entry["endpoints"]), (1843, {}, {}))

    def test_a_value_out_of_shape_writes_nothing(self):
        for bad in ({**SAMPLE, "outcome": "fine"}, {**SAMPLE, "calls": -1}, {**SAMPLE, "seconds": "1 -->"}, {**SAMPLE, "stopped_in": "x -->"},
                    {**SAMPLE, "phases": {"a b": {"seconds": 1, "calls": 1}}}, None):
            with self.assertRaises(ValueError):
                plancost.ledger_line(bad)

    def test_the_printed_lines(self):
        head, phases = plancost.summary_lines(SAMPLE)
        self.assertEqual(head, "Plan cost (ok): 312.4 s, 1843 GitHub calls (1790 REST, 53 GraphQL; 280.1 s waiting for GitHub). "
                               "Reading the organisation 160.0 s (1200 calls), grooming 61.0 s (210 calls), display reads 30.2 s (120 calls), "
                               "deciding 50.0 s (300 calls), outside the phases 11.2 s (13 calls).")
        self.assertTrue(phases.startswith("Plan phases: open_items 120.0 s/900, groom 61.0 s/210, handle_pull 50.0 s/300"), phases)

    def test_the_summary_says_median_and_worst(self):
        entries = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": plancost.ledger_line(SAMPLE)}] * 3, ACTIONS_BOT)
        text = "\n".join(plan_cost.summary_text(entries))
        self.assertIn("3 ticks (3 ok)", text)
        self.assertIn("seconds                     312.4    312.4", text)
        self.assertNotIn("remaining", text)
        lows = [{**SAMPLE, "rate": {"core": {"remaining": n, "limit": 5000, "reset": 1796145600}}} for n in (40, 900, 1500)]
        entries = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": plancost.ledger_line(c)} for c in lows + [SAMPLE]], ACTIONS_BOT)
        self.assertIn("remaining REST              900.0     40.0   of 5000, on 3 of 4 ticks", "\n".join(plan_cost.summary_text(entries)))


class PlanStep(unittest.TestCase):
    """scripts/plan.py as the tick runs it: the lines in the log and the file
    beside the plan, after a plan and after a failed one."""

    def setUp(self):
        # What a Plan missed is kept for its process; here a test of another module may have left something in it.
        clean = mock.patch.dict(ledgerread.AWAY, clear=True)
        clean.start()
        self.addCleanup(clean.stop)

    def run_plan(self, build_plan=None, rate=None, due=True, settings=None):
        out = io.StringIO()
        gh = busy_org()
        gh.rate = dict(rate or {})
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out), \
                mock.patch.dict(os.environ, {"GH_TOKEN": "t", "GITHUB_RUN_ID": "77", "GITHUB_STEP_SUMMARY": os.path.join(folder, "summary"),
                                             "GITHUB_OUTPUT": os.path.join(folder, "output")}), \
                mock.patch.object(plan_script, "GitHub", lambda token, api=None: gh), \
                mock.patch.object(plan_script.config, "load", lambda path=None: settings or fx.cfg()), \
                mock.patch.object(plan_script.schedules, "load_all", lambda path: []), \
                mock.patch.object(plan_script.ghosts_mod, "load", lambda root: None), \
                mock.patch.object(plan_script.projects, "trial_refusals", lambda *a: []), \
                mock.patch.object(plan_script, "shipped_due", lambda cfg, now: due), \
                mock.patch.object(plan_script.planner, "build_plan", build_plan or planner.build_plan):
            code = plan_script.main(["--out", os.path.join(folder, "plan.json")])
            with open(os.path.join(folder, plan_script.COST_FILE), encoding="utf-8") as handle:
                cost = json.load(handle)
        return code, out.getvalue(), cost

    def test_a_plan_prints_its_cost_and_leaves_it_beside_the_plan(self):
        code, said, cost = self.run_plan()
        self.assertEqual(code, 0)
        self.assertIn("Plan cost (ok): ", said)
        self.assertIn("Plan phases: ", said)
        self.assertEqual((cost["outcome"], cost["run"]), ("ok", 77))
        self.assertIn("shipped", cost["phases"])
        self.assertTrue(plancost.ledger_line(cost).startswith("<!-- agent-plan-cost run=77 "))

    def test_a_plan_that_wasnt_told_the_places_of_the_labs_room_says_so_once(self):
        for runs, times in (({"app": ("work", "review")}, 1), ({}, 0)):
            code, said, cost = self.run_plan(settings=dataclasses.replace(fx.cfg(), forge_runs=runs))
            self.assertEqual((code, said.count("The lab didn't say how many places its room for models has: 1 is assumed"), cost.get("forge_room")), (0, times, "unsaid" if times else None))

    def test_a_failed_plan_prints_its_cost_too(self):
        def fails(*args, clock=None, **kwargs):
            with clock.phase("load_ledgers"):
                raise GitHubError(502, "GET", "repos/acme/control/issues", "bad gateway")
        code, said, cost = self.run_plan(fails)
        self.assertEqual(code, 1)
        self.assertIn("Plan cost (failed, stopped in load_ledgers): ", said)
        self.assertEqual((cost["outcome"], cost["stopped_in"]), ("failed", "load_ledgers"))

    def test_the_allowance_left_is_printed_and_left_beside_the_plan(self):
        rate = {"core": {"remaining": 0, "limit": 5000, "reset": 1796145600}}

        def fails(*args, clock=None, **kwargs):
            with clock.phase("load_ledgers"):
                raise GitHubError(403, "GET", "repos/acme/control/issues", "API rate limit exceeded for installation ID 1")
        for build_plan in (None, fails):
            code, said, cost = self.run_plan(build_plan, rate=rate)
            self.assertEqual(cost["rate"], rate)
            self.assertIn("Allowance left: REST 0 of 5000 (resets 17:20 UTC).", said)
            self.assertIn(" remaining=0 limit=5000 reset=20261201T172000Z -->", plancost.ledger_line(cost))
        # No answer said it (the fake has no headers): the line says dashes.
        _, said, cost = self.run_plan()
        self.assertEqual(cost["rate"], {})
        self.assertNotIn("Allowance left", said)

    def test_a_crash_prints_its_cost_too(self):
        def crashes(*args, clock=None, **kwargs):
            with clock.phase("handle_pull"):
                raise KeyError("x")
        out = io.StringIO()
        with self.assertRaises(KeyError), contextlib.redirect_stdout(out):
            self.run_plan(crashes)


class Ledger(unittest.TestCase):
    """scripts/plan_cost.py write: one comment on this month's `Plan cost`
    issue; never a failed tick."""

    def write(self, cost, gh=None, raw=None):
        gh = gh or FakeGitHub()
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out), \
                mock.patch.dict(os.environ, {"CONTROL_TOKEN": "t", "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}"}), \
                mock.patch.object(plan_cost.config, "load", lambda path=None: fx.cfg()), \
                mock.patch.object(plan_cost.runtime, "github_from_env", lambda name: gh), \
                mock.patch.object(plan_cost.runtime, "now", lambda: NOW):
            path = os.path.join(folder, "plan-cost.json")
            if cost is not None or raw is not None:
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(raw if raw is not None else json.dumps(cost))
            code = plan_cost.main(["write", path])
            left = os.path.exists(path)
        return code, out.getvalue(), gh, left

    def test_one_line_on_this_months_issue(self):
        code, said, gh, left = self.write(SAMPLE)
        self.assertEqual((code, left), (0, False))
        (issue,) = [i for i in gh.control_issues if i["title"].startswith("Plan cost ")]
        self.assertEqual(issue["title"], f"Plan cost {NOW:%Y-%m}")
        self.assertEqual([entry for entry in gh.log if entry[0] == "comment"], [("comment", fx.CONTROL, issue["number"], plancost.ledger_line(SAMPLE))])
        self.assertIn("Written down in Plan cost", said)

    def test_nothing_goes_wrong_loudly(self):
        code, said, _, left = self.write(None)
        self.assertEqual((code, left), (0, False))
        self.assertIn("nothing to write down", said)
        code, said, _, left = self.write(None, raw="not json")
        self.assertEqual((code, left), (0, False))
        self.assertIn("::warning::what Plan cost was not written down", said)
        broken = FakeGitHub()
        broken.fail["create_issue"] = GitHubError(403, "POST", "issues", "Resource not accessible")
        broken.fail["issues"] = GitHubError(403, "GET", "issues", "Resource not accessible")
        code, said, _, left = self.write(SAMPLE, gh=broken)
        self.assertEqual((code, left), (0, False))
        self.assertIn("::warning::what Plan cost was not written down: GitHub answered 403", said)


if __name__ == "__main__":
    unittest.main()
