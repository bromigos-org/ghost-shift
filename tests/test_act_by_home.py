"""Act on a repository that lives on the lab's forge (agentlib/homes.py): its
tickets, pull requests and landings go there through the broker and its copy
on GitHub is never asked nor written, while the engine's runs and records stay
where the engine runs. The same handlers, with GitHub's as they were."""
import contextlib
import dataclasses
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx  # noqa: I001  (it puts scripts/ on the path)
import act
import status
from fake_github import BOT, SHA, FakeGitHub
from test_homes import NeverAsked, as_forge, registry

from agentlib import actrequests, homes, mergequeue, planner, schedroute, stall, trackeritems
from agentlib.github import GitHubError, NoGitHub



BUILDERS = """builders:
  logins: [bromigodev]
  label: needs-review
"""


class Pulls:
    """agentlib/forgepulls.py's names, noted in the forge's own log."""

    def __init__(self, forge):
        self.forge, self.said = forge, {"land": "asked", "again": "started"}

    def _do(self, what, *args):
        said = self.said.get(what)
        self.forge.log.append((what, *args))
        if isinstance(said, Exception):
            raise said
        return said

    def land(self, _owner, repo, number, head, approval):
        return self._do("land", repo, number, head, approval)

    def again(self, _owner, repo, number, head, comment):
        return self._do("again", repo, number, head, comment)

    def close_pull(self, _owner, repo, number, comment, delete_branch=False):
        return self._do("close_pull", repo, number, comment, delete_branch)

    def drop_branch(self, _owner, repo, branch):
        return self._do("drop_branch", repo, branch)


class There(unittest.TestCase):
    def setUp(self):
        self.github, self.forge = FakeGitHub(), as_forge(FakeGitHub())
        self.pulls = Pulls(self.forge)
        self.homes = registry(app="forge", web="github", control="github")
        control = homes.ByHome(NeverAsked(self.github, "app"), self.forge, self.homes, fx.ORG, write=self.forge, pulls=self.pulls)
        self.actor = act.Actor(fx.cfg(), control.over(NeverAsked(self.github, "app")), control, "main")
        self.actor.homes = self.homes

    def run_one(self, **action):
        self.actor.run({"actions": [action]})
        return self.actor.results[-1]

    def ledger(self, title):
        return [body for (_name, number), rows in self.github.comment_map.items() for body in [r["body"] for r in rows]
                if any(i["number"] == number and i["title"].startswith(title) for i in self.github.control_issues)] or [
            row[-1] for row in self.github.log if row[0] == "comment"]


