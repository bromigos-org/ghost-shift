"""A run of work.yml, review.yml or schedule.yml that a workflow's own token
started goes on only if the run ledger shows that the planner decided exactly
that start (agentlib/starts.py, scripts/start_check.py).

The lines are written by the real writers (act.py, and work.py's hand-over);
GitHub is the in-memory one."""

import contextlib
import io
import json
import os
import re
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

import act
import start_check
from agentlib import config, ledgerread, markers, starts
from agentlib.github import ACTIONS_BOT, GitHubError

EPOCH = fx.EPOCH
TASK = "0123456789abcdef0123456789abcdef"
SHA = fx.SHA
TICK = 9_100_001          # the tick run that starts things in these tests
ME = 9_200_050            # the started run
WRITTEN = NOW - timedelta(seconds=40)   # when the tick wrote the start line

WORK = {"type": "work", "repo": "app", "issue": 7, "mode": "new", "pr": "", "attempt": 1, "reason": "", "runner": "acme-lab", "review_runner": "acme-lab",
        "account": 2, "tries": 1, "timeout_minutes": 90, "label_number": 7, "epoch": EPOCH, "task_hash": TASK, "why": "ready"}
REVIEW = {"type": "review", "repo": "app", "pr": 12, "sha": SHA, "runner": "acme-lab", "account": 1, "task_hash": TASK, "epoch": EPOCH, "why": "no verdict"}
SCHEDULE = {"type": "schedule", "id": "morning", "runner": "acme-lab", "account": 1, "timeout_minutes": 30, "why": "due"}
NAMES = {"work": "work app#7 new a2", "review": f"review app#12 {SHA}", "schedule": "schedule morning"}
ACTIONS = {"work": WORK, "review": REVIEW, "schedule": SCHEDULE}


def run_info(run, workflow_file, title, created=None, branch="main", event="workflow_dispatch", status="in_progress", updated=None):
    return {"id": run, "path": f".github/workflows/{workflow_file}", "head_branch": branch, "event": event, "display_title": title, "status": status,
            "created_at": markers.iso(created or NOW - timedelta(seconds=30)), "updated_at": markers.iso(updated or NOW)}


class Scene:
    """What the tick did, and the control repository as the started run then
    sees it: the ledger with the tick's lines, the runs, and the run itself."""

    def __init__(self, workflow="work", action=None, written=WRITTEN, tick=None, fail_dispatch=False):
        self.workflow = workflow
        tick_side = FakeGitHub()
        if fail_dispatch:
            tick_side.fail["dispatch"] = GitHubError(500, "POST", "x", "down")
        actor = act.Actor(fx.cfg(), FakeGitHub(), tick_side, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(TICK)}):
            actor.run({"actions": [dict(action or ACTIONS[workflow])]})
        self.failed = actor.failed
        self.tick_log = list(tick_side.log)
        self.dispatched = [entry for entry in tick_side.log if entry[0] == "dispatch"]
        self.inputs = dict(self.dispatched[0][3]) if self.dispatched else {}
        self.bodies = [entry[3] for entry in tick_side.log if entry[0] == "comment"]
        # The repository, read by the started run.
        self.gh = FakeGitHub()
        self.gh.add_repo(fx.CONTROL)
        self.comments = [fx.comment(body, user=ACTIONS_BOT, at=markers.iso(written + timedelta(seconds=index)), id=100 + index) for index, body in enumerate(self.bodies)]
        self.gh.state_issue("Runs", 3, self.comments)
        self.runs = {TICK: tick or run_info(TICK, "tick.yml", "tick", created=NOW - timedelta(minutes=2), event="workflow_dispatch"),
                     ME: run_info(ME, starts.WORKFLOWS[workflow], NAMES[workflow])}
        self.gh.workflow_run = lambda owner, name, run_id: self.runs.get(run_id)
        self.gh.runs_of[starts.WORKFLOWS[workflow]] = [self.runs[ME]]

    def check(self, inputs=None, run=ME, now=NOW, **more):
        return starts.check(self.gh, fx.cfg(), self.workflow, self.inputs if inputs is None else inputs, run, now, **more)

    def refused(self, case, words, **more):
        with case.assertRaises(starts.Refused) as caught:
            self.check(**more)
        case.assertIn(words, str(caught.exception))


