"""Plan's scope checks read the ledgers where their lines are (2026-12-23).

Whether the lead narrowed a ticket, and whether its saved work was published or
held under that narrowing, stands in the Unstick and Reviews ledgers. Plan's
strict reader of those (`ledgerread.matching`, through `scopeplan.Reads`) was
never given the session store's copy, only the planner's own readers were. With
a ledger written to the store (`ledger_sources`) every ticket would then have
been held for want of a copy that was there.

What these tests hold, each through Plan's own step (scripts/plan.py `main`
with `--ledgers FILE`, as tick.yml runs it) and never a hand-set STORE_LEDGERS:

  * A narrowing the store alone has is found; one taken back is not.
  * With no copy, or one that can't be used, the ticket is held: the scope
    can't be told, which is never "there is no such line".
  * A ledger both places have needs no whole read of GitHub, and no line of it
    is asked for alone, however many tickets ask.
  * No strict reader in Plan is given a client without the copy.

No network: GitHub is a stand-in server on this computer."""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import re
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

import fake_github as fx
import plan as plan_step
import test_split_tick as st
from agentlib import effectivescope, github, homes, ledgerread, ledgerstore, markers, moved, policy, projects, runtime, schedules, scopeplan, unstick
from fake_github import ACTIONS_BOT, NOW
from github_server import GitHubServer

SIX = ledgerstore.months_back(NOW, 6)
UNSTICK, REVIEWS = 40, 2            # the ledgers' issues on GitHub
TICKET = ("web", 21)
REAL_BY_HOME = homes.by_home
# The test's own rules and room, never this business's policy.yml: tickets are unstuck, none is checked for its size before its first
# start, and both of the world's tickets have a slot. (This file runs in every copy of the engine: tests/make_copy.py.)
POLICY = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\nunstick:\n  enabled: true\n')


def business(**sources):
    cfg = fx.gated_cfg()
    return dataclasses.replace(cfg, ledger_sources=sources, limits={**cfg.limits, "max_parallel_work": 6})


def narrowing(card=TICKET, minutes=20, title="", body="") -> dict:
    """A tick's line, as a comment: the lead narrowed this ticket."""
    at = fx.ago(minutes=minutes)
    fields = {"why": "Only the test is doable now.", "done_when": "A test proves it.", "title": "", "task_card": f"{card[0]}#{card[1]}",
              "task_hash": markers.task_hash(title, body), "task_at": at}
    return fx.comment(unstick.comment(card, "blocked", "narrow", False, "issue", 0, "d" * 32, fx.TICK_RUN, fields, None), user=ACTIONS_BOT, at=at)


def part(ledger: str, *rows, sources=("github", "dual", "store"), revokes=(), months=None, **complete) -> dict:
    """The fetch step's part. `rows`: comments; one marked `copied` has that id on GitHub too, the rest the store alone has."""
    months = months or (SIX if ledger == "unstick" else ledgerstore.months_back(NOW, 2))
    ends = [markers.iso(NOW - timedelta(days=len(sources) - n)) for n in range(1, len(sources))]
    lines = []
    for n, row in enumerate(rows, 1):
        copied = row.get("copied")
        lines.append({"key": f"gh-{copied}" if copied else f"st-{n:032x}", "comment_id": copied or ledgerread.DIRECT_ID_BASE + n, "direct": not copied,
                      "body": row["body"], "author": ACTIONS_BOT, "at": row["created_at"], "month": row["created_at"][:7],
                      "mirror_issue": {"unstick": UNSTICK, "reviews": REVIEWS}[ledger] if copied else None})
    return {"schema": 1, "ledger": ledger, "months": months, "fetched_at": markers.iso(NOW), "lines": lines, "revokes": list(revokes),
            "sources": [{"source": source, "from": since, "to": to} for source, since, to in zip(sources, [None, *ends], [*ends, None])],
            "complete": {"at": markers.iso(NOW - timedelta(minutes=5)), "watermark": max((row.get("copied") or 0 for row in rows), default=0),
                         "months": months, "refused": [], "edits": months, **complete}}


