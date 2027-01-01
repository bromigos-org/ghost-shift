"""With this repository's own `ledger_sources` a whole Plan still starts a ticket, and GitHub's Act still merges.
A ledger moves only when both pass with it.

The other tests keep every ledger on GitHub, whatever business.yml says (tests/fake_github.py `_no_ledger_moved`), so a
switch there reached no planner in any test: on December 23, 2026 one for `unstick: dual` passed them all, and with it no
ticket would have started, because one reader in Plan never gets the store's copy (agentlib/ledgerread.py `matching`).
Here Plan runs through its own command, with the file its step before leaves it: each ledger's part from the session
store, moved where business.yml says it is.

And Act's merge: on December 25, 2026 `reviews: dual` passed all of the above, and with it no approval older than the
store's last copy would have merged: the merge check asks GitHub whether the approving comment was ever edited, by an id
the store's copy of the line does not have.

Run: python3 -m unittest tests.test_ledger_switch_plan -v
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock

import fake_github as fx
import test_act_by_home as by_home
import test_scope_reconciliation as reconciliation
from fake_github import ACTIONS_BOT, FakeGitHub

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "sessions"))

import act  # noqa: E402
import plan as plan_script  # noqa: E402
from agentlib import brokerclient, config, effectivescope, github, ledgerread, ledgersource, ledgerstore, ledgerwrite, markers, planner, reviewguard, runtime, scopeplan  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402
import sessions as real_store  # noqa: E402

RUN, WORK, REVIEWS, LINE = 77, 4242, 4, 5001
OWN = config.load(os.path.join(ROOT, "business.yml"), need_timezone=False).ledger_sources      # by its path: as it is


class Clock(datetime):
    """The tests' own time for Plan, which asks `datetime.now` itself."""

    @classmethod
    def now(cls, tz=None):
        return fx.NOW


def spans(source: str) -> list:
    """Where a ledger's lines were written: `dual` for two days, or `dual` for two and then the store alone for one."""
    days = {"dual": [("dual", 2)], "store": [("dual", 3), ("store", 1)]}.get(source, [])
    begun = [(name, markers.iso(fx.NOW - timedelta(days=ago))) for name, ago in days]
    ends = [start for _name, start in begun] + [None]
    return [{"source": "github", "from": None, "to": ends[0]}, *({"source": name, "from": start, "to": ends[n + 1]} for n, (name, start) in enumerate(begun))]


def fetched(sources: dict, missing=()) -> dict:
    """What `ledgers_fetch.py fetch` leaves: every ledger it fetches, empty, compared a minute ago."""
    parts = {}
    for name in ledgerstore.REGISTRY:
        if name in ledgerstore.NOT_FETCHED or name in missing:
            continue
        months = ledgerstore.months_back(fx.NOW, ledgerstore.months_of(name))
        moved = sources.get(name, "github") != "github"
        ends = name in ledgerstore.EDIT_SENSITIVE
        parts[name] = {"schema": 1, "ledger": name, "months": months, "fetched_at": markers.iso(fx.NOW), "lines": [],
                       "complete": {"at": markers.iso(fx.NOW - timedelta(minutes=1)), "watermark": 0, "months": months, "refused": [], **({"edits": months} if ends else {})},
                       **({"sources": spans(sources[name])} if moved else {}), **({"revokes": []} if ends else {})}
    return {"schema": 2, "run": RUN, "job": "tick", "ledgers": parts}