class StatusStep(unittest.TestCase):
    """scripts/status.py writes in the control repository wherever that lives: the Status issue, two ledgers and the digests."""

    def step(self, place: str, home: str = ""):
        github, forge = FakeGitHub(), as_forge(FakeGitHub())
        forge.state_list = lambda _org, _repo, _label: []
        forge.lost_record = lambda _org, _repo, _title: None        # no record has lost its label
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        plan = os.path.join(folder.name, "plan.json")
        key = "act-" + "a" * 8
        with open(plan, "w", encoding="utf-8") as handle:
            json.dump(planner.build_plan(fx.cfg(), FakeGitHub(), fx.NOW, 2, []), handle)
        with open(os.path.join(folder.name, "tracker-results.json"), "w", encoding="ascii") as handle:
            json.dump({"results": [{"kind": actrequests.RESULT_KIND, "number": 70, "key": key, "act": "make_video", "result": "made", "made": {"id": "1"}, "cost": 1, "unit": "credits"}]}, handle)
        env = {"GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "AGENTS_ENABLED": "true", "GITHUB_RUN_ID": str(fx.TICK_RUN), "CONTROL_TOKEN": "t", "READ_TOKEN": "",
               "GITHUB_STEP_SUMMARY": "", "AGENT_RUN_PLACE": place, "AGENT_BROKER_URL": "http://broker.example"}
        out, own = io.StringIO(), NoGitHub("this run has no GitHub token") if place else github
        with mock.patch.dict(os.environ, env), mock.patch.object(status.config, "load", lambda **_k: fx.cfg()), mock.patch.object(status.runtime, "now", lambda: fx.NOW), \
                mock.patch.object(status.runtime, "github_from_env", lambda _name: own), contextlib.redirect_stdout(out), \
                mock.patch.object(homes.projects, "load_homes", lambda *_a: registry(app="forge", web="github", **{fx.CONTROL: home or ("forge" if place else "github")})), \
                mock.patch.object(homes, "ForgeChecks", lambda *_a, **_k: forge), mock.patch.object(status.forgewrite, "ForgeWrite", lambda _broker, _mint: forge), \
                mock.patch.object(schedroute, "new_finding_lines", lambda *_a: ["a finding"]), mock.patch.object(trackeritems, "capped", lambda *_a: ["finding/app/7"]):
            self.assertEqual(status.main(["--update", plan]), 0)
        made = lambda gh: [(row[0], row[2]) for row in gh.log if row[0] in ("create_issue", "comment")]  # noqa: E731
        return made(github), made(forge), out.getvalue()

    def test_on_the_forge_when_the_control_repository_lives_there(self):
        github, forge, said = self.step("forge")
        self.assertEqual(github, [])
        self.assertIn(("create_issue", "Status"), forge, said)
        self.assertIn(("comment", 70), forge, said)
        self.assertEqual((len([r for r in forge if r[0] == "create_issue"]), len([r for r in forge if r[0] == "comment"])), (3, 3), forge)
        self.assertNotIn("was not", said)

    def test_on_github_while_the_engine_runs_there(self):
        github, forge, said = self.step("")
        self.assertEqual(forge, [])
        self.assertEqual((len([r for r in github if r[0] == "create_issue"]), len([r for r in github if r[0] == "comment"])), (3, 3), said)

    def test_the_old_grants_are_asked_of_github_wherever_the_control_repository_lives(self):
        """Whether a comment there was edited only GitHub knows: the forge would say it is gone, and the grant would count as edited."""
        for home in ("github", "forge"):
            with self.subTest(home=home), mock.patch.object(status, "old_grants") as asked:
                self.step("", home)
                self.assertEqual([type(call.args[0]) for call in asked.call_args_list], [FakeGitHub])
                self.assertFalse(hasattr(asked.call_args.args[0], "state_list"), "GitHub's own client, not the forge's")


class Tickets(There):
    def test_labels_comments_closes_and_new_tickets_go_there(self):
        self.forge.add_repo("app")
        self.forge.add_issue("app", 100007, labels=("agent-ready",))
        self.run_one(type="stuck", repo="app", number=100007, comment="Stopped.", why="x")
        self.assertEqual([row[0] for row in self.forge.log], ["add_labels", "comment"])
        self.forge.log.clear()
        what = self.run_one(type="event_ticket_close", repo="app", issue=100007, close=True, why="cleared")
        self.assertEqual((what[0], [row[0] for row in self.forge.log]), ("alert ticket closed", ["comment", "close_issue"]))
        self.assertEqual([row for row in self.github.log if "app" in row], [], "nothing on GitHub")

    def test_a_repository_on_github_is_as_it_was(self):
        self.github.add_repo("web")
        self.github.add_issue("web", 7, labels=("agent-ready",))
        self.run_one(type="stuck", repo="web", number=7, comment="Stopped.", why="x")
        self.assertEqual([row[0] for row in self.github.log], ["add_labels", "comment"])
        self.assertEqual(self.forge.log, [])

    def test_the_owners_hand_off_assigns_there(self):
        self.assertIn("assign", homes.WRITES)

    def test_a_tick_without_a_token_of_githubs_still_works_there(self):
        self.actor.write = self.actor.control.over(NoGitHub("no write token was minted for this tick"))
        self.run_one(type="note", repo="app", number=100007, comment="Said.", why="x")
        self.assertEqual([row[0] for row in self.forge.log], ["comment"])
        what = self.run_one(type="note", repo="web", number=7, comment="Said.", why="x")
        self.assertIn("no write token was minted", what[2])

    def test_no_githubs_allowance_is_kept_for_a_start_that_needs_none(self):
        plan = {"actions": [], "active_runs": {"work": [1] * 60}}
        self.github.rate = {"core": {"remaining": 5, "limit": 5000, "reset": int(act.runtime.now().timestamp()) + 3000}}
        self.assertEqual(self.actor.allowance_kept(plan, {"type": "work", "repo": "app"}), "")


