"""A change to a job or the goals where the control repository lives on the
lab's forge (agentlib/owndrafts.py): opened through the broker, reviewed and
landed only while the owner's choice or yes waits, held to exactly their text,
and never merged by the tick."""
import dataclasses
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx  # noqa: I001  (it puts scripts/ on the path)
import act
import review
from fake_github import BOT, FakeGitHub, NOW
from test_homes import NeverAsked, as_forge, registry
from test_schedule_edits import CHOICE, FILE, edit_choice
from test_schedule_kind import POLICY, ledger_line, request

from agentlib import choices, homes, leadtickets, markers, owndrafts, planner, scheduledraft, schedules
from agentlib.github import GitHubError

MAIN, HEAD, TIP = "e" * 40, "d" * 40, "7" * 40
BRANCH = scheduledraft.screen_branch("evening", CHOICE)
PATH = "schedules/evening.md"


class Broker:
    """agentlib/forgepulls.py's names over the same stand-in forge."""

    def __init__(self, forge):
        self.forge, self.opened, self.closed, self.dropped, self.landed, self.refuse = forge, [], [], [], [], None

    def draft_file(self, _owner, repo, branch, path, text, was, title, body, key):
        if self.refuse:
            raise self.refuse
        there = [p for (name, _n), p in self.forge.pulls.items() if name == repo and p.get("key") == key]
        if there:
            pull = there[0]
            return {"number": pull["number"], "created": False, "state": "merged" if pull.get("merged_at") else pull["state"], "head": pull["head"]["sha"]}
        self.opened.append((branch, path, text, was, title, body, key))
        pull = {**fx.pull(100001, 0, repo_name=repo, ref=branch, sha=HEAD), "key": key, "title": title, "labels": []}
        self.forge.pulls[(repo, 100001)] = pull
        self.forge.files[(repo, 100001)] = [{"filename": path}]
        self.forge.contents[(repo, HEAD, path)] = text
        self.forge.branches[(repo, branch)] = HEAD
        return {"number": 100001, "created": True, "state": "open", "head": HEAD}

    def close_pull(self, _owner, repo, number, comment, delete_branch=False):
        self.closed.append((number, comment, delete_branch))
        self.forge.pulls[(repo, number)]["state"] = "closed"
        return {"closed": True}

    def drop_branch(self, _owner, _repo, branch):
        self.dropped.append(branch)
        return True

    def land(self, _owner, _repo, number, head, approval):
        self.landed.append((number, head, approval))
        return "asked"


class There(unittest.TestCase):
    def setUp(self):
        self.github, self.forge = FakeGitHub(), as_forge(FakeGitHub())
        self.broker, self.homes = Broker(self.forge), registry(app="github", control="forge")
        self.forge.branches[("control", "main")] = MAIN
        self.forge.contents[("control", MAIN, PATH)] = FILE
        self.forge.pulls_for_branch = lambda _o, repo, branch, state="all": [dict(p) for (name, _n), p in self.forge.pulls.items()
                                                                             if name == repo and p["head"]["ref"] == branch and state in ("all", p["state"])]
        self.forge.open_pulls = lambda _o, repo: [dict(p) for (name, _n), p in self.forge.pulls.items() if name == repo and p["state"] == "open"]
        self.github.is_record = lambda _number: True
        self.control = homes.ByHome(NeverAsked(self.github), self.forge, self.homes, fx.ORG, records=("control", lambda _labels: True), write=self.forge, pulls=self.broker)
        self.cfg = dataclasses.replace(fx.gated_cfg(), sessions_schedule_edits=True, timezone="America/Los_Angeles")
        self.actor = act.Actor(self.cfg, self.control.over(NeverAsked(self.github)), self.control, "main")
        self.actor.homes = self.homes
        for patcher in (mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}), mock.patch.object(act.runtime, "now", lambda: NOW)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.nothing_merged = lambda: self.assertEqual([e for gh in (self.github, self.forge) for e in gh.log if e[0] in ("merge", "create_branch", "put_file", "create_pull")], [])
        self.addCleanup(self.nothing_merged)

    def run_edit(self, choice=None, **more):
        choice = choice or edit_choice()
        self.actor.results.clear(), self.actor.choice_outcomes.clear()
        self.actor.run({"actions": [{"type": "edit_schedule", "choice_id": choice["choice_id"], "kind": choice["choice"], "detail": choices.detail_of(choice["detail"]),
                                     "name": "Morning", "at": choice["at"], "why": "an owner chose it", **more}]})
        return self.actor.results[-1], list(self.actor.choice_outcomes)