class Starts(unittest.TestCase):
    def plan(self, sources: dict, missing=()) -> tuple:
        gh, out = FakeGitHub(), io.StringIO()
        gh.add_repo("app")
        gh.add_issue("app", 7)
        cfg = dataclasses.replace(fx.cfg(), ledger_sources=dict(sources))
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out), \
                mock.patch.dict(os.environ, {"GH_TOKEN": "t", "GITHUB_RUN_ID": str(RUN), "GITHUB_JOB": "tick", "RUNNER_TEMP": folder, "GITHUB_STEP_SUMMARY": os.path.join(folder, "summary"),
                                             "GITHUB_OUTPUT": os.path.join(folder, "output"), "TICK_BY": "heartbeat", "GITHUB_EVENT_NAME": "workflow_dispatch",
                                             "GITHUB_ACTOR": ACTIONS_BOT, "GITHUB_TRIGGERING_ACTOR": ACTIONS_BOT}), \
                mock.patch.object(plan_script, "GitHub", lambda token, api=None: gh), \
                mock.patch.object(plan_script.config, "load", lambda path=None: cfg), \
                mock.patch.object(plan_script.schedules, "load_all", lambda path: []), \
                mock.patch.object(plan_script.ghosts_mod, "load", lambda root: None), \
                mock.patch.object(plan_script.projects, "trial_refusals", lambda *a: []), \
                mock.patch.object(plan_script, "shipped_due", lambda cfg, now: False), \
                mock.patch.object(plan_script, "datetime", Clock), \
                mock.patch.object(runtime, "now", lambda: fx.NOW):
            ledgers, made = os.path.join(folder, "ledgers.json"), os.path.join(folder, "plan.json")
            with open(ledgers, "w", encoding="utf-8") as handle:
                json.dump(fetched(sources, missing), handle)
            code = plan_script.main(["--accounts", "2", "--out", made, "--ledgers", ledgers])
            self.assertEqual(code, 0, out.getvalue()[-2000:])
            with open(made, encoding="utf-8") as handle:
                plan = json.load(handle)
        return [(a.get("repo"), a.get("issue")) for a in plan["actions"] if a["type"] == "work"], plan, out.getvalue()

    def said(self, plan: dict, out: str) -> str:
        return json.dumps({k: plan.get(k) for k in ("notes", "warnings", "holds")}, indent=1)[:3000] + out[-1500:]

    def test_with_every_ledger_on_github(self):
        started, plan, out = self.plan({})
        self.assertEqual(started, [("app", 7)], self.said(plan, out))

    def test_with_the_ledgers_where_business_yml_puts_them(self):
        started, plan, out = self.plan(OWN)
        self.assertEqual(started, [("app", 7)], self.said(plan, out))

    def test_with_any_one_ledger_moved(self):
        """What a switch may name next, before business.yml does."""
        for name in sorted(ledgerstore.REGISTRY):
            for source in ("dual", "store"):
                with self.subTest(ledger=name, source=source):
                    started, plan, out = self.plan({name: source})
                    self.assertEqual(started, [("app", 7)], self.said(plan, out))

    def test_the_file_says_what_the_store_says(self):
        for source, now in (("github", "github"), ("dual", "dual"), ("store", "store")):
            self.assertEqual(ledgersource.intervals({"ledger": "runs", "sources": spans(source)})[-1]["source"], now)