class WhatTheTickWrites(unittest.TestCase):
    """Every run the tick starts is in the ledger first, bound to its dispatch."""

    def test_each_dispatch_is_preceded_by_its_line_and_carries_its_nonce(self):
        for workflow in ("work", "review", "schedule"):
            scene = Scene(workflow)
            kinds = [entry[0] for entry in scene.tick_log if entry[0] in ("comment", "dispatch")]
            self.assertEqual(kinds, ["comment", "dispatch"], f"{workflow}: the line, then the dispatch")
            ((_, file, ref, inputs),) = scene.dispatched
            self.assertEqual((file, ref), (starts.WORKFLOWS[workflow], "main"))
            self.assertRegex(inputs["nonce"], r"^[0-9a-f]{32}$")
            first, second, note = scene.bodies[0].split("\n", 2)
            sent = {name: value for name, value in inputs.items() if name != "nonce"}
            self.assertEqual(second, f"<!-- agent-start kind=start workflow={workflow} nonce={inputs['nonce']} inputs={starts.inputs_digest(sent)} -->")
            self.assertTrue(note and "<!--" not in note)
            (record,) = starts.records(scene.comments)
            self.assertEqual((record["workflow"], record["kind"], record["nonce"], record["inputs"], record["run"]),
                             (workflow, "start", inputs["nonce"], starts.inputs_digest(sent), TICK))
        # The first line is the line the planner has always written and counted.
        work, review, schedule = (Scene(w).bodies[0].split("\n")[0] for w in ("work", "review", "schedule"))
        self.assertEqual(work, markers.run_marker("start", "app", 7, EPOCH, "new", 2, TASK, run=TICK))
        self.assertEqual(review, markers.review_start_marker("app", 12, SHA, TICK))
        self.assertEqual(schedule, f"<!-- agent-schedule-start kind=start id=morning account=1 run={TICK} -->")
        # So everything that reads the ledger reads it as before.
        (line,) = markers.run_entries(Scene("work").comments, ACTIONS_BOT)
        self.assertEqual((line["kind"], line["repo"], line["issue"], line["account"], line["task"], line["run"]), ("start", "app", 7, 2, TASK, TICK))
        (line,) = markers.review_starts(Scene("review").comments, ACTIONS_BOT)
        self.assertEqual((line["kind"], line["repo"], line["pr"], line["sha"], line["run"]), ("start", "app", 12, SHA, TICK))

    def test_every_nonce_is_new(self):
        nonces = {Scene(workflow).inputs["nonce"] for workflow in ("work", "review", "schedule") for _ in range(5)}
        self.assertEqual(len(nonces), 15)
        self.assertEqual(len(starts.new_nonce()), 32)

    def test_every_input_of_the_workflow_is_sent_and_so_bound(self):
        """The digest in the line covers what is sent. The started run
        compares it with ALL its inputs, defaults included, so the sender
        sends every input the workflow has."""
        for workflow in ("work", "review", "schedule"):
            with open(os.path.join(config.repo_root(), ".github", "workflows", starts.WORKFLOWS[workflow]), encoding="utf-8") as handle:
                text = handle.read()
            block = text.split("  workflow_dispatch:\n    inputs:\n", 1)[1].split("\npermissions:", 1)[0]
            declared = re.findall(r"(?m)^      ([a-z_]+):$", block)
            self.assertIn("nonce", declared, workflow)
            self.assertEqual(sorted(Scene(workflow).inputs), sorted(declared), workflow)
            self.assertRegex(block, r'(?m)^      nonce:\n(?:        #.*\n)+        description: .*\n        required: false\n        type: string\n        default: ""$', workflow)

    def test_a_dispatch_that_fails_is_taken_back_by_nonce(self):
        for workflow in ("work", "review", "schedule"):
            scene = Scene(workflow, fail_dispatch=True)
            self.assertEqual(scene.dispatched, [])
            self.assertEqual(len(scene.bodies), 2, workflow)
            start, cancel = starts.records(scene.comments)
            self.assertEqual((start["kind"], cancel["kind"], cancel["workflow"]), ("start", "cancel", workflow))
            self.assertTrue(start["nonce"] and start["nonce"] == cancel["nonce"], "the cancel names the start it takes back")
            self.assertEqual(scene.bodies[1].split("\n")[1], f"<!-- agent-start kind=cancel workflow={workflow} nonce={start['nonce']} -->")
        # The planner still counts the cancelled work start as taken back.
        scene = Scene("work", fail_dispatch=True)
        item = markers.work_item(markers.run_entries(scene.comments, ACTIONS_BOT), "app", 7, EPOCH)
        self.assertEqual(item.starts, [])


