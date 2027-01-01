"""Grants the tick makes (agentlib/grants.py; docs/security.md, "Grants the
tick makes"): the planner opens a read-only file for a ticket's next attempt
only when a check refused it, a member's text names it, and code may grant
it; act.py writes the ledger line and the note; the work run trusts only the
tick's lines and drops what a person takes back."""

import json
import os
import unittest
from unittest import mock

import fake_github as fx
from fake_github import BOT, CONTROL, EPOCH, NOW, OWNER, SHA, FakeGitHub

import act
import work
from agentlib import grants, ledgerread, planner
from agentlib.github import ACTIONS_BOT, GitHubError

REFUSED = ("The system's checks refused the commits: it changes test configuration, a snapshot, or the test scripts, sections or targets of a build file: "
           "{path}. That is read-only unless the issue has a line `agent-may-edit: <that path>`.")


def plan(gh):
    return planner.build_plan(fx.cfg(), gh, NOW, 2, ())


def actions(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


def grant_comment(path, epoch=EPOCH, issue=7, repo="app", user=ACTIONS_BOT, run=fx.TICK_RUN, id=1):
    return fx.comment(grants.line(repo, issue, epoch, path, run, "a check refused it"), user=user, at=fx.ago(minutes=20), id=id)


class Grantable(unittest.TestCase):
    def test_only_a_person_opens_what_instructs_agents_and_code_never_loosens_a_test(self):
        for path in ("AGENTS.md", "CLAUDE.md", "tests/test_parser.py", ".github/workflows/ci.yml", "tests/*.snap", "../x", "a/"):
            self.assertTrue(grants.grantable(path, "app", CONTROL), path)
        for path in ("jest.config.js", "pytest.ini", "tests/__snapshots__/parser.snap", "src/parser.py", "docs/guide.md"):
            self.assertEqual(grants.grantable(path, "app", CONTROL), "", path)

    def test_never_a_file_on_the_control_repositorys_closed_list(self):
        self.assertIn("closed list", grants.grantable("scripts/account_token.py", CONTROL, CONTROL))
        self.assertIn("gated", grants.grantable("business.yml", CONTROL, CONTROL), "the stricter path since 2026-12-02: never by code")
        self.assertEqual(grants.grantable("business.yml", "app", CONTROL), "")

    def test_the_refused_path_and_the_text_that_names_it(self):
        self.assertEqual(grants.refused_path([REFUSED.format(path="jest.config.js")]), "jest.config.js")
        self.assertEqual(grants.refused_path(["The reviewer asked for tests."]), "")
        self.assertTrue(grants.names("Extend `jest.config.js` to cover the parser.", "jest.config.js"))
        self.assertFalse(grants.names("Extend old-jest.config.js.bak", "jest.config.js"))
        self.assertFalse(grants.names("Extend src/jest.config.js", "jest.config.js"))

    def test_a_line_is_one_exact_shape(self):
        with self.assertRaises(ValueError):
            grants.line("app", 7, EPOCH, "a b.js", 1, "")
        (found,) = grants.lines([grant_comment("jest.config.js")], ACTIONS_BOT)
        self.assertEqual((found["repo"], found["issue"], found["epoch"], found["path"], found["run"]), ("app", 7, EPOCH, "jest.config.js", fx.TICK_RUN))
        edited = dict(grant_comment("jest.config.js"), updated_at=fx.ago(minutes=1))
        self.assertEqual(grants.lines([edited, grant_comment("jest.config.js", user="mallory")], ACTIONS_BOT), [])


def with_repos():
    gh = FakeGitHub()
    gh.add_repo("app")
    gh.add_repo(CONTROL)
    return gh


class Planner(unittest.TestCase):
    def setUp(self):
        self.gh = with_repos()

    def refused(self, path="jest.config.js", body="Make the parser accept empty input. Extend jest.config.js to collect its coverage.", user=OWNER):
        self.gh.add_issue("app", 7, user=user)
        self.gh.items["app"][0]["body"] = body
        self.gh.run_ledger(fx.started("app", 7))
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, SHA, "request_changes", "high", error="checks", reasons=(REFUSED.format(path=path),),
                                                     at=fx.ago(minutes=10))])

    def test_a_refused_file_the_members_text_names_is_opened_for_the_next_attempt(self):
        self.refused()
        p = plan(self.gh)
        (grant,) = actions(p, "grant")
        self.assertEqual((grant["repo"], grant["issue"], grant["epoch"], grant["path"]), ("app", 7, EPOCH, "jest.config.js"))
        (start,) = actions(p, "work")
        self.assertIn("the tick opens jest.config.js, which the ticket names (a grant)", start["why"])

    def test_nothing_is_granted_that_code_may_not_grant(self):
        for path in ("AGENTS.md", ".github/workflows/ci.yml"):
            with self.subTest(path=path):
                self.gh = with_repos()
                self.refused(path=path, body=f"Change {path}.")
                self.assertEqual(actions(plan(self.gh), "grant"), [])

    def test_a_ghosts_own_text_never_opens_a_file_for_itself(self):
        self.refused(user=BOT)
        self.assertEqual(actions(plan(self.gh), "grant"), [])

    def test_text_a_non_member_edited_opens_nothing(self):
        self.refused()
        self.gh.edits[("app", 7)] = [{"editor": "mallory"}]
        self.assertEqual(actions(plan(self.gh), "grant"), [])

    def test_a_ticket_that_does_not_name_the_file_gets_no_grant(self):
        self.refused(body="Make the parser accept empty input.")
        self.assertEqual(actions(plan(self.gh), "grant"), [])

    def test_one_grant_per_path_and_labelling(self):
        self.refused()
        self.gh.state_issue("Grants", 9, [grant_comment("jest.config.js")])
        p = plan(self.gh)
        self.assertEqual(actions(p, "grant"), [], "a second refusal of the same file goes on as before, to a person")
        self.assertEqual(len(actions(p, "work")), 1)

    def test_a_grant_for_an_earlier_labelling_does_not_count(self):
        self.refused()
        self.gh.state_issue("Grants", 9, [grant_comment("jest.config.js", epoch="20261101T000000Z")])
        self.assertEqual(len(actions(plan(self.gh), "grant")), 1)