@mock.patch.dict("agentlib.ledgerread.AWAY")       # what a ledger missed here is for no later test
class Merges(unittest.TestCase):
    """Act at GitHub, with the ledgers' file its job fetched: the approval the plan chose is read again as GitHub has it now."""

    def setUp(self):
        fx.register(WORK, "work.yml", "work app#7 new a1")
        self.control = fx.FakeGitHub()
        self.control.add_repo(fx.CONTROL)
        self.approval = dict(fx.ledger("app", 7, fx.SHA, "approve", "low", run=WORK, at=fx.ago(minutes=30)), id=LINE,
                             issue_url=f"https://api.github.com/repos/acme/{fx.CONTROL}/issues/{REVIEWS}")
        self.approval["updated_at"] = self.approval["created_at"]
        self.control.state_issue("Reviews", REVIEWS, [self.approval])
        self.asked = []
        self.control.get = self.by_id

    def by_id(self, path, **_query):
        self.asked.append(path)
        self.control._maybe_fail("get")
        found = [c for c in self.control.comment_map[(fx.CONTROL, REVIEWS)] if path.endswith(f"/issues/comments/{c['id']}")]
        if not found:
            raise GitHubError(404, "GET", path, "Not Found")
        return dict(found[0], node_id=f"IC_{found[0]['id']}")

    GITHUB, FORGE = {"AGENT_RUN_PLACE": "", "GITHUB_SERVER_URL": "https://github.com"}, {"AGENT_RUN_PLACE": "forge", "GITHUB_SERVER_URL": "https://forge.example", "GITHUB_REF_NAME": "main"}

    def merge(self, sources: dict, copied=True, place=GITHUB, checked=None, there=None) -> tuple:
        """What Act did with the plan's merge, the approval in the store's copy (`copied`) or written since."""
        parts = fetched(sources)["ledgers"]
        title = {REVIEWS: self.control.control_issues[0]["title"]}
        if copied:
            parts["reviews"]["lines"] = [dict(line, seq=1) for line in ledgerstore.mirror_lines([self.copy], title)]
            parts["reviews"]["complete"]["watermark"] = LINE
        if checked is not None:
            parts["reviews"]["checked"] = ledgerstore.checked(checked)
        run = WORK
        if there is not None:
            parts["reviews"].update(lines=there, complete={**parts["reviews"]["complete"], "watermark": 0})
            run = markers.ledger_entries(ledgerstore.as_comments(there), ACTIONS_BOT)[0].run
        write = fx.FakeGitHub()
        write.pulls[("app", 12)] = fx.pull(12, 7)
        actor = act.Actor(dataclasses.replace(fx.cfg(), ledger_sources=dict(sources)), write, self.control, "main")
        # (A temp folder of its own: Act notes there a line it could not write, and in the job's own that note is another test's.)
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(runtime, "STORE_LEDGERS", parts), mock.patch.object(runtime, "now", lambda: fx.NOW), \
                mock.patch.dict(os.environ, dict(place, RUNNER_TEMP=folder)), contextlib.redirect_stdout(io.StringIO()), mock.patch.dict(github.FORGE_RUNS, clear=True):
            ledgerread.learn_forge_runs(fx.CONTROL, parts)
            self.control.bad_runs.update({number: info for (_control, number), info in github.FORGE_RUNS.items()})        # as github.py answers them
            actor.run({"actions": [{"type": "merge", "repo": "app", "pr": 12, "issue": 7, "sha": fx.SHA, "method": "squash", "branch": "agent/issue-7",
                                    "title": "Handle empty input", "why": "green", "approved_run": run, "queue": False}]})
        return len(write.did("merge")), actor.results

    @property
    def copy(self) -> dict:
        """The approval as it was when the store copied it, whatever GitHub has now."""
        return dict(self.approval, updated_at=self.approval["created_at"])

    SWITCHES = {"every ledger at GitHub": {}, "business.yml": OWN, "business.yml, and what it names next": {**OWN, "reviews": "dual", "trials": "dual"}}

    def test_an_approval_the_store_has_a_copy_of_merges(self):
        for name, sources in self.SWITCHES.items():
            for copied in (True, False):
                with self.subTest(sources=name, copied=copied):
                    self.asked.clear()
                    at = self.copy["created_at"] if copied else markers.iso(fx.NOW - timedelta(seconds=20))
                    self.control.comment_map[(fx.CONTROL, REVIEWS)] = [dict(self.approval, created_at=at, updated_at=at)]
                    merged, said = self.merge(sources, copied)
                    self.assertEqual(merged, 1, said)
                    self.assertEqual(len(self.asked), int(copied), "the copied line is asked of GitHub, by its id")

    def test_with_any_one_ledger_in_both_places(self):
        for name in sorted(ledgerstore.REGISTRY):
            with self.subTest(ledger=name):
                merged, said = self.merge({name: "dual"})
                self.assertEqual(merged, 1, said)

    def test_only_what_github_says_was_never_edited_merges(self):
        """Each at the moment of the merge, after the store's last copy, which still has the line as it was."""
        written, issue = self.approval, (fx.CONTROL, REVIEWS)
        ways = {
            "edited": lambda: self.control.comment_map.update({issue: [dict(written, updated_at=markers.iso(fx.NOW))]}),
            "edited in the second it was written": lambda: setattr(self.control, "edited_nodes", (f"IC_{LINE}",)),
            "deleted": lambda: self.control.comment_map.update({issue: []}),
            "GitHub does not give the comment": lambda: self.control.fail.update({"get": GitHubError(502, "GET", "x", "no")}),
            "GitHub does not say whether it was edited": lambda: self.control.fail.update({"edited_comments": GitHubError(502, "POST", "graphql", "no")}),
        }
        for name, sources in self.SWITCHES.items():
            for way, happen in ways.items():
                with self.subTest(sources=name, way=way):
                    self.control.comment_map[issue], self.control.edited_nodes = [written], ()
                    self.control.fail.clear()
                    self.assertEqual(self.merge(sources)[0], 1)
                    happen()
                    merged, said = self.merge(sources)
                    self.assertEqual((merged, said[0][0]), (0, "merge skipped"), said)

    def test_on_the_forge_one_from_before_the_move_merges_only_with_githubs_answer_for_that_text(self):
        """There is no GitHub to ask there: it was asked at the last whole copy (session_tick.check_approvals)."""
        (line,) = ledgerstore.mirror_lines([self.copy], {REVIEWS: self.control.control_issues[0]["title"]})
        writer = {"workflow": "sessions-tick.yml", "run": 9}

        def answer(edited=False, writer=writer, **more):
            return {**ledgerstore.checked_line({**line, **more}, edited, 9), "seq": 1, "writer": writer}

        sources = {**OWN, "reviews": "dual", "trials": "dual"}
        self.assertEqual(self.merge(sources, place=self.FORGE, checked=[answer()])[0], 1)
        self.assertEqual(self.asked, [], "and nobody is asked")
        refused = {
            "no answer": [], "never fetched": None, "edited": [answer(edited=True)], "for another text": [answer(body=line["body"] + " ")],
            "for another comment": [answer(comment_id=LINE + 1, key=f"gh-{LINE + 1}")], "under another key": [dict(answer(), key="gh-1")],
            "by the tick": [answer(writer={"workflow": "tick.yml", "run": 9})], "by another run than it names": [answer(writer=dict(writer, run=10))],
            "by a run on the forge": [answer(writer=dict(writer, place="forge"))], "by another control repository's": [answer(writer=dict(writer, repository="x"))],
            "by nobody the store names": [answer(writer=None)],
        }
        for why, checked in refused.items():
            with self.subTest(why):
                merged, said = self.merge(sources, place=self.FORGE, checked=checked)
                self.assertEqual((merged, said[0][0]), (0, "merge skipped"), said)
                self.assertIn("nobody edited the approving line", said[0][2])
        # At GitHub that answer is nothing: GitHub is asked, as ever.
        self.control.edited_nodes = (f"IC_{LINE}",)
        self.assertEqual(self.merge(sources, checked=[answer()])[0], 0)

    def test_on_the_forge_one_written_there_merges_only_from_a_review_started_for_this_commit(self):
        """A direct line of the store, which nobody can edit; its writer is the store's word, after the broker proved the run."""
        run, other = 41, "b" * 40

        def started(sha=fx.SHA, pr=12, repo="app", issue=7) -> dict:
            return {"name": f"review {repo}#{pr} {sha}", "about": {"repo": repo, "issue": issue}, "repository": f"acme/{fx.CONTROL}"}

        def line(over=None, **writer) -> dict:
            body = fx.ledger("app", 7, fx.SHA, "approve", "low", run=run)["body"]
            return {"seq": 9, "key": "st-" + "a" * 32, "comment_id": ledgerstore.DIRECT_ID_BASE + 9, "month": "2026-11", "at": markers.iso(fx.NOW - timedelta(minutes=10)),
                    "author": ACTIONS_BOT, "body": body, "writer": {"workflow": "review-report.yml", "run": run, "place": "forge", "started": started(), **writer}, **(over or {})}

        for source in ("dual", "store"):
            sources = {**OWN, "reviews": source, "trials": source}
            with self.subTest(source=source):
                merged, said = self.merge(sources, place=self.FORGE, there=[line()])
                self.assertEqual((merged, self.asked), (1, []), said)
            refused = {
                "a copied comment without its id for GitHub": line({"key": f"gh-{LINE}", "comment_id": LINE}),
                "a copied one under a direct line's key": line({"comment_id": LINE}), "a direct number under a copy's key": line({"key": f"gh-{LINE}"}),
                "a direct line the store says is copied": line({"copied": True}),
                "written by the tick": line(workflow="tick.yml"), "by the work run that wrote the change": line(workflow="work-finish.yml"),
                "by the step before the last": line(workflow="review.yml"), "by a run at GitHub": line(place="github"), "by another run": line(run=run + 1),
                "by a run of another control repository": line(repository="acme/other"), "by nobody the store names": line({"writer": None}),
                "for another commit": line(started=started(sha=other)), "for another pull request": line(started=started(pr=13)),
                "for another repository": line(started=started(repo="web")), "for another ticket": line(started=started(issue=8)),
                "nobody kept what for": line(started=None),
            }
            for why, there in refused.items():
                with self.subTest(why, source=source):
                    merged, said = self.merge(sources, place=self.FORGE, there=[there])
                    self.assertEqual((merged, said[0][0]), (0, "merge skipped"), said)

    def test_each_of_those_refusals_is_the_edit_checks_own(self):
        """The run's own check comes first and refuses most of them too: here each is asked of the edit check alone."""
        key, number, run = "st-" + "a" * 32, ledgerstore.DIRECT_ID_BASE + 9, 41
        about = {"name": f"review app#12 {fx.SHA}", "about": {"repo": "app", "issue": 7}, "repository": f"acme/{fx.CONTROL}"}
        writer = {"workflow": "review-report.yml", "run": run, "place": "forge", "started": about}
        approval = reviewguard.approval_for("app", 12, issue=7, head=fx.SHA, run=run, scope_digest="none", task_hash="", epoch="0")
        good = {"key": key, "comment_id": number, "writer": writer}
        ways = [{"key": f"gh-{LINE}"}, {"comment_id": LINE}, {"copied": True}, {"writer": None}, *({"writer": {**writer, **more}} for more in (
            {"workflow": "tick.yml"}, {"workflow": "work-finish.yml"}, {"workflow": "review.yml"}, {"place": "github"}, {"run": 42}, {"repository": "acme/other"},
            {"started": None}, *({"started": {**about, "name": name}} for name in (f"review app#12 {'b' * 40}", f"review app#13 {fx.SHA}", f"review web#12 {fx.SHA}", "work app#7 new a1")),
            {"started": {**about, "about": {"repo": "app", "issue": 8}}}))]
        for lines, counts in (([good], True), ([good, good], False), ([], False), *(([{**good, **way}], False) for way in ways)):
            entry = SimpleNamespace(comment=lines[0]["comment_id"] if lines else number, run=run, sha=fx.SHA, posted=0)
            with self.subTest(lines=lines), mock.patch.object(runtime, "STORE_LEDGERS", {"reviews": {"lines": lines}}):
                self.assertEqual(reviewguard._written_there(fx.cfg(), approval, entry), lines[0] if counts else None)
                # And for a change at GitHub none of it is looked at: without GitHub's own record it is refused, as before.
                with mock.patch.dict(os.environ, self.GITHUB):
                    self.assertRaises(effectivescope.ScopeError, reviewguard._never_edited, self.control, self.control, fx.cfg(), approval, SimpleNamespace(**vars(entry), node_id=""))


