"""A run may write an engine file its ticket doesn't name, unless a person merges it; the two
approvals decide what lands (agentlib/controlpaths.py `ticket_opens`,
agentlib/task.py `engine`, agentlib/enginechange.py; docs/security.md, "What
ghosts never change")."""

import dataclasses
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, BOT, CONTROL, NOW, OWNER, FakeGitHub

import work
from agentlib import approvals, enginechange, markers, onereview, planner, preflight, task
from agentlib.github import GitHubError

GATED, CLOSED, PERSONS = "scripts/work.py", "scripts/agentlib/markers.py", "scripts/agentlib/controlpaths.py"
RUNNER = "tests/run_suite.py"
PARTLY = ("broker/broker.py", "scripts/agentlib/task.py")      # two approvals merge them; each holds a part of who may approve
TREE = [GATED, CLOSED, PERSONS, RUNNER, *PARTLY, "scripts/agentlib/groom.py", "broker/tests/test_acts.py", ".github/workflows/ci.yml"]
NOT = "agent-may-not-edit: "


def said(body, author=OWNER, editors=()):
    return {"id": 5, "author": author, "editors": list(editors), "body": body, "created_at": fx.ago(minutes=5)}


class WhoseTicket(unittest.TestCase):
    """agentlib/task.py `engine`."""
    def engine(self, user=OWNER, body="", comments=(), repo=CONTROL, vouched="", edits=()):
        gh = FakeGitHub()
        gh.items[repo] = [dict(fx.issue(7, user=user), body=body, comments=len(comments))]
        gh.opt_comments[(repo, 7)] = list(comments)
        gh.edits[(repo, 7)] = [{"editor": e} for e in edits]
        found = task.engine(gh, fx.cfg(), repo, gh.items[repo][0], vouched)
        self.reads = gh.trust_calls
        return found

    def test_a_members_ticket_and_the_systems_own_not_an_outsiders_nor_another_repositorys(self):
        self.assertEqual((self.engine(), self.reads), ((), 0), "nothing said: nothing read")
        self.assertEqual(self.engine(user=BOT), (), "one the system filed, from an alert's or a mail's words too: the two approvals protect")
        for other in (dict(user="stranger"), dict(user="stranger", vouched="plane:11111111-1111-4111-8111-111111111111"), dict(repo="app")):
            self.assertIsNone(self.engine(**other), other)

    def test_what_a_person_closes_stays_closed(self):
        line = NOT + GATED
        self.assertEqual(self.engine(body=line), (GATED,))
        self.assertEqual(self.engine(comments=[said(line)]), (GATED,))
        self.assertEqual(self.engine(comments=[said(line, author="stranger")]), (), "an outsider's line closes nothing")
        self.assertEqual(self.engine(user=BOT, body=line), (), "nor does text nobody vouches for")
        self.assertEqual(self.engine(user=BOT, body=line, vouched="plane:11111111-1111-4111-8111-111111111111"), (GATED,), "a tracker's item its members wrote")

    def test_what_cannot_be_read_is_no_guess(self):
        gh = FakeGitHub()
        gh.items[CONTROL] = [dict(fx.issue(7), comments=3)]
        with mock.patch.object(gh, "issue_trust", side_effect=GitHubError(502, "GET", "/x", "down")), self.assertRaises(GitHubError):
            task.engine(gh, fx.cfg(), CONTROL, gh.items[CONTROL][0])