@mock.patch.dict("agentlib.ledgerread.AWAY")       # what a ledger missed here is for no later test
class ThroughPlan(unittest.TestCase):
    def plan(self, sources: dict, ledgers: dict | None, on_github=()):
        """One round of tick.yml's Plan step; (the plan, what it printed, the paths GitHub was asked)."""
        world = st.world()
        world.state_issue("Unstick", UNSTICK, list(on_github))
        for row in world.control_issues:
            row.setdefault("body", "")
            row.setdefault("created_at", fx.ago(days=2))
        server = GitHubServer(world, fx.ORG, fx.CONTROL)
        self.addCleanup(server.close)
        cfg = business(**sources)
        where = st.registry(app="github", web="github", **{fx.CONTROL: "github"})
        env = {"GH_TOKEN": "read", "CONTROL_TOKEN": "own", "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "AGENTS_ENABLED": "true",
               "GITHUB_RUN_ID": str(fx.TICK_RUN), "GITHUB_REF_NAME": "main", "GITHUB_ACTOR": ACTIONS_BOT, "AGENT_ACCOUNT_COUNT": "2", "AGENT_LANE": cfg.lane}
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            path, args = os.path.join(folder, "plan.json"), []
            if ledgers is not None:
                args = ["--ledgers", os.path.join(folder, "ledgers.json")]
                Path(args[1]).write_text(json.dumps({"schema": 2, "run": fx.TICK_RUN, "job": "tick", "ledgers": ledgers}), encoding="utf-8")
            with mock.patch.dict(os.environ, env), mock.patch.object(github.GitHub, "moved", moved.Moved(folder)), \
                    mock.patch.object(github, "_test_api", server.url), mock.patch.object(homes, "by_home", lambda gh, cfg, *_a, **_k: REAL_BY_HOME(gh, cfg, registry=where)), \
                    mock.patch.object(projects, "load_homes", lambda *_a: where), mock.patch.object(projects, "load", lambda *_a: where), \
                    mock.patch("agentlib.config.load", lambda *_a, **_k: cfg), mock.patch.object(policy, "load", lambda *_a: POLICY), mock.patch.object(schedules, "load_all", lambda *_a: []), \
                    mock.patch.object(projects, "trial_refusals", lambda *_a: []), mock.patch.object(plan_step, "datetime", st.Clock), \
                    mock.patch.object(runtime, "now", lambda: NOW), mock.patch.object(runtime, "STORE_LEDGERS", None), contextlib.redirect_stdout(out):
                os.environ.pop("AGENT_RUN_PLACE", None)
                self.assertIn(plan_step.main(["--out", path, *args]), (0, 1), out.getvalue()[-2000:])
                self.assertIsNone(runtime.STORE_LEDGERS, "as in a real Plan: nobody sets it")
            plan = json.loads(Path(path).read_text(encoding="utf-8"))
        return plan, out.getvalue(), [f"{p}?{q}" for m, p, q, _b in server.asked if m == "GET"]

    def of(self, plan, ticket=TICKET) -> tuple:
        """(the kinds of actions on the ticket, why it waits)."""
        return (sorted(a["type"] for a in plan["actions"] if (a.get("repo"), a.get("issue") or a.get("number")) == ticket),
                " ".join(str(w.get("why")) for w in plan["waiting"] if (w.get("repo"), w.get("number")) == ticket))

    def held(self, found, why: str):
        kinds, waits = found
        self.assertEqual(kinds, [], "nothing is started on it")
        self.assertIn(why, waits)

    NARROWED = "the narrowing has no matching authenticated task snapshot"        # its words when the line is found: the text is not the ticket's

    def test_today_on_github_alone(self):
        plan, _out, asked = self.plan({}, None)
        self.assertEqual(self.of(plan)[0], ["work"], "no narrowing: it goes on")
        self.assertTrue([p for p in asked if p.startswith(f"/repos/acme/control/issues/{UNSTICK}/comments")])
        plan, _out, _asked = self.plan({}, None, on_github=[narrowing()])
        self.held(self.of(plan), self.NARROWED)

    def test_a_narrowing_the_store_alone_has_is_found(self):
        for sources in (("github", "dual", "store"), ("store",)):
            with self.subTest(sources):
                plan, _out, asked = self.plan({"unstick": "store"}, {"unstick": part("unstick", narrowing(), sources=sources)})
                self.held(self.of(plan), self.NARROWED)
                self.assertFalse([p for p in asked if f"/issues/{UNSTICK}/comments" in p], "GitHub has nothing of it to say")

    def test_one_taken_back_in_the_store_is_none(self):
        plan, _out, _asked = self.plan({"unstick": "store"}, {"unstick": part("unstick", narrowing(), revokes=[{"key": f"st-{1:032x}", "by": "founder", "at": markers.iso(NOW)}])})
        self.assertEqual(self.of(plan)[0], ["work"])

    def test_no_line_in_a_copy_that_can_be_read_goes_on(self):
        for source, sources in (("store", ("github", "dual", "store")), ("dual", ("github", "dual"))):
            with self.subTest(source):
                plan, _out, _asked = self.plan({"unstick": source}, {"unstick": part("unstick", narrowing(("web", 11)), sources=sources)})
                self.assertEqual(self.of(plan)[0], ["work"], "the switch holds only the ticket the line is of")

    def test_with_the_store_away_the_scope_cannot_be_told(self):
        """Never "no such line": GitHub's old lines are there, and are not all of them."""
        broken = part("unstick", narrowing())
        broken["lines"][0]["body"] = ""
        for source in ("store", "dual"):
            for ledgers in (None, {}, {"unstick": broken}, {"unstick": dict(part("unstick", narrowing()), revokes=None)}):
                with self.subTest(source, ledgers=ledgers and list(ledgers)):
                    plan, _out, _asked = self.plan({"unstick": source}, ledgers, on_github=[narrowing(("web", 11))])
                    self.assertEqual(plan["actions"], [])
                    self.assertRegex(" ".join(plan["warnings"]), r"LEDGERS UNREADABLE \(503 the Unstick ledger (has lines in the session store alone|is read from the session store only), and there is no copy")

    def test_saved_work_held_by_a_line_of_the_reviews_ledger_stays_held(self):
        """The ticket's work was put by to wait for a new narrowing; the line that says so is in the Reviews ledger."""
        item = next(i for i in st.world().items["web"] if i["number"] == 21)
        narrowed = narrowing(minutes=80, title=item["title"], body=item.get("body") or "")
        inputs = {"repo": "web", "issue": 21, "task_hash": markers.task_hash(item["title"], item.get("body") or ""), "epoch": "20261127T190000Z"}
        hold = fx.comment(effectivescope.hold_marker(inputs, fx.SHA, fx.TIP, "4" * 64, fx.work_run("web", 21)), user=ACTIONS_BOT, at=fx.ago(minutes=50))
        said = "saved work awaits a new authenticated narrowing"
        unstick_part = part("unstick", dict(narrowed, copied=701), sources=("github", "dual"))
        for source, sources in (("store", ("github", "dual", "store")), ("dual", ("github", "dual"))):
            row = hold if source == "store" else dict(hold, copied=801)
            with self.subTest(source):
                both = {"unstick": "dual", "reviews": source}
                plan, _out, asked = self.plan(both, {"unstick": unstick_part, "reviews": part("reviews", row, sources=sources)}, on_github=[narrowed])
                self.held(self.of(plan), said)
                self.assertFalse([p for p in asked if f"/issues/{REVIEWS}/comments" in p and "since" not in p], "never the whole ledger")
                # Without that line the same ticket goes on, under the narrowing.
                plan, _out, _asked = self.plan(both, {"unstick": unstick_part, "reviews": part("reviews", sources=sources)}, on_github=[narrowed])
                self.assertNotEqual(self.of(plan)[0], [], self.of(plan)[1])

    def test_the_scope_reader_alone_says_so_too(self):
        """Should the planner's own reader ever go on without the copy, the ticket is held all the same."""
        cfg = dataclasses.replace(fx.gated_cfg(), ledger_sources={"unstick": "store"})
        for parts in (None, {}, {"unstick": dict(part("unstick", narrowing()), revokes=None)}):
            reads = self.reads(cfg, parts, [narrowing(("web", 11))])
            with self.assertRaises(ledgerread.NoCopy):
                effectivescope.has_narrowing(reads, cfg, *TICKET)

    def reads(self, cfg, parts, on_github=()):
        world = st.world()
        world.state_issue("Unstick", UNSTICK, [dict(row, issue_url=f"https://api.github.com/repos/acme/control/issues/{UNSTICK}") for row in on_github])
        reads = scopeplan.Reads(world, cfg)
        reads.store_parts = parts
        clock = mock.patch.object(runtime, "now", lambda: NOW)
        clock.start()
        self.addCleanup(clock.stop)
        return reads

    def test_a_ledger_both_places_have_is_read_once_however_many_ask(self):
        old = dict(narrowing(minutes=60), copied=701)
        copy = part("unstick", old, dict(narrowing(("web", 11), minutes=50), copied=702), sources=("github", "dual"))
        newer = dict(narrowing(("app", 5), minutes=20), id=703)
        cfg = dataclasses.replace(fx.gated_cfg(), ledger_sources={"unstick": "dual"})
        reads = self.reads(cfg, {"unstick": copy}, [dict(old, id=701), newer])
        world, asked = reads._gh, []
        real = world.comments
        world.comments = lambda owner, repo, number, since=None: (asked.append((number, since)), real(owner, repo, number, since=since))[1]
        with mock.patch.object(ledgerread, "one_comment", side_effect=AssertionError("no line is read alone")):
            found = [effectivescope.has_narrowing(reads, cfg, *card) for card in (TICKET, ("web", 11), ("app", 5), ("app", 6)) * 5]
        self.assertEqual(found, [True, True, True, False] * 5, "the copy's, and GitHub's newer one")
        self.assertEqual([number for number, _since in asked], [UNSTICK], "one read, of what is newer")
        self.assertIsNotNone(asked[0][1])

    def test_a_ledger_still_githubs_alone_is_read_as_before(self):
        copy = {k: v for k, v in part("unstick", sources=("github",)).items() if k not in ("sources", "revokes")}
        reads = self.reads(fx.gated_cfg(), {"unstick": copy}, [narrowing()])
        self.assertTrue(effectivescope.has_narrowing(reads, fx.gated_cfg(), *TICKET), "GitHub's own line, read there")