@mock.patch.dict("agentlib.ledgerread.AWAY")
class LandingsFromGitHub(by_home.There):
    """Act at GitHub, about a change that lives on the lab's forge: its approval is a line of the store and no comment, so GitHub can't say
    that nobody edited it. (2026-12-28: every tick refused it, "cannot be told apart from an edited one", and the lane was never asked.)"""

    RUN, PULL, TICKET, SEQ = 41, 100012, 100007, 9

    def setUp(self):
        super().setUp()
        self.github.add_repo(fx.CONTROL)
        self.github.state_issue("Reviews", REVIEWS, [])
        self.forge.add_repo("app")
        self.forge.add_issue("app", self.TICKET, labels=("agent-ready",))
        self.forge.pulls[("app", self.PULL)] = fx.pull(self.PULL, self.TICKET)
        self.revokes, self.asked, self.away, self.proof = [], [], None, lambda: "t"
        self.given = self.kept = self.line()

    def line(self, over=None, about=None, **writer) -> dict:
        started = {"name": f"review app#{self.PULL} {fx.SHA}", "about": {"repo": "app", "issue": self.TICKET}, "repository": f"acme/{fx.CONTROL}", **(about or {})}
        body = fx.ledger("app", self.TICKET, fx.SHA, "approve", "low", run=self.RUN)["body"]
        return {"seq": self.SEQ, "key": "st-" + "a" * 32, "comment_id": ledgerstore.DIRECT_ID_BASE + self.SEQ, "month": "2026-11", "at": markers.iso(fx.NOW - timedelta(minutes=10)),
                "author": ACTIONS_BOT, "body": body, "writer": {"workflow": "review-report.yml", "run": self.RUN, "place": "forge", "started": started, **writer}, "direct": True, **(over or {})}

    def store(self, request, **_more) -> tuple:
        """The broker's relay of a ledger read (broker.py `sessions_ledger`), with the store's own check of what is asked and its own
        answer (sessions.py `check_ledger_read`, `_ledger_answer`); only the rows are ours, chosen as `_ledger_rows` does."""
        if self.away is not None:
            if isinstance(self.away, Exception):
                raise self.away
            return self.away
        self.assertEqual((request.get_method(), request.full_url, request.get_header("Authorization")), ("POST", "https://broker.example/v1/sessions/ledger/read", "Bearer t"))
        given = json.loads(request.data)
        ask = None if "repository" in given else real_store.check_ledger_read(given)
        if ask is None:
            return 400, {"error": "bad request"}
        self.asked.append(given)
        lines = [line for line in [self.kept] if line and ask["ledger"] == "reviews" and line["seq"] > ask["after"] and line["month"] in ask["months"]
                 and (ask.get("direct", "exclude") == "include" or line["key"].startswith("st-") == (ask.get("direct") == "only"))]
        rows = [(line["seq"], line["key"], hashlib.sha256(line["body"].encode()).hexdigest(), line["body"]) for line in lines]
        self.assertTrue(ask["keys_only"], "the rows here have a line's keys alone")
        return 200, real_store.Store._ledger_answer(mock.Mock(spec=real_store.Store), ask["ledger"], ask, rows, [], [{"source": "dual", "from": "2026-11-01T00:00:00Z"}], self.revokes)

    def act(self) -> tuple:
        parts = fetched({**OWN, "reviews": "dual"})["ledgers"]
        parts["reviews"]["lines"] = [self.given] if self.given else []
        self.forge.log.clear()
        self.actor.failed, self.actor.cfg = 0, dataclasses.replace(fx.cfg(), ledger_sources=dict(OWN))
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "", "GITHUB_SERVER_URL": "https://github.com", "AGENT_BROKER_URL": "https://broker.example"}), \
                mock.patch.object(runtime, "STORE_LEDGERS", parts), mock.patch.object(runtime, "now", lambda: fx.NOW), mock.patch.object(ledgerwrite, "bearer", lambda _broker: self.proof), \
                mock.patch.object(ledgerwrite, "_DOWN", [None]), mock.patch.object(ledgerwrite, "PATIENCE_SECONDS", 0), mock.patch.dict(github.FORGE_RUNS, clear=True), \
                mock.patch.object(brokerclient, "answer", self.store), contextlib.redirect_stdout(io.StringIO()):
            ledgerread.learn_forge_runs(fx.CONTROL, parts)
            self.github.bad_runs.update({number: info for (_control, number), info in github.FORGE_RUNS.items()})        # as github.py answers them
            said = self.run_one(type="merge", repo="app", pr=self.PULL, issue=self.TICKET, sha=fx.SHA, method="squash", branch=f"agent/issue-{self.TICKET}",
                                title="Handle empty input", why="green", approved_run=self.RUN)
        self.github.bad_runs.clear()
        return said, [row[0] for row in self.forge.log]

    def test_one_a_review_there_wrote_for_this_commit_asks_the_lane(self):
        said, done = self.act()
        self.assertEqual((said[0], done, self.actor.failed), ("asked to land", ["land", "comment"], 0), said)
        (ask,) = self.asked
        self.assertEqual((ask["after"], ask["limit"], ask["keys_only"], ask["direct"]), (self.SEQ - 1, 1, True, "only"), "that line alone")

    def test_any_other_line_asks_nobody(self):
        other = "b" * 40
        ways = {
            "written by another account's run (the tick)": self.line(workflow="tick.yml"), "by the run that wrote the change": self.line(workflow="work-finish.yml"),
            "by the step before the last": self.line(workflow="review.yml"), "by a run at GitHub": self.line(place="github"),
            "by nobody the store names": self.line({"writer": None}), "a comment's copy under a direct line's key": self.line({"copied": True}),
            "for another commit": self.line(about={"name": f"review app#{self.PULL} {other}"}), "for another pull request": self.line(about={"name": f"review app#{self.PULL + 1} {fx.SHA}"}),
            "for another ticket": self.line(about={"about": {"repo": "app", "issue": self.TICKET + 1}}),
            "a run that isn't there": self.line(run=self.RUN + 1), "of a run nobody kept": self.line(started=None),
            "a run of another repository": self.line(about={"repository": "acme/other"}), "a run of another control repository": self.line(repository="acme/other"),
            "a review of another repository": self.line(about={"name": f"review web#{self.PULL} {fx.SHA}", "about": {"repo": "web", "issue": self.TICKET}}),
            "in another account's name": self.line({"author": "someone"}), "no line": None,
        }
        for why, line in ways.items():
            with self.subTest(why):
                self.given = self.kept = line
                said, done = self.act()
                self.assertEqual((said[0], done, self.actor.failed), ("merge skipped", [], 1), said)
                self.assertRegex(said[2], "no current authenticated scope binding|no review on the forge wrote the approving line")

    def test_each_of_those_is_the_checks_own_word(self):
        """The run's own check comes first and refuses most of them: here the line's check is asked alone, with a run nobody doubts."""
        with mock.patch.object(reviewguard.starts, "checked_run", return_value=True):
            self.assertEqual(self.act()[0][0], "asked to land")
            self.asked.clear()
            for more in ({"workflow": "tick.yml"}, {"workflow": "work-finish.yml"}, {"place": "github"}, {"repository": "acme/other"}, {"run": self.RUN + 1}, {"started": None},
                         {"about": {"name": f"review app#{self.PULL} {'b' * 40}"}}, {"about": {"repository": "acme/other"}}):
                with self.subTest(more):
                    self.given = self.kept = self.line(**more)
                    self.assertIn("no review on the forge wrote the approving line for this commit", self.act()[0][2])
            self.assertEqual(self.asked, [], "the store is not even asked about it")

    def test_one_taken_back_or_changed_since_asks_nobody(self):
        gone = {"key": self.given["key"], "by": "founder", "at": markers.iso(fx.NOW)}
        self.revokes = [gone]
        said, done = self.act()
        self.assertEqual((said[0], done), ("merge skipped", []))
        self.assertIn("the approving line was taken back", said[2])
        self.revokes = [{**gone, "key": "st-" + "c" * 32}]
        self.assertEqual(self.act()[0][0], "asked to land", "another line taken back is not this one")
        # The store was sent a refusal, and the tick's copy says yes.
        self.revokes, self.kept = [], self.line({"body": self.given["body"].replace("verdict=approve", "verdict=request_changes")})
        said, done = self.act()
        self.assertEqual((said[0], done), ("merge skipped", []))
        self.assertIn("is not as it was written", said[2])

    def test_a_store_that_does_not_say_is_not_known_yet(self):
        ways = {"no answer": OSError("away"), "it is away": (503, {"error": "unavailable"}), "refused": (403, {"error": "forbidden"}), "an older one": (404, {}), "not its shape": (200, {}),
                "no word on what was taken back": (200, {"schema": 1, "ledger": "reviews", "lines": [{"seq": self.SEQ, "key": self.given["key"], "sha256": hashlib.sha256(self.given["body"].encode()).hexdigest()}]}),
                "no such line": (200, {"schema": 1, "ledger": "reviews", "lines": [], "revokes": []}),
                "another line": (200, {"schema": 1, "ledger": "reviews", "lines": [{"seq": self.SEQ + 1, "key": self.given["key"], "sha256": "0" * 64}], "revokes": []})}
        for why, answer in ways.items():
            with self.subTest(why):
                self.away = answer
                said, done = self.act()
                self.assertEqual((said[0], done, self.actor.failed), ("merge skipped", [], 1), said)
                self.assertIn("is not known yet", said[2])
        self.away = None
        for why, proof in {"no right to ask": None, "no identity token": mock.Mock(side_effect=brokerclient.NoToken("none given"))}.items():
            with self.subTest(why):
                self.proof = proof
                said, done = self.act()
                self.assertEqual((said[0], done, self.actor.failed), ("merge skipped", [], 1), said)
                self.assertIn("is not known yet", said[2])
        self.proof = lambda: "t"
        self.assertEqual(self.act()[0][0], "asked to land", "asked again by the next tick")