class BeforeTheStart(unittest.TestCase):
    def setUp(self):
        self.gh, self.reviews = FakeGitHub(), []
        self.gh.add_repo(CONTROL)
        self.gh.trees = {CONTROL: TREE}

    def plan(self, body, starts=0, user=OWNER, comments=(), refused="", out=False):
        self.gh = FakeGitHub()
        self.gh.add_repo(CONTROL)
        self.gh.trees = {CONTROL: TREE}
        self.gh.add_issue(CONTROL, 7, user=user)
        self.gh.items[CONTROL][-1].update(body=body, title="Say why a run stopped", comments=len(comments))
        self.gh.opt_comments[(CONTROL, 7)] = list(comments)
        self.gh.run_ledger(*[fx.started(CONTROL, 7, mode="new", at=fx.ago(minutes=50)) for _ in range(starts)])
        lines = []
        if refused:
            lines.append(fx.ledger(CONTROL, 7, fx.SHA, "request_changes", "high", error="checks", reasons=(refused,), at=fx.ago(minutes=20)))
        self.gh.state_issue("Reviews", 2, lines)
        with mock.patch.object(planner._Planner, "second_out", lambda p: NOW + timedelta(days=7) if out else None):
            p = planner.build_plan(fx.gated_cfg(), self.gh, NOW, 2)
        return [a["type"] for a in p["actions"] if a["type"] == "work"], [(w["kind"], w["why"]) for w in p["waiting"] if w.get("number") == 7]

    def test_a_ticket_that_names_an_engine_file_starts_and_one_that_names_a_persons_waits(self):
        for path in (GATED, CLOSED):
            self.assertEqual(self.plan(f"Say it in {path}."), (["work"], []), path)
            self.assertEqual(self.plan(f"Say it in {path}.", user=BOT), (["work"], []), "one the system filed, as for a gated file")
        # (The runner's file is a test too: a member's own words that name a test open it, the system's never do.)
        for path, user in ((PERSONS, OWNER), (PERSONS, BOT), (RUNNER, BOT), *((path, user) for path in PARTLY for user in (OWNER, BOT))):
            started, waits = self.plan(f"Say it in {path}.", user=user)
            self.assertEqual((started, waits[0][0]), ([], preflight.WAIT_KIND), path)

    def test_a_persons_line_closes_it_before_the_start(self):
        for kw in (dict(body=f"Say it in {GATED}.\n\n{NOT}{GATED}"), dict(body=f"Say it in {GATED}.", comments=[said(NOT + GATED)])):
            started, waits = self.plan(**kw)
            self.assertEqual((started, waits[0][0]), ([], preflight.WAIT_KIND))
            self.assertIn("a person closed it", waits[0][1])

    def test_a_ticket_an_earlier_run_was_refused_for_comes_loose(self):
        why = f"it changes {GATED} (`{GATED}`), code that decides what a ghost may do, which a run may change only when its ticket names it in an `agent-may-edit:` line"
        self.assertEqual(self.plan("Say why.", starts=1, refused=why)[0], ["work"])
        self.assertEqual(self.plan("Say why.", starts=1, refused=why.replace(GATED, CLOSED))[0], ["work"])
        self.assertEqual(self.plan("Say why.", starts=1, refused=why.replace(GATED, PERSONS))[0], [])

    def test_while_no_second_company_can_answer_it_waits_before_the_start_as_it_did(self):
        started, ((kind, why),) = self.plan(f"Say it in {GATED}.", out=True)
        self.assertEqual((started, kind), ([], "queued"))
        self.assertIn("it starts by itself", why)
        self.assertEqual(self.plan(f"Say it in {GATED}.\n\nagent-may-edit: {GATED}\n", out=True)[0], ["work"], "one whose ticket opens it starts as before")
        self.assertEqual(self.plan("Say it in scripts/agentlib/groom.py.", out=True)[0], ["work"])

    def test_on_the_labs_forge_every_ticket_that_needs_two_companies_waits_for_the_second(self):
        def waits(body, there=True, out=True, comments=(), unread=False):
            p = planner._Planner(fx.gated_cfg(), FakeGitHub(), NOW, 2, [])
            p.gh.lives_on_forge = lambda repo: there and repo == CONTROL
            p.gh.issue_trust = mock.Mock(side_effect=planner.GitHubError(502, "GET", "comments", "away"), return_value={"comments": list(comments)})
            if not unread:
                p.gh.issue_trust.side_effect = None
            p.second_out = lambda: NOW + timedelta(days=4) if out else None
            held = p.engine_at_home_waits(CONTROL, 7, dict(fx.issue(7), body=body), NOW - timedelta(hours=1))
            said = [(w["kind"], w["why"]) for w in p.waiting]
            self.assertEqual(held, bool(said))
            return said
        opened = f"Say it in {GATED}.\n\nagent-may-edit: {GATED}\n"
        ((kind, why),) = waits(opened)
        self.assertEqual(kind, "queued")
        self.assertIn(GATED, why)
        self.assertIn("it starts by itself then, or as soon as one answers", why)
        self.assertTrue(waits(opened, unread=True), "comments that can't be read start nothing")
        self.assertEqual(waits(opened, there=False), [], "at GitHub it starts as before")
        self.assertEqual(waits(opened, out=False), [], "a second company can answer")
        self.assertEqual(waits("Say it in docs/lead.md."), [], "one company lands it")
        self.assertEqual(waits(opened, comments=[said("agent-preflight: start")]), [], "a person judged that it starts")
        self.assertTrue(waits(opened, comments=[said("agent-preflight: start", author="stranger")]), "not a person of ours")

    def test_a_moved_ticket_with_a_finished_change_waits_whatever_its_text_names(self):
        """2026-12-28: 109 such tickets would have been written anew on the forge. The hold outlasts the day the second company answers again,
        and ends with the ticket's pull request there."""
        moved = 100123

        def tick(number=moved, known=True, out=True, there=True, pulls=()):
            gh = FakeGitHub()
            gh.add_repo(CONTROL)
            gh.trees = {CONTROL: TREE}
            gh.add_issue(CONTROL, number, user=BOT)
            gh.items[CONTROL][-1].update(body="Say it in scripts/agentlib/groom.py.", title="Say why a run stopped", comments=0)
            gh.state_issue("Reviews", 2, [])
            gh.lives_on_forge = lambda repo: there and repo == CONTROL
            gh.seen_at = lambda *a: True
            gh.branch_pulls[(CONTROL, markers.branch_for(number))] = list(pulls)        # what the batched reads answer from too
            with mock.patch.object(planner._Planner, "second_out", lambda p: NOW + timedelta(days=4) if out else None), \
                    mock.patch.object(onereview, "finished", lambda: {moved: GATED} if known else {}):
                p = planner.build_plan(fx.gated_cfg(), gh, NOW, 2)
            about = [a["type"] for a in p["actions"] if number in (a.get("number"), a.get("issue"))]
            return about, [(w["kind"], GATED in w["why"]) for w in p["waiting"] if w.get("number") == number]

        self.assertEqual(tick(), ([], [("queued", True)]), "no start, no comment, no label, nothing for VECTOR")
        self.assertEqual(tick(out=False), ([], [("queued", True)]), "nor once a second company can answer")
        pull = lambda who, state: {"number": 100400, "state": state, "user": {"login": who}, "closed_at": fx.ago(hours=200) if state == "closed" else None}  # noqa: E731
        self.assertEqual(tick(out=False, pulls=[pull(BOT, "open")])[1][0][0], "has-pr")
        self.assertEqual(tick(out=False, pulls=[pull(BOT, "closed")]), (["work"], []), "its pull request was here: the next attempt goes on from its commits")
        self.assertEqual(tick(out=False, pulls=[pull("stranger", "closed")]), ([], [("queued", True)]), "a pull request of somebody else's is none of the engine's")
        self.assertEqual(tick(known=False), (["work"], []), "without the file it would be written anew")
        self.assertEqual(tick(moved + 1), (["work"], []))
        self.assertEqual(tick(there=False), (["work"], []), "only once the repository is on the forge")