class StartedByTheBot(unittest.TestCase):
    """The first step of the started run, for a run a workflow's token started."""

    def test_a_start_the_planner_wrote_goes_on(self):
        for workflow in ("work", "review", "schedule"):
            scene = Scene(workflow)
            line = scene.check()
            self.assertEqual((line["workflow"], line["kind"], line["run"], line["legacy"]), (workflow, "start", TICK, False))
            self.assertEqual(scene.gh.asked_runs, [(starts.WORKFLOWS[workflow], markers.iso(WRITTEN - timedelta(seconds=10)))])

    def test_no_line_is_refused(self):
        for workflow in ("work", "review", "schedule"):
            scene = Scene(workflow)
            # A nonce that is in no line: what a token that cannot read or write the ledger can offer.
            for nonce in (starts.new_nonce(), "0" * 32):
                scene.refused(self, "no start line with this run's nonce", inputs={**scene.inputs, "nonce": nonce})
            scene.refused(self, "not a nonce", inputs={**scene.inputs, "nonce": "not-a-nonce"})
            scene.refused(self, "not a nonce", inputs={**scene.inputs, "nonce": scene.inputs["nonce"].upper()})
            # An empty ledger.
            scene.gh.comment_map[(fx.CONTROL, 3)] = []
            scene.refused(self, "no start line with this run's nonce")
        # No nonce at all, once the transition is over.
        scene = Scene("work")
        late = starts.TRANSITION_ENDS + timedelta(seconds=1)
        scene.refused(self, "names no start", inputs={k: v for k, v in scene.inputs.items() if k != "nonce"}, now=late)
        scene.refused(self, "names no start", inputs={**scene.inputs, "nonce": ""}, now=late)

    def test_a_line_for_other_inputs_is_refused(self):
        """The right nonce with anything else changed: another issue, another
        account, another mode, another fingerprint, and the inputs the line
        does not name in words (the runner, the time limit, the attempt)."""
        scene = Scene("work")
        for name, value in (("issue", "8"), ("repo", "web"), ("account", "1"), ("mode", "fix"), ("task_hash", "f" * 32), ("epoch", "20261101T000000Z"),
                            ("runner", "ubuntu-latest"), ("review_runner", "elsewhere"), ("timeout_minutes", "350"), ("attempt", "3"), ("tries", "2"),
                            ("reason", "restart"), ("pr", "12")):
            scene.refused(self, "inputs are not the ones its start line was written for", inputs={**scene.inputs, name: value})
        scene.refused(self, "inputs are not the ones", inputs={**scene.inputs, "extra": "1"})
        scene.refused(self, "inputs are not the ones", inputs={k: v for k, v in scene.inputs.items() if k != "timeout_minutes"})
        scene = Scene("review")
        for name, value in (("pr", "13"), ("sha", "b" * 40), ("repo", "web"), ("account", "2"), ("runner", "ubuntu-latest"), ("task_hash", ""), ("epoch", "0")):
            scene.refused(self, "inputs are not the ones", inputs={**scene.inputs, name: value})
        scene = Scene("schedule")
        for name, value in (("schedule", "weekly"), ("account", "2"), ("runner", "ubuntu-latest"), ("timeout_minutes", "350")):
            scene.refused(self, "inputs are not the ones", inputs={**scene.inputs, name: value})
        # A line of one workflow does not start another.
        work, review = Scene("work"), Scene("review")
        review.gh.comment_map[(fx.CONTROL, 3)] = work.comments
        review.refused(self, "no start line with this run's nonce", inputs={**review.inputs, "nonce": work.inputs["nonce"]})

    def test_an_empty_input_and_a_missing_one_are_the_same(self):
        """Whether GitHub hands an empty optional input on or leaves it out
        must not matter; neither must white space around a value."""
        scene = Scene("work")
        self.assertEqual((scene.inputs["pr"], scene.inputs["reason"]), ("", ""))
        without = {k: v for k, v in scene.inputs.items() if v != ""}
        self.assertLess(len(without), len(scene.inputs))
        self.assertEqual(scene.check(inputs=without)["kind"], "start")
        self.assertEqual(scene.check(inputs={**scene.inputs, "pr": None, "issue": 7, "account": " 2 "})["kind"], "start")
        digest = starts.inputs_digest
        self.assertEqual(digest({"a": "1", "b": ""}), digest({"a": 1}))
        self.assertEqual(digest({"a": "1", "nonce": "x"}), digest({"a": "1"}), "the nonce is not part of what it binds")
        self.assertNotEqual(digest({"a": "1"}), digest({"a": "2"}))
        self.assertNotEqual(digest({"a": "1"}), digest({"b": "1"}))
        self.assertNotEqual(digest({"a": "1", "b": "2"}), digest({"a": "12"}))

    def test_a_nonce_is_good_for_one_run(self):
        """First use wins. A new dispatch that repeats the nonce and the
        inputs has the same name and a higher run id."""
        scene = Scene("work")
        other = ME + 7
        scene.runs[other] = run_info(other, "work.yml", NAMES["work"], created=NOW - timedelta(seconds=5))
        scene.gh.runs_of["work.yml"] = [scene.runs[other], scene.runs[ME]]
        self.assertEqual(scene.check()["kind"], "start", "the first run goes on")
        scene.refused(self, f"already used by run {ME}", run=other)
        # Whatever order GitHub lists them in, and however many copies there are.
        for copy in range(3):
            extra = other + 1 + copy
            scene.runs[extra] = run_info(extra, "work.yml", NAMES["work"], created=NOW)
            scene.gh.runs_of["work.yml"].insert(0, scene.runs[extra])
            scene.refused(self, f"already used by run {ME}", run=extra)
        self.assertEqual(scene.check()["kind"], "start")
        # A run with another name, or from before the line was written, used another start.
        scene = Scene("work")
        scene.gh.runs_of["work.yml"] = [run_info(ME - 5, "work.yml", "work app#7 new a1", created=NOW - timedelta(seconds=20)),
                                         run_info(ME - 9, "work.yml", NAMES["work"], created=WRITTEN - timedelta(minutes=30)), scene.runs[ME]]
        self.assertEqual(scene.check()["kind"], "start")
        # If the list of runs is not whole, nothing is taken on trust.
        scene.gh.runs_whole = False
        scene.refused(self, "too many runs")

    def test_a_line_is_good_on_one_side_only(self):
        """GitHub and the lab's forge each list only their own runs: one line used on both would be two runs."""
        from agentlib import forgestarts
        for workflow in ("work", "review", "schedule"):
            with self.subTest(workflow=workflow):
                scene = Scene(workflow)
                forge = {"AGENT_RUN_PLACE": "forge", "GITHUB_REF_NAME": "main"}     # a run there has its branch from its own variables
                with mock.patch.dict(os.environ, forge):
                    scene.refused(self, "is for a run on GitHub")
                for comment in scene.comments:
                    rows = comment["body"].split("\n")
                    comment["body"] = "\n".join([*rows[:2], forgestarts.row(workflow, forgestarts.words_of(scene.inputs, scene.inputs["nonce"])), *rows[2:]])
                scene.refused(self, "is for a run on the lab's forge")
                with mock.patch.dict(os.environ, forge):
                    scene.check()
                with mock.patch.dict(os.environ, {**forge, "GITHUB_REF_NAME": "merge-queue/try"}):
                    scene.refused(self, "on the default branch")

    def test_a_re_run_of_the_same_run_goes_on(self):
        """"Re-run all jobs" keeps the run's id: the docs promise it for a
        failed model job. A person may re-run as often as they like; a
        workflow's token, a few times."""
        scene = Scene("work")
        for attempt in (1, 2, 3, 9):
            self.assertEqual(scene.check(attempt=attempt)["kind"], "start", attempt)
        for attempt in (1, 2, starts.MAX_BOT_ATTEMPTS):
            self.assertEqual(scene.check(attempt=attempt, rerun_by_bot=True)["kind"], "start", attempt)
        scene.refused(self, "re-run by a workflow's own token", attempt=starts.MAX_BOT_ATTEMPTS + 1, rerun_by_bot=True)
        # Later the same day, still; the next day, no: the planner starts it again if it is still wanted.
        self.assertEqual(scene.check(now=NOW + timedelta(hours=23), attempt=2)["kind"], "start")
        scene.refused(self, "more than 24 hours old", now=NOW + timedelta(hours=25), attempt=2)
        # Also when other runs of the same name have come and gone since.
        scene.gh.runs_of["work.yml"] = [run_info(ME + 40, "work.yml", NAMES["work"], created=NOW + timedelta(hours=1)), scene.runs[ME]]
        self.assertEqual(scene.check(now=NOW + timedelta(hours=2), attempt=2)["kind"], "start")

    def test_a_line_someone_else_wrote_is_refused(self):
        for workflow in ("work", "review", "schedule"):
            for author in (fx.BOT, fx.OWNER, "mallory", ""):
                scene = Scene(workflow)
                for comment in scene.comments:
                    comment["user"] = {"login": author}
                scene.refused(self, "no start line with this run's nonce")
                self.assertEqual(starts.records(scene.comments), [], f"{workflow}: a line by {author or 'nobody'} is no line")

    def test_the_words_of_the_line_must_say_what_its_digest_says(self):
        """The digest binds every input. The fields a person can read in the
        first line are compared as well: a line whose two halves disagree
        starts nothing."""
        for workflow, old, new in (("work", "issue=7 ", "issue=8 "), ("work", "repo=app ", "repo=web "), ("work", "account=2 ", "account=1 "),
                                   ("work", f"task={TASK}", "task=" + "f" * 32), ("work", f"epoch={EPOCH}", "epoch=20261101T000000Z"),
                                   ("review", "pr=12 ", "pr=13 "), ("review", f"sha={SHA}", "sha=" + "b" * 40), ("schedule", "id=morning ", "id=weekly "),
                                   ("schedule", "account=1 ", "account=2 ")):
            scene = Scene(workflow)
            first, rest = scene.comments[0]["body"].split("\n", 1)
            self.assertIn(old, first)
            scene.comments[0]["body"] = first.replace(old, new) + "\n" + rest
            scene.refused(self, "inputs are not the ones its start line was written for")

    def test_a_line_from_a_run_that_is_not_the_planners_is_refused(self):
        """github-actions[bot] is the author of anything any workflow file on
        any branch writes. The line must name a tick run on the default
        branch that was alive when the line was written."""
        long_ago = NOW - timedelta(hours=5)
        for label, tick in (
            ("another workflow", run_info(TICK, "work.yml", "work app#7 new a2", created=NOW - timedelta(minutes=2))),
            ("ci", run_info(TICK, "ci.yml", "CI", created=NOW - timedelta(minutes=2), event="push")),
            ("the heartbeat", run_info(TICK, "heartbeat.yml", "heartbeat", created=NOW - timedelta(minutes=2))),
            ("a tick on a branch", run_info(TICK, "tick.yml", "tick", created=NOW - timedelta(minutes=2), branch="feature")),
            ("a tick started by a push", run_info(TICK, "tick.yml", "tick", created=NOW - timedelta(minutes=2), event="push")),
            ("a tick that ended hours before the line", run_info(TICK, "tick.yml", "tick", created=long_ago, status="completed", updated=long_ago + timedelta(minutes=2))),
            ("a tick that began after the line", run_info(TICK, "tick.yml", "tick", created=NOW + timedelta(hours=1))),
            ("no such run", None),
        ):
            scene = Scene("work", tick=tick)
            if tick is None:
                del scene.runs[TICK]
            scene.refused(self, "not written by a run of the planner")
        # A line that names no run at all.
        scene = Scene("work")
        scene.comments[0]["body"] = scene.comments[0]["body"].replace(f" run={TICK}", "")
        scene.refused(self, "not written by a run of the planner")

    def test_a_start_that_was_taken_back_is_refused(self):
        for workflow in ("work", "review", "schedule"):
            scene = Scene(workflow, fail_dispatch=True)
            nonce = starts.records(scene.comments)[0]["nonce"]
            sent = {k: str(v) for k, v in {"work": {k: WORK[k] for k in ("repo", "issue", "mode", "pr", "attempt", "reason", "runner", "review_runner", "account", "tries",
                                                                             "timeout_minutes", "epoch", "task_hash")},
                                           "review": {k: REVIEW[k] for k in ("repo", "pr", "sha", "runner", "account", "task_hash", "epoch")},
                                           "schedule": {"schedule": "morning", "runner": "acme-lab", "account": 1, "timeout_minutes": 30}}[workflow].items()}
            scene.refused(self, "was taken back", inputs={**sent, "nonce": nonce})
            # Without the cancel line the same inputs would have passed: it is the cancel that refuses.
            scene.gh.comment_map[(fx.CONTROL, 3)] = scene.comments[:1]
            self.assertEqual(scene.check(inputs={**sent, "nonce": nonce})["kind"], "start", workflow)

    def test_a_line_that_is_not_one_line_per_nonce_is_refused(self):
        scene = Scene("work")
        scene.gh.comment_map[(fx.CONTROL, 3)] = scene.comments + [dict(scene.comments[0], id=999)]
        scene.refused(self, "more than one start line")
        # A binding on a line of another kind, or on no line, binds nothing.
        scene = Scene("work")
        second = scene.bodies[0].split("\n")[1]
        for body in (second + "\nno first line", markers.run_marker("stale", "app", 7, EPOCH, run=TICK) + "\n" + second,
                     markers.review_start_marker("app", 12, SHA, TICK) + "\n" + second, scene.bodies[0].replace("\n", "\n\n", 1),
                     "> " + scene.bodies[0], scene.bodies[0].split("\n")[0] + "\n" + second.replace("kind=start", "kind=cancel")):
            scene.gh.comment_map[(fx.CONTROL, 3)] = [fx.comment(body, user=ACTIONS_BOT, at=markers.iso(WRITTEN), id=5)]
            with self.assertRaises(starts.Refused, msg=body):
                scene.check()

    def test_the_run_itself_must_be_a_dispatch_of_that_workflow_on_the_default_branch(self):
        for label, me in (("a branch", run_info(ME, "work.yml", NAMES["work"], branch="feature")), ("another workflow", run_info(ME, "review.yml", NAMES["work"])),
                          ("not a dispatch", run_info(ME, "work.yml", NAMES["work"], event="schedule")), ("unknown", None)):
            scene = Scene("work")
            scene.runs[ME] = me
            scene.refused(self, "not a dispatched run of work.yml on the default branch")
        scene = Scene("work")
        scene.refused(self, "not a dispatched run", run=0)
        with self.assertRaises(starts.Refused):
            starts.check(scene.gh, fx.cfg(), "tick", scene.inputs, ME, NOW)

    def test_a_hand_over_is_a_start_too(self):
        """A work run that hits a usage limit hands the work to another
        account: it writes the hand-over into the ledger, bound the same
        way, and the next run looks it up. The writer must be the work run
        for the same repository and issue."""
        import work
        inputs = {"repo": "app", "issue": 7, "mode": "new", "pr": None, "attempt": 1, "reason": "", "runner": "acme-lab", "review_runner": "acme-lab", "account": 1,
                  "tries": 1, "timeout_minutes": 90, "epoch": EPOCH, "task_hash": TASK, "session_anchor": "github:1475073738#7"}
        control = FakeGitHub()
        old = 9_300_000
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(old)}):
            account, sent = work.next_account(fx.cfg(), control, inputs, 3, NOW)
        self.assertEqual(account, 2)
        self.assertEqual({k: str(v) for k, v in sent.items() if k != "nonce"},
                         {"repo": "app", "issue": "7", "mode": "new", "pr": "", "attempt": "1", "reason": "", "runner": "acme-lab", "review_runner": "acme-lab",
                          "account": "2", "tries": "2", "timeout_minutes": "90", "epoch": EPOCH, "task_hash": TASK,
                          "session_anchor": "github:1475073738#7"}, "the next account's run keeps the session")
        (body,) = [entry[3] for entry in control.did("comment")]
        self.assertEqual(body.split("\n")[0], markers.run_marker("handover", "app", 7, EPOCH, "new", 2, run=old))
        self.assertEqual(body.split("\n")[1], f"<!-- agent-start kind=start workflow=work nonce={sent['nonce']} inputs={starts.inputs_digest(sent)} -->")

        def scene(writer):
            gh = FakeGitHub()
            gh.add_repo(fx.CONTROL)
            gh.state_issue("Runs", 3, [fx.comment(body, user=ACTIONS_BOT, at=markers.iso(WRITTEN), id=1)])
            runs = {old: writer, ME: run_info(ME, "work.yml", "work app#7 new a2")}
            gh.workflow_run = lambda owner, name, run_id: runs.get(run_id)
            gh.runs_of["work.yml"] = [runs[ME]]
            return gh

        dispatched = {k: str(v) for k, v in sent.items()}
        line = starts.check(scene(run_info(old, "work.yml", "work app#7 new a1", created=NOW - timedelta(hours=1))), fx.cfg(), "work", dispatched, ME, NOW)
        self.assertEqual((line["kind"], line["run"]), ("handover", old))
        for label, writer in (("a work run for another issue", run_info(old, "work.yml", "work app#8 new a1", created=NOW - timedelta(hours=1))),
                              ("a work run for another repository", run_info(old, "work.yml", "work web#7 new a1", created=NOW - timedelta(hours=1))),
                              ("the tick", run_info(old, "tick.yml", "tick", created=NOW - timedelta(hours=1))),
                              ("a review run", run_info(old, "review.yml", f"review app#7 {SHA}", created=NOW - timedelta(hours=1))),
                              ("a work run on a branch", run_info(old, "work.yml", "work app#7 new a1", created=NOW - timedelta(hours=1), branch="x"))):
            with self.assertRaises(starts.Refused, msg=label) as caught:
                starts.check(scene(writer), fx.cfg(), "work", dispatched, ME, NOW)
            self.assertIn("not written by a run of the planner", str(caught.exception))
        with self.assertRaises(starts.Refused):
            starts.check(scene(run_info(old, "work.yml", "work app#7 new a1", created=NOW - timedelta(hours=1))), fx.cfg(), "work", {**dispatched, "account": "3"}, ME, NOW)


