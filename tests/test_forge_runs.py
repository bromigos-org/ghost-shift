"""A ledger line of a run on the lab's forge (docs/sessions.md, "The store as
the ledgers' record", "Whose run it is").

GitHub and the forge count their runs apart, so a forge run's number is
nothing to GitHub. The session store says who wrote each of its own lines,
from the identity token the account broker checked. What these tests hold:

  * a line a forge run wrote counts, and GitHub is never asked for that run
    (`Counts`), by every reader's one check (starts.checked_run) and through
    the file the readers are handed (`Handed`);
  * nothing else is taken for one: a GitHub writer's line, a copy of a comment,
    another workflow's, a comment that names the run, a number that could be
    GitHub's, an answer of GitHub's in the same shape (`Nothing`);
  * the session store's run asks and copies none of them (`SessionTick`).
"""

import contextlib
import hashlib
import io
import json
import os
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx  # puts scripts/ on the path
import ledgers_fetch
import session_tick
import work
from agentlib import builderprs, effectivescope, ghosttickets, github, grantcheck, grants, leadtickets, ledgerread, markers, planner, runtime, scopeanchor, starts, trackers, unstick
from agentlib.github import GitHub

AT = datetime(2026, 12, 23, 20, 0, 0, tzinfo=timezone.utc)