class Screen(There):
    def test_opened_once_then_done_when_it_has_landed(self):
        for _tick in range(2):
            said, outcomes = self.run_edit()
            self.assertEqual((said[0], outcomes), ("job change waits", []))
        ((branch, path, text, was, title, body, key),) = self.broker.opened
        self.assertEqual((branch, path, title, key), (BRANCH, PATH, "Schedule change: evening", f"edit:{CHOICE}"))
        self.assertEqual(was, self.forge.file_text(fx.ORG, "control", PATH, "main")[1])
        self.assertIn(CHOICE, body)
        self.assertNotIn("GitHub", said[2])
        # The lane landed it.
        self.forge.pulls[("control", 100001)].update(state="closed", merged_at=markers.iso(NOW))
        self.forge.contents[("control", MAIN, PATH)] = text
        said, (outcome,) = self.run_edit()
        self.assertEqual((said[0], outcome["state"], self.broker.dropped), ("job change: edit_job", "done", [BRANCH]))

    def test_every_end_that_is_not_a_landing_is_said_and_closes_it(self):
        def other_file():
            self.forge.contents[("control", HEAD, PATH)] = FILE + "\nmore\n"

        def two_files():
            self.forge.files[("control", 100001)].append({"filename": "policy.yml"})

        def closed():
            self.forge.pulls[("control", 100001)]["state"] = "closed"
        late = edit_choice()
        late["at"] = markers.iso(NOW - timedelta(hours=7))
        for name, change, words, choice, more in (
                ("another text", other_file, "changed by somebody else", None, {}), ("a second file", two_files, "changed by somebody else", None, {}),
                ("closed by hand", closed, "was closed", None, {}), ("too long", lambda: None, "six hours", late, {}),
                ("the reviewer's no", lambda: None, "asked for changes: too often", None, {"changes_asked": "too often"})):
            with self.subTest(name):
                self.setUp()
                self.run_edit()
                change()
                _said, (outcome,) = self.run_edit(choice, **more)
                self.assertEqual(outcome["state"], "refused")
                self.assertIn(words, outcome["line"])
                self.assertEqual([c[::2] for c in self.broker.closed], [] if name == "closed by hand" else [(100001, True)])

    def test_a_forge_that_is_away_or_a_file_changed_meanwhile_waits(self):
        for error in (GitHubError(503, "POST", "/v1/forge/pr", "no answer"), GitHubError(409, "POST", "/v1/forge/pr", "changed")):
            self.broker.refuse = error
            said, outcomes = self.run_edit()
            self.assertEqual((said[0], outcomes, self.actor.failed), ("job change waits", [], 0))

    def test_a_held_one_waits(self):
        self.run_edit()
        self.forge.pulls[("control", 100001)]["labels"] = [{"name": "agent-gated-path"}]
        said, outcomes = self.run_edit(changes_asked="no")
        self.assertEqual((said[0], outcomes, self.broker.closed), ("job change waits", [], []))