class Transition(unittest.TestCase):
    """Runs and ticks that were under way when starts began to be bound
    start runs the old way: a plain line, no nonce. Accepted for a while."""

    def legacy(self, workflow="work", written=WRITTEN):
        scene = Scene(workflow, written=written)
        for comment in scene.comments:
            comment["body"] = "\n".join(row for row in comment["body"].split("\n") if not row.startswith("<!-- agent-start "))
        scene.inputs = {k: v for k, v in scene.inputs.items() if k != "nonce"}
        return scene

    def setUp(self):
        self.before = starts.TRANSITION_ENDS - timedelta(hours=6)

    def at(self, moment, workflow="work"):
        return self.legacy(workflow, written=moment - timedelta(seconds=40)), moment

    def test_a_fresh_plain_line_is_accepted_until_the_transition_ends(self):
        for workflow in ("work", "review"):
            scene, now = self.at(self.before, workflow)
            scene.runs[TICK] = run_info(TICK, "tick.yml", "tick", created=now - timedelta(minutes=2), updated=now)
            scene.runs[ME] = run_info(ME, starts.WORKFLOWS[workflow], NAMES[workflow], created=now - timedelta(seconds=30), updated=now)
            scene.gh.runs_of[starts.WORKFLOWS[workflow]] = [scene.runs[ME]]
            line = scene.check(now=now)
            self.assertEqual((line["legacy"], line["nonce"], line["run"]), (True, "", TICK), workflow)
            # Its inputs must still be the ones the line names.
            name, value = ("issue", "8") if workflow == "work" else ("sha", "b" * 40)
            scene.refused(self, "no fresh line", inputs={**scene.inputs, name: value}, now=now)
            # And it is still one line, one run.
            scene.runs[ME + 3] = run_info(ME + 3, starts.WORKFLOWS[workflow], NAMES[workflow], created=now, updated=now)
            scene.gh.runs_of[starts.WORKFLOWS[workflow]].append(scene.runs[ME + 3])
            scene.refused(self, f"already used by run {ME}", run=ME + 3, now=now)
            # Not a stale one, and not after the end.
            scene.refused(self, "no fresh line", now=now + starts.LEGACY_FRESH + timedelta(minutes=2))
        scene, now = self.at(starts.TRANSITION_ENDS + timedelta(minutes=1))
        scene.refused(self, "names no start", now=now)

    def test_schedules_had_no_line_before_so_a_plain_schedule_start_is_refused(self):
        scene, now = self.at(self.before, "schedule")
        scene.refused(self, "no fresh line", now=now)
        # As it really was: a tick from before wrote nothing for a schedule.
        scene.gh.comment_map[(fx.CONTROL, 3)] = []
        scene.refused(self, "no fresh line", now=now)

    def test_a_line_with_a_binding_never_counts_as_a_plain_one(self):
        scene = Scene("work")
        scene.refused(self, "no fresh line", inputs={k: v for k, v in scene.inputs.items() if k != "nonce"}, now=NOW)
        self.assertLess(NOW, starts.TRANSITION_ENDS, "(this test runs inside the transition's time)")

    def test_the_transition_ends_by_itself(self):
        self.assertEqual(markers.iso(starts.TRANSITION_ENDS), "2026-11-30T00:00:00Z")
        self.assertLessEqual(starts.LEGACY_FRESH, timedelta(hours=1))