def stamp(minutes: int = 0) -> str:
    return (AT + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def line(run=41, minutes=0, place="forge", workflow="tick.yml", key=None, **more):
    writer = {"workflow": workflow, "run": run, **({"place": place} if place else {})}
    return {"seq": 1, "key": key or f"st-{abs(minutes):032x}", "body": f"<!-- agent-act key=x run={run} -->\nx", "at": stamp(minutes), "month": "2026-12", "writer": writer, **more}


class Case(unittest.TestCase):
    def setUp(self):
        github.FORGE_RUNS.clear()
        self.addCleanup(github.FORGE_RUNS.clear)
        self.gh = GitHub("t")
        self.asked = []

        def nothing(*arguments, **_more):
            self.asked.append(arguments)
            raise github.GitHubError(404, "GET", "x", "no such run")
        for name in ("get", "_open"):
            self.enterContext(mock.patch.object(self.gh, name, nothing))

    def learn(self, *lines, ledger="acts"):
        return ledgerread.learn_forge_runs("Control", {ledger: {"lines": list(lines)}})

    def counts(self, run=41, minutes=0, files=("tick.yml",), match=None) -> bool:
        return starts.checked_run(self.gh, "org", "control", run, self.gh.workflow_run("org", "control", run), files, "main", at=AT + timedelta(minutes=minutes), match=match)


class Counts(Case):
    def test_its_own_lines_and_github_is_not_asked(self):
        self.assertFalse(self.counts())
        self.assertTrue(self.asked, "a run nobody told of is GitHub's")
        self.asked.clear()
        self.learn(line(), line(minutes=3))
        self.assertTrue(self.counts() and self.counts(minutes=3))
        self.assertEqual(self.gh.refresh_workflow_run("org", "control", 41)["id"], 41)
        self.assertEqual(self.asked, [])

    def test_a_run_s_lines_in_several_ledgers(self):
        self.learn(line(minutes=0))
        self.learn(line(minutes=40), ledger="waits")
        self.assertTrue(self.counts() and self.counts(minutes=40))
        self.assertFalse(self.counts(minutes=20), "a comment between the two that names the run")
        self.assertEqual(len(github.FORGE_RUNS), 1)


class OnTheForge(Case):
    """A run there has no word from GitHub at all: `self.gh` refuses everything it is asked."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge", "GITHUB_REF_NAME": "main"}))
        self.cfg = types.SimpleNamespace(org="org", control_repo="control")
        self.learn(line())

    def test_a_ticket_the_lead_narrowed_there(self):
        # In the trial of 2026-12-22 every run of such a ticket ended in its prepare step: it asked GitHub for the control repository's branch.
        found = {"why": "Only the lookup", "done_when": "Exact path matches pass", "task_card": "app#7", "task_hash": "a" * 32, "task_at": stamp()}
        body = unstick.comment(("app", 7), "blocked", "narrow", False, "issue", 0, "a" * 32, 41, found, None)
        said = {"body": body, "user": {"login": github.ACTIONS_BOT}, "created_at": stamp(), "updated_at": stamp()}
        inputs = {"repo": "app", "issue": 7, "epoch": AT.replace(hour=21).strftime("%Y%m%dT%H%M%SZ"), "task_hash": "a" * 32}

        def scope(comment):
            with mock.patch.object(effectivescope.runtime, "ledger_comments", lambda _gh, _cfg, title, *_, **__: [comment] if title == unstick.TITLE else []):
                return effectivescope.resolve(self.gh, self.cfg, inputs).done_when
        self.assertEqual(scope(said), "Exact path matches pass")
        self.assertEqual(self.asked, [])
        self.assertEqual(scope({**said, "created_at": stamp(1), "updated_at": stamp(1)}), "", "a comment that names the run at another time")

    def test_every_reader_of_a_tick_s_word_on_a_ticket(self):
        at = {"outcome": "start", "repo": "app", "issue": 7, "run": 41, "at": AT, "epoch": "e", "path": "docs/x.md", "by": "owner"}
        source = types.SimpleNamespace(title="Plane", kind="plane", settings=lambda _cfg: {}, lines=lambda *_: [at])
        for module, name, value, read in ((leadtickets, "lines", lambda *_: [at], lambda: leadtickets.trusted_start(self.gh, self.cfg, "app", 7, comments=[])),
                                          (ghosttickets, "lines", lambda *_: [at], lambda: ghosttickets.trusted_start(self.gh, self.cfg, "app", 7, comments=[])),
                                          (trackers, "SOURCES", (source,), lambda: trackers.trusted_line(self.gh, self.cfg, "app", 7))):
            with self.subTest(module.__name__), mock.patch.object(module, name, value), mock.patch.object(runtime, "ledger_comments", lambda *_, **__: []):
                self.assertEqual(read()["run"], 41)
        self.assertEqual(self.asked, [])

    def test_a_run_there_is_told_what_the_ledgers_hold(self):
        # A run there has no GitHub token, and each of these once took that for "there is no such line": no grant counted, and a fix run was told that the
        # first run's acceptance contract is not on record. Any call to GitHub would raise here.
        cfg, task, at = fx.cfg(), "a" * 32, runtime.now() - timedelta(minutes=5)
        when = markers.iso(at)
        self.learn({**line(), "at": when})

        def said(body):
            return {"body": body, "user": {"login": github.ACTIONS_BOT}, "created_at": when, "updated_at": when}
        kept = {planner.REVIEWS_TITLE: [fx.ledger("app", 7, "b" * 40, "request_changes", "low", reasons=("Say what it returns.",), at=when),
                                         fx.contract("app", 7, task, "Done means: add says what it returns.", at=when)]}
        inputs = {"repo": "app", "issue": 7, "epoch": "20261223T200000Z", "task_hash": task, "mode": "fix", "pr": 12, "subject": ""}
        # A tick's line in the store itself, which nobody can edit there (`grants.never_edited`).
        grant = said(grants.line("app", 7, inputs["epoch"], "tests/snapshots/add.snap", 41, "needed"))
        kept[grants.TITLE] = [{**grant, "id": ledgerread.DIRECT_ID_BASE + 5}]
        with mock.patch.dict(os.environ, {"CONTROL_TOKEN": ""}), mock.patch.object(runtime, "ledger_comments", lambda _gh, _cfg, title, *_, **__: kept.get(title, [])):
            self.assertEqual(work.granted_for(cfg, inputs), ["tests/snapshots/add.snap"])
            self.assertEqual(work.granted_for(cfg, {**inputs, "epoch": "20261223T210000Z"}), [], "another labelling's")
            # A comment of GitHub's, which only GitHub can say was never edited: by the answer its tick wrote while it could (agentlib/grantcheck.py).
            answer = {**said(grantcheck.line(5, grant["body"], False, 41)), "id": ledgerread.DIRECT_ID_BASE + 6}
            for more, counts in (([answer], ["tests/snapshots/add.snap"]), ([], [])):
                with mock.patch.dict(kept, {grants.TITLE: [{**grant, "id": 5}, *more]}):
                    self.assertEqual(work.granted_for(cfg, inputs), counts)
            self.assertEqual(work.last_rejection(cfg, "app", 7)[1], ["Say what it returns."])
            self.assertIn("Done means: add says what it returns.", work.contract_context(cfg, inputs, "tag"))
            with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": ""}):   # on GitHub a step without its token leaves them out, as before
                self.assertEqual((work.granted_for(cfg, inputs), work.last_rejection(cfg, "app", 7)), ([], None))
                self.assertIn("not on record", work.contract_context(cfg, inputs, "tag"))
            # A ticket written again by one family (its first copy: 7), told what the first attempts found.
            kept[unstick.TITLE] = [said(unstick.comment((cfg.control_repo, 7), "one_writer", "drop", False, "issue", 12, "", 41, {"why": "Both wrote it.", "home": "ACME-7"}, None))]
            kept[planner.REVIEWS_TITLE] = [fx.ledger(cfg.control_repo, 7, "b" * 40, "request_changes", "low", reasons=("Say what it returns.",), at=when)]
            again = {"repo": cfg.control_repo, "issue": 20}, {"body": "Plane item: [ACME-7](https://plane.example/ACME-7/) (x)"}
            self.assertIn("still open: Say what it returns.", work.written_again_context(cfg, *again, "tag"))
        self.assertEqual(self.asked, [])

    def test_a_ledger_that_cannot_be_read_there_stops_the_run(self):
        # Never "nothing granted" or "nothing rejected". Without the store's file every one of them ends at the client that refuses GitHub.
        cfg = fx.cfg()
        inputs = {"repo": "app", "issue": 7, "epoch": "20261223T200000Z", "task_hash": "a" * 32, "subject": "", "mode": "fix"}
        issue = {"number": 7, "title": "t", "body": "b", "user": {"login": cfg.bot_login}}
        source = types.SimpleNamespace(title="Plane", kind="plane", settings=lambda _cfg: {}, lines=lambda *_: [])
        with mock.patch.dict(os.environ, {"CONTROL_TOKEN": ""}), mock.patch.object(trackers, "SOURCES", (source,)), mock.patch.object(runtime, "STORE_LEDGERS", None):
            for name, read in (("granted", lambda: work.granted_for(cfg, inputs)), ("vouched", lambda: work.vouched_for(cfg, inputs, issue)),
                               ("call", lambda: work.call_for(cfg, inputs, issue)), ("subject", lambda: work.subject_for(cfg, inputs, issue)),
                               ("rejection", lambda: work.last_rejection(cfg, "app", 7)), ("contract", lambda: work.contract_context(cfg, inputs, "tag")),
                               ("scope", lambda: work.effective_scope(work.ledger_client(), cfg, inputs))):
                with self.subTest(name), self.assertRaisesRegex(github.GitHubError, "no GitHub token"):
                    read()
            # The handoff note is a hint and stops nothing by itself, there as on GitHub. It says so, and the scope above is read from
            # the same ledger in the same step, so a run whose Reviews ledger can't be read doesn't start.
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                self.assertIsNone(work.stored_handoff(cfg, inputs))
                self.assertEqual(work.written_again_context(cfg, {"repo": cfg.control_repo, "issue": 20}, {"body": "Plane item: [ACME-7](https://plane.example/ACME-7/) (x)"}, "tag"), "")
                self.assertIsNone(work.ticket_before(cfg, {**inputs, "mode": "new"}, None))
            self.assertIn("handoff notes could not be read", said.getvalue())
            self.assertIn("the ticket before this one could not be read", said.getvalue())
            self.assertIn("what the first attempts found could not be read", said.getvalue())

    def test_on_github_its_word_is_asked_as_before(self):
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": ""}), mock.patch.object(self.gh, "repo", lambda org, repo: {"default_branch": f"{org}-{repo}"}):
            self.assertEqual(starts.own_branch(self.gh, "org", "control"), "org-control")
        self.assertEqual(starts.own_branch(self.gh, "org", "control"), "main")


SHA = "a" * 40


def begun(name="work app#7 new a3", about=None, repository="org/Control") -> dict:
    return {"name": name, "about": {"repo": "app", "issue": "7"} if about is None else about, "repository": repository}


def of(n):
    return lambda p: p["kind"] == "work" and p["repo"] == "app" and p["issue"] == n


class StartedFor(Case):
    """What the broker started a run for (sessions migration 115) is what GitHub's title of a run says."""

    def began(self, started, workflow="work.yml"):
        github.FORGE_RUNS.clear()
        one = line(workflow=workflow)
        one["writer"]["started"] = started
        self.learn(one)

    def test_a_line_about_the_run_s_own_ticket(self):
        self.began(begun())
        self.assertTrue(self.counts(files=("work.yml",), match=of(7)))
        self.assertFalse(self.counts(files=("work.yml",), match=of(8)))
        self.assertFalse(self.counts(files=("work.yml",), match=of(7), minutes=1), "still only at its own second")
        self.began(begun("work app#0 plane:ticket 7 new a3", {"repo": "app", "issue": 0, "subject": "plane:ticket 7"}))
        self.assertTrue(self.counts(files=("work.yml",), match=lambda p: p.get("subject") == "plane:ticket 7"))
        self.began(begun(f"review app#12 {SHA}", {"repo": "app", "issue": "7"}), "review.yml")
        self.assertTrue(self.counts(files=("review.yml",), match=lambda p: p["kind"] == "review" and p["pr"] == 12 and p["sha"] == SHA))

    def test_nothing_is_taken_of_a_row_that_is_not_ours_or_says_two_things(self):
        for started in (None, "work app#7 new a3", {}, begun(repository="org/room"), begun(repository=""), begun(repository=None), begun("anything"), begun(name=None),
                        begun(about={"repo": "other", "issue": "7"}), begun(about={"repo": "app", "issue": "8"}), begun(about={"repo": "app"}), begun(about="app#7"),
                        begun("work app#0 plane:ticket 7 new a3", {"repo": "app", "issue": 0, "subject": "plane:ticket 8"}),
                        begun("work app#0 plane:ticket 7 new a3", {"repo": "app", "issue": 0})):
            self.began(started)
            self.assertFalse(self.counts(files=("work.yml",), match=lambda _parsed: True), started)
            self.assertTrue(self.counts(files=("work.yml",)), "it is a run of work.yml all the same")

    def test_the_chain_s_last_run_counts_as_work_yml_does_where_the_ticket_is_asked(self):
        self.began(begun(), "work-finish.yml")
        info = self.gh.workflow_run("org", "control", 41)

        def said(match, more=starts.FORGE_FINISH, files=("work.yml",)):
            return starts.run_checks_out(info, files, "main", at=AT, match=match, forge_files=more)
        self.assertTrue(said(of(7)))
        self.assertFalse(said(of(8)) or said(of(7), more=()) or said(None))
        self.began(begun(), "work-judge.yml")
        info = self.gh.workflow_run("org", "control", 41)
        self.assertFalse(said(of(7)), "no other file of the chain")
        self.assertFalse(starts.run_checks_out({"path": ".github/workflows/work-finish.yml", "head_branch": "main", "event": "workflow_dispatch", "display_title": "work app#7 new a3",
                                                "created_at": stamp(-5), "updated_at": stamp(5)}, ("work.yml",), "main", at=AT, match=of(7), forge_files=starts.FORGE_FINISH), "not on GitHub")

    def test_plan_counts_a_hand_over_a_round_and_a_refund_of_the_chain_s_last_run(self):
        plan = object.__new__(planner._Planner)
        plan.__dict__.update(gh=self.gh, cfg=mock.Mock(org="org", control_repo="control"), control_branch="main", _run_cache={}, _listed=set())
        for issue, counted in ((7, 3), (8, 0)):
            self.began(begun(), "work-finish.yml")
            plan._run_cache = {}
            plan.run_lines = [dict(kind=kind, repo="app", issue=issue, epoch="0", run=41, at=AT, round=1 if kind == "round" else 0) for kind in ("handover", "round", "refund")]
            with mock.patch.object(planner.markers, "WorkItem", side_effect=lambda lines: lines):
                self.assertEqual(len(plan.item("app", issue, "0")), counted)
        plan.run_lines = [dict(kind="start", repo="app", issue=7, epoch="0", run=41, at=AT)]
        with mock.patch.object(planner.markers, "WorkItem", side_effect=lambda lines: lines):
            self.assertEqual(plan.item("app", 7, "0"), [], "a start is the tick's alone")

    def test_a_parked_run_s_own_block_is_known_by_the_line_it_parked_with(self):
        plan = object.__new__(planner._Planner)
        plan.__dict__.update(gh=self.gh, cfg=mock.Mock(org="org", control_repo="control", bot_login="bot[bot]", label=lambda name: name), control_branch="main", _run_cache={}, _listed=set())
        event = lambda minutes: {"label": {"name": "blocked"}, "actor": {"login": "bot[bot]"}, "created_at": stamp(minutes)}
        for number, counted in ((7, True), (8, False)):
            self.began(begun(), "work-finish.yml")
            plan._run_cache = {}
            with mock.patch.object(plan, "parked_for", return_value={"run": 41, "at": AT}):
                self.assertIs(plan.parked_unblock("app", number, AT - timedelta(minutes=9), event(-1), event(5)), counted)
                self.assertFalse(plan.parked_unblock("app", number, AT - timedelta(minutes=9), event(1), event(5)), "a block put on after it parked is another's")

    def test_a_review_s_ticket_that_cannot_be_read_is_none_we_take(self):
        name = f"review app#12 {SHA}"
        for about, ticket in (({"issue": "7"}, 7), ({"issue": 7}, 7), ({}, ""), ({"issue": "0"}, ""), ({"issue": "0", "subject": "plane:ticket 7"}, "plane:ticket 7")):
            self.assertEqual(ledgerread._started_for("control", begun(name, {"repo": "app", **about}))["ticket"], ticket, about)
        for about in ({"issue": "7x"}, {"issue": "07"}, {"issue": -7}, {"issue": [7]}, {"subject": "ticket 7"}, {"subject": 7}, {"issue": True}):
            self.assertIsNone(ledgerread._started_for("control", begun(name, {"repo": "app", **about})), about)

    def test_the_last_run_counts_nowhere_a_line_of_no_ticket_is_asked(self):
        self.began(begun(), "work-finish.yml")
        plan = object.__new__(planner._Planner)
        plan.__dict__.update(gh=self.gh, cfg=mock.Mock(org="org", control_repo="control"), control_branch="main", _run_cache={}, _listed=set())
        self.assertFalse(plan.run_ok(41, ("work.yml",), lambda p: p["kind"] == "work", at=AT), "a reader that doesn't say that work.yml's last job may write it")
        self.assertFalse(plan.run_ok(41, ("work.yml",), at=AT, finish=True), "nor one that doesn't ask what it was started for")
        self.assertTrue(plan.run_ok(41, ("work.yml",), of(7), at=AT, finish=True))

    def test_an_account_s_limit_and_readings_of_the_chain_s_last_run_count(self):
        """Without them Plan starts work on an account that has no room."""
        def told(started, workflow="work-finish.yml"):
            github.FORGE_RUNS.clear()
            one = line(workflow=workflow, at=fx.ago(minutes=5))
            one["writer"]["started"] = started
            self.learn(one, ledger="accounts")
            gh = fx.FakeGitHub()
            gh.add_repo("app")
            gh.add_issue("app", 7)
            gh.bad_runs[41] = github.FORGE_RUNS[("control", 41)]
            resets = fx.NOW + timedelta(hours=9)
            body = "\n".join([markers.account_line(1, fx.NOW - timedelta(minutes=5), "work app#7", 41)]
                             + [markers.usage_line(account, {"window": "seven_day", "utilization": 0.3, "resets_at": resets}, 41) for account in (2, 0)])
            gh.state_issue("Accounts", 1, [fx.comment(body, user=github.ACTIONS_BOT, at=fx.ago(minutes=5))])
            made = planner.build_plan(fx.cfg(), gh, fx.NOW, 3, ())
            return next(a["account"] for a in made["actions"] if a["type"] == "work"), sorted(made["accounts"]["usage"]), "gpt_usage" in made["accounts"]
        self.assertEqual(told(begun("work app#7 new a2")), (3, ["2"], True), "off the limited one, and the one read as empty before the one read as used")
        self.assertEqual(told(begun("work app#8 new a3", {"repo": "app", "issue": "8"})), (1, [], True), "another ticket's run on another account: the ChatGPT plan's reading alone")
        for started, workflow in ((None, "work-finish.yml"), (begun("work app#7 new a2"), "work-judge.yml")):
            self.assertEqual(told(started, workflow), (1, [], False), workflow)

    def test_the_scope_the_chain_s_last_run_published_or_held_with_counts_for_its_ticket(self):
        cfg, target = mock.Mock(org="org", control_repo="control"), scopeanchor.Target("app", 7, 12, SHA, "b" * 32, "20261223T190000Z")
        published = effectivescope.publication_marker(target.inputs(), effectivescope.Scope("c" * 64), SHA, 41)
        anchor = scopeanchor.Anchor("publication", 41, hashlib.sha256(published.encode()).hexdigest(), "c" * 64)
        held = effectivescope.hold_marker(target.inputs(), SHA, "d" * 40, "4" * 64, 41)
        for started, workflow, counted in ((begun(), "work-finish.yml", True), (begun("work app#8 new a3", {"repo": "app", "issue": "8"}), "work-finish.yml", False),
                                           (None, "work-finish.yml", False), (begun(), "work-judge.yml", False)):
            self.began(started, workflow)
            for body, ask in ((published, lambda: effectivescope.published(self.gh, cfg, target.inputs(), SHA)), (held, lambda: effectivescope.held(self.gh, cfg, target.inputs())),
                              (published, lambda: scopeanchor.verify(self.gh, cfg, target, anchor, before=AT) is None)):
                with mock.patch.object(ledgerread, "matching", return_value=[fx.comment(body, user=github.ACTIONS_BOT, at=stamp())]), \
                        mock.patch.object(self.gh, "repo", return_value={"default_branch": "main"}):
                    try:
                        found = bool(ask())
                    except effectivescope.ScopeError:
                        found = False
                self.assertIs(found, counted, (started, workflow, body))

    def test_a_ticket_the_run_proposes_is_judged_by_its_line_s_own_ticket(self):
        plan = object.__new__(planner._Planner)
        plan.__dict__.update(gh=self.gh, cfg=mock.Mock(org="org", control_repo="control"), control="control", control_branch="main")
        for issue, counted in ((7, True), (8, False)):
            self.began(begun(), "work-finish.yml")
            plan.__dict__.update(_run_cache={}, _listed=set())
            entry = {"source": "author", "repo": "app", "issue": issue, "pr": 0, "run": 41, "at": AT, "items": [{"title": "Another ticket: app#99", "repo": "site"}]}
            self.assertIs(plan.ghost_request_ok(entry), counted)

    def test_the_run_that_reports_a_review_counts_as_review_yml_by_the_store_s_record_alone(self):
        review = begun(f"review app#12 {SHA}")
        for started, workflow, counted in ((review, "review-report.yml", True), (None, "review-report.yml", False), (begun(), "review-report.yml", False),
                                           (review, "review-judge.yml", False), (review, "work-finish.yml", False)):
            self.began(started, workflow)
            self.assertIs(self.counts(files=("review.yml",)), counted, (started, workflow))
            self.assertIs(self.counts(files=("work.yml", "review.yml"), match=lambda p: p["kind"] == "review" and p["sha"] == SHA), counted)
            self.assertFalse(self.counts(files=("work.yml",)) or self.counts(files=("tick.yml",)))
        self.assertFalse(starts.run_checks_out({"path": ".github/workflows/review-report.yml", "head_branch": "main", "event": "workflow_dispatch",
                                                "display_title": f"review app#12 {SHA}", "created_at": stamp(-5), "updated_at": stamp(5)}, ("review.yml",), "main", at=AT), "not on GitHub")

    def test_a_review_s_verdict_is_for_the_ticket_its_run_was_started_for(self):
        plan = object.__new__(planner._Planner)
        plan.__dict__.update(gh=self.gh, cfg=mock.Mock(org="org", control_repo="control"), control_branch="main", _run_cache={}, _listed=set())

        plan.verdict_scope = lambda _repo, _issue: ({}, None)

        def verdict(issue, subject=""):
            return mock.Mock(repo="app", issue=issue, subject=subject, sha=SHA, scope_digest="", posted=0, run=41, at=AT)
        plan.review_lines = [verdict(7), verdict(8), verdict(0, "plane:ticket 7"), verdict(0, "plane:ticket 8")]
        for about, counted in (({"repo": "app", "issue": "7"}, (1, 0, 0, 0)), ({"repo": "app", "issue": 0, "subject": "plane:ticket 7"}, (0, 0, 1, 0)),
                               ({"repo": "app"}, (0, 0, 0, 0))):
            self.began(begun(f"review app#12 {SHA}", about), "review-report.yml")
            plan._run_cache = {}
            found = (len(plan.verdicts("app", 7)), len(plan.verdicts("app", 8)), len(plan.item_verdicts("app", "plane:ticket 7")), len(plan.item_verdicts("app", "plane:ticket 8")))
            self.assertEqual(found, counted, about)

    def test_a_builder_s_verdict_and_a_reviewer_s_ticket_are_for_that_ticket_too(self):
        plan = object.__new__(planner._Planner)
        plan.__dict__.update(gh=self.gh, control="control", cfg=mock.Mock(org="org", control_repo="control"), control_branch="main", _run_cache={}, _listed=set(), org="org")

        def asked(issue):
            return {"repo": "app", "issue": issue, "pr": 12, "source": "gate", "run": 41, "at": AT}
        plan.review_lines = [mock.Mock(repo="app", issue=0, subject=subject, sha=SHA, posted=0, run=41, at=AT, verdict="approve", error="") for subject in ("", "plane:ticket 7")]
        for about, tickets, builder in (({"repo": "app", "issue": "7"}, (True, False, False), False), ({"repo": "app", "issue": 0, "subject": "plane:ticket 7"}, (False, False, True), False),
                                        ({"repo": "app"}, (False, False, True), True)):
            self.began(begun(f"review app#12 {SHA}", about), "review-report.yml")
            plan._run_cache = {}
            self.assertEqual(tuple(plan.ghost_request_ok(asked(issue)) for issue in (7, 8, 0)), tickets, about)
            self.assertEqual([entry.subject for entry in builderprs.verdicts_of(plan, "app", SHA)], [""] if builder else [], about)

    def test_what_a_line_of_the_reviews_ledger_is_about(self):
        line = mock.Mock(repo="app", issue=7, subject="", sha=SHA)
        plane = mock.Mock(repo="app", issue=0, subject="plane:ticket 7", sha=SHA)
        review = {"kind": "review", "repo": "app", "pr": 12, "sha": SHA}
        for started, counted in ((review, (True, True)), (dict(review, ticket=7), (True, False)), (dict(review, ticket="plane:ticket 7"), (False, True)), (dict(review, ticket=""), (False, False)),
                                 (dict(review, sha="b" * 40), (False, False)), (dict(review, repo="web"), (False, False)), ({"kind": "work", "repo": "app", "issue": 7}, (True, False)),
                                 ({"kind": "work", "repo": "app", "issue": 0, "subject": "plane:ticket 7"}, (False, True)), ({"kind": "schedule", "id": "x"}, (False, False))):
            self.assertEqual((starts.verdict_of(started, line), starts.verdict_of(started, plane)), counted, started)


class Nothing(Case):
    def test_what_is_not_the_forge_s_is_not_learned(self):
        self.assertEqual(self.learn(line(place=None), line(place="github"), line(place="lab"), line(key="gh-41"), line(run=0), line(run=True), line(run="41"), line(run=10 ** 9),
                                    line(at="yesterday"), line(workflow=None), {"key": "st-1"}, "x"), 0)
        self.assertEqual(ledgerread.learn_forge_runs("control", None), 0)
        self.assertEqual(ledgerread.learn_forge_runs("control", {"acts": "x", "waits": {"lines": None}}), 0)

    def test_another_workflow_another_time_and_what_a_run_was_for(self):
        self.learn(line())
        self.assertFalse(self.counts(files=("work.yml",)))
        self.assertFalse(self.counts(minutes=1) or self.counts(minutes=-1), "a comment that names it at another time")
        info = self.gh.workflow_run("org", "control", 41)
        self.assertFalse(starts.run_checks_out(info, ("tick.yml",), "main"), "nor when its reader does not say when")
        self.assertFalse(self.counts(match=lambda _parsed: True), "nobody says what this run was started for")
        self.assertEqual(self.asked, [])

    def test_one_number_is_one_workflow_s(self):
        self.learn(line(), line(minutes=60, workflow="work.yml"))
        self.assertFalse(self.counts(minutes=60) or self.counts(minutes=60, files=("work.yml",)))

    def test_another_repository_s_run_of_that_number(self):
        self.learn(line())
        self.assertIsNone(self.gh.workflow_run("org", "app", 41))
        self.assertEqual(len(self.asked), 1)

    def test_an_answer_of_github_s_in_that_shape(self):
        self.learn(line())
        self.assertFalse(starts.run_checks_out(dict(self.gh.workflow_run("org", "control", 41)), ("tick.yml",), "main", at=AT))


class Handed(Case):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "5"}))

    def file(self, **more) -> str:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = os.path.join(folder.name, "ledgers.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"schema": 2, "run": 5, "job": "ledgers", "control": "Control", "ledgers": {"acts": {"lines": [line()]}}, **more}, handle)
        return path

    def test_whoever_loads_the_ledgers_file_knows_them(self):
        self.assertIn("acts", ledgerread.load_file(self.file(), run=5, job="ledgers"))
        self.assertTrue(self.counts())

    def test_plan_counts_the_start_a_forge_tick_wrote_and_no_comment_that_names_it(self):
        """The whole way: the file, the merge of the store's lines with GitHub's comments, the parser, Plan's own check."""
        spans = [{"source": "github", "from": None, "to": stamp(-60)}, {"source": "dual", "from": stamp(-60), "to": None}]
        body = markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "", run=41) + "\nnote"
        made = line(at=stamp()[:-1] + ".734512Z", key="st-" + "a" * 32, comment_id=10 ** 15 + 7, seq=7, author=github.ACTIONS_BOT, mirror_issue=None, direct=True, body=body)
        part = {"schema": 1, "ledger": "runs", "months": ["2026-12", "2026-11"], "fetched_at": stamp(5), "lines": [made], "sources": spans,
                "complete": {"at": stamp(5), "watermark": 0, "months": ["2026-12", "2026-11"]}}
        forged = {"id": 9001, "user": {"login": github.ACTIONS_BOT}, "created_at": stamp(2), "updated_at": stamp(2), "issue_url": "https://api.github.com/repos/acme/control/issues/3",
                  "body": markers.run_marker("start", "app", 7, fx.EPOCH, "new", 2, "", run=41) + "\nnote"}
        for place, counted in (("forge", [1]), ("github", [])):
            github.FORGE_RUNS.clear()
            part["lines"] = [dict(made, writer={"workflow": "tick.yml", "run": 41, "place": place})]
            parts = ledgerread.load_file(self.file(ledgers={"runs": part}))
            found, info = ledgerread.read(parts["runs"], [{"number": 3, "title": "Runs 2026-12"}], lambda _number, _since: [forged], AT + timedelta(minutes=6), 10)
            self.assertEqual((info["source"], len(found)), ("store", 2), info)
            plan = planner._Planner(fx.cfg(), fx.FakeGitHub(), AT + timedelta(minutes=6), 2, ())
            plan.gh, plan.run_lines, self.asked[:] = self.gh, markers.run_entries(found, github.ACTIONS_BOT), []
            with mock.patch.object(markers, "WorkItem", side_effect=list):
                self.assertEqual([entry["account"] for entry in plan.item("app", 7, fx.EPOCH)], counted, place)
            self.assertEqual(bool(self.asked), place == "github")

    def test_not_from_another_run_s_file_nor_one_that_names_no_repository(self):
        self.assertIsNone(ledgerread.load_file(self.file(run=6), run=5, job="ledgers"))
        self.assertIn("acts", ledgerread.load_file(self.file(run=6)), "Plan asks for no run: it reads the lines, and learns of no forge run")
        self.assertIn("acts", ledgerread.load_file(self.file(control=None)))
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": ""}):
            self.assertIn("acts", ledgerread.load_file(self.file(run=0)), "a process that knows no run of its own")
        self.assertEqual(github.FORGE_RUNS, {})

    def test_the_fetch_asks_the_store_for_github_s_runs_only(self):
        with mock.patch.object(ledgers_fetch, "_read", return_value={"runs": []}) as read:
            ledgers_fetch.fetch_runs("http://broker.test", "control", {"acts": {"lines": [line(), line(run=27000000001, minutes=1, place=None)]}}, AT, with_jobs=False)
        self.assertEqual([call.args[2]["ids"] for call in read.call_args_list], [[27000000001]])


class SessionTick(Case):
    def test_a_forge_run_costs_no_ask_and_is_no_run_of_github_s_to_copy(self):
        reader = session_tick.Reader.__new__(session_tick.Reader)
        reader.gh, reader.org, reader.control, reader.branch = self.gh, "org", "Control", "main"
        reader._runs, reader.trusted, reader.asked_records, reader.runs_asked, reader.backfill = {}, set(), {}, session_tick.RUN_ASKS_MOST, False
        self.learn(line())
        self.assertTrue(reader.ok(41, ("tick.yml",), AT))
        self.assertFalse(reader.ok(41, ("work.yml",), AT) or reader.ok(41, ("tick.yml",), AT + timedelta(minutes=1)))
        self.assertEqual((reader.runs_asked, reader.asked_records, self.asked), (session_tick.RUN_ASKS_MOST, {}, []))


if __name__ == "__main__":
    unittest.main()