class Acting(unittest.TestCase):
    def test_the_ledger_line_then_the_note_with_how_to_take_it_back(self):
        write, control = FakeGitHub(), FakeGitHub()
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            act.Actor(fx.cfg(), write, control, "main").run({"actions": [
                {"type": "grant", "repo": "app", "issue": 7, "epoch": EPOCH, "path": "jest.config.js", "reason": "a check refused it", "why": "x"}]})
        ((_, _, _, line),) = control.did("comment")
        (found,) = grants.lines([{"body": line, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=1)}], ACTIONS_BOT)
        self.assertEqual((found["path"], found["epoch"], found["run"]), ("jest.config.js", EPOCH, fx.TICK_RUN))
        ((_, repo, number, note),) = write.did("comment")
        self.assertEqual((repo, number), ("app", 7))
        self.assertIn("agent-may-not-edit: jest.config.js", note)
        self.assertEqual(grants.undone([note]), set(), "the bot's own note never reads as a line")

    def test_the_grant_goes_before_the_start(self):
        self.assertLess(act.ORDER["grant"], act.ORDER["work"])


class WorkRun(unittest.TestCase):
    INPUTS = {"repo": "app", "issue": "7", "epoch": EPOCH}

    def issue(self):
        return {"number": 7, "title": "Do the thing", "body": "Extend jest.config.js.", "user": {"login": OWNER}, "comments": 1}

    def test_only_the_ticks_lines_for_this_labelling_count(self):
        control = with_repos()
        control.state_issue("Grants", 9, [
            grant_comment("jest.config.js", id=1),
            grant_comment("pytest.ini", user="mallory", id=2),
            grant_comment("setup.cfg", epoch="20261101T000000Z", id=3),
            grant_comment("AGENTS.md", id=4),
            grant_comment("tox.ini", run=fx.work_run("app", 7), id=5),
        ])
        found = grants.trusted(control, fx.cfg(), "app", 7, EPOCH, NOW)
        self.assertEqual([g["path"] for g in found], ["jest.config.js"])

    def test_a_line_edited_in_the_second_it_was_written_opens_nothing(self):
        """`updated_at` is in whole seconds and says nothing of it (control#5011): GitHub's `lastEditedAt` does."""
        def read(*comments, edited=()):
            control = with_repos()
            control.state_issue("Grants", 9, list(comments))
            control.edited_nodes = edited
            return [g["path"] for g in grants.trusted(control, fx.cfg(), "app", 7, EPOCH, NOW)]
        both = (grant_comment("jest.config.js", id=1), grant_comment("pytest.ini", id=2))
        self.assertEqual(read(*both), ["jest.config.js", "pytest.ini"])
        self.assertEqual(read(*both, edited=("IC_1",)), ["pytest.ini"])
        self.assertEqual(read(dict(both[0], node_id=None)), [], "one GitHub gives no id for cannot be asked about")
        control = with_repos()
        control.state_issue("Grants", 9, [both[0]])
        control.fail["edited_comments"] = GitHubError(502, "POST", "graphql", "no")
        with self.assertRaises(GitHubError):
            grants.trusted(control, fx.cfg(), "app", 7, EPOCH, NOW)

    def test_the_stores_copy_of_a_line_counts_as_github_has_it_now(self):
        """A copy has no `updated_at` and no `node_id`: GitHub's own comment is read for it."""
        on_github = dict(grant_comment("jest.config.js", id=5), node_id="IC_5")
        copy = {k: v for k, v in on_github.items() if k != "node_id"}
        other = dict(grant_comment("pytest.ini", id=5), node_id="IC_5")
        for now, edited, counts in ((on_github, (), True), (on_github, ("IC_5",), False), (dict(on_github, updated_at=fx.ago(minutes=1)), (), False),
                                    (other, (), False), (dict(copy), (), False), (None, (), False)):
            gh = FakeGitHub()
            gh.edited_nodes = edited
            with self.subTest(now=now, edited=edited), mock.patch.object(ledgerread, "one_comment", return_value=now):
                found = grants.never_edited(gh, fx.cfg(), grants.lines([copy], ACTIONS_BOT))
                self.assertEqual([g["path"] for g in found], ["jest.config.js"] if counts else [])
        # One the engine wrote to the store itself: no comment, so nothing to ask, and nobody can edit it.
        own = dict(copy, id=ledgerread.DIRECT_ID_BASE + 3)
        with mock.patch.object(ledgerread, "one_comment", side_effect=AssertionError("no call")):
            self.assertEqual(len(grants.never_edited(FakeGitHub(), fx.cfg(), grants.lines([own], ACTIONS_BOT))), 1)

    def test_the_task_opens_the_granted_path_unless_a_person_took_it_back(self):
        gh = FakeGitHub()
        gh.items["app"] = [self.issue()]
        with mock.patch.dict(os.environ, {"GRANTED": json.dumps(["jest.config.js"])}):
            self.assertIn("jest.config.js", work.the_task(fx.cfg(), gh, self.INPUTS, self.issue(), vouched="").opened)
            gh.opt_comments[("app", 7)] = [fx.opt_comment("agent-may-not-edit: jest.config.js", author="mallory")]
            self.assertIn("jest.config.js", work.the_task(fx.cfg(), gh, self.INPUTS, self.issue(), vouched="").opened, "only a maintainer takes it back")
            gh.opt_comments[("app", 7)] = [fx.opt_comment("agent-may-not-edit: `jest.config.js`")]
            self.assertNotIn("jest.config.js", work.the_task(fx.cfg(), gh, self.INPUTS, self.issue(), vouched="").opened)

    def test_a_granted_output_that_does_not_hold_opens_nothing(self):
        for given in ("", "not json", json.dumps(["AGENTS.md"]), json.dumps([".github/workflows/x.yml"]), json.dumps({"a": 1})):
            with self.subTest(given=given), mock.patch.dict(os.environ, {"GRANTED": given}):
                self.assertEqual(work.granted_for(fx.cfg(), self.INPUTS), [])


if __name__ == "__main__":
    unittest.main()