class Step(unittest.TestCase):
    """scripts/start_check.py, as the first job runs it."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.output = os.path.join(self.dir.name, "output")
        self.summary = os.path.join(self.dir.name, "summary")

    def run_step(self, scene, *arguments, actor=ACTIONS_BOT, rerunner=None, inputs=None, attempt="1", **env):
        variables = {"AGENTS_ENABLED": "true", "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR": actor,
                     "GITHUB_TRIGGERING_ACTOR": actor if rerunner is None else rerunner, "GITHUB_RUN_ID": str(ME), "GITHUB_RUN_ATTEMPT": attempt,
                     "CONTROL_TOKEN": "t", "GITHUB_OUTPUT": self.output, "GITHUB_STEP_SUMMARY": self.summary,
                     "START_INPUTS": json.dumps(scene.inputs if inputs is None else inputs)}
        variables.update(env)
        for path in (self.output, self.summary):
            if os.path.exists(path):
                os.remove(path)
        out = io.StringIO()
        asked = []
        self.slept = []
        with mock.patch.dict(os.environ, variables), mock.patch.object(start_check.config, "load", lambda **kwargs: asked.append(kwargs) or fx.cfg()), \
                mock.patch.object(start_check.runtime, "github_from_env", lambda name: asked.append(name) or scene.gh), \
                mock.patch.object(start_check.runtime, "now", lambda: NOW), contextlib.redirect_stdout(out):
            try:
                code = start_check.main(list(arguments) or [scene.workflow], sleep=self.slept.append)
            except SystemExit as stop:
                code = stop.code
        self.asked = asked

        def read(path):
            if not os.path.exists(path):
                return ""
            with open(path, encoding="utf-8") as handle:
                return handle.read()

        return code, out.getvalue(), read(self.output), read(self.summary)

    def test_a_planned_start_passes_and_says_who_started_it(self):
        for workflow in ("work", "review", "schedule"):
            scene = Scene(workflow)
            code, said, output, summary = self.run_step(scene)
            self.assertEqual((code, output), (0, "start=planned\n"), said)
            self.assertIn(f"Started by the planner: the tick (run {TICK}) wrote this start into the run ledger at {markers.iso(WRITTEN)}.", said)
            self.assertIn("Started by the planner", summary)
            self.assertNotIn("::error::", said)
            self.assertEqual(self.asked, [{"need_timezone": False}, "CONTROL_TOKEN"], "this workflow's own token, and no time zone data: it runs before the runner check")
            self.assertEqual(scene.gh.log, [], "it reads; it writes nothing")

    def test_a_start_the_planner_did_not_write_stops_the_run_here(self):
        scene = Scene("work")
        cases = (
            ({**scene.inputs, "nonce": starts.new_nonce()}, "no start line with this run's nonce"),
            ({**scene.inputs, "issue": "8"}, "inputs are not the ones its start line was written for"),
            ({**scene.inputs, "account": "1"}, "inputs are not the ones"),
            ({**scene.inputs, "runner": "ubuntu-latest"}, "inputs are not the ones"),
        )
        for inputs, words in cases:
            code, said, output, summary = self.run_step(scene, inputs=inputs)
            self.assertEqual((code, output), (1, ""), "no output: the jobs that wait for it do not run")
            self.assertIn("::error::this run was started by a workflow's own token, and not by the planner:", said)
            self.assertIn(words, said)
            self.assertIn("Nothing was done", said)
            self.assertIn("Refused: this run was not started by the planner", summary)
            self.assertEqual(scene.gh.log, [])

    def test_a_line_that_github_does_not_show_yet_is_looked_for_again(self):
        """The line is written before the dispatch, but two of GitHub's
        services are involved. A line that turns up a few seconds late does
        not cost a planned run; every other refusal is final at once."""
        scene = Scene("work")
        line, shown = scene.gh.comment_map[(fx.CONTROL, 3)], []
        real = scene.gh.comments

        def late(owner, name, number, since=None):
            shown.append(len(shown))
            return real(owner, name, number) if len(shown) >= 3 else []

        scene.gh.comments = late
        code, said, output, _ = self.run_step(scene)
        self.assertEqual((code, output, self.slept), (0, "start=planned\n", list(start_check.LOOK_AGAIN_SECONDS)))
        self.assertEqual(said.count("Looking again."), 2)
        # A line that never turns up: refused after the same few looks.
        scene.gh.comments = lambda owner, name, number, since=None: []
        code, said, output, _ = self.run_step(scene)
        self.assertEqual((code, output, self.slept), (1, "", list(start_check.LOOK_AGAIN_SECONDS)))
        self.assertLessEqual(sum(start_check.LOOK_AGAIN_SECONDS), 30)
        # Wrong inputs are not looked at twice.
        scene = Scene("work")
        self.assertEqual(self.run_step(scene, inputs={**scene.inputs, "issue": "8"})[0], 1)
        self.assertEqual(self.slept, [])
        self.assertTrue(line)

    def test_github_not_answering_stops_it_too(self):
        for call in ("issues", "comments", "workflow_runs_since"):
            scene = Scene("work")
            scene.gh.fail[call] = GitHubError(502, "GET", "x", "@bob ::error::boom")
            code, said, output, summary = self.run_step(scene)
            self.assertEqual((code, output), (1, ""), call)
            self.assertIn("the start could not be checked", said)
            self.assertIn("not taken on trust", said)
            self.assertNotIn("@bob", said)
            self.assertEqual(said.count("::error::"), 1)

    def test_a_person_starts_by_hand_without_a_line(self):
        """As documented: `gh workflow run schedule.yml -f schedule=… -f account=1`."""
        for workflow, inputs in (("schedule", {"schedule": "morning", "runner": "acme-lab", "account": "1", "timeout_minutes": "30", "nonce": ""}),
                                 ("work", {k: v for k, v in Scene("work").inputs.items() if k != "nonce"}),
                                 ("review", {"repo": "app", "pr": "12", "sha": SHA, "runner": "acme-lab", "account": "0", "task_hash": "", "epoch": "0", "nonce": ""})):
            scene = Scene(workflow)
            scene.gh.comment_map[(fx.CONTROL, 3)] = []     # no line of the planner's anywhere
            code, said, output, summary = self.run_step(scene, actor=fx.OWNER, inputs=inputs)
            self.assertEqual((code, output), (0, "start=hand\n"), said)
            self.assertIn(f"Started by hand by {fx.OWNER}, not by the planner.", said)
            self.assertIn(f"Started by hand by {fx.OWNER}", summary)
            self.assertEqual(scene.gh.log, [], "this job only reads: the run's last job tells the ledger")
            self.assertEqual(scene.gh.asked_runs, [], "and no line is looked for")
        # Even a nonce that is in the ledger changes nothing for a person: the run is theirs.
        scene = Scene("work")
        self.assertEqual(self.run_step(scene, actor=fx.OWNER)[2], "start=hand\n")
        # A workflow's token re-running a person's run repeats that person's start.
        self.assertEqual(self.run_step(scene, actor=fx.OWNER, rerunner=ACTIONS_BOT, attempt="2")[2], "start=hand\n")
        # A person re-running a run the planner started: the line is still asked for.
        self.assertEqual(self.run_step(scene, rerunner=fx.OWNER, attempt="7")[2], "start=planned\n")
        self.assertEqual(self.run_step(scene, rerunner=fx.OWNER, attempt="7", inputs={**scene.inputs, "issue": "8"})[0], 1)
        self.assertEqual(self.run_step(scene, attempt="7")[0], 1, "a workflow's token re-running it for the seventh time")

    def test_the_ledger_is_told_about_a_hand_start_once(self):
        """By the last job, which has the run's pass: the first only reads (review.py `report`; work.py and schedule.py below)."""
        import review
        inputs = {"repo": "app", "pr": "12", "sha": SHA}
        control = FakeGitHub()
        control.add_repo(fx.CONTROL)

        def told(actor=fx.OWNER, **changes):
            said = io.StringIO()
            with mock.patch.dict(os.environ, {"GITHUB_ACTOR": actor, "GITHUB_RUN_ID": str(ME)}), mock.patch.object(review.runtime, "now", lambda: NOW), \
                    contextlib.redirect_stdout(said):
                review.note_hand_start(control, fx.cfg(), {**inputs, **changes})
            return said.getvalue()
        told()
        ((_, repo, number, body),) = control.did("comment")
        self.assertEqual(body, f"<!-- agent-hand workflow=review by={fx.OWNER} run={ME} -->\nreview app#12 {SHA}: started by hand by {fx.OWNER}, not by the planner")
        # A re-run of the same run adds nothing.
        control.comment_map[(repo, number)] = [fx.comment(body, user=ACTIONS_BOT, at=markers.iso(NOW), id=77)]
        control.log.clear()
        told()
        self.assertEqual(control.did("comment"), [])
        # A hand line is no start: the planner's counts do not see it, and it starts nothing.
        self.assertEqual(markers.run_entries(control.comment_map[(repo, number)], ACTIONS_BOT), [])
        self.assertEqual(starts.records(control.comment_map[(repo, number)]), [])
        told(actor=ACTIONS_BOT)
        self.assertEqual(control.did("comment"), [], "a run the planner started gets no such line")
        # What a person types never becomes a command or a mention in the ledger.
        control.comment_map[(repo, number)] = []
        told(repo="x\n::error::boom @bob <!--")
        body = control.did("comment")[0][3]
        self.assertEqual(len(body.split("\n")), 2)
        self.assertNotIn("@bob", body)
        self.assertEqual(body.count("<!--"), 1)
        # If the ledger cannot be written, the run still goes on: it was a person's to start.
        control.fail["comment"] = GitHubError(403, "POST", "x", "no")
        self.assertIn("::warning::the run ledger was not told", told())
        # The store alone has the lines and this job has no copy of them: the line is written, a re-run's twice.
        with mock.patch.object(starts, "ACTIONS_BOT", ACTIONS_BOT), mock.patch("agentlib.runtime.ledger_comments", side_effect=ledgerread.NoCopy("no copy")), \
                mock.patch("agentlib.ledgerwrite.append") as append:
            self.assertTrue(starts.record_hand(control, fx.cfg(), "review", "review app#12", fx.OWNER, ME, NOW))
        self.assertEqual(append.call_count, 1)

    def test_work_and_schedule_tell_the_ledger_in_their_last_job(self):
        import work
        control = FakeGitHub()
        control.add_repo(fx.CONTROL)
        with mock.patch.dict(os.environ, {"GITHUB_ACTOR": fx.OWNER, "GITHUB_RUN_ID": str(ME)}), contextlib.redirect_stdout(io.StringIO()):
            work.note_hand_start(control, fx.cfg(), "work", "work app#7 new a2", NOW)
        self.assertEqual([entry[3] for entry in control.did("comment")],
                         [f"<!-- agent-hand workflow=work by={fx.OWNER} run={ME} -->\nwork app#7 new a2: started by hand by {fx.OWNER}, not by the planner"])
        control.log.clear()
        with mock.patch.dict(os.environ, {"GITHUB_ACTOR": ACTIONS_BOT, "GITHUB_RUN_ID": str(ME)}):
            work.note_hand_start(control, fx.cfg(), "work", "work app#7 new a2", NOW)
        self.assertEqual(control.log, [], "a run the planner started gets no such line")
        with open(os.path.join(config.repo_root(), "scripts", "schedule.py"), encoding="utf-8") as handle:
            self.assertIn('starts.record_hand(control, cfg, "schedule", markers.schedule_run_name(schedule.id), login, runtime.run_id(), now)', handle.read())

    def test_who_may_start_at_all_and_what_the_step_needs(self):
        scene = Scene("work")
        for change, words in (({"actor": "mallory"}, "may not start this workflow"), ({"rerunner": "mallory"}, "may not start this workflow"),
                              ({"AGENTS_ENABLED": "false"}, "switched off"), ({"GITHUB_REPOSITORY": "someone/else"}, "business.yml describes"),
                              ({"START_INPUTS": ""}, "START_INPUTS is missing"), ({"START_INPUTS": "[1]"}, "not the run's inputs"),
                              ({"START_INPUTS": "{not json"}, "not the run's inputs"), ({"START_INPUTS": '{"repo": {"a": 1}}'}, "not the run's inputs"),
                              ({"START_INPUTS": "x" * 30000}, "START_INPUTS is missing")):
            code, said, output, _ = self.run_step(scene, **change)
            self.assertEqual((code, output), (1, ""), change)
            self.assertIn(words, said)
        for arguments in (["tick"], ["work", "review"], ["--record-hand"], ["Work"]):
            code, said, output, _ = self.run_step(scene, *arguments)
            self.assertEqual((code, output), (2, ""), arguments)


if __name__ == "__main__":
    unittest.main()