class Drafted(There):
    def lines(self):
        rows = [row for table in self.github.comment_map.values() for row in table]
        return leadtickets.lines([{**row, "user": {"login": act.ACTIONS_BOT}, "created_at": markers.iso(NOW)} for row in rows]
                                 or [{"body": e[3], "user": {"login": act.ACTIONS_BOT}, "created_at": markers.iso(NOW)} for e in self.github.did("comment")], act.ACTIONS_BOT)

    def run_one(self, **action):
        self.actor.run({"actions": [action]})
        return self.actor.results[-1]

    def draft(self):
        return self.run_one(type="draft_schedule", repo="control", request=request(), outcome="propose", rule="schedule.draft", mode="draft", why="asked")

    def merge(self, line, **more):
        return self.run_one(type="merge_schedule", repo="control", request=request(2, provenance="request_answer_owner"), outcome="start", rule="schedule.merge", pr=line["issue"],
                            sha256=line["draft"]["sha256"], branch=line["draft"]["branch"], action="add", draft_request=line["request"], why="the owner said yes", **more)

    def test_drafted_then_landed_on_the_yes_and_only_then_written_down(self):
        self.draft()
        (line,) = self.lines()
        ((branch, path, text, was, _title, body, _key),) = self.broker.opened
        self.assertEqual((line["outcome"], line["issue"], line["draft"]), ("propose", 100001, {"path": path, "sha256": scheduledraft.sha256(text), "branch": branch, "action": "add"}))
        self.assertIsNone(was)
        self.assertNotIn("said yes", body, "nobody has yet")
        self.assertEqual(self.merge(line)[0], "job change waits")
        self.assertEqual(len(self.lines()), 1, "the request stays open")
        self.forge.pulls[("control", 100001)].update(state="closed", merged_at=markers.iso(NOW))
        self.merge(line)
        self.assertEqual((self.lines()[-1]["outcome"], self.lines()[-1]["rule"], self.broker.dropped), ("start", "schedule.merge", [branch]))

    def test_a_text_he_did_not_see_and_a_reviewers_no_end_it(self):
        for more, rule in (({}, "schedule-draft-changed"), ({"changes_asked": "it can't work"}, "schedule-draft-refused")):
            with self.subTest(rule):
                self.setUp()
                self.draft()
                (line,) = self.lines()
                if not more:
                    self.forge.contents[("control", HEAD, line["draft"]["path"])] += "more\n"
                self.merge(line, **more)
                self.assertEqual((self.lines()[-1]["outcome"], self.lines()[-1]["rule"], len(self.broker.closed)), ("never", rule, 1))

    def test_another_text_in_its_pull_request_is_never_what_he_is_asked_about(self):
        with mock.patch.object(self.broker, "draft_file", wraps=self.broker.draft_file) as made:
            self.draft()
            self.assertEqual(made.call_count, 1)
        self.github.comment_map.clear(), self.github.log.clear()
        self.forge.contents[("control", HEAD, "schedules/stale-tickets.md")] += "more\n"
        self.draft()
        self.assertEqual((self.lines()[-1]["outcome"], self.lines()[-1]["rule"]), ("never", "schedule-draft-changed"))