class Closing(There):
    def test_a_closed_pull_request_says_why_and_takes_its_branch_along(self):
        self.actor.close_pull(self.actor.write, "app", 100012, "Not needed.", True)
        self.actor.delete_branch(self.actor.write, "app", "agent/issue-100007")
        self.assertEqual(self.forge.log, [("close_pull", "app", 100012, "Not needed.", True), ("drop_branch", "app", "agent/issue-100007")])
        self.github.pulls[("web", 12)] = fx.pull(12, 7, "web")
        self.actor.close_pull(self.actor.write, "web", 12, "Not needed.")
        self.assertEqual([row[0] for row in self.github.log], ["close_pull"])


class Landing(There):
    def setUp(self):
        super().setUp()
        self.forge.add_repo("app")
        self.forge.add_issue("app", 100007, labels=("agent-ready",))
        self.forge.pulls[("app", 100012)] = fx.pull(100012, 100007)
        self.action = {"type": "merge", "repo": "app", "pr": 100012, "issue": 100007, "sha": SHA, "method": "squash", "branch": "agent/issue-100007", "title": "Handle empty input",
                       "why": "green", "approved_run": 41}
        guard = mock.patch.object(act.reviewguard, "check")
        self.guard = guard.start()
        self.addCleanup(guard.stop)

    def test_its_lane_is_asked_and_the_approving_run_is_written_down_once(self):
        what = self.run_one(**self.action)
        self.assertEqual(what[0], "asked to land")
        (land, comment) = self.forge.log
        self.assertEqual(land[:4], ("land", "app", 100012, SHA))
        self.assertIn("by run 41", land[4])
        (record,) = mergequeue.records(comment[-1])
        self.assertEqual((record["op"], record["sha"], record["work"], record["issue"]), ("enqueue", SHA, 41, 100007))
        self.assertEqual(self.guard.call_count, 1, "the approval is held to the ledger as for a merge on GitHub")
        self.pulls.said["land"] = "asked_already"
        self.forge.log.clear()
        self.assertEqual(self.run_one(**self.action)[0], "landing")
        self.assertEqual([row[0] for row in self.forge.log], ["land", "comment"], "asked, but the record isn't there: written now")
        self.forge.comment_map[("app", 100012)] = [fx.comment(comment[-1], user=BOT)]
        self.forge.log.clear()
        self.assertEqual(self.run_one(**self.action)[0], "landing")
        self.assertEqual([row[0] for row in self.forge.log], ["land"])
        self.assertEqual((self.actor.failed, [row for row in self.github.log if "app" in row]), (0, []))

    def test_what_is_not_asked_is_said_and_only_a_refusal_fails(self):
        for said in ("moved", "held", "taken_back", "not_open"):
            self.pulls.said["land"] = said
            self.assertEqual(self.run_one(**self.action)[0], "merge skipped", said)
        self.assertEqual((self.actor.failed, [row for row in self.forge.log if row[0] == "comment"]), (0, []))
        self.pulls.said["land"] = GitHubError(409, "POST", "/v1/forge/pr", "not_official")
        self.assertEqual((self.run_one(**self.action)[0], self.actor.failed), ("landing not asked", 1))

    def test_a_commit_whose_approval_was_taken_back_goes_to_vector_at_once(self):
        """2026-12-27, sandbox-work#100028: the lane was to be asked again every tick, and no answer could change."""
        self.pulls.said["land"] = "taken_back"
        words = {"why": "its approval was taken back at this commit", "comment": "Both sides.\n\nNeeds a person: a new commit."}
        self.assertEqual(self.run_one(**self.action, taken_back=words), ("marked stuck", "app#100012", words["why"]))
        self.assertEqual([row for row in self.forge.log if row[0] != "land"], [("add_labels", "app", 100012, ("agent-stuck",)), ("comment", "app", 100012, words["comment"])])
        self.assertEqual((self.actor.failed, [row for row in self.github.log if "app" in row]), (0, []))
        self.forge.log.clear()
        self.pulls.said["land"] = "asked"
        self.assertEqual(self.run_one(**self.action, taken_back=words)[0], "asked to land", "the words are for that one answer alone")

    def test_every_check_before_a_merge_stands_before_a_landing(self):
        for change in ({"sha": "b" * 40}, {"draft": True}, {"user": "someone"}):
            self.forge.pulls[("app", 100012)] = fx.pull(100012, 100007, **change)
            self.assertEqual(self.run_one(**self.action)[0], "merge skipped", change)
        self.forge.pulls[("app", 100012)] = {**fx.pull(100012, 100007), "labels": [{"name": "agent-gated-path"}]}
        self.assertEqual(self.run_one(**self.action)[0], "merge skipped")
        self.guard.side_effect = act.effectivescope.ScopeError("changed")
        self.forge.pulls[("app", 100012)] = fx.pull(100012, 100007)
        self.assertEqual(self.run_one(**self.action)[0], "merge skipped")
        self.assertEqual(self.forge.log, [])

    def test_a_home_nobody_knows_and_a_client_that_asks_only_github_land_nothing(self):
        self.actor.homes = None
        self.assertEqual(self.run_one(**self.action)[0], "merge skipped")
        self.actor.homes, self.actor.write = self.homes, self.github
        self.assertEqual(self.run_one(**self.action)[0], "merge skipped")
        self.assertEqual((self.forge.log, self.github.log), ([], []))

    def test_a_builders_change_lands_there_too_with_no_ticket_on_the_record(self):
        settings = self.actor.cfg.builders or act.config.parse(fx.BUSINESS + BUILDERS).builders
        self.actor.cfg = mock.Mock(wraps=self.actor.cfg, builders=settings, org=fx.ORG, control_repo="control", bot_login=BOT, public_words={}, merge_method="squash")
        self.actor.cfg.label.side_effect = fx.cfg().label
        pull = fx.pull(100012, 0, ref="fix/x", user=sorted(settings.logins)[0])
        self.forge.pulls[("app", 100012)] = {**pull, "labels": [{"name": settings.label}]}
        with mock.patch.object(planner, "commit_state", return_value=("success", [], [])):
            what = self.run_one(type="builder_merge", repo="app", pr=100012, sha=SHA, base="main", title="Fix x", why="green", approved_run=9)
        self.assertEqual((what[0], [row[0] for row in self.forge.log]), ("asked to land", ["land", "comment"]))
        (record,) = mergequeue.records(self.forge.log[-1][-1])
        self.assertEqual((record["issue"], record["work"]), (0, 9))