class OneFamily(unittest.TestCase):
    """planner `one_family` goes by what a run's commits hold."""
    def family(self, comments=(), reviews=(), body="", families=("claude",)):
        c = dataclasses.replace(fx.gated_cfg(), work_gpt_model="gpt-6.2-sol", accounts_source="broker", review_gated_merge=approvals.TWO)
        p = planner._Planner(c, FakeGitHub(), NOW, 2, [])
        p.open_issues = {CONTROL: {7: dict(fx.issue(7), body=body, created_at=fx.ago(hours=5))}}
        p.run_lines = [{"repo": CONTROL, "issue": 7, "kind": "start", "mode": "new", "family": f, "epoch": fx.EPOCH, "at": NOW} for f in families]
        p.grant_lines, p.review_comments, p.review_lines = [], list(comments), list(reviews)
        p.comment_opens_gated = lambda *a: False
        return p.one_family(CONTROL, 7)

    def line(self, issue=7, user=ACTIONS_BOT):
        return fx.comment(enginechange.comment(CONTROL, issue, 11), user=user)

    def test_from_the_first_commit_that_holds_one(self):
        self.assertEqual(self.family(), "")
        self.assertEqual((self.family([self.line()]), self.family([self.line()], families=("gpt",))), ("claude", "gpt"))
        self.assertEqual(self.family([self.line(8)]), "", "another ticket's")
        self.assertEqual(self.family([self.line(user="stranger")]), "", "a line nobody of ours wrote")
        self.assertEqual(self.family(body=f"Say it in {GATED}."), "claude", "its text names one: its change will hold it")

    def test_a_change_under_way_when_this_landed_counts_by_what_the_checks_refused(self):
        def refusal(path, issue=7):
            return markers.ReviewEntry(CONTROL, issue, markers.NO_SHA, "request_changes", "high", "checks", [f"it changes {path} (`{path}`), code that decides what a ghost "
                                       "may do, which a run may change only when its ticket names it"], NOW, run=11, engine="checks")
        self.assertEqual(self.family(reviews=[refusal(GATED)]), "claude")
        self.assertEqual(self.family(reviews=[refusal(GATED, 8)]), "")

    def test_what_a_check_read_says_whether_it_holds_one(self):
        for check, holds in ((dict(head="a" * 40, paths=[GATED], reason=""), True), (dict(head="a" * 40, paths=["docs/a.md"], reason=""), False),
                             (dict(head="a" * 40, paths=[], reason="the change could not be listed"), True), (dict(head="", paths=[], reason="no bundle"), False),
                             (dict(head="a" * 40, paths=[], reason="no new commits"), False)):
            self.assertEqual(enginechange.changed(check), holds, check)
        with self.assertRaises(ValueError):
            enginechange.comment("bad name", 7, 1)

    def test_the_verify_job_writes_it_and_on_the_labs_forge_the_step_that_may(self):
        inputs, wrote, told = {"repo": CONTROL, "issue": 7}, [], []
        with mock.patch.object(work.ledgerwrite, "append", lambda control, cfg, title, line, *a: wrote.append((title, line))), \
                mock.patch.object(work.runtime, "set_output", lambda *a: told.append(a)), mock.patch.object(work.runtime, "run_id", lambda: 11):
            work.engine_change_made(None, fx.cfg(), inputs)
            with mock.patch.dict(os.environ, {"REFUSAL_LATER": "true"}):
                work.engine_change_made(None, fx.cfg(), inputs)
        self.assertEqual((wrote, told), ([(planner.REVIEWS_TITLE, enginechange.comment(CONTROL, 7, 11))], [("engine_change", "yes")]))


class WhatTheRunIsTold(unittest.TestCase):
    def test_the_brief_names_kinds_not_files(self):
        said = work.engine_words(fx.cfg(), {"repo": CONTROL}, ())
        self.assertIn("any other engine file the task needs", said)
        for shut in ("a person merges", "`broker/broker.py`", "`scripts/agentlib/task.py`", "`tests/run_suite.py`", "every workflow", "existing tests"):
            self.assertIn(shut, said)
        self.assertLess(len(said), 500)
        self.assertIn(f"`{GATED}`", work.engine_words(fx.cfg(), {"repo": CONTROL}, (GATED,)))
        self.assertEqual((work.engine_words(fx.cfg(), {"repo": CONTROL}, None), work.engine_words(fx.cfg(), {"repo": "app"}, None)), ("", ""))


if __name__ == "__main__":
    unittest.main()