class EveryStrictReader(unittest.TestCase):
    def test_none_in_plan_is_given_a_client_without_the_copy(self):
        """The readers that go to `ledgerread.matching`, wherever the planner's modules call them."""
        asks = re.compile(r"\b(scopereconcile\.validate)\(self\.gh, (\w[\w.]*), self\.cfg"
                          r"|\b((?:effectivescope|scopeanchor|scopereconcile)\.[a-z_]+|ledgerread\.matching)\((self\.\w+(?:\.again\(\))?|reads), self\.cfg")
        found = {}
        for path in sorted((Path(plan_step.__file__).parent / "agentlib").glob("*.py")):
            for one in asks.finditer(path.read_text(encoding="utf-8")):
                found.setdefault(one[1] or one[3], set()).add(one[2] or one[4])
        self.assertEqual(found, {"effectivescope.has_narrowing": {"self.scope_reads"}, "effectivescope.resolve": {"self.scope_reads"},
                                 "effectivescope.resolve_review": {"self.scope_reads"}, "effectivescope.check_review": {"self.scope_reads"},
                                 "scopeanchor.discover": {"self.scope_reads.again()"}, "scopereconcile.make": {"reads"}, "scopereconcile.validate": {"reads"}},
                         "a new one: hand it the scope reader, which has the store's copy, never Plan's plain client")

    def test_again_has_the_copy_and_none_of_the_answers(self):
        first = scopeplan.Reads(st.world(), fx.cfg())
        first.store_parts, first.matching_memo["x"] = {"unstick": {}}, []
        self.assertIs(first.again().store_parts, first.store_parts)
        self.assertEqual(first.again().matching_memo, {})


if __name__ == "__main__":
    unittest.main()