class TheEnginesOwn(There):
    """A builder's change to a gated file of the control repository, once that lives on the forge."""

    def setUp(self):
        super().setUp()
        self.actor.homes = registry(app="forge", control="forge")
        self.actor.control = homes.ByHome(NeverAsked(self.github), self.forge, self.actor.homes, fx.ORG, write=self.forge, pulls=self.pulls)
        self.actor.write = self.actor.control.over(NeverAsked(self.github))
        self.actor.read = self.actor.control.over(NeverAsked(self.github))
        settings = act.config.parse(fx.BUSINESS + BUILDERS).builders
        self.actor.cfg = dataclasses.replace(self.actor.cfg, builders=settings, review_gated_merge=act.approvals.TWO)
        pull = fx.pull(100012, 0, "control", ref="fix/x", user=sorted(settings.logins)[0])
        self.forge.pulls[("control", 100012)] = {**pull, "labels": [{"name": settings.label}]}

    def ask(self, *files, **more):
        self.forge.log.clear()
        with mock.patch.object(planner, "commit_state", return_value=("success", [], [])), mock.patch.object(act.Actor, "merge_files", return_value=(list(files), "")):
            return self.run_one(**{"type": "builder_merge", "repo": "control", "pr": 100012, "sha": SHA, "base": "main", "queue": True, "title": "Fix x", "why": "green",
                                   "approved_run": 9, "approvals": [31, 32], "writers": ["claude"], "approved_by": "a (codex) and b (local)", **more})

    def test_its_lane_is_asked_with_where_the_approvals_are(self):
        what = self.ask("scripts/act.py", "docs/how-it-works.md")
        self.assertEqual((what[0], [row[0] for row in self.forge.log]), ("asked to land", ["land", "comment"]))
        (record,) = mergequeue.records(self.forge.log[-1][-1])
        self.assertEqual((record["issue"], record["work"], record["approvals"], record["writers"]), (0, 9, [31, 32], ["claude"]))
        self.assertIn("the lane checked the approvals it takes, of this exact commit", self.forge.log[-1][-1])
        self.assertNotIn("a (codex)", self.forge.log[-1][-1], "which two counted is the lane's to say")

    def test_without_both_on_the_plan_or_for_a_persons_file_it_is_not_asked(self):
        for files, more, why in ((("scripts/act.py",), {"approvals": []}, "names no two approvals"), (("scripts/act.py",), {"writers": []}, "names no two approvals"),
                                 (("scripts/act.py", "business.yml"), {}, "person merges"), ((".github/workflows/tick.yml",), {"approvals": None}, "person merges")):
            what = self.ask(*files, **more)
            self.assertEqual((what[0], self.forge.log), ("merge skipped", []), files)
            self.assertIn(why, what[2])

    def test_where_it_lives_is_read_once_so_the_plans_word_never_reaches_github(self):
        """Were it on the forge for the approvals and on GitHub for the merge, the plan's word alone would merge it there."""
        for kind, more in (("builder_merge", {}), ("merge", {"issue": 100007, "method": "squash"})):
            for answers in ([True], [False]):
                with self.subTest(kind=kind, first=answers[0]), mock.patch.object(act.reviewguard, "check"), \
                        mock.patch.object(act.Actor, "moved", return_value=""), mock.patch.object(act.Actor, "there", side_effect=answers + [not answers[0]] * 5) as there, \
                        mock.patch.object(act.approvals, "proven", return_value=(None, "not proven")) as proven:
                    if kind == "merge":
                        self.forge.pulls[("control", 100012)] = fx.pull(100012, 100007, "control")
                        self.forge.add_repo("control")
                        self.forge.add_issue("control", 100007)
                    what = self.ask("scripts/act.py", type=kind, **more)
                    self.assertEqual((there.call_count, proven.call_count), (1, 0 if answers[0] else 1))
                    self.assertEqual((what[0], [row[0] for row in self.forge.log + self.github.log if row[0] in ("land", "merge", "add_labels")]),
                                     ("asked to land", ["land"]) if answers[0] else ("merge skipped", []))

    def test_on_github_they_are_read_again_as_ever(self):
        self.actor.homes = self.homes
        self.github.pulls[("control", 100012)] = self.forge.pulls[("control", 100012)]
        self.actor.write = self.actor.read = self.github
        with mock.patch.object(act.approvals, "proven", return_value=(None, "only one model family approved this exact commit")) as proven:
            self.assertIn("only one model family", self.ask("scripts/act.py")[2])
        self.assertEqual(proven.call_count, 1)