class PlansOwnReads(unittest.TestCase):
    """Plan hands its copy of the ledgers to its client, not to the process: a plain read must find it there too. On December 25, 2026
    VECTOR narrowed a ticket our bot had opened, with its pull request open, and the check of that head read the Plane ledger as if
    there were no copy: the narrow was held, and the tick ended red."""

    def setUp(self):
        self.case = reconciliation.Reconciliation()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.gh = self.case.gh
        trackers_of = ("tickets:\n  plane:\n    workspace: acme\n    projects:\n      ACME:\n        default_repo: \"\"\n"
                       "  linear:\n    workspace: acme\n    teams:\n      ENG:\n        default_repo: \"\"\n")
        self.sources = {"plane": "dual", "linear": "dual"}      # (Named here: a copy of this repository has no switch in its business.yml.)
        self.cfg = dataclasses.replace(config.parse(fx.BUSINESS + trackers_of), ledger_sources=self.sources)
        self.assertEqual([item["number"] for item in self.gh.items["app"] if "pull_request" not in item], [], "the ticket is made here, by our bot")
        self.gh.items["app"].append({**self.gh.issue("acme", "app", 7), "labels": [{"name": "agent-ready"}], "user": {"login": self.cfg.bot_login}, "comments": 0})
        self.parts = {name: fetched(self.sources)["ledgers"][name] for name in self.sources}
        away = mock.patch.object(ledgerread, "AWAY", {})
        away.start()
        self.addCleanup(away.stop)

    def planner(self, parts):
        made = planner._Planner(self.cfg, self.gh, fx.NOW, 2, ())
        made.ledgers_store = made.scope_reads.store_parts = parts
        made.run()
        made.actions.clear()
        made.waiting.clear()
        return made

    def narrow(self, parts) -> tuple:
        made = self.planner(parts)
        card = {"repo": "app", "issue": 7, "pr": 12, "where": "pr", "card": "app#7", "class": "blocked", "labels": [], "refiled": False, "title": "Task", "stop": "Stopped"}
        moved = made.unstick_move(card, "narrow", {key: value for key, value in self.case.fields.items() if key != "reconcile"}, "e" * 32)
        return moved, [action["type"] for action in made.actions], [row["why"] for row in made.waiting]

    def test_a_narrow_of_our_bots_ticket_with_its_pull_request_open_is_carried_out(self):
        moved, actions, waiting = self.narrow(self.parts)
        self.assertEqual((actions, waiting, ledgerread.away_line()), (["unstick"], [], ""), moved)

    def test_with_no_copy_it_is_held_and_said(self):
        for missing in ("plane", "linear"):
            with self.subTest(missing=missing):
                ledgerread.AWAY.clear()
                moved, actions, waiting = self.narrow({name: part for name, part in self.parts.items() if name != missing})
                self.assertEqual((moved, actions), (False, []))
                self.assertIn(f"the {ledgerstore.LEDGERS[missing]} ledger is read from the session store only", waiting[0])
                self.assertIn(ledgerstore.LEDGERS[missing], ledgerread.away_line())

    def test_the_review_of_that_head_is_planned(self):
        """The same check, once the narrow is on the Unstick ledger."""
        self.case.append()
        plan = planner.build_plan(self.cfg, self.gh, fx.NOW, 2, (), ledgers_store=self.parts)
        self.assertEqual([action["type"] for action in plan["actions"] if action.get("repo") == "app"], ["review"], plan["waiting"])
        self.assertEqual(ledgerread.away_line(), "")

    def test_every_ledger_is_read_from_the_copy_plan_was_given(self):
        """Whatever Plan reads next in this way, and wherever its ledger is kept."""
        for source in ("dual", "store"):
            sources = {name: source for name in ledgerstore.REGISTRY if name not in ledgerstore.NOT_FETCHED}
            cfg, parts = dataclasses.replace(self.cfg, ledger_sources=sources), fetched(sources)["ledgers"]
            reads = scopeplan.Reads(FakeGitHub(), cfg)
            for name in sources:
                title = ledgerstore.LEDGERS[name]
                with self.subTest(ledger=name, source=source):
                    reads.store_parts = None
                    if source == "store" or name in ledgerstore.EDIT_SENSITIVE:
                        with self.assertRaises(ledgerread.NoCopy):
                            runtime.ledger_comments(reads, cfg, title, fx.NOW, months=ledgerstore.months_of(name))
                    reads.store_parts = parts
                    for client in (reads, reads.again()):
                        self.assertEqual(runtime.ledger_comments(client, cfg, title, fx.NOW, months=ledgerstore.months_of(name)), [])


if __name__ == "__main__":
    unittest.main()