class Planned(There):
    """The plan's part: review and landing, only beside a choice or a yes that waits."""

    def setUp(self):
        super().setUp()
        self.nothing_merged = lambda: None
        self.forge.add_repo("control"), self.github.add_repo("control")
        self.evening = schedules.parse("evening", FILE)
        self.run_edit()
        self.forge.checks[("control", HEAD)] = [fx.check()]
        self.forge.commit = lambda *_a: {"sha": TIP}
        self.forge.compare = lambda _o, repo, _base, _head: {"files": list(self.forge.files[(repo, 100001)])}

    def plan(self, *asked, **more):
        self.forge.log.clear(), self.github.log.clear()
        return planner.build_plan(self.cfg, self.control, NOW, 2, [self.evening], choices={"choices": list(asked)}, **more)

    def one(self, p, kind):
        found = [a for a in p["actions"] if a["type"] == kind]
        self.assertLessEqual(len(found), 1)
        return found[0] if found else None

    def verdict(self, verdict="approve", risk="low"):
        line = fx.ledger("control", 0, HEAD, verdict, risk, base=TIP, run=fx.review_run("control", 100001, HEAD))
        self.github.state_issue("Reviews", 2, [line])

    def test_nothing_goes_on_without_his_choice(self):
        self.verdict()
        p = self.plan()
        self.assertEqual((self.one(p, "review"), self.one(p, "builder_merge"), self.one(p, "merge")), (None, None, None))

    def test_reviewed_then_the_lane_is_asked_for_exactly_that(self):
        p = self.plan(edit_choice())
        self.assertEqual((self.one(p, "review") or {}).get("sha"), HEAD, p["waiting"])
        self.assertIsNotNone(self.one(p, "edit_schedule"))
        self.verdict()
        p = self.plan(edit_choice())
        step = self.one(p, "builder_merge")
        self.assertIsNotNone(step, p["waiting"])
        self.assertEqual(step["own"], owndrafts.own(PATH, self.broker.opened[0][2], BRANCH))
        self.actor.run({"actions": [step]})
        self.assertEqual(self.broker.landed[0][:2], (100001, HEAD), self.actor.results)
        # Pushed to since, or another file beside it: the lane is not asked.
        for change in (lambda: self.forge.contents.update({("control", HEAD, PATH): "other"}), lambda: self.forge.files.update({("control", 100001): [{"filename": PATH}, {"filename": "policy.yml"}]})):
            self.broker.landed.clear()
            change()
            self.actor.run({"actions": [step]})
            self.assertEqual((self.broker.landed, self.actor.results[-1][0]), ([], "merge skipped"))

    def test_the_reviewers_no_reaches_the_card(self):
        self.verdict("request_changes", "high")
        p = self.plan(edit_choice())
        self.assertTrue(self.one(p, "edit_schedule")["changes_asked"])
        self.assertIsNone(self.one(p, "builder_merge"))

    def test_vectors_draft_goes_on_with_the_owners_yes_alone(self):
        forge_pull = self.forge.pulls[("control", 100001)]
        branch = "schedule-draft/stale-tickets-11111111"
        forge_pull["head"]["ref"] = branch
        said = {"path": "schedules/stale-tickets.md", "sha256": "a" * 64, "branch": branch}
        self.github.state_issue("Lead", 3, [ledger_line(request(), 100001, "propose", "schedule.draft", {**said, "action": "add"})])
        lead = lambda provenance: {"requests": [request(2, provenance=provenance)], "policy": POLICY, "autostart": True}  # noqa: E731
        p = self.plan(lead=lead("request_answer_member"))
        self.assertEqual((self.one(p, "review"), self.one(p, "merge_schedule")), (None, None))
        p = self.plan(lead=lead("request_answer_owner"))
        self.assertIsNotNone(self.one(p, "merge_schedule"), p["actions"])
        self.assertEqual((self.one(p, "review") or {}).get("sha"), HEAD, p["waiting"])


class Which(unittest.TestCase):
    def test_only_the_engines_own_from_those_branches_in_the_control_repository(self):
        cfg = fx.cfg()
        self.assertEqual(fx.pull(1, 0, repo_name="control", ref=BRANCH)["user"]["login"], BOT)
        self.assertTrue(owndrafts.opened_here(cfg, fx.pull(1, 0, repo_name="control", ref=BRANCH)))
        for more in ({"repo_name": "app"}, {"ref": "agent/issue-7"}, {"ref": "schedule-edit/../x"}, {"user": "alice"}, {"ref": "goals-draft/short"}):
            self.assertFalse(owndrafts.opened_here(cfg, fx.pull(1, 0, **{"repo_name": "control", "ref": BRANCH, **more})), more)
        self.assertTrue(review.builder_pull(cfg, fx.pull(1, 0, repo_name="control", ref="goals-draft/0123abcd")))


if __name__ == "__main__":
    unittest.main()