class ControlFiles(There):
    """A change to one of the control repository's own files, once that lives on the forge (tests/test_own_drafts.py has the ways)."""

    def setUp(self):
        super().setUp()
        self.actor.homes = registry(app="forge", control="forge")
        control = homes.ByHome(NeverAsked(self.github), self.forge, self.actor.homes, fx.ORG, records=("control", lambda labels: "agent-state" in labels), write=self.forge, pulls=self.pulls)
        self.github.is_record = lambda _number: True
        self.actor.control, self.actor.write = control, control.over(NeverAsked(self.github))

    def test_a_job_that_is_gone_is_said_from_the_forges_own_file(self):
        what = self.run_one(type="edit_schedule", choice_id="c" * 16, kind="edit_job", detail={"job": "digest", "from": {}, "to": {}}, why="x")
        self.assertEqual(what[0], "job change refused")
        (outcome,) = self.actor.choice_outcomes
        self.assertEqual(outcome, {"choice_id": "c" * 16, "state": "refused", "line": "Refused: there is no such job any more."})
        self.assertEqual((self.actor.failed, self.forge.log), (0, []))


class ChecksAgain(There):
    ACTION = {"type": "stall", "repo": "app", "issue": 100007, "pr": 100012, "sha": SHA, "step": "rerun", "try_": 1, "tries": 1, "why": "the tests say retry"}

    def lines(self):
        return [row[-1] for row in self.github.log if row[0] == "comment" and "agent-stall" in str(row[-1])]

    def test_both_shapes_are_written_down_and_started_again(self):
        for shape, words in (("red", "no attempt was spent"), ("no_checks", "No checks ran")):
            self.forge.log.clear(), self.github.log.clear()
            self.run_one(**self.ACTION, shape=shape)
            ((what, repo, number, head, comment),) = self.forge.log
            self.assertEqual((what, repo, number, head), ("again", "app", 100012, SHA))
            self.assertIn(words, comment)
            (line,) = self.lines()
            self.assertTrue(line.endswith("asking for its checks again: the tests say retry"), line)
        self.assertEqual(self.actor.failed, 0)

    def test_one_that_did_not_happen_counts_as_a_try_and_says_so(self):
        for said, words in ((GitHubError(409, "POST", "/v1/forge/pr", "asked_of_lane"), "not started again (409 asked_of_lane)"), ("moved", "another commit"), ("closed", "could not be opened again yet")):
            self.github.log.clear()
            self.pulls.said["again"] = said
            self.assertEqual(self.run_one(**self.ACTION, shape="red")[0], "checks not started again")
            first, line = self.lines()
            self.assertIn(words, line)
            found = stall.lines([fx.comment(body, user=fx.ACTIONS_BOT) for body in (first, line)], fx.ACTIONS_BOT)
            self.assertEqual([row["why"] for row in stall.tries(found, "app", 100007, 100012, SHA, "rerun")], [found[1]["why"]], "one try, and its last word")

    def test_the_two_refusals_that_stand_fail_no_tick(self):
        for said in ("closed_by_another", "timeline_full"):
            self.github.log.clear()
            self.pulls.said["again"] = said
            self.run_one(**self.ACTION, shape="red")
            self.assertEqual(self.lines()[1].split("\n")[1], act.forgepulls.WARNED[said])
            told = [row for row in self.forge.log if row[0] == "comment"]
            self.assertEqual([row[2] for row in told], [100012, 100007], "on the pull request and on its ticket")
            self.assertIn(act.forgepulls.WARNED[said], told[1][3])
            self.forge.log.clear()
            self.forge.pulls[("app", 100012)] = {**fx.pull(100012, 100007), "state": "closed"}
            self.assertEqual(self.run_one(type="reopen_pull", repo="app", pr=100012, issue=100007, sha=SHA, why="x")[0], "not opened again yet")
            self.assertEqual([row[2] for row in self.forge.log if row[0] == "comment"], [100012, 100007])
            self.forge.log.clear()
        self.assertEqual(self.actor.failed, 0)

    def test_a_ledger_that_takes_nothing_restarts_nothing(self):
        """Or the same head would be restarted for ever: no try would ever count."""
        with mock.patch.object(self.github, "comment", side_effect=GitHubError(502, "POST", "x", "away")):
            self.run_one(**self.ACTION, shape="red")
        self.assertEqual(self.forge.log, [])

    def test_on_github_too_a_second_line_says_that_it_did_not_happen(self):
        action = {**self.ACTION, "repo": "web", "issue": 7, "pr": 12, "shape": "red"}
        with mock.patch("schedule.retrigger", return_value="Closed and reopened it at once."):
            self.run_one(**action)
        self.assertEqual(len(self.lines()), 1)
        self.assertIn("infrastructure", [row for row in self.github.log if row[0] == "comment" and "web" in row][0][3])
        self.github.log.clear()
        with mock.patch("schedule.retrigger", return_value="Closed and reopened it at once."):
            self.run_one(**action, found_right=True)
        (told,) = [row[3] for row in self.github.log if row[0] == "comment" and "web" in row]
        self.assertIn("a fix run found nothing to change on this approved commit", told)
        self.assertNotIn("infrastructure", told)
        self.github.log.clear()
        with mock.patch("schedule.retrigger", side_effect=GitHubError(502, "PATCH", "x", "away")):
            self.run_one(**action)
        self.assertIn("not started again (502 away)", self.lines()[1])
        self.assertEqual([row for row in self.github.log if row[0] == "comment" and "web" in row], [], "no word of a restart on the pull request")
        self.github.log.clear()
        self.github.request = lambda _method, _path, body=None: {} if body == {"state": "closed"} else (_ for _ in ()).throw(GitHubError(422, "PATCH", "x", "no"))
        self.assertEqual(self.run_one(**action)[0], "checks not started again")
        self.assertIn("GitHub refused to open it again", self.lines()[1])
        self.assertIn("reopen it by hand", self.github.log[-1][-1], "and the pull request says it")

    def test_one_left_closed_is_opened_by_the_next_tick(self):
        self.forge.pulls[("app", 100012)] = fx.pull(100012, 100007)
        self.assertEqual((self.run_one(type="reopen_pull", repo="app", pr=100012, sha=SHA, why="x")[0], self.forge.log), ("open already", []))
        self.forge.pulls[("app", 100012)]["state"] = "closed"
        self.assertEqual(self.run_one(type="reopen_pull", repo="app", pr=100012, sha=SHA, why="x")[0], "opened again")
        self.assertEqual(self.forge.log[-1][:4], ("again", "app", 100012, SHA))


class ThePlannerReads(unittest.TestCase):
    """What the next plan makes of a pull request on the forge that was closed, or landed."""

    def planner(self, pull, comments=(), events=()):
        forge = as_forge(FakeGitHub())
        forge.opt_comments[("app", 100012)] = [{"id": n, "author": who.removesuffix("[bot]"), "created_at": fx.ago(hours=1), "body": body, "editors": []} for n, (who, body) in enumerate(comments, 1)]
        forge.events[("app", 100012)] = [{"event": what, "actor": {"login": who}, "created_at": fx.ago(minutes=5)} for what, who in events]
        gh = homes.ByHome(NeverAsked(FakeGitHub(), "app"), forge, registry(app="forge", web="github"), fx.ORG)
        made = planner._Planner.__new__(planner._Planner)
        made.gh, made.cfg, made.actions = gh, fx.cfg(), []
        return made, {**fx.pull(100012, 100007), "state": "closed", "merged_at": None, "closed_at": fx.ago(minutes=5), **pull}

    MARK = f"<!-- forge-again head={SHA} -->\nThe checks are started again."

    def test_a_restart_that_only_closed_is_no_ones_decision(self):
        plan, pull = self.planner({}, [(BOT, self.MARK)], [("closed", BOT)])
        self.assertTrue(plan.half_restarted("app", pull, 100007))
        ((action),) = plan.actions
        self.assertEqual((action["type"], action["pr"], action["sha"], action["issue"]), ("reopen_pull", 100012, SHA, 100007))

    def test_a_close_by_anybody_or_for_anything_else_stands(self):
        for comments, events, more in (([(BOT, self.MARK)], [("closed", "nick")], {}), ([(BOT, self.MARK), (BOT, "Dropped by the owner.")], [("closed", BOT)], {}), ([(BOT, self.MARK), (BOT, "The checks of pull request #100012 were not started again.")], [("closed", BOT)], {}),
                                       ([("nick", self.MARK)], [("closed", BOT)], {}), ([], [("closed", BOT)], {}), ([(BOT, self.MARK)], [("closed", BOT)], {"merged_at": fx.ago(minutes=5)}),
                                       ([(BOT, self.MARK.replace(SHA, "b" * 40))], [("closed", BOT)], {}), ([(BOT, self.MARK)], [("closed", BOT)], {"user": {"login": "nick"}})):
            plan, pull = self.planner(more, comments, events)
            self.assertFalse(plan.half_restarted("app", pull), (comments, events, more))
            self.assertEqual(plan.actions, [])

    def test_who_landed_it(self):
        """The lane, on what the tick asked it to land: the tick's. On a person's approval, or by anybody's hand: a person's."""
        record = (BOT, mergequeue.enqueue_comment(SHA, 100007, 100012, "Handle empty input (#100012)", "x", 41))
        for by, comments, want in (("forge-queue[bot]", [record], ("tick", 41)), ("forge-queue[bot]", [], (None, None)), ("nick", [record], (None, None))):
            plan, pull = self.planner({"merged_at": fx.ago(minutes=5), "merge_commit_sha": "c" * 40, "merged_by": {"login": by}})
            plan.gh._forge.closed_pulls = lambda _owner, _repo, pull=pull: [{**pull, "merged_by": None}]       # as the forge's list has it
            plan.gh._forge.pulls[("app", 100012)] = pull
            pull["labels"] = [{"name": mergequeue.LABEL}]          # GitHub's word for it: nothing here
            plan.gh._forge.comment_map[("app", 100012)] = [fx.comment(body, user=who) for who, body in comments]
            plan.now, plan.included = fx.NOW, [{"name": "app"}]
            plan.merged_lines, plan.run_lines = [{"by": "tick", "repo": "web", "pr": 3}], [{"kind": "start", "repo": "app", "at": fx.NOW}]
            plan.person_merges()
            (line,) = plan.actions
            self.assertEqual((line["type"], line.get("by"), line.get("work"), line["issue"], line["sha"]), ("merged_line", *want, 100007, "c" * 40), (by, comments))
            if by == "forge-queue[bot]":
                plan.actions = []
                for read in ("comments", "pull"):
                    with mock.patch.object(plan.gh._forge, read, side_effect=GitHubError(502, "GET", "x", "away")):
                        plan.person_merges()
                self.assertEqual(plan.actions, [], "not known now: asked again next time, never a person's for good")


if __name__ == "__main__":
    unittest.main()
