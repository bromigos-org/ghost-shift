"""Fix rounds inside one work run (docs/how-it-works.md, "Fix rounds").

When the gate asks for changes on commits that passed every check, the same
attempt goes on: the finish job starts the next round at once, the author
fixes the reviewer's findings on top of its own commits, every check runs
again, and the gate reviews again, told what it asked for and what changed
since. At most `review_fix_rounds` rounds, inside the time limit; the
attempt counts once.

The replays at the end take the three first real tickets that burned whole
attempts on one small note each (tests/fixtures/rounds/cases.json) through
every step of a work run with real git: prepare, the agent's job, collect,
verify, review, finish, and the next round's prepare from the archive the
round before kept.
"""

import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import CONTROL, EPOCH, NOW, SHA, SHA2, TIP, FakeGitHub

import work
from agentlib import handoff, markers, planner, receipt, reviewcap, runtime, scopeplan, starts, verdict
from agentlib.github import ACTIONS_BOT

import review as reviewing
import act

REAL_PATH = os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")
BASE_ENV = {"PATH": REAL_PATH, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "HOME": "/nonexistent"}
GIT_ENV = dict(BASE_ENV, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
ARCHIVE = "a" * 64
CONTRACT = "c" * 64
TASK = markers.task_hash("Parser crashes on empty input", "Body text.")
ENV = {
    "AGENTS_ENABLED": "true", "GITHUB_REPOSITORY": "acme/control", "AGENT_ACCOUNT_COUNT": "2", "AGENT_BOT_USER_ID": "123",
    "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR": ACTIONS_BOT, "GITHUB_TRIGGERING_ACTOR": ACTIONS_BOT,
    "IN_REPO": "app", "IN_ISSUE": "7", "IN_MODE": "new", "IN_PR": "", "IN_ATTEMPT": "1", "IN_REASON": "", "IN_RUNNER": "acme-lab",
    "IN_REVIEW_RUNNER": "acme-lab", "IN_ACCOUNT": "1", "IN_TRIES": "1", "IN_TIMEOUT_MINUTES": "90", "IN_EPOCH": EPOCH, "IN_TASK_HASH": TASK, "PATH": REAL_PATH,
    "LEAD_SCOPE": "none",
}

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "rounds", "cases.json"), encoding="utf-8") as _handle:
    CASES = {case["id"]: case for case in json.load(_handle)["cases"]}


def prior(runs=(501,), artifact=5011, archive=ARCHIVE, head=SHA, base=SHA2, contract=CONTRACT) -> str:
    return work.prior_text(list(runs), artifact, archive, head, base, contract)


class Ledgers(FakeGitHub):
    """A control repository whose ledgers read back what was written to
    them, as GitHub's do."""

    def comment(self, owner, name, number, body):
        result = super().comment(owner, name, number, body)
        if name == CONTROL:
            written = self.comment_map.setdefault((name, number), [])
            written.append({"id": 9000 + len(written), "body": body, "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW)})
        return result


class Inputs(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("sys.stdout", new_callable=io.StringIO)
        patcher.start()
        self.addCleanup(patcher.stop)

    def read(self, **over):
        with mock.patch.dict(os.environ, dict(ENV, **over), clear=True):
            return work.read_inputs(fx.cfg(), 2)

    def test_a_first_round_has_no_prior_and_a_fix_round_needs_one(self):
        self.assertEqual((self.read()["round"], self.read()["prior"]), (1, ""))
        self.assertEqual((self.read(IN_ROUND="2", IN_PRIOR=prior())["round"]), 2)
        self.assertEqual(self.read(IN_ROUND="3", IN_PRIOR=prior(runs=(501, 502)))["prior"], prior(runs=(501, 502)))
        for bad in ({"IN_ROUND": "0"}, {"IN_ROUND": "7"}, {"IN_ROUND": "two"}, {"IN_ROUND": "2"}, {"IN_PRIOR": prior()},
                    {"IN_ROUND": "3", "IN_PRIOR": prior()}, {"IN_ROUND": "2", "IN_PRIOR": prior(runs=(501, 502))},
                    {"IN_ROUND": "2", "IN_PRIOR": prior().replace(".", ";", 1)}, {"IN_ROUND": "2", "IN_PRIOR": prior() + " ; id"}):
            with self.assertRaises(SystemExit, msg=bad):
                self.read(**bad)

    def test_prior_reads_back_what_was_written(self):
        parsed = work.parse_prior(prior(runs=(501, 502), contract="none"))
        self.assertEqual(parsed, {"runs": [501, 502], "run": 502, "artifact": 5011, "sha256": ARCHIVE, "head": SHA, "base": SHA2, "contract": "none", "session": None})
        kept = {"artifact": 7001, "sha256": "e" * 64}
        self.assertEqual(work.parse_prior(work.prior_text([501], 5011, ARCHIVE, SHA, SHA2, "none", kept))["session"], kept, "the writer's session rides along")
        with self.assertRaises(ValueError):
            work.prior_text([1, 2, 3, 4, 5, 6], 1, ARCHIVE, SHA, SHA2, "none")
        self.assertEqual(work.contract_digest(""), "none")

    def test_a_round_that_hands_over_to_another_account_stays_the_same_round(self):
        inputs = self.read(IN_ROUND="2", IN_PRIOR=prior())
        moved = work.handover_inputs(inputs, 2)
        self.assertEqual((moved["round"], moved["prior"], moved["account"], moved["tries"]), (2, prior(), 2, 2))
        self.assertNotIn("round", work.handover_inputs(self.read(), 2), "a first round sends no round, as the tick does not")


class LedgerKinds(unittest.TestCase):
    def test_a_round_line_names_its_round_and_counts_as_no_start(self):
        line = markers.run_marker("round", "app", 7, EPOCH, "new", 1, run=501, round_=2)
        self.assertEqual(line, f"<!-- agent-run kind=round repo=app issue=7 epoch={EPOCH} mode=new account=1 run=501 round=2 -->")
        self.assertIn(" round=2 ", markers.run_marker("cancel", "app", 7, EPOCH, run=501, round_=2))
        for bad in ({"kind": "round"}, {"kind": "start", "round_": 2}, {"kind": "handover", "round_": 2}):
            with self.assertRaises(ValueError):
                markers.run_marker(bad["kind"], "app", 7, EPOCH, "new", 1, run=501, round_=bad.get("round_", 0))
        (entry,) = markers.run_entries([fx.comment(line, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((entry["kind"], entry["round"], entry["run"]), ("round", 2, 501))
        item = markers.WorkItem([dict(entry), *markers.run_entries([fx.started("app", 7)], ACTIONS_BOT)])
        self.assertEqual((len(item.starts), len(item.rounds)), (1, 1))

    def test_a_verdict_line_records_its_round(self):
        result = verdict.evaluate(fx.answer("request_changes", "low", ["Strengthen the test."]), "ok", "", changed=fx.CHANGED)
        body = verdict.render_ledger_comment(result, "app", 7, SHA, "gate", "", TIP, 501, 2)
        self.assertIn(" round=2 ", body.split("\n")[0])
        (entry,) = markers.ledger_entries([fx.comment(body, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((entry.round, entry.run, entry.reasons), (2, 501, ["Strengthen the test."]))


def planner_with(run_lines, review_lines, runs=(501, 502, 503)):
    """A planner that knows only these ledger lines, and these work runs as
    runs that check out (with the tick's)."""
    plan = planner._Planner.__new__(planner._Planner)
    plan.cfg = fx.cfg()
    plan.gh = FakeGitHub()
    plan.scope_reads = scopeplan.Reads(plan.gh, plan.cfg)
    plan._verdict_scopes = {}
    plan.run_lines = markers.run_entries(run_lines, ACTIONS_BOT)
    plan.review_lines = markers.ledger_entries(review_lines, ACTIONS_BOT)
    plan.work_runs = {}
    plan.run_ok = lambda run_id, files, match=None, at=None: run_id in set(runs) | {fx.TICK_RUN}
    return plan


class Counting(unittest.TestCase):
    """The planner counts attempts, not rounds."""

    def planner_with(self, run_lines, review_lines):
        return planner_with(run_lines, review_lines)

    def round_line(self, run, number):
        return fx.comment(markers.run_marker("round", "app", 7, EPOCH, "new", 1, run=run, round_=number), user=ACTIONS_BOT)

    def test_a_rejection_its_run_answered_with_a_fix_round_is_not_an_attempt_turned_down(self):
        reviews = [fx.ledger("app", 7, SHA, "request_changes", "low", run=501), fx.ledger("app", 7, SHA2, "request_changes", "medium", run=502),
                   fx.ledger("app", 7, TIP, "request_changes", "medium", run=503)]
        rounds = [fx.started("app", 7), self.round_line(501, 2), self.round_line(502, 3)]
        plan = self.planner_with(rounds, reviews)
        self.assertEqual(plan.rejections("app", 7, None), 1, "three reviews in one attempt: the last one counts, once")
        self.assertEqual(plan.continued_runs("app", 7), {501, 502})
        self.assertEqual(self.planner_with([fx.started("app", 7)], reviews).rejections("app", 7, None), 3, "without round lines every rejection counts, as before")
        # A round line another issue's run wrote excuses nothing here.
        other = fx.comment(markers.run_marker("round", "app", 8, EPOCH, "new", 1, run=501, round_=2), user=ACTIONS_BOT)
        self.assertEqual(self.planner_with([fx.started("app", 7), other], reviews).rejections("app", 7, None), 3)

    def test_a_round_whose_dispatch_failed_is_taken_back_and_its_rejection_counts(self):
        reviews = [fx.ledger("app", 7, SHA, "request_changes", "low", run=501)]
        cancel = fx.comment(markers.run_marker("cancel", "app", 7, EPOCH, run=501, round_=2), user=ACTIONS_BOT)
        plan = self.planner_with([fx.started("app", 7), self.round_line(501, 2), cancel], reviews)
        self.assertEqual(plan.continued_runs("app", 7), set())
        self.assertEqual(plan.rejections("app", 7, None), 1)
        item = plan.item("app", 7, EPOCH)
        self.assertEqual((len(item.starts), len(item.rounds)), (1, 0), "a round's cancel takes back that round, never a start")
        # A cancel for another round, or by another run, takes back nothing.
        for other in (markers.run_marker("cancel", "app", 7, EPOCH, run=501, round_=3), markers.run_marker("cancel", "app", 7, EPOCH, run=502, round_=2)):
            plan = self.planner_with([fx.started("app", 7), self.round_line(501, 2), fx.comment(other, user=ACTIONS_BOT)], reviews)
            self.assertEqual(plan.rejections("app", 7, None), 0, other)

    def test_rounds_are_runs_the_ledger_explains(self):
        plan = self.planner_with([fx.started("app", 7), self.round_line(501, 2), self.round_line(502, 3)], [])
        item = plan.item("app", 7, EPOCH)
        plan.work_runs = {("app", 7): [NOW, NOW, NOW]}
        self.assertFalse(plan.ledger_gap("app", 7, item, None), "a start and two rounds explain three work runs")
        plan.work_runs = {("app", 7): [NOW, NOW, NOW, NOW]}
        self.assertTrue(plan.ledger_gap("app", 7, item, None))
        self.assertEqual(len(item.starts), 1, "the attempt is one start, whatever its rounds")

    def test_a_refunded_start_explains_its_run(self):
        # bromigOS#294, 1 Dec 2026: one start, its refund (the broker restarted
        # under the run), one work run. The ledger is whole.
        refund = fx.comment(markers.run_marker("refund", "app", 7, EPOCH, run=501), user=ACTIONS_BOT)
        plan = self.planner_with([fx.started("app", 7), refund], [])
        item = plan.item("app", 7, EPOCH)
        self.assertEqual((len(item.starts), item.refunds), (0, 1))
        plan.work_runs = {("app", 7): [NOW]}
        self.assertFalse(plan.ledger_gap("app", 7, item, None), "the refunded start's run")
        plan.work_runs = {("app", 7): [NOW, NOW]}
        self.assertTrue(plan.ledger_gap("app", 7, item, None), "a second run no line explains")
        cancel = fx.comment(markers.run_marker("cancel", "app", 7, EPOCH, run=501), user=ACTIONS_BOT)
        plan = self.planner_with([fx.started("app", 7), cancel], [])
        plan.work_runs = {("app", 7): [NOW]}
        self.assertTrue(plan.ledger_gap("app", 7, plan.item("app", 7, EPOCH), None), "a cancelled dispatch never ran")


class TheRoundsStartCheck(unittest.TestCase):
    """A round's run passes the first step only with the line the finish job
    of the round before wrote for exactly its dispatch."""

    def test_a_round_line_by_the_work_run_of_the_same_issue_starts_exactly_one_run(self):
        writer = fx.register(7701, "work.yml", "work app#7 new a1", created=markers.iso(NOW), status="in_progress")
        me = fx.register(7702, "work.yml", "work app#7 new a1", created=markers.iso(NOW), status="in_progress")
        inputs = {"repo": "app", "issue": "7", "mode": "new", "pr": "", "attempt": "1", "reason": "", "runner": "acme-lab", "review_runner": "acme-lab",
                  "account": "1", "tries": "1", "timeout_minutes": "60", "epoch": EPOCH, "task_hash": TASK, "session_anchor": "", "round": "2", "prior": prior()}
        nonce = starts.new_nonce()
        line = starts.stamped(markers.run_marker("round", "app", 7, EPOCH, "new", 1, run=writer, round_=2), "work", nonce, inputs, "note")
        gh = FakeGitHub()
        gh.add_repo(CONTROL)
        gh.state_issue("Runs", 3, [fx.comment(line, user=ACTIONS_BOT, at=markers.iso(NOW))])
        gh.runs_of["work.yml"] = [fx.RUN_INFOS[me]]
        found = starts.check(gh, fx.cfg(), "work", dict(inputs, nonce=nonce), me, NOW)
        self.assertEqual((found["kind"], found["run"]), ("round", writer))
        with self.assertRaises(starts.Refused):
            starts.check(gh, fx.cfg(), "work", dict(inputs, nonce=nonce, prior=prior(artifact=6)), me, NOW)
        # Written by a work run for another issue: refused.
        other = fx.register(7703, "work.yml", "work app#8 new a1", created=markers.iso(NOW), status="in_progress")
        gh.comment_map[(CONTROL, 3)] = [fx.comment(starts.stamped(markers.run_marker("round", "app", 7, EPOCH, "new", 1, run=other, round_=2), "work", nonce, inputs, "x"),
                                                   user=ACTIONS_BOT, at=markers.iso(NOW))]
        with self.assertRaises(starts.Refused):
            starts.check(gh, fx.cfg(), "work", dict(inputs, nonce=nonce), me, NOW)


class ReviewPrompt(unittest.TestCase):
    """The re-review: what it asked for, what changed, and the convergence
    rule, for each of the three real cases."""

    def build(self, case, previous):
        return reviewing.build_prompt(fx.cfg(), "app", "Proposed change.", "#7", "title", "body", case["issue"]["title"], case["issue"]["body"],
                                      "diff --git a/x b/x\n+whole change\n", ["a fact"], acceptance="contract", previous=previous,
                                      delta="diff --git a/x b/x\n+what changed this round\n", round_no=1, rounds=2)

    def test_prior_findings_preserve_long_commands_and_significant_whitespace(self):
        reason = "Check the original command:\r\n\t" + "x" * 650 + "\nrg '  image:  ' charts/service/values.yaml\n"
        text = self.build(next(iter(CASES.values())), [reason])
        block = text.partition("BEGIN YOUR FINDINGS LAST ROUND")[2].partition("END YOUR FINDINGS LAST ROUND")[0]
        self.assertIn(reason.encode(), block.encode())

    def test_the_rubric_has_the_re_review_rule_only_in_a_fix_round(self):
        for case in CASES.values():
            findings = case["rounds"][0]["gate"]["reasons"]
            text = self.build(case, findings)
            rule = text.partition("## This is a re-review: fix round 1 of 2")[2].partition("Proposed change.")[0]
            self.assertTrue(rule, case["id"])
            for needed in ("Your findings from last round first", "never holds the change", "files it as a follow-up ticket",
                           "`[prior]`", "`[new]`", "approve"):
                self.assertIn(needed, rule, (case["id"], needed))
            mine = text.partition("BEGIN YOUR FINDINGS LAST ROUND")[2].partition("END YOUR FINDINGS LAST ROUND")[0]
            for reason in findings:
                self.assertIn(prompts_one_line(reason)[:60], mine, case["id"])
            changed = text.partition("BEGIN CHANGES SINCE LAST ROUND")[2].partition("END CHANGES SINCE LAST ROUND")[0]
            self.assertIn("+what changed this round", changed)
            self.assertLess(text.index("BEGIN YOUR FINDINGS LAST ROUND"), text.index("BEGIN DIFF"), "the findings come before the whole change")
            # The findings are data, in a tagged block like the rest.
            self.assertEqual(len(set(re.findall(r"----- BEGIN (?:YOUR FINDINGS LAST ROUND|DIFF|ISSUE BODY) ([0-9a-f]{32}) -----", text))), 1)
            first = self.build(case, None)
            self.assertNotIn("re-review", first)
            self.assertNotIn("YOUR FINDINGS LAST ROUND", first)


def prompts_one_line(text):
    from agentlib import prompts
    return prompts.one_line(text, 600)


# ------------------------------------------------------------------ replays

def sh(cwd, *args, env=None):
    return subprocess.run(["git", *args], cwd=cwd, env=env or GIT_ENV, check=True, capture_output=True, text=True).stdout.strip()


class Replay(unittest.TestCase):
    """One case of cases.json through every step of the work runs of one
    attempt, each job on a machine (a directory) of its own, handing over
    only what the workflow hands over: the job outputs and the artifacts."""

    CASE = ""

    def setUp(self):
        self.case = CASES[self.CASE]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.gh, self.control = FakeGitHub(), Ledgers()
        self.gh.add_repo("app")
        self.gh.items["app"] = [dict(fx.issue(7, ("agent-ready", "agent-working"), title=self.case["issue"]["title"]), body=self.case["issue"]["body"])]
        self.task = markers.task_hash(self.case["issue"]["title"], self.case["issue"]["body"])
        self.remote()
        self.outputs = {}
        self.round_no = 0
        self.started = None
        self.prompts = {"author": [], "gate": []}
        # Limits a test sets apart from fx.cfg's (a third round needs `max_findings_rounds` 3).
        self.limits = {}
        # Opt-in (FixRoundSessionArtifacts): the run's artifacts as GitHub keeps
        # them, {run: {artifact id: path}}, so a step that removes them is felt
        # by the next round's fetch; and the author's session, as Claude Code keeps it.
        self.artifacts = None
        self.resumed_from: list[str] = []
        patches = [
            mock.patch.object(work.config, "load", lambda path=None, need_timezone=True: fx.cfg(**self.limits)),
            mock.patch.object(runtime, "github_from_env", lambda name: self.gh if name == "GH_TOKEN" else self.control),
            mock.patch.object(runtime, "summary", lambda text: None),
            mock.patch.object(runtime, "set_output", lambda name, value: self.outputs.__setitem__(name, value)),
            mock.patch.object(runtime, "now", lambda: NOW),
            mock.patch.object(work, "remote_url", lambda cfg, repo: self.url),
            # The steps that read the control repository's ledgers with a
            # client of their own (the earlier rejection, a fix run's contract).
            mock.patch.object(work, "GitHub", lambda *args, **kwargs: self.control),
            mock.patch.object(work.claude_cli, "ensure_cli", lambda version, sha, dest: "/cli/claude"),
            mock.patch.object(work.claude_cli, "run_print", self.author),
            mock.patch.object(work.reviewing, "gate_review", self.gate),
            # The stand-in check's model (agentlib/standins.py): what the round's `standins` says, else nothing to send back.
            mock.patch.object(work.reviewing, "ask_standins", self.standins),
            # The company's decision records come from the control repository's
            # checkout only on its default branch (work.company_decisions): none
            # here, whatever branch and checkout the tests run in.
            mock.patch.object(work, "company_decisions", lambda root=None: ([], "")),
            mock.patch("sys.stdout", new_callable=io.StringIO),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def remote(self):
        seed = os.path.join(self.tmp.name, "seed")
        self.bare = os.path.join(self.tmp.name, "remote.git")
        sh(self.tmp.name, "init", "-q", "--bare", self.bare)
        sh(self.tmp.name, "init", "-q", "-b", "main", seed)
        files = {".github/workflows/ci.yml": "name: ci\n", **self.case["base"]}
        for path, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(seed, path)), exist_ok=True)
            with open(os.path.join(seed, path), "w") as handle:
                handle.write(text)
        sh(seed, "add", "-A")
        sh(seed, "commit", "-q", "-m", "seed")
        sh(seed, "push", "-q", self.bare, "main")
        self.url = f"file://{self.bare}"

    # -- the two models ----------------------------------------------------
    def author(self, binary, prompt_text, **kwargs):
        """The agent: what cases.json says it does in this round."""
        self.prompts["author"].append(prompt_text)
        step = self.case["rounds"][self.round_no - 1]["author"]
        checkout, out = kwargs["workdir"], kwargs["extra_env"]["AGENT_OUT"]
        for path, text in step.get("files", {}).items():
            os.makedirs(os.path.dirname(os.path.join(checkout, path)), exist_ok=True)
            with open(os.path.join(checkout, path), "w") as handle:
                handle.write(text)
        if step.get("files"):
            sh(checkout, "add", "-A", env=BASE_ENV)
            sh(checkout, "commit", "-q", "-m", f"Round {self.round_no}", env=BASE_ENV)
        for name, text in step.get("out", {}).items():
            with open(os.path.join(out, name), "w") as handle:
                handle.write(text)
        for message in step.get("session", []):
            # What the CLI streams as it works (agentlib/claims.py reads its checks and edits).
            kwargs["on_message"](message)
        if self.artifacts is None:
            return {"ok": True, "text": "done", "turns": 12, "subtype": "success", "limited": False, "error": ""}
        # The conversation, where Claude Code keeps it under the run's HOME;
        # a resumed round forks it under a new id.
        self.resumed_from.append(kwargs.get("resume") or "")
        session = f"0b6c1f7e-2d3a-4e5f-8a9b-1c2d3e4f5a{self.round_no:02x}"
        folder = os.path.join(kwargs["home"], ".claude", "projects", "-work-repo")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, f"{session}.jsonl"), "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "user", "message": f"round {self.round_no}"}) + "\n")
        return {"ok": True, "text": "done", "turns": 12, "subtype": "success", "limited": False, "error": "", "session_id": session}

    def standins(self, cfg, prompt_text, key):
        """The stand-in check's model: the round's `standins` answer, as JSON."""
        self.prompts.setdefault("standins", []).append(prompt_text)
        answer = self.case["rounds"][self.round_no - 1].get("standins")
        return json.dumps(answer) if answer is not None else ""

    def gate(self, cfg, prompt_text, key, family=None, addressed=()):
        """The gate: answers as the real one did, covering exactly the files
        the prompt lists."""
        self.prompts["gate"].append(prompt_text)
        answer = self.case["rounds"][self.round_no - 1]["gate"]
        reviewing.LAST_WAIT_SECONDS = float(answer.get("waited", 0))
        if answer.get("verdict") == "unavailable":
            return "error", "no gate model could serve (big-model: the gateway answered HTTP 503)", ""
        changed = prompt_text.partition("----- BEGIN CHANGED FILES")[2].partition("\n", )[2].partition("----- END CHANGED FILES")[0].strip().splitlines()
        return "ok", "", json.dumps({"verdict": answer["verdict"], "reasons": answer["reasons"], "risk": answer["risk"], "reviewed_paths": changed,
                                     "omitted_paths": [], "complete": True, "limitations": [], **({"out_of_scope": answer["out_of_scope"]} if answer.get("out_of_scope") else {}),
                                     **({"classes": answer["classes"]} if answer.get("classes") else {})})

    # -- the jobs ----------------------------------------------------------
    def job(self, run, name, inputs, step, **env):
        machine = self.agent_machine(run) if name == "agent" else os.path.join(self.tmp.name, str(run), name)
        os.makedirs(machine, exist_ok=True)
        values = dict(ENV, RUNNER_TEMP=machine, GITHUB_RUN_ID=str(run), GITHUB_REF_NAME="main", IN_TASK_HASH=self.task,
                      RUN_URL=f"https://github.com/acme/control/actions/runs/{run}", GH_TOKEN="a-token", CONTROL_TOKEN="control-token")
        values.update({f"IN_{key.upper()}": str(value) for key, value in inputs.items() if key != "nonce"})
        values.update(env)
        self.outputs = {}
        with mock.patch.dict(os.environ, values, clear=True):
            self.assertEqual(getattr(work, step)(), 0, f"{name}: {step}")
        return machine, dict(self.outputs)

    def agent_machine(self, run) -> str:
        """The agent job's machine. With the artifacts modelled, every round's
        agent job runs at the same paths, as GitHub's runners do (the writer's
        session is bound to its working directory)."""
        return os.path.join(self.tmp.name, str(run), "agent") if self.artifacts is None else os.path.join(self.tmp.name, "agent-machine")

    def one_run(self, run, inputs, kept=None, author_token="claude-token"):
        """prepare, agent, verify, review, finish: returns (the dispatched
        inputs of the next round or None, the agent's archive)."""
        self.round_no += 1
        fx.register(run, "work.yml", f"work app#7 {inputs['mode']} a{inputs['account']}", created=markers.iso(NOW), status="in_progress")
        prep_dir = os.path.join(self.tmp.name, str(run), "prepare")
        if kept:
            # The step "Fetch the earlier round's commits": that run's
            # artifact, by its id.
            os.makedirs(os.path.join(prep_dir, "prior"), exist_ok=True)
            shutil.copy(kept, os.path.join(prep_dir, "prior", "agent-out.tar"))
        _m, pre = self.job(run, "prepare", inputs, "preflight")
        if self.artifacts is not None and pre.get("prior_run"):
            # The steps "Fetch the earlier round's commits" and "Fetch the writer's
            # session": by id from that run, only what GitHub still holds.
            held = self.artifacts.get(int(pre["prior_run"]), {})
            for wanted, folder, file in ((pre.get("prior_artifact"), "prior", "agent-out.tar"), (pre.get("prior_session"), "prior-session", work.SESSION_TAR)):
                if wanted and int(wanted) in held:
                    os.makedirs(os.path.join(prep_dir, folder), exist_ok=True)
                    shutil.copy(held[int(wanted)], os.path.join(prep_dir, folder, file))
        _m, prep = self.job(run, "prepare", inputs, "prepare")
        self.assertEqual(prep["status"], "ready")
        if kept:
            self.assertEqual((pre["prior_run"], pre["prior_artifact"]), tuple(str(v) for v in (work.parse_prior(inputs["prior"])["run"], work.parse_prior(inputs["prior"])["artifact"])))
        # The agent's job: the archive by id, its hash checked, unpacked.
        agent_dir = self.agent_machine(run)
        if self.artifacts is not None:
            shutil.rmtree(agent_dir, ignore_errors=True)
        os.makedirs(agent_dir, exist_ok=True)
        tar = os.path.join(prep_dir, "agent-in.tar")
        self.assertEqual(handoff.sha256(tar), prep["in_sha256"])
        handoff.unpack(tar, os.path.join(agent_dir, "agent-area"))
        if prep.get("session_sha256"):
            # "Hand the writer's session to the agent job", its hash checked there.
            self.assertEqual(handoff.sha256(os.path.join(prep_dir, work.SESSION_IN)), prep["session_sha256"])
            shutil.copy(os.path.join(prep_dir, work.SESSION_IN), os.path.join(agent_dir, work.SESSION_IN))
        self.job(run, "agent", inputs, "run", CLAUDE_CODE_OAUTH_TOKEN=author_token, WORK_GATEWAY_KEY=author_token, REVIEW_ONLY=prep.get("review_only", "false"), SESSION_WHY=prep.get("session_why", ""))
        self.job(run, "agent", inputs, "collect", BASE_SHA=prep["base_sha"])
        archive = os.path.join(agent_dir, "agent-out.tar")
        artifact_id = run * 10 + 1
        session_tar, session_id = os.path.join(agent_dir, work.SESSION_TAR), ""
        if self.artifacts is not None:
            # What the agent job uploaded, out of its machine (the next round's runs there).
            os.makedirs(os.path.join(self.tmp.name, str(run), "uploaded"), exist_ok=True)
            archive = shutil.copy(archive, os.path.join(self.tmp.name, str(run), "uploaded", "agent-out.tar"))
            if os.path.isfile(session_tar):
                session_tar = shutil.copy(session_tar, os.path.join(self.tmp.name, str(run), "uploaded", work.SESSION_TAR))
            self.artifacts[run] = {artifact_id: archive}
            if os.path.isfile(session_tar):
                session_id = str(run * 10 + 2)
                self.artifacts[run][int(session_id)] = session_tar
                # The finish job's "Fetch the writer's session", by that id.
                os.makedirs(os.path.join(self.tmp.name, str(run), "finish", "kept-session"), exist_ok=True)
                shutil.copy(session_tar, os.path.join(self.tmp.name, str(run), "finish", "kept-session", work.SESSION_TAR))
        common = {"PREPARE_STATUS": "ready", "BASE_SHA": prep["base_sha"], "LEAD_SCOPE": prep["lead_scope"], "ROUND_CONTRACT": prep.get("round_contract", "")}
        verify_dir, ver = self.job(run, "verify", inputs, "verify", HANDOFF_TAR=archive, **common)
        self.assertEqual(ver["state"], "review", ver.get("reason"))
        review_tar = os.path.join(verify_dir, "review-in.tar")
        # The gate's job: its workflow step unpacks the prompt after the hash
        # matched; work.py gate asks the models and hands its verdict on.
        gate_dir = os.path.join(self.tmp.name, str(run), "gate")
        self.assertTrue(handoff.unpack_verified(review_tar, ver["prompt_sha256"], os.path.join(gate_dir, "review-area")))
        _g, gated = self.job(run, "gate", inputs, "gate", REVIEW_GATEWAY_KEY="gateway-key")
        _m, rev = self.job(run, "review", inputs, "review", GATE_RESULT="success", GATE_TAR=os.path.join(gate_dir, "gate-out.tar"), GATE_SHA256=gated["out_sha256"],
                           SECOND=ver["second"], VERIFIED_HEAD=ver["head_sha"], VERIFIED_BASE=ver["base_tip"])
        before = len(self.control.did("dispatch"))
        self.job(run, "finish", inputs, "finish", HANDOFF_TAR=archive, HANDOFF_SHA256=ver["handoff_sha256"], PREPARE_MEGABYTES="1",
                 STARTED=str(self.started or int(time.time())), STARTED_ISO=markers.iso(NOW), AGENT_RESULT="success", AGENT_OUT_ID=str(artifact_id),
                 AGENT_SESSION_ID=session_id,
                 VERIFY_RESULT="success", VERIFY_STATE=ver["state"], VERIFY_REASON=ver.get("reason", ""), VERIFICATION=ver.get("verification", ""),
                 VERIFIED_HEAD=ver["head_sha"], VERIFIED_BASE=ver["base_tip"], REVIEW_RESULT="success", REVIEW_STATE=rev["state"],
                 REVIEW_STRIKES=rev.get("strikes", ""), REVIEW_WAITED=rev.get("waited", ""), CLAUDE_RESULT="skipped", CHANGED_PATHS_SHA256=ver["paths_sha256"], CHANGED_PATHS_COUNT=ver["paths_count"],
                 **common)
        dispatched = self.control.did("dispatch")[before:]
        self.assertLessEqual(len(dispatched), 1)
        return (dict(dispatched[0][3]) if dispatched else None), archive, ver

    def first_inputs(self):
        return {"repo": "app", "issue": 7, "mode": "new", "pr": "", "attempt": 1, "reason": "", "runner": "acme-lab", "review_runner": "acme-lab",
                "account": 1, "tries": 1, "timeout_minutes": 90, "epoch": EPOCH, "task_hash": self.task, "session_anchor": ""}

    def replay(self):
        """Every round of the attempt; returns what each round's verify saw."""
        inputs, kept, seen, run = self.first_inputs(), None, [], 600
        while inputs is not None:
            run += 1
            inputs, kept, ver = self.one_run(run, inputs, kept)
            seen.append(ver)
            if inputs is not None:
                self.assertTrue(starts.check(self.control_for_check(run + 1, inputs), fx.cfg(), "work", inputs, run + 1, NOW), "the next round would pass its start check")
        return seen

    def control_for_check(self, me, inputs):
        """The control repository as the next round's first step sees it."""
        fx.register(me, "work.yml", f"work app#7 {inputs['mode']} a{inputs['account']}", created=markers.iso(NOW), status="in_progress")
        self.control.repos = [r for r in self.control.repos if r["name"] != CONTROL] + [fx.repo(CONTROL)]
        self.control.runs_of["work.yml"] = [fx.RUN_INFOS[me]]
        return self.control

    def reviews(self):
        return [entry for entry in markers.ledger_entries([c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], ACTIONS_BOT)]

    def round_lines(self):
        return [e for e in markers.run_entries([c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], ACTIONS_BOT) if e["kind"] == "round"]

    def check_case(self):
        rounds = self.case["rounds"]
        self.replay()
        self.assertEqual(self.round_no, len(rounds), "one work run per round, and no more")
        # Each round's author got the reviewer's findings of the round before
        # and the contract, and none of the earlier attempt's other words.
        for number, (step, text) in enumerate(zip(rounds, self.prompts["author"]), 1):
            if number == 1:
                self.assertNotIn("REVIEWER'S FINDINGS", text)
                continue
            findings = text.partition("BEGIN REVIEWER'S FINDINGS")[2].partition("END REVIEWER'S FINDINGS")[0]
            for reason in rounds[number - 2]["gate"]["reasons"]:
                self.assertIn(prompts_one_line(reason)[:50], findings, (number, reason))
            self.assertIn(f"fix round {number - 1} of 2", text)
            self.assertIn(rounds[0]["author"]["out"]["acceptance.md"][:40], text.partition("BEGIN ACCEPTANCE CONTRACT")[2])
            self.assertNotIn("WHY THE EARLIER ATTEMPT WAS TURNED DOWN", text)
        # Each re-review was told what it asked for, checked those first,
        # and was shown what changed since.
        for number, (step, text) in enumerate(zip(rounds, self.prompts["gate"]), 1):
            if number == 1:
                self.assertNotIn("re-review", text)
                continue
            mine = text.partition("BEGIN YOUR FINDINGS LAST ROUND")[2].partition("END YOUR FINDINGS LAST ROUND")[0]
            for needed in step["expect_findings"]:
                self.assertIn(needed, mine, (number, needed))
            changed = text.partition("BEGIN CHANGES SINCE LAST ROUND")[2].partition("END CHANGES SINCE LAST ROUND")[0]
            for needed in step["expect_changed"]:
                self.assertIn(needed, changed, (number, needed))
            self.assertIn(rounds[0]["author"]["out"]["acceptance.md"][:40], text.partition("BEGIN ACCEPTANCE CONTRACT")[2], "judged by the contract the attempt began with")
        # The ledgers: one verdict per round, for the commit it saw, and one
        # round line per fix round, by the run before it.
        verdicts = self.reviews()
        self.assertEqual([entry.round for entry in verdicts], list(range(1, len(rounds) + 1)))
        self.assertEqual([entry.verdict for entry in verdicts], [step["gate"]["verdict"] for step in rounds])
        self.assertEqual([(line["round"], line["run"]) for line in self.round_lines()], [(n + 1, 600 + n) for n in range(1, len(rounds))])
        return verdicts

    def published(self):
        return self.gh.did("create_pull")


class ReplayOrderingTest(Replay):
    """acme-admin#475: "the new ordering test can pass by accident", then
    "remove the sort option the ticket did not ask for". Both fixable: the
    change is published in the second fix round."""

    CASE = "acme-admin-475"

    def test_a_new_point_on_untouched_code_is_a_follow_up_and_the_change_goes_ahead(self):
        """The second review's only open point ("remove the sort
        option") is new and on a file the fix round did not change, so it is
        a follow-up and the change is published after one fix round."""
        self.case = json.loads(json.dumps(self.case))
        self.case["rounds"] = self.case["rounds"][:2]
        self.replay()
        self.assertEqual(self.round_no, 2, "no third round")
        self.assertEqual(len(self.published()), 1)
        first, second = self.reviews()
        self.assertEqual((first.verdict, second.verdict, second.by), ("request_changes", "approve", "unchanged_rule"))
        self.assertTrue(any(reason.startswith("[follow-up] Remove the Posted column's sortValue") for reason in second.reasons), second.reasons)
        (line,) = [c["body"] for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs if "by=unchanged_rule" in c["body"]]
        self.assertIn("is new and on code this fix did not touch, so it goes as follow-ups", line)


class ReplayStandinCheck(Replay):
    """EXAMPLE-600: on the attempt's first review the stand-in check finds a
    hollow test; the writer fixes it in a round of its own without the gate
    being asked, and the gate's first look is a full first review."""

    CASE = "acme-admin-475"

    def setUp(self):
        super().setUp()
        case = json.loads(json.dumps(self.case))
        first, last = case["rounds"][0], case["rounds"][2]
        first["standins"] = {"hits": [
            {"kind": "tautology", "path": "test/comments-order.test.ts", "line": 3, "why": "It sorts the rows it just inserted and asserts that order."},
            {"kind": "standin", "path": "src/comments/query.ts", "line": 1, "real": "none", "why": "Not a test file: dropped by code."}]}
        first["gate"] = {"verdict": "request_changes", "risk": "high", "reasons": ["The gate must not be asked on these commits."]}
        second = {"author": case["rounds"][1]["author"], "gate": last["gate"],
                  "standins": {"hits": [{"kind": "tautology", "path": "test/comments-order.test.ts", "line": 3, "why": "Never asked twice."}]}}
        case["rounds"] = [first, second]
        self.case = case

    def test_a_hollow_test_goes_back_before_the_gate_and_the_gates_first_look_is_full(self):
        self.replay()
        self.assertEqual(self.round_no, 2)
        self.assertEqual(len(self.prompts["standins"]), 1, "once per attempt, on its first review")
        self.assertEqual(len(self.prompts["gate"]), 1, "the gate was not asked on the first round's commits")
        first, second = self.reviews()
        self.assertEqual((first.verdict, first.error, first.engine), ("request_changes", "standins", "standins"))
        self.assertEqual(len(first.reasons), 1, "the hit on a file that is not a test is dropped by code")
        self.assertTrue(first.reasons[0].startswith("[new] A test that cannot fail: `test/comments-order.test.ts:3`"), first.reasons)
        self.assertEqual(second.verdict, "approve")
        # The writer got the finding; the stand-in check's line is no review, no rejection and no review round.
        self.assertIn("A test that cannot fail", self.prompts["author"][1])
        self.assertEqual(reviewcap.findings_rounds(self.reviews(), "app", 7), (0, False))
        self.assertEqual(reviewcap.used(self.reviews(), "app", 7), 1)
        # The gate's first look at the attempt is a first review in full, not a later round.
        self.assertIn("No reviewer has seen this attempt yet", self.prompts["gate"][0])
        self.assertNotIn("Last round you asked for changes", self.prompts["gate"][0])
        self.assertEqual(len(self.published()), 1)


class ReplayPhoneSpec(Replay):
    """acme-site#3136: "the guard can pass on a 404; compare with the
    configured viewport". Fixable: published in the first fix round."""

    CASE = "acme-site-3136"

    def test_published_within_one_fix_round(self):
        self.check_case()
        self.assertEqual(len(self.published()), 1)
        record = [entry[3] for entry in self.gh.did("comment") if entry[2] == 7]
        self.assertIn("fix round 1 of 2 starts now", record[0])
        self.assertIn("This run was fix round 1 of 2 of its attempt.", record[1])


class ReplayWorkflowStep(Replay):
    """brodec#405: "add the lint step to .github/workflows/ci.yml", which an
    agent may not do and the issue puts out of scope. Not fixable here: after
    two fix rounds nothing is published, and the attempt counts as one
    rejection, so the planner allows one clean restart and then a person."""

    CASE = "brodec-405"

    def test_still_refused_after_two_fix_rounds(self):
        self.limits = {"max_findings_rounds": 3}
        verdicts = self.check_case()
        self.assertEqual(self.published(), [])
        self.assertEqual(sh(self.tmp.name, "--git-dir", self.bare, "branch", "--list", "agent/issue-7"), "", "nothing reached the repository")
        last = [entry[3] for entry in self.gh.did("comment") if entry[2] == 7][-1]
        self.assertIn("the reviewer did not approve the commits, so nothing was pushed", last)
        self.assertIn("no further fix round: its 2 fix round(s) are used", last)
        self.assertNotIn(("add_labels", "app", 7, ("agent-stuck",)), self.gh.log, "the planner decides: one clean restart")
        # The attempt counts once.
        runs = {600 + n for n in range(1, len(self.case["rounds"]) + 1)}
        plan = planner_with([fx.started("app", 7)] + list(self.control.comment_map.get((CONTROL, self.runs_issue()), [])),
                            [c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], runs)
        self.assertEqual(plan.rejections("app", 7, None), 1)
        self.assertEqual(len(verdicts), 3)

    def test_two_rounds_with_findings_left_go_to_vector_instead_of_a_third(self):
        """The gate asked for changes twice, so no third round
        starts; the tick hands the ticket to VECTOR's moves."""
        self.case = json.loads(json.dumps(self.case))
        self.case["rounds"] = self.case["rounds"][:2]
        verdicts = self.check_case()
        self.assertEqual([v.verdict for v in verdicts], ["request_changes", "request_changes"])
        last = [entry[3] for entry in self.gh.did("comment") if entry[2] == 7][-1]
        self.assertIn("no further fix round: the reviewer asked for changes in 2 review rounds (`max_findings_rounds`); the ticket goes to VECTOR's moves", last)

    def test_a_workflow_change_ticket_is_written_down_once_on_the_last_round(self):
        # A real ticket with rounds: the CI step the reviewer keeps asking for is
        # a ticket for a person. A round that goes on carries it; only the
        # attempt's last round, which publishes nothing, writes it down.
        self.limits = {"max_findings_rounds": 3}
        self.case = json.loads(json.dumps(self.case))
        self.case["rounds"][0]["author"]["out"]["tickets.json"] = json.dumps([{
            "title": "Run npm run lint for brodec.ai in CI", "why": "The CI workflow does not run the new lint script.",
            "acceptance": "CI runs npm run lint in brodec.ai", "kind": "ci-fix", "repo": "app", "size": 3,
            "evidence": [".github/workflows/ci.yml:1"], "paths": [".github/workflows/ci.yml"]}])
        self.replay()
        written = [c["body"] for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs if "agent-ghost-tickets" in c["body"] and "source=author" in c["body"]]
        self.assertEqual(len(written), 1, "once, by the last round")
        self.assertIn(f"run={600 + len(self.case['rounds'])} ", written[0])
        self.assertIn("Run npm run lint for brodec.ai in CI", written[0])
        last = [entry[3] for entry in self.gh.did("comment") if entry[2] == 7][-1]
        self.assertIn("Run npm run lint for brodec.ai in CI", last, "and the last round's receipt lists it")

    def runs_issue(self):
        return next(i["number"] for i in self.control.control_issues if i["title"].startswith("Runs "))

    def test_a_round_whose_commits_touch_a_workflow_is_refused_and_ends_the_attempt(self):
        self.case = json.loads(json.dumps(self.case))
        self.case["rounds"][1]["author"]["files"][".github/workflows/ci.yml"] = "name: ci\njobs: {lint: {steps: [{run: npm run lint}]}}\n"
        inputs, kept, _ver = self.one_run(701, self.first_inputs())
        self.round_no = 1
        self.assertIsNotNone(inputs)
        fx.register(702, "work.yml", "work app#7 new a1", created=markers.iso(NOW), status="in_progress")
        prep_dir = os.path.join(self.tmp.name, "702", "prepare")
        os.makedirs(os.path.join(prep_dir, "prior"))
        shutil.copy(kept, os.path.join(prep_dir, "prior", "agent-out.tar"))
        self.round_no = 2
        self.job(702, "prepare", inputs, "prepare")
        prep = dict(self.outputs)
        handoff.unpack(os.path.join(prep_dir, "agent-in.tar"), os.path.join(self.tmp.name, "702", "agent", "agent-area"))
        self.job(702, "agent", inputs, "run", CLAUDE_CODE_OAUTH_TOKEN="claude-token")
        self.job(702, "agent", inputs, "collect", BASE_SHA=prep["base_sha"])
        _m, ver = self.job(702, "verify", inputs, "verify", HANDOFF_TAR=os.path.join(self.tmp.name, "702", "agent", "agent-out.tar"), PREPARE_STATUS="ready",
                           BASE_SHA=prep["base_sha"], ROUND_CONTRACT=prep["round_contract"])
        self.assertEqual(ver["state"], "refused")
        self.assertIn("workflow files", ver["reason"])
        self.assertEqual(self.reviews()[-1].round, 2)


class ReplayWhatCiRuns(Replay):
    """acme-site#3136 (the other company's run 46378036618): the gate approved the
    spec but asked to be shown that the base workflow runs it, which neither
    it nor the author could see. The reviewer now gets what CI on the default
    branch runs, read by the system; where CI truly does not run it, the
    workflow change is a ticket for a person, not a rejection."""

    CASE = "acme-site-3136-ci"

    def check_ci(self):
        self.replay()
        block = self.prompts["gate"][0].partition("BEGIN CI ON THE DEFAULT BRANCH")[2].partition("END CI ON THE DEFAULT BRANCH")[0]
        for needed in self.case["rounds"][0]["expect_ci"]:
            self.assertIn(needed, block, needed)
        self.assertIn("## What CI on the default branch runs", self.prompts["gate"][0])
        self.assertIn("is in the block CI ON THE DEFAULT BRANCH", self.prompts["gate"][0].partition("Facts from the system:")[2].partition("\n\n")[0])
        self.assertEqual(len(self.published()), 1)

    def test_the_reviewer_sees_that_ci_runs_the_new_spec(self):
        self.check_ci()

    def test_a_change_without_tests_or_talk_of_ci_gets_no_block(self):
        self.case = json.loads(json.dumps(CASES["acme-admin-475"]))
        self.case["rounds"] = [dict(self.case["rounds"][0], author={**self.case["rounds"][0]["author"],
                               "files": {"src/comments/query.ts": "export const ORDER_BY = 'seen_at DESC';\n"}}, gate={"verdict": "approve", "risk": "low", "reasons": ["ok"]})]
        self.case["issue"] = {"title": "Tidy the query", "body": "Keep the order."}
        self.case["rounds"][0]["author"]["out"] = {**self.case["rounds"][0]["author"]["out"], "acceptance.md": "Order unchanged.", "pr-body.md": "Tidies the query."}
        self.gh.items["app"][0].update(title="Tidy the query", body="Keep the order.")
        self.task = markers.task_hash("Tidy the query", "Keep the order.")
        self.replay()
        self.assertNotIn("CI ON THE DEFAULT BRANCH", self.prompts["gate"][0])


class RoundRuleReplay(Replay):
    """acme-admin#475 with a second review that asks for changes on a
    minor new point only (a header's wording), classed minor, with that
    point also proposed as a follow-up: the round rule makes it an approval,
    the change is published, the follow-up is filed, and the ledger says the
    approval was by the round rule."""

    CASE = "acme-admin-475"

    def test_a_round_two_verdict_of_only_minor_new_points_is_an_approval_with_its_follow_up_filed(self):
        self.case = json.loads(json.dumps(CASES["acme-admin-475"]))
        follow_up = {"title": "Say 'Posted at' in the comment list header", "why": "The header reads 'Posted' while the other column reads 'Seen at'.",
                     "kind": "follow-up", "acceptance": "The comment list's header reads 'Posted at'", "size": 2, "evidence": ["src/comments/page.tsx:3"]}
        self.case["rounds"] = self.case["rounds"][:2]
        self.case["rounds"][1]["gate"] = {
            "verdict": "request_changes", "risk": "low",
            "reasons": ["[ok] The ordering test now uses two rows whose Posted and Seen orders disagree, so it fails if the query sorts by Posted.",
                        "[new] The new column's header says 'Posted' where the other says 'Seen'; 'Posted at' would read better."],
            "classes": [{"reason": 2, "class": "minor"}], "out_of_scope": [follow_up]}
        self.replay()
        self.assertEqual(self.round_no, 2, "no third round")
        self.assertEqual(len(self.published()), 1, "published on the round rule's approval")
        first, second = self.reviews()
        self.assertEqual((first.verdict, first.by), ("request_changes", ""))
        self.assertEqual((second.verdict, second.risk, second.by, second.round), ("approve", "low", "round_rule", 2))
        self.assertTrue(any("Posted at" in reason for reason in second.reasons), "the minor point is kept with the approval")
        tickets = [c["body"] for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs if "agent-ghost-tickets" in c["body"]]
        self.assertTrue(any("source=gate" in body and "Say 'Posted at' in the comment list header" in body for body in tickets), tickets)
        (line,) = [c["body"] for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs if "by=round_rule" in c["body"]]
        self.assertIn("Approved by the round rule (1 minor new point(s), no earlier point open, nothing serious)", line)
        self.assertIn('"classes"', self.prompts["gate"][1], "the re-review is told to class its points")
        record = [e[3] for e in self.gh.did("comment") if e[2] == 7 and "Agent run" in e[3]][-1]
        self.assertIn("Approved by the round rule", record, "visible on the ticket's own record, not only in the ledger")

    def test_a_read_only_file_the_change_cannot_be_safe_without_goes_to_a_person(self):
        """A serious read-only finding (the CI workflow must gain a guard)
        never becomes an approval and never a fix round the ghost cannot do."""
        self.case = json.loads(json.dumps(CASES["acme-admin-475"]))
        self.case["rounds"] = self.case["rounds"][:1]
        self.case["rounds"][0]["gate"] = {
            "verdict": "request_changes", "risk": "medium", "reasons": ["The CI workflow must run the new ordering test, or the change ships untested."],
            "classes": [{"reason": 1, "class": "read_only", "path": ".github/workflows/ci.yml", "category": "done_when_not_met",
                         "why": "The done-when needs CI to run the ordering test."}]}
        nxt, _kept, _ver = self.one_run(611, self.first_inputs())
        self.assertIsNone(nxt, "no fix round: the ghost cannot change the workflow")
        self.assertEqual(self.published(), [])
        said = [e[3] for e in self.gh.did("comment") if e[2] == 7 and e[3].startswith("This change needs a read-only file changed with it")]
        self.assertEqual(len(said), 1)
        self.assertIn("`.github/workflows/ci.yml` (done when not met)", said[0])
        self.assertIn(("add_labels", "app", 7, ("agent-blocked",)), self.gh.log)


class ClaimReplay(Replay):
    """The receipt says the tests pass; the writer's session shows
    the last `npm test` failing. The receipt's Verification says so, the gate
    is told with the line, and its approval does not stand: a fix round."""

    def session(self, last_ok: bool) -> list:
        def bash(n, command):
            return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"b{n}", "name": "Bash", "input": {"command": command}}]}}

        def result(n, ok):
            return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"b{n}", "is_error": not ok,
                                                             "content": "ok" if ok else "Exit code 1\n1 failed"}]}}
        edit = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "e1", "name": "Edit",
                                                              "input": {"file_path": "src/comments/query.ts", "old_string": "a", "new_string": "b"}}]}}
        return [bash(1, "npm test"), result(1, True), edit, bash(2, "npm test"), result(2, last_ok)]

    CASE = "acme-admin-475"

    def setUp(self):
        super().setUp()
        self.case = json.loads(json.dumps(CASES[self.CASE]))
        self.case["rounds"] = self.case["rounds"][:1]
        author = self.case["rounds"][0]["author"]
        author["out"]["receipt.json"] = json.dumps({"delivered": "A Posted column next to Seen. All tests pass.", "check_it_yourself": "npm test"})
        self.case["rounds"][0]["gate"] = {"verdict": "approve", "risk": "low", "reasons": ["Matches the issue."]}

    def test_a_false_claim_holds_the_approval(self):
        self.case["rounds"][0]["author"]["session"] = self.session(last_ok=False)
        nxt, _kept, ver = self.one_run(611, self.first_inputs())
        self.assertEqual(self.published(), [], "not published on a false claim")
        self.assertIsNotNone(nxt, "a fix round, as for any request for changes")
        self.assertIn(["claims", "failed"], [entry[:2] for entry in json.loads(ver["verification"])])
        gate = self.prompts["gate"][0]
        self.assertIn("BEGIN CLAIMS IN THE RECEIPT", gate)
        self.assertIn("C1: All tests pass.", gate)
        self.assertIn("the last run of the tests in the writer's session failed", gate)
        (entry,) = self.reviews()
        self.assertEqual((entry.verdict, entry.by), ("request_changes", "claim_rule"))
        self.assertTrue(entry.reasons[0].startswith("[new] The receipt says the tests passed"))

    def test_a_claim_the_session_bears_out_changes_nothing(self):
        self.case["rounds"][0]["author"]["session"] = self.session(last_ok=True)
        nxt, _kept, ver = self.one_run(611, self.first_inputs())
        self.assertEqual(len(self.published()), 1)
        self.assertIn(["claims", "passed"], [entry[:2] for entry in json.loads(ver["verification"])])
        self.assertNotIn("BEGIN CLAIMS IN THE RECEIPT", self.prompts["gate"][0])


class KeptWork(Replay):
    """Never throw away converging work (docs/how-it-works.md, "Kept work and
    the review cap"). acme-admin#475 with one fix round: its second review
    marks the first finding fixed and raises one new one, and the round is
    the last, so the attempt ends; its archive is kept, the kept line and an
    issue comment written; the next attempt carries on from it, at round 2,
    with the findings, and is approved (the case's third review)."""

    CASE = "acme-admin-475"

    def setUp(self):
        super().setUp()
        self.limits = {"review_fix_rounds": 1}
        # The second review's new point names the test file round 2 changed, so it holds (a new
        # point on code the round did not touch would be a follow-up, and the change would go ahead).
        self.case = json.loads(json.dumps(self.case))
        gate = self.case["rounds"][1]["gate"]
        gate["reasons"] = [r + " Cover it in `test/comments-order.test.ts`." if r.startswith("[new") else r for r in gate["reasons"]]
        patcher = mock.patch.object(work.config, "load", lambda path=None, need_timezone=True: fx.cfg(**self.limits))
        patcher.start()
        self.addCleanup(patcher.stop)

    def kept_lines(self):
        return markers.kept_entries([c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], ACTIONS_BOT)

    def keep_attempt(self):
        """Rounds 1 and 2 of attempt 1, then the kept step: (round 2's inputs, its archive, the kept line)."""
        inputs, kept, _ver = self.one_run(601, self.first_inputs())
        self.assertIsNotNone(inputs, "round 1 was turned down and round 2 started")
        last = dict(inputs)
        nothing, archive, _ver = self.one_run(602, inputs, kept)
        self.assertIsNone(nothing, "no round left")
        self.assertEqual(self.outputs.get("keep"), "true")
        self.assertEqual(self.outputs.get("keep_name"), "kept-app-7-1")
        self.job(602, "finish", last, "kept", KEPT_ID="6021")
        (line,) = self.kept_lines()
        return last, archive, line

    def test_a_converging_attempt_is_kept_and_the_next_one_carries_on_from_it(self):
        last, archive, line = self.keep_attempt()
        self.assertEqual((line["repo"], line["issue"], line["attempt"], line["run"], line["archive"], line["converging"]), ("app", 7, 1, 602, 6021, True))
        self.assertEqual(line["sha256"], handoff.sha256(archive))
        self.assertEqual(line["runs"], [601, 602])
        self.assertIn(("fixed", "The ordering test now uses two rows whose Posted and Seen orders disagree, so it fails if the query sorts by Posted."), line["findings"])
        self.assertTrue(any(state == "new" and "sortValue" in text for state, text in line["findings"]))
        said = [e[3] for e in self.gh.did("comment") if e[2] == 7 and "kept for 14 days" in e[3]]
        self.assertEqual(len(said), 1)
        self.assertIn("carries on from these commits", said[0])
        self.assertIn("review 2 of 6", said[0])
        self.assertIn("sortValue", said[0], "the open finding, on the issue")
        # The next attempt, as the planner starts it from the kept line.
        prior = f"{line['run']}.{line['archive']}.{line['sha256']}.{line['head']}.{line['base']}.{line['contract']}"
        resumed = dict(self.first_inputs(), attempt=2, round=2, prior=prior, reason="resume")
        self.limits = {"review_fix_rounds": 2}
        nothing, _archive, ver = self.one_run(701, resumed, archive)
        self.assertIsNone(nothing)
        self.assertEqual(len(self.published()), 1, "approved and published")
        author = self.prompts["author"][-1]
        self.assertIn("carries on the work of the last one", author)
        self.assertIn("sortValue", author.partition("BEGIN REVIEWER'S FINDINGS")[2], "the kept findings")
        gate = self.prompts["gate"][-1]
        self.assertIn("BEGIN CHANGES SINCE LAST ROUND", gate, "the default branch did not move: an ordinary fix round")

    def test_the_writers_session_kept_with_the_work_is_named_on_the_kept_line(self):
        # docs/how-it-works.md, "The writer's session": the finish job hashed it
        # (`session_sha256` in its kept record), the step before uploaded it.
        inputs, kept, _ver = self.one_run(601, self.first_inputs())
        last = dict(inputs)
        self.one_run(602, inputs, kept)
        record_path = os.path.join(self.tmp.name, "602", "finish", *work.KEPT_FILE)
        with open(record_path, encoding="utf-8") as handle:
            record = json.load(handle)
        self.assertEqual(record["session_sha256"], "", "this run kept no session")
        record["session_sha256"] = "e" * 64
        with open(record_path, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
        self.job(602, "finish", last, "kept", KEPT_ID="6021", KEPT_SESSION_ID="6022")
        (line,) = self.kept_lines()
        self.assertEqual(line["session"], {"artifact": 6022, "sha256": "e" * 64})

    def test_a_kept_attempt_is_replayed_when_the_default_branch_moved(self):
        _last, archive, line = self.keep_attempt()
        seed = os.path.join(self.tmp.name, "moved")
        sh(self.tmp.name, "clone", "-q", "-b", "main", self.bare, seed)
        with open(os.path.join(seed, "README.md"), "w") as handle:
            handle.write("moved\n")
        sh(seed, "add", "-A")
        sh(seed, "commit", "-q", "-m", "elsewhere")
        sh(seed, "push", "-q", "origin", "HEAD:main")
        prior = f"{line['run']}.{line['archive']}.{line['sha256']}.{line['head']}.{line['base']}.{line['contract']}"
        self.limits = {"review_fix_rounds": 2}
        self.one_run(702, dict(self.first_inputs(), attempt=2, round=2, prior=prior, reason="resume"), archive)
        self.assertIn("replayed the kept commits onto it", self.prompts["author"][-1])
        gate = self.prompts["gate"][-1]
        self.assertIn("carries on the last attempt's kept work", gate)
        self.assertNotIn("BEGIN CHANGES SINCE LAST ROUND", gate)
        self.assertIn("sortValue", gate.partition("BEGIN YOUR FINDINGS LAST ROUND")[2], "its findings are still checked first")
        self.assertEqual(len(self.published()), 1)

    def test_the_review_cap_ends_the_rounds_and_a_persons_reset_line_restarts_the_count(self):
        self.limits = {"review_fix_rounds": 2, "max_reviews_per_ticket": 1}
        nothing, _archive, _ver = self.one_run(611, self.first_inputs())
        self.assertIsNone(nothing, "one review is the cap: no fix round")
        self.assertEqual(self.outputs.get("keep"), "true", "kept all the same")
        record = [e[3] for e in self.gh.did("comment") if e[2] == 7 and "Agent run" in e[3]][-1]
        self.assertIn("the reviewer has reviewed it 1 times, the cap", record)
        # A person's reset line, after that review: the count starts again.
        self.setUp()
        self.limits = {"review_fix_rounds": 2, "max_reviews_per_ticket": 1}
        self.gh.comment_map[("app", 7)] = [fx.comment("agent-reviews-reset: the spec was wrong, fixed now", user=fx.OWNER, at=markers.iso(NOW - timedelta(days=2)))]
        self.assertIsNone(self.one_run(612, self.first_inputs())[0], "a reset before the review does not lift it")
        self.setUp()
        self.limits = {"review_fix_rounds": 2, "max_reviews_per_ticket": 2}
        self.gh.comment_map[("app", 7)] = [fx.comment("agent-reviews-reset: try once more", user="mallory", at=markers.iso(NOW + timedelta(minutes=1)))]
        self.assertIsNotNone(self.one_run(613, self.first_inputs())[0], "under the cap: the round starts; nobody's line was needed")


class FixRoundSessionArtifacts(Replay):
    """2 Dec 2026: round 1 kept the writer's session, its finish
    job removed the run's artifacts except the archive, and the fix round's
    prepare job could not fetch the session its `prior` named, so every fix
    round of an even issue died there. The real sequence, end to end, with
    the artifacts as GitHub holds them: round 1 saves a session, its finish
    job's clean-up runs, the fix round's prepare job fetches what is left."""

    CASE = "acme-admin-475"

    def setUp(self):
        super().setUp()
        self.artifacts = {}

        def delete(owner, name, run_id, keep=()):
            held = self.artifacts.get(int(run_id), {})
            for artifact in [a for a in held if a not in set(keep or ())]:
                del held[artifact]
            return 0

        patcher = mock.patch.object(self.control, "delete_run_artifacts", delete)
        patcher.start()
        self.addCleanup(patcher.stop)
        # The resumed arm for this ticket (the coin is the issue's number).
        arm = mock.patch.object(work, "writer_arm", lambda inputs, prior, harness: ("resumed", "ok") if prior and prior.get("session") else ("cold", "none"))
        arm.start()
        self.addCleanup(arm.stop)

    def test_the_fix_round_resumes_the_session_round_one_kept_after_its_clean_up(self):
        inputs, _kept, _ver = self.one_run(601, self.first_inputs())
        self.assertIsNotNone(inputs, "round 1 was turned down and round 2 started")
        prior = work.parse_prior(inputs["prior"])
        self.assertEqual(prior["session"]["artifact"], 6012, "round 2's prior names the session round 1 kept")
        self.assertEqual(set(self.artifacts[601]), {6011, 6012}, "the clean-up kept the archive and the session")
        self.one_run(602, inputs)
        lines = markers.writer_entries([c for (n, _i), cs in self.control.comment_map.items() if n == CONTROL for c in cs], ACTIONS_BOT)
        self.assertEqual([(l["state"], l["why"]) for l in lines], [("resumed", "ok")])
        self.assertEqual(self.resumed_from[-1], "0b6c1f7e-2d3a-4e5f-8a9b-1c2d3e4f5a01", "round 2 resumed round 1's conversation")
        (line,) = [l for l in markers.writer_entries([c for (n, _i), cs in self.control.comment_map.items() if n == CONTROL for c in cs], ACTIONS_BOT)]
        self.assertEqual((line["state"], line["why"]), ("resumed", "ok"))

    def test_an_archive_that_is_gone_ends_the_round_cleanly_and_takes_the_start_back(self):
        inputs, _kept, _ver = self.one_run(601, self.first_inputs())
        self.artifacts[601].clear()
        self.round_no += 1
        _m, pre = self.job(602, "prepare", inputs, "preflight")
        self.assertEqual(pre["prior_artifact"], "6011")
        _m, prep = self.job(602, "prepare", inputs, "prepare")
        self.assertEqual(prep["status"], "prior_gone", "the prepare job does not fail")
        self.assertEqual(prep["prior_gone"], "601/6011")
        before = len(self.gh.did("comment"))
        self.job(602, "finish", inputs, "finish", PREPARE_STATUS="prior_gone", PREPARE_MEGABYTES="", STARTED=str(int(time.time())), STARTED_ISO=markers.iso(NOW),
                 AGENT_RESULT="skipped", VERIFY_RESULT="skipped", REVIEW_RESULT="skipped", CLAUDE_RESULT="skipped", BASE_SHA="")
        record = [e[3] for e in self.gh.did("comment")[before:] if e[2] == 7]
        self.assertTrue(any("the earlier work this run was to carry on is gone (run 601's archive could not be fetched)" in r
                            and "this start does not count and the next tick starts a fresh attempt" in r for r in record), record)
        refunds = [e for e in markers.run_entries([c for (n, _i), cs in self.control.comment_map.items() if n == CONTROL for c in cs], ACTIONS_BOT)
                   if e["kind"] == "refund"]
        self.assertEqual([(e["gone"], e["run"]) for e in refunds], [(601, 602)])
        bodies = [c["body"] for (n, _i), cs in self.control.comment_map.items() if n == CONTROL for c in cs if "gone=601" in c["body"]]
        self.assertNotIn(work.INFRA_MARK, bodies[0], "not one of the attempt's infra retries")

    def test_an_archive_with_no_commits_is_taken_back_like_a_gone_one(self):
        """2 Dec 2026: control#989, #1068, brodec#588 and #591 carried on an
        earlier round whose archive held no commits; each run failed ("the
        earlier round's archive holds no commits") and the ticket went stuck.
        Now the start is taken back and the next attempt starts fresh."""
        import tarfile
        inputs, _kept, _ver = self.one_run(601, self.first_inputs())
        path = self.artifacts[601][6011]
        kept = os.path.join(self.tmp.name, "no-commits.tar")
        with tarfile.open(path, "r:") as old, tarfile.open(kept, "w:") as new:
            for member in old:
                if member.name.lstrip("./") != "branch.bundle":
                    new.addfile(member, old.extractfile(member) if member.isreg() else None)
        shutil.copy(kept, path)
        self.round_no += 1
        self.job(602, "prepare", inputs, "preflight")
        # The step "Fetch the earlier round's commits": GitHub still holds the archive, and it is fetched.
        os.makedirs(os.path.join(self.tmp.name, "602", "prepare", "prior"), exist_ok=True)
        shutil.copy(path, os.path.join(self.tmp.name, "602", "prepare", "prior", "agent-out.tar"))
        _m, prep = self.job(602, "prepare", inputs, "prepare")
        self.assertEqual((prep["status"], prep["prior_gone"]), ("prior_gone", "601/6011"), "the prepare job does not fail")
        self.job(602, "finish", inputs, "finish", PREPARE_STATUS="prior_gone", PREPARE_MEGABYTES="", STARTED=str(int(time.time())), STARTED_ISO=markers.iso(NOW),
                 AGENT_RESULT="skipped", VERIFY_RESULT="skipped", REVIEW_RESULT="skipped", CLAUDE_RESULT="skipped", BASE_SHA="")
        refunds = [e for e in markers.run_entries([c for (n, _i), cs in self.control.comment_map.items() if n == CONTROL for c in cs], ACTIONS_BOT)
                   if e["kind"] == "refund"]
        self.assertEqual([(e["gone"], e["run"]) for e in refunds], [(601, 602)], "the planner does not hand that work out again")

    def test_a_session_that_is_gone_starts_the_round_cold_and_says_so(self):
        inputs, _kept, _ver = self.one_run(601, self.first_inputs())
        del self.artifacts[601][6012]
        self.one_run(602, inputs)
        self.assertEqual(self.resumed_from[-1], "", "cold")
        (line,) = [l for l in markers.writer_entries([c for (n, _i), cs in self.control.comment_map.items() if n == CONTROL for c in cs], ACTIONS_BOT)]
        self.assertEqual((line["state"], line["why"]), ("cold", "gone"))


class ParkedRun(Replay):
    """docs/how-it-works.md, "A parked run": a run that stops on a question
    only a person answers (its blocked.md names the Q-n) is parked: its
    archive is kept as kept work's is, and the parked line goes to the Runs
    ledger with the question, the archive's hash and the branch's commit."""

    CASE = "acme-admin-475"

    def blocked_run(self, run, inputs, said, commits=True):
        self.case = json.loads(json.dumps(CASES[self.CASE]))
        step = self.case["rounds"][0]["author"]
        if not commits:
            step["files"] = {}
        step["out"] = {name: text for name, text in step.get("out", {}).items() if name == "acceptance.md"}
        step["out"]["blocked.md"] = said
        self.round_no += 1
        fx.register(run, "work.yml", f"work app#7 {inputs['mode']} a{inputs['account']}", created=markers.iso(NOW), status="in_progress")
        _m, _pre = self.job(run, "prepare", inputs, "preflight")
        _m, prep = self.job(run, "prepare", inputs, "prepare")
        prep_dir, agent_dir = (os.path.join(self.tmp.name, str(run), name) for name in ("prepare", "agent"))
        os.makedirs(agent_dir, exist_ok=True)
        handoff.unpack(os.path.join(prep_dir, "agent-in.tar"), os.path.join(agent_dir, "agent-area"))
        self.job(run, "agent", inputs, "run", CLAUDE_CODE_OAUTH_TOKEN="claude-token")
        self.job(run, "agent", inputs, "collect", BASE_SHA=prep["base_sha"])
        archive = os.path.join(agent_dir, "agent-out.tar")
        common = {"PREPARE_STATUS": "ready", "BASE_SHA": prep["base_sha"], "LEAD_SCOPE": prep["lead_scope"], "ROUND_CONTRACT": prep.get("round_contract", "")}
        _v, ver = self.job(run, "verify", inputs, "verify", HANDOFF_TAR=archive, **common)
        self.assertEqual(ver["state"], "blocked")
        _f, done = self.job(run, "finish", inputs, "finish", HANDOFF_TAR=archive, HANDOFF_SHA256=ver["handoff_sha256"], PREPARE_MEGABYTES="1",
                            STARTED=str(int(time.time())), STARTED_ISO=markers.iso(NOW), AGENT_RESULT="success", AGENT_OUT_ID=str(run * 10 + 1),
                            VERIFY_RESULT="success", VERIFY_STATE="blocked", REVIEW_RESULT="skipped", CLAUDE_RESULT="skipped", **common)
        return done, archive, ver, prep

    def parked_lines(self):
        return markers.parked_entries([c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], ACTIONS_BOT)

    def test_a_run_that_waits_on_a_persons_answer_is_parked_with_its_work(self):
        inputs = self.first_inputs()
        done, archive, ver, prep = self.blocked_run(621, inputs, "Waiting on Q-41: whether the export may include archived rows.")
        self.assertEqual((done.get("keep"), done.get("keep_name"), done.get("keep_session")), ("true", "parked-app-7-1", ""))
        self.job(621, "finish", inputs, "kept", KEPT_ID="6211")
        (line,) = self.parked_lines()
        self.assertEqual((line["repo"], line["issue"], line["epoch"], line["attempt"], line["run"], line["question"], line["archive"]),
                         ("app", 7, EPOCH, 1, 621, 41, 6211))
        self.assertEqual(line["sha256"], handoff.sha256(archive), "the bytes the verify job hashed")
        self.assertEqual(line["base"], prep["base_sha"])
        self.assertNotEqual(line["head"], line["base"], "the branch's commit in the agent's bundle")
        self.assertEqual((line["runs"], line["session"]), ([621], None))
        self.assertEqual(self.kept_entries(), [], "not a kept line: the planner does not resume it as converging work")
        said = [e[3] for e in self.gh.did("comment") if e[2] == 7 and "parked on Q-41" in e[3]]
        self.assertEqual(len(said), 1)
        self.assertIn("when a person answers Q-41", said[0])
        self.assertIn(("add_labels", "app", 7, ("agent-blocked",)), self.gh.log, "blocked as before")

    def test_the_attempt_that_carries_a_parked_run_on_is_told_the_question_and_reviewed_in_full(self):
        inputs = self.first_inputs()
        _done, archive, _ver, _prep = self.blocked_run(621, inputs, "Waiting on Q-41: whether the export may include archived rows.")
        self.job(621, "finish", inputs, "kept", KEPT_ID="6211")
        (line,) = self.parked_lines()
        # As the planner starts it (planner `parked_for`): round 2 of a new attempt, from the parked line.
        prior = f"{line['run']}.{line['archive']}.{line['sha256']}.{line['head']}.{line['base']}.{line['contract']}"
        self.case = json.loads(json.dumps(CASES[self.CASE]))
        self.round_no = 1  # the case's second round: the author adds to the parked commits
        _nothing, _archive, ver = self.one_run(721, dict(inputs, attempt=1, round=2, prior=prior, reason="parked"), archive)
        author = self.prompts["author"][-1]
        self.assertIn("stopped on Q-41", author)
        self.assertIn("`inbox` tool", author)
        self.assertIn(work.PARKED_KEPT_WORDS.strip(), author, "its commits are on the branch")
        self.assertNotIn("REVIEWER'S FINDINGS", author)
        gate = self.prompts["gate"][-1]
        self.assertIn("No reviewer has seen these commits", gate)
        self.assertNotIn("BEGIN CHANGES SINCE LAST ROUND", gate)
        self.assertNotIn("BEGIN YOUR FINDINGS LAST ROUND", gate)

    def test_a_parked_attempt_whose_line_is_not_in_the_ledger_does_not_start(self):
        inputs = self.first_inputs()
        _done, archive, _ver, _prep = self.blocked_run(621, inputs, "Waiting on Q-41.")
        # No kept step: no parked line.
        prior = work.prior_text([621], 6211, handoff.sha256(archive), "1" * 40, "2" * 40, "none")
        with self.assertRaises(SystemExit):
            self.one_run(722, dict(inputs, attempt=1, round=2, prior=prior, reason="parked"), archive)

    def test_a_parked_run_with_no_commits_names_its_start_as_its_head(self):
        inputs = self.first_inputs()
        done, archive, _ver, prep = self.blocked_run(622, inputs, "I need Q-7 answered first.", commits=False)
        self.assertEqual(done.get("keep"), "true")
        self.job(622, "finish", inputs, "kept", KEPT_ID="6221")
        (line,) = self.parked_lines()
        self.assertEqual((line["question"], line["head"]), (7, prep["base_sha"]))
        prior = work.prior_text([line["run"]], line["archive"], line["sha256"], line["head"], line["base"], line["contract"])
        self.case = json.loads(json.dumps(CASES[self.CASE]))
        self.round_no = 0
        _next, _archive, verified = self.one_run(722, dict(inputs, round=2, prior=prior, reason="parked"), archive)
        self.assertEqual(verified["state"], "review")
        self.assertTrue(self.prompts["gate"], "the resumed change still reaches full review")

    def test_an_empty_parked_archive_requires_its_exact_trusted_marker(self):
        inputs = self.first_inputs()
        _done, archive, _ver, _prep = self.blocked_run(622, inputs, "I need Q-7 answered first.", commits=False)
        self.job(622, "finish", inputs, "kept", KEPT_ID="6221")
        (line,) = self.parked_lines()
        entries = {key: list(value) for key, value in self.control.comment_map.items()}
        for bad in ("marker", "head", "epoch", "contract", "archive", "hash", "contents", "missing"):
            with self.subTest(bad=bad):
                self.control.comment_map = {key: list(value) for key, value in entries.items()}
                if bad == "marker":
                    self.control.comment_map = {}
                values = {**line, **({"head": "1" * 40} if bad == "head" else {}),
                          **({"contract": "c" * 64} if bad == "contract" else {}),
                          **({"archive": 6222} if bad == "archive" else {}),
                          **({"sha256": "d" * 64} if bad == "hash" else {})}
                prior = work.prior_text([values["run"]], values["archive"], values["sha256"], values["head"], values["base"], values["contract"])
                resumed = dict(inputs, round=2, prior=prior, reason="parked", **({"epoch": "20261201T000000Z"} if bad == "epoch" else {}))
                folder = os.path.join(self.tmp.name, "723", "prepare", "prior")
                os.makedirs(folder, exist_ok=True)
                shutil.copy(archive, os.path.join(folder, "agent-out.tar"))
                if bad == "contents":
                    with open(os.path.join(folder, "agent-out.tar"), "ab") as handle:
                        handle.write(b"changed")
                if bad == "missing":
                    os.remove(os.path.join(folder, "agent-out.tar"))
                with self.assertRaises(SystemExit):
                    self.job(723, "prepare", resumed, "prepare")
                self.assertNotEqual(self.outputs.get("status"), "prior_gone")

    def test_a_blocked_run_that_names_no_question_is_not_parked(self):
        done, _archive, _ver, _prep = self.blocked_run(623, self.first_inputs(), "The ticket asks for two things that contradict each other.")
        self.assertNotIn("keep", done)
        self.assertEqual(self.parked_lines(), [])

    def kept_entries(self):
        return markers.kept_entries([c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], ACTIONS_BOT)


class TestsBeforeTheGate(Replay):
    """docs/how-it-works.md, "Tests before the gate": the repository's own
    test command (projects.yml `test`) on the verified commits, in a job of
    its own with no credential. Red: the gate is not asked, the failure is the
    writer's next findings (`error=tests`, never a review). Green: the gate."""

    CASE = "acme-admin-475"

    def run_with_tests(self, run, inputs, command, kept=None, qa=None):
        """prepare, agent, verify, tests, then the gate only when the tests
        job succeeded, review and finish: as work.yml runs them."""
        self.round_no += 1
        fx.register(run, "work.yml", f"work app#7 {inputs['mode']} a{inputs['account']}", created=markers.iso(NOW), status="in_progress")
        prep_dir = os.path.join(self.tmp.name, str(run), "prepare")
        if kept:
            os.makedirs(os.path.join(prep_dir, "prior"), exist_ok=True)
            shutil.copy(kept, os.path.join(prep_dir, "prior", "agent-out.tar"))
        with mock.patch.object(work, "test_command", lambda repo: (command, 5)):
            self.job(run, "prepare", inputs, "preflight")
            _m, prep = self.job(run, "prepare", inputs, "prepare")
        self.assertEqual(prep["tests"], "yes")
        tar = os.path.join(prep_dir, "agent-in.tar")
        agent_dir = os.path.join(self.tmp.name, str(run), "agent")
        os.makedirs(agent_dir, exist_ok=True)
        handoff.unpack(tar, os.path.join(agent_dir, "agent-area"))
        self.job(run, "agent", inputs, "run", CLAUDE_CODE_OAUTH_TOKEN="claude-token")
        self.job(run, "agent", inputs, "collect", BASE_SHA=prep["base_sha"])
        archive = os.path.join(agent_dir, "agent-out.tar")
        common = {"PREPARE_STATUS": "ready", "BASE_SHA": prep["base_sha"], "LEAD_SCOPE": prep["lead_scope"], "ROUND_CONTRACT": prep.get("round_contract", "")}
        verify_dir, ver = self.job(run, "verify", inputs, "verify", HANDOFF_TAR=archive, **common)
        # The tests job: the prepared checkout and the agent's archive, each by its hash.
        tests_dir = os.path.join(self.tmp.name, str(run), "tests")
        handoff.unpack(tar, os.path.join(tests_dir, "agent-area"))
        os.makedirs(os.path.join(tests_dir, "out"))
        self.assertEqual(handoff.sha256(archive), ver["handoff_sha256"])
        shutil.copy(archive, os.path.join(tests_dir, "out", "agent-out.tar"))
        values = dict(test_env(run, inputs, self.task), RUNNER_TEMP=tests_dir, VERIFIED_HEAD=ver["head_sha"],
                      QA_ROWS=ver.get("qa", "") if qa is None else qa)
        with mock.patch.dict(os.environ, values, clear=True):
            code = work.tests()
        tests_result = "success" if code == 0 else "failure"
        gate_env = {}
        if tests_result == "success":
            gate_dir = os.path.join(self.tmp.name, str(run), "gate")
            self.assertTrue(handoff.unpack_verified(os.path.join(verify_dir, "review-in.tar"), ver["prompt_sha256"], os.path.join(gate_dir, "review-area")))
            _g, gated = self.job(run, "gate", inputs, "gate", REVIEW_GATEWAY_KEY="gateway-key", TESTS_TAR=os.path.join(tests_dir, "tests-out.tar"))
            gate_env = {"GATE_RESULT": "success", "GATE_TAR": os.path.join(gate_dir, "gate-out.tar"), "GATE_SHA256": gated["out_sha256"]}
        else:
            gate_env = {"GATE_RESULT": "skipped"}
        _m, rev = self.job(run, "review", inputs, "review", TESTS_RESULT=tests_result, TESTS_TAR=os.path.join(tests_dir, "tests-out.tar"), SECOND=ver["second"],
                           VERIFIED_HEAD=ver["head_sha"], VERIFIED_BASE=ver["base_tip"], **gate_env)
        before = len(self.control.did("dispatch"))
        self.job(run, "finish", inputs, "finish", HANDOFF_TAR=archive, HANDOFF_SHA256=ver["handoff_sha256"], PREPARE_MEGABYTES="1",
                 STARTED=str(int(time.time())), STARTED_ISO=markers.iso(NOW), AGENT_RESULT="success", AGENT_OUT_ID=str(run * 10 + 1),
                 VERIFY_RESULT="success", VERIFY_STATE=ver["state"], VERIFY_REASON=ver.get("reason", ""), VERIFICATION=ver.get("verification", ""),
                 VERIFIED_HEAD=ver["head_sha"], VERIFIED_BASE=ver["base_tip"], REVIEW_RESULT="success", REVIEW_STATE=rev["state"],
                 REVIEW_STRIKES=rev.get("strikes", ""), REVIEW_WAITED=rev.get("waited", ""), CLAUDE_RESULT="skipped", CHANGED_PATHS_SHA256=ver["paths_sha256"],
                 CHANGED_PATHS_COUNT=ver["paths_count"], **common)
        dispatched = self.control.did("dispatch")[before:]
        return (dict(dispatched[0][3]) if dispatched else None), archive, code

    def test_red_tests_go_back_to_the_writer_without_the_gate(self):
        gates = len(self.prompts["gate"])
        nxt, kept, code = self.run_with_tests(601, self.first_inputs(), "test -f src/comments/missing.ts || { echo 'FAIL newest seen first: expected 2026-11-02'; exit 3; }")
        self.assertEqual(code, 1, "the tests job fails when the tests are red")
        self.assertEqual(len(self.prompts["gate"]), gates, "no gate was asked")
        (line,) = self.reviews()
        self.assertEqual((line.verdict, line.error, line.engine), ("request_changes", "tests", "tests"))
        self.assertIn("exited 3", line.reasons[0])
        self.assertIn("FAIL newest seen first", line.reasons[0])
        self.assertIsNotNone(nxt, "a fix round, with the failure as its findings")
        self.assertEqual(int(nxt["round"]), 2)
        self.assertEqual(reviewcap.used(self.reviews(), "app", 7), 0, "not a review of the cap")
        # The next round's writer is told what failed.
        self.round_no = 1
        self.run_with_tests(602, nxt, "true", kept)
        self.assertIn("FAIL newest seen first", self.prompts["author"][-1].partition("BEGIN REVIEWER'S FINDINGS")[2])
        self.assertEqual(len(self.prompts["gate"]), gates + 1, "green: the gate is asked")

    def test_green_tests_change_nothing(self):
        _nxt, _kept, code = self.run_with_tests(611, self.first_inputs(), "git log -1 --format=%H > /dev/null && true")
        self.assertEqual(code, 0)
        self.assertNotIn("tests", [e.error for e in self.reviews()], "the gate's verdict, as before")
        self.assertEqual(len(self.prompts["gate"]), 1)

    def test_the_tests_run_with_no_credential(self):
        seen = {}
        real = subprocess.run

        def spy(args, **kwargs):
            if args[:2] == ["bash", "-c"]:
                seen.update(kwargs["env"])
            return real(args, **kwargs)

        with mock.patch.object(work.subprocess, "run", spy):
            self.run_with_tests(621, self.first_inputs(), "true")
        self.assertTrue(seen)
        for name in seen:
            self.assertNotRegex(name, r"TOKEN|KEY|SECRET|TICKET|PASSWORD", name)


class ContractChecks(TestsBeforeTheGate):
    """docs/how-it-works.md, "The contract's checks": the
    contract's `check:` lines run in the tests job on the verified commits;
    a line the system can judge that fails goes back to the writer before
    review, the rest reach the gate as the system's facts."""

    def rows(self, *rows):
        return json.dumps([{"n": n, "check": check, "pass": passes} for n, (check, passes) in enumerate(rows, 1)])

    def test_archive_commands_reach_sandbox_unchanged_across_rounds(self) -> None:
        self.case = json.loads(json.dumps(self.case))
        command = ("grep -Fxq '  image: pkg@sha256:abcd' check-bytes.txt && "
                   "grep -Fxq 'x::y' check-bytes.txt && grep -Fxq '<!-- literal -->' check-bytes.txt && "
                   "grep -Fxq '&lt;!-- authored @\u200bsha' check-bytes.txt")
        contract = f"Affected: operators\n1. The exact image is pinned.\n   check: {command}\n   pass: exit 0\n"
        author = self.case["rounds"][0]["author"]
        author["files"]["check-bytes.txt"] = "  image: pkg@sha256:abcd\nx::y\n<!-- literal -->\n&lt;!-- authored @\u200bsha\n"
        author["out"]["acceptance.md"] = contract
        nxt, kept, code = self.run_with_tests(645, self.first_inputs(), "true")
        self.assertEqual(code, 0)
        self.assertIsNotNone(nxt)
        _nxt, _kept, code = self.run_with_tests(646, nxt, "true", kept)
        self.assertEqual(code, 0)
        for run in (645, 646):
            (result,) = work.read_json_file(os.path.join(self.tmp.name, str(run), "tests", "tests-out", "qa.json"))["rows"]
            self.assertEqual((result["check"], result["state"]), (command, "passed"))

    def test_long_archive_command_executes_unchanged_across_rounds(self) -> None:
        self.case = json.loads(json.dumps(self.case))
        command = 'python3 -c \'from pathlib import Path; import re; report=Path("docs/ci-runner-audit.md").read_text(); actual=[(p.name,str(i)) for p in Path(".github/workflows").glob("*.yml") for i,line in enumerate(p.read_text().splitlines(),1) if line.startswith("    runs-on:")]; cited=re.findall(r"/\\.github/workflows/([^/#]+)#L(\\d+)\\)","\\n".join(line for line in report.splitlines() if line.startswith("| ["))); assert sorted(actual)==sorted(cited)\''
        contract = f"Affected: operators\n1. Runner citations match.\n   check: {command}\n   pass: exit 0\n"
        author = self.case["rounds"][0]["author"]
        seed = os.path.join(self.tmp.name, "seed")
        with open(os.path.join(seed, ".github", "workflows", "ci.yml"), "w") as handle:
            handle.write("jobs:\n  test:\n    runs-on: self-hosted\n")
        sh(seed, "add", ".github/workflows/ci.yml")
        sh(seed, "commit", "-q", "-m", "Seed runner fixture")
        sh(seed, "push", "-q", self.bare, "main")
        author["files"]["docs/ci-runner-audit.md"] = "| [CI](/.github/workflows/ci.yml#L3) |\n"
        author["out"]["acceptance.md"] = contract
        nxt, kept, code = self.run_with_tests(647, self.first_inputs(), "true")
        result_path = os.path.join(self.tmp.name, "647", "tests", "tests-out", "qa.json")
        (result,) = work.read_json_file(result_path)["rows"]
        self.assertEqual(code, 0, result)
        self.assertIsNotNone(nxt)
        _nxt, _kept, code = self.run_with_tests(648, nxt, "true", kept)
        self.assertEqual(code, 0)
        for run in (647, 648):
            (result,) = work.read_json_file(os.path.join(self.tmp.name, str(run), "tests", "tests-out", "qa.json"))["rows"]
            self.assertEqual((result["check"], result["state"], result["exit"]), (command, "passed", 0))
        for prompt in self.prompts["gate"]:
            block = prompt.partition("BEGIN CONTRACT CHECKS RUN BY THE SYSTEM")[2]
            checks = [json.loads(line.removeprefix("check: ")) for line in block.splitlines() if line.startswith("check: ")]
            self.assertEqual(checks, [command])

    def test_a_failing_line_is_caught_before_review(self):
        gates = len(self.prompts["gate"])
        nxt, _kept, code = self.run_with_tests(631, self.first_inputs(), "true",
                                               qa=self.rows(("true", "exit 0"), ("echo the old words", 'prints "the new words"')))
        self.assertEqual(code, 1)
        self.assertEqual(len(self.prompts["gate"]), gates, "no gate was asked")
        (line,) = self.reviews()
        self.assertEqual((line.verdict, line.error), ("request_changes", "tests"))
        self.assertIn("Line 2 of the acceptance contract does not hold", line.reasons[0])
        self.assertIn("the old words", line.reasons[0])
        self.assertIsNotNone(nxt, "a fix round, with the failure as its findings")
        self.assertEqual(reviewcap.used(self.reviews(), "app", 7), 0, "not a review of the cap")

    def test_the_gate_sees_each_lines_result(self):
        _nxt, _kept, code = self.run_with_tests(641, self.first_inputs(), "true",
                                                qa=self.rows(("git log -1 --format=%H", "exit 0"), ("echo two columns", "the table has two columns")))
        self.assertEqual(code, 0)
        prompt = self.prompts["gate"][-1]
        self.assertIn("The system ran the acceptance contract's 2 check line(s) on these commits", prompt)
        block = prompt.partition("BEGIN CONTRACT CHECKS RUN BY THE SYSTEM")[2]
        self.assertIn("line 1: passed, exit 0", block)
        self.assertIn("line 2: unchecked, exit 0; output ends: two columns", block)

    def test_gate_evidence_preserves_executable_check(self) -> None:
        command = ("printf '%0600d\\n' 0; printf '%b\\n' '\\040\\040enabled: true' | tee acceptance-values.yaml; "
                   + ": " + "padding" * 25 + "; grep -q '^  enabled: true$' acceptance-values.yaml")
        _nxt, _kept, code = self.run_with_tests(642, self.first_inputs(), "true",
                                              qa=work.qa_output(f"Affected: users\n1. Indentation holds.\n   check: {command}\n   pass: exit 0"))
        self.assertEqual(code, 0)
        prompt = self.prompts["gate"][-1]
        block = prompt.partition("BEGIN CONTRACT CHECKS RUN BY THE SYSTEM")[2]
        checks = [json.loads(line.removeprefix("check: ")) for line in block.splitlines() if line.startswith("check: ")]
        self.assertEqual(checks, [command])
        (result,) = work.read_json_file(os.path.join(self.tmp.name, "642", "tests", "tests-out", "qa.json"))["rows"]
        self.assertEqual(len(result["tail"]), work.QA_TAIL)
        output_line = next(line for line in block.splitlines() if "; output ends: " in line)
        self.assertEqual(len(output_line.partition("; output ends: ")[2]), 400)
        rerun = subprocess.run(["bash", "-c", checks[0]], cwd=os.path.join(self.tmp.name, "642", "tests", "agent-area", "repo"),
                               capture_output=True, check=False)
        self.assertEqual(rerun.returncode, 0, rerun.stderr)

    def test_failed_check_reaches_next_author_verbatim(self) -> None:
        command = ("printf '%0600d\\n' 0; printf '%b\\n' '\\040\\040enabled: true' | tee acceptance-values.yaml; "
                   + ": " + "padding" * 75 + "; grep -q '^  enabled: true$' acceptance-values.yaml")
        nxt, kept, code = self.run_with_tests(643, self.first_inputs(), "true",
                                            qa=self.rows((command, "exit 1")))
        self.assertEqual(code, 1)
        self.assertIn(command, self.reviews()[0].reasons[0])
        self.round_no = 1
        self.run_with_tests(644, nxt, "true", kept)
        findings = self.prompts["author"][-1].partition("BEGIN REVIEWER'S FINDINGS")[2]
        self.assertIn(command, findings)

    def test_no_lines_no_block(self):
        self.run_with_tests(651, self.first_inputs(), "true", qa="")
        self.assertNotIn("BEGIN CONTRACT CHECKS RUN BY THE SYSTEM", self.prompts["gate"][-1])


def test_env(run, inputs, task):
    values = dict(ENV, GITHUB_RUN_ID=str(run), GITHUB_REF_NAME="main", IN_TASK_HASH=task)
    values.update({f"IN_{key.upper()}": str(value) for key, value in inputs.items() if key != "nonce"})
    return values


class ReplayWhatCiDoesNotRun(Replay):
    """The same ticket where the default branch's workflow runs a fixed list
    without the new spec: only a workflow change fixes that, so the reviewer
    approves the spec and files the change for a person."""

    CASE = "acme-site-3136-ci-missing"
    check_ci = ReplayWhatCiRuns.check_ci

    def test_the_workflow_change_is_a_ticket_not_a_rejection(self):
        self.check_ci()
        tickets = [c["body"] for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs if "agent-ghost-tickets" in c["body"]]
        self.assertTrue(any("source=gate" in body and "Run e2e/cli-phone.spec.ts in the e2e job" in body for body in tickets))


class BrokerRestarted(Replay):
    """bromigOS#222, 2026-11-30: the broker's pin rollout landed while a
    ghost's Agent job ran; its egress and session grants, which the broker
    keeps in memory, were gone ("unknown_grant"). Grants now survive a
    restart in the broker's state file; as the backstop for a restart the
    file did not cover, an attempt that published nothing takes its start
    back when the broker's /healthz says it started while the run's model
    jobs held its grants."""

    CASE = "acme-admin-475"

    def run_with_broker(self, started_at, run=961, agent="success", extra=(), running=False, previous_stop=None):
        self.control.jobs[run] = [
            {"id": 1, "name": "Prepare", "started_at": markers.iso(NOW - timedelta(minutes=40)), "completed_at": markers.iso(NOW - timedelta(minutes=39)),
             "status": "completed", "runner_name": "r1"},
            {"id": 2, "name": "Ticket (author)", "started_at": markers.iso(NOW - timedelta(minutes=39)), "completed_at": markers.iso(NOW - timedelta(minutes=38)),
             "status": "completed", "runner_name": "r2"},
            {"id": 3, "name": "Agent", "started_at": markers.iso(NOW - timedelta(minutes=38)), "runner_name": "r3",
             **({"status": "in_progress"} if running else
                {"completed_at": markers.iso(NOW - timedelta(minutes=10)), "status": "completed", "conclusion": agent})},
            *extra]

        class Answer(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def urlopen(url, timeout=None):
            self.asked.append(url)
            body = {"status": "ok"} if started_at is None else {"status": "ok", "started_at": started_at}
            if previous_stop is not None:
                body["previous_stop"] = previous_stop
            return Answer(json.dumps(body).encode())

        self.asked = []
        patcher = mock.patch.object(work.urllib.request, "urlopen", urlopen)
        patcher.start()
        self.addCleanup(patcher.stop)
        real_job = self.job

        def job(run_, name, inputs, step, **env):
            return real_job(run_, name, inputs, step, **(dict(env, AGENT_BROKER_URL="http://broker.lab:8080") if step == "finish" else env))

        self.job = job
        return self.one_run(run, self.first_inputs())

    def refunds(self):
        lines = markers.run_entries([c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], ACTIONS_BOT)
        return [line for line in lines if line["kind"] == "refund"]

    def test_a_restart_a_finished_run_lived_through_is_not_its_ending(self):
        """2026-11-30 and 12-01: 12 of the 13 runs refunded for a restart had
        every job succeed and ended on their own (the reviewer, too large,
        the agent's own word)."""
        # The gate asked for changes; with no round left the attempt ends, and it counts.
        with mock.patch.object(work.config, "load", lambda path=None, need_timezone=True: fx.cfg(review_fix_rounds=0)):
            inputs, _kept, _ver = self.run_with_broker(markers.iso(NOW - timedelta(minutes=20)))
        self.assertIsNone(inputs)
        self.assertEqual(self.refunds(), [])
        record = [e[3] for e in self.gh.did("comment") if e[2] == 7][-1]
        self.assertNotIn("this start does not count", record)

    def test_a_restart_while_a_grant_job_failed_takes_the_start_back(self):
        with mock.patch.object(work.config, "load", lambda path=None, need_timezone=True: fx.cfg(review_fix_rounds=0)):
            self.run_with_broker(markers.iso(NOW - timedelta(minutes=20)), agent="failure")
        self.assertEqual(self.asked, ["http://broker.lab:8080/healthz"])
        (refund,) = self.refunds()
        self.assertEqual(refund["run"], 961)
        record = [e[3] for e in self.gh.did("comment") if e[2] == 7][-1]
        self.assertIn("the account broker restarted at", record)
        self.assertIn("that job failed", record)
        self.assertIn("this start does not count", record)
        # EXAMPLE-650: not the change's doing, so the next tick tries again: never a stuck label for a person to take off.
        self.assertIn("the account broker restarted under it", record)
        self.assertIn("the next tick tries again", record)
        self.assertNotIn(("add_labels", "app", 7, ("agent-stuck",)), self.gh.log)

    def test_a_restart_between_the_ticket_and_a_failed_redeem_takes_the_start_back(self):
        """acme-admin#482, 2026-11-30: the broker restarted at 16:55:55,
        after Ticket (author) ended and before Agent began; Agent's ticket was
        refused. The one restart refund of thirteen whose run it ended."""
        with mock.patch.object(work.config, "load", lambda path=None, need_timezone=True: fx.cfg(review_fix_rounds=0)):
            # Ticket (author) ended 38 minutes ago and Agent began 38 minutes ago; the restart falls between in the same minute.
            self.run_with_broker(markers.iso(NOW - timedelta(minutes=38, seconds=30)), agent="failure")
        (refund,) = self.refunds()
        self.assertEqual(refund["run"], 961)

    @staticmethod
    def skipped(name, minutes_ago):
        """A job GitHub skipped: it never ran, but it has start and end
        times (the end a second before the start), as GitHub writes them."""
        return {"id": 9 if "Ticket" in name else 10, "name": name, "status": "completed", "conclusion": "skipped",
                "started_at": markers.iso(NOW - timedelta(minutes=minutes_ago)), "completed_at": markers.iso(NOW - timedelta(minutes=minutes_ago, seconds=1))}

    def test_skipped_second_review_jobs_across_a_restart_give_no_refund(self):
        """The other company's run 46857939526 (acme-api#1881), 2026-12-02: Ticket
        (author) and Agent succeeded, the broker restarted at 10:23:03 while
        the gate ran, and the second review's two jobs were skipped at
        10:24:30 (after the restart). The skipped jobs counted as failed, and
        the run was refunded; so were all 7 of the other company's restart refunds of
        2026-12-01 and 12-02."""
        skipped = (self.skipped("Ticket (second-review)", 2), self.skipped("Second review (Claude, no tools)", 2))
        with mock.patch.object(work.config, "load", lambda path=None, need_timezone=True: fx.cfg(review_fix_rounds=0)):
            self.run_with_broker(markers.iso(NOW - timedelta(minutes=5)), extra=skipped)
        self.assertEqual(self.refunds(), [])
        record = [e[3] for e in self.gh.did("comment") if e[2] == 7][-1]
        self.assertNotIn("this start does not count", record)

    def test_a_grant_job_that_failed_was_cancelled_or_timed_out_or_still_runs_gives_a_refund(self):
        restart = NOW - timedelta(minutes=20)
        skipped = (self.skipped("Ticket (second-review)", 2), self.skipped("Second review (Claude, no tools)", 2))
        for agent, running in (("failure", False), ("cancelled", False), ("timed_out", False), ("", True)):
            self.setUp()
            with mock.patch.object(work.config, "load", lambda path=None, need_timezone=True: fx.cfg(review_fix_rounds=0)):
                self.run_with_broker(markers.iso(restart), agent=agent, extra=skipped, running=running)
            (refund,) = self.refunds()
            self.assertEqual(refund["run"], 961, agent)
            # The refund names the broker's start: the count of starts voided per restart.
            self.assertEqual(refund["restart"], markers.epoch_of(restart), agent)
            self.assertEqual(markers.restart_refunds(self.refunds()), {markers.epoch_of(restart): 1})

    def test_the_restart_refund_line_is_the_count_and_still_takes_the_start_back(self):
        first, second = NOW - timedelta(hours=2), NOW - timedelta(minutes=20)
        lines = [fx.comment(markers.run_marker("refund", "app", issue, EPOCH, run=run, restart=when) + "\nnote", user=ACTIONS_BOT)
                 for issue, run, when in ((7, 971, first), (8, 972, first), (9, 973, second))]
        entries = markers.run_entries(lines + [fx.comment(markers.run_marker("refund", "app", 10, EPOCH, run=974) + "\nnote", user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual(markers.restart_refunds(entries), {markers.epoch_of(first): 2, markers.epoch_of(second): 1})
        # A refund line with the field is still a refund to the planner.
        plan = planner_with([fx.started("app", 7), lines[0]], [], (971,))
        self.assertEqual(len(plan.item("app", 7, EPOCH).starts), 0)
        with self.assertRaises(ValueError):
            markers.run_marker("start", "app", 7, EPOCH, run=971, restart=first)

    def test_the_refund_line_says_how_the_broker_before_stopped(self):
        """EXAMPLE-650: the restart's cause (the broker's /healthz
        `previous_stop`), for the shift doctor's count of restarts."""
        for previous, cause, words in (("crash", "crash", "(it had crashed)"), ("shutdown", "shutdown", "(it was stopped: a new image or a lab update)"),
                                       (None, "unknown", ""), ("rebooted", "unknown", "")):
            self.setUp()
            with mock.patch.object(work.config, "load", lambda path=None, need_timezone=True: fx.cfg(review_fix_rounds=0)):
                self.run_with_broker(markers.iso(NOW - timedelta(minutes=20)), agent="failure", previous_stop=previous)
            (refund,) = self.refunds()
            self.assertEqual(refund["cause"], cause, previous)
            record = [e[3] for e in self.gh.did("comment") if e[2] == 7][-1]
            self.assertIn(f"restarted at {markers.iso(NOW - timedelta(minutes=20))}{' ' + words if words else ''} while", record)
        with self.assertRaises(ValueError):
            markers.run_marker("refund", "app", 7, EPOCH, run=971, cause="crash")
        with self.assertRaises(ValueError):
            markers.run_marker("refund", "app", 7, EPOCH, run=971, restart=NOW, cause="meteor")

    def test_restart_refunds_have_their_own_count(self):
        """EXAMPLE-650: starts a broker restart voided never use up the refunds
        a dead gateway gets, and a broker that keeps restarting under one
        ticket still ends in a person after MAX_RESTART_REFUNDS."""
        when = NOW - timedelta(minutes=20)
        plain = [fx.comment(markers.run_marker("refund", "app", 7, EPOCH, run=951) + "\nnote", user=ACTIONS_BOT) for _ in range(5)]
        restarts = [fx.comment(markers.run_marker("refund", "app", 7, EPOCH, run=951, restart=when) + "\nnote", user=ACTIONS_BOT) for _ in range(9)]
        plan = planner_with([fx.started("app", 7) for _ in range(14)] + plain + restarts, [], (951,))
        self.assertEqual(len(plan.item("app", 7, EPOCH).starts), 14 - markers.MAX_REFUNDS - markers.MAX_RESTART_REFUNDS)
        plan = planner_with([fx.started("app", 7) for _ in range(3)] + restarts[:3], [], (951,))
        self.assertEqual(len(plan.item("app", 7, EPOCH).starts), 0, "three restarts voided three starts: none counts")

    def test_a_restart_after_the_failed_job_ended_changes_nothing(self):
        with mock.patch.object(work.config, "load", lambda path=None, need_timezone=True: fx.cfg(review_fix_rounds=0)):
            self.run_with_broker(markers.iso(NOW - timedelta(minutes=5)), agent="failure")
        self.assertEqual(self.refunds(), [])

    def test_a_restart_before_or_after_the_model_jobs_changes_nothing(self):
        for started in (markers.iso(NOW - timedelta(hours=2)), markers.iso(NOW - timedelta(minutes=5)), None):
            self.setUp()
            with mock.patch.object(work.config, "load", lambda path=None, need_timezone=True: fx.cfg(review_fix_rounds=0)):
                self.run_with_broker(started)
            self.assertEqual(self.refunds(), [], started)


class ReviewerUnavailable(Replay):
    """mehshell#5, 2026-11-30 08:02Z: the review gateway answered 503 for both
    gate models. A reviewer that cannot answer is not the change's doing: it
    spends no attempt and is no rejection; and the time the gate spent waiting
    for the gateway is not the round's."""

    CASE = "acme-admin-475"

    def test_saved_unpublished_fix_is_reviewed_and_pushed_without_another_writer(self):
        self.case = json.loads(json.dumps(self.case))
        self.case["rounds"][0]["gate"] = {"verdict": "unavailable"}
        self.case["rounds"][1]["gate"] = {"verdict": "approve", "risk": "low", "reasons": []}
        base = sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "main").strip()
        sh(self.tmp.name, "--git-dir", self.bare, "branch", "agent/issue-7", base)
        pull = self.gh.add_pull("app", 12, 7, sha=base)
        self.gh.branch_pulls[("app", "agent/issue-7")] = [pull]
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready")]
        self.gh.checks[("app", base)] = [fx.check()]
        self.control.state_issue("Reviews", 2, [fx.ledger("app", 7, base, "request_changes", "high", engine="gate")])
        first = dict(self.first_inputs(), mode="fix", pr=12, reason="review")
        self.control.run_ledger(fx.comment(markers.run_marker("start", "app", 7, EPOCH, "fix", 1, self.task,
                                                            run=fx.TICK_RUN, family=first.get("family", "claude")), user=ACTIONS_BOT))
        _next, archive, verified = self.one_run(951, first)
        self.assertEqual(self.outputs.get("keep"), "true")
        self.job(951, "finish", first, "kept", KEPT_ID="9511")
        (line,) = markers.kept_entries([c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], ACTIONS_BOT)
        self.assertEqual((line["contract"], line["base"]), ("none", base))
        self.gh.control_issues = self.control.control_issues
        self.gh.comment_map.update(self.control.comment_map)
        cfg = getattr(self, "planner_cfg", fx.cfg(review_retry_minutes=0))
        planned = planner.build_plan(cfg, self.gh, NOW, 2, ())
        (action,) = [a for a in planned["actions"] if a["type"] == "work"]
        self.assertEqual((action["mode"], action["reason"]), ("fix", "resume"))
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor = act.Actor(cfg, self.gh, self.control, "main")
            actor.run({"actions": [action]})
        self.assertEqual(actor.failed, 0)
        ((_, workflow, _, resumed),) = self.control.did("dispatch")
        self.assertEqual((workflow, resumed["round"], resumed["prior"]),
                         ("work.yml", "2", f"{line['run']}.{line['archive']}.{line['sha256']}.{line['head']}.{line['base']}.none"))
        with mock.patch.dict(ENV, {"AGENT_ACCOUNT_COUNT": "0"}):
            _next, _archive, retried = self.one_run(952, resumed, archive, author_token="")
        self.assertEqual(len(self.prompts["author"]), 1)
        self.assertEqual(retried["head_sha"], verified["head_sha"])
        self.assertEqual(sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "agent/issue-7").strip(), verified["head_sha"],
                         [entry[3] for entry in self.gh.did("comment")][-1:])
        self.assertEqual(self.gh.did("create_pull"), [])

    def test_unavailable_review_keeps_commits_and_retries_without_the_writer(self):
        self.case = json.loads(json.dumps(self.case))
        self.case["rounds"][0]["gate"] = {"verdict": "unavailable"}
        self.case["rounds"][1]["gate"] = {"verdict": "approve", "risk": "low", "reasons": []}
        first = self.first_inputs()
        _next, archive, verified = self.one_run(951, first)
        self.assertEqual(self.outputs.get("keep"), "true")
        self.job(951, "finish", first, "kept", KEPT_ID="9511")
        lines = markers.kept_entries([c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], ACTIONS_BOT)
        (line,) = lines
        self.assertTrue(line["pending_review"])
        prior = f"{line['run']}.{line['archive']}.{line['sha256']}.{line['head']}.{line['base']}.{line['contract']}"
        resumed = dict(first, attempt=2, round=2, prior=prior, reason="resume")
        with mock.patch.dict(ENV, {"AGENT_ACCOUNT_COUNT": "0"}):
            _next, _archive, retried = self.one_run(952, resumed, archive, author_token="")
        self.assertEqual(len(self.prompts["author"]), 1)
        self.assertEqual(retried["head_sha"], verified["head_sha"])
        self.assertEqual(len(self.published()), 1)

    def test_gpt_archive_resumes_without_an_author_key(self):
        self.gpt_resume(self.test_unavailable_review_keeps_commits_and_retries_without_the_writer)

    def test_gpt_fix_archive_resumes_without_an_author_key(self):
        self.gpt_resume(self.test_saved_unpublished_fix_is_reviewed_and_pushed_without_another_writer)

    def gpt_resume(self, scenario):
        from dataclasses import replace
        cfg = replace(fx.cfg(), work_gpt_model="gpt-6.2-sol", work_gpt_merge="after_review", review_second="gateway")
        self.planner_cfg = replace(cfg, limits={**cfg.limits, "review_retry_minutes": 0})
        original_inputs = self.first_inputs
        with (mock.patch.object(work.config, "load", return_value=cfg),
              mock.patch.object(work.codex_cli, "ensure_cli", return_value="/cli/codex"),
              mock.patch.object(work.codex_cli, "run_exec", side_effect=self.author),
              mock.patch.object(work.reviewing, "gateway_second", side_effect=lambda cfg, prompt, key, model, **kw:
                                (self.gate(cfg, prompt, key)[2], {"status": "ok", "note": "", "model": "isolated-reviewer", "review_context": "fresh"})),
              mock.patch.object(self, "first_inputs", side_effect=lambda: dict(original_inputs(), family="gpt"))):
            scenario()
        with open(os.path.join(self.agent_machine(952), "agent-run.json")) as handle:
            report = json.load(handle)
        self.assertEqual((report["family"], report["turns"], report["subtype"]), ("gpt", 0, "review_retry"))

    def test_review_only_decision_and_archive_must_agree(self):
        self.test_unavailable_review_keeps_commits_and_retries_without_the_writer()
        prep_dir = os.path.join(self.tmp.name, "952", "prepare")
        area = os.path.join(self.agent_machine(952), "agent-area")
        with open(os.path.join(area, "review-pending.json")) as handle:
            original = json.load(handle)
        first = self.first_inputs()
        resumed = dict(first, attempt=2, round=2, prior=original["prior"], reason="resume")
        for altered in ("flag", "missing", "head", "base", "prior", "bundle"):
            with self.subTest(altered=altered):
                shutil.rmtree(area)
                handoff.unpack(os.path.join(prep_dir, "agent-in.tar"), area)
                path = os.path.join(area, "review-pending.json")
                if altered == "missing":
                    os.remove(path)
                elif altered == "bundle":
                    os.remove(os.path.join(area, "round", "branch.bundle"))
                elif altered != "flag":
                    with open(path, "w") as handle:
                        json.dump(dict(original, **{altered: "f" * 40}), handle)
                with self.assertRaises(AssertionError):
                    self.job(952, "agent", resumed, "run", REVIEW_ONLY="false" if altered == "flag" else "true")
                with open(os.path.join(self.agent_machine(952), "agent-run.json")) as handle:
                    self.assertEqual(json.load(handle)["outcome"], "not_started")
        self.assertEqual(len(self.prompts["author"]), 1)

    def test_an_untrusted_pending_review_line_cannot_skip_the_writer(self):
        self.case = json.loads(json.dumps(self.case))
        self.case["rounds"][0]["gate"] = {"verdict": "unavailable"}
        first = self.first_inputs()
        _next, archive, _verified = self.one_run(951, first)
        self.job(951, "finish", first, "kept", KEPT_ID="9511")
        comments = [c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs]
        (line,) = markers.kept_entries(comments, ACTIONS_BOT)
        resumed = dict(first, attempt=2, round=2, reason="resume",
                       prior=f"{line['run']}.{line['archive']}.{line['sha256']}.{line['head']}.{line['base']}.{line['contract']}")
        for comment in comments:
            if markers.kept_entries([comment], ACTIONS_BOT):
                comment["user"] = {"login": "untrusted-person"}
        self.job(952, "prepare", resumed, "preflight")
        prep_dir = os.path.join(self.tmp.name, "952", "prepare")
        os.makedirs(os.path.join(prep_dir, "prior"), exist_ok=True)
        shutil.copy(archive, os.path.join(prep_dir, "prior", "agent-out.tar"))
        with self.assertRaises(SystemExit):
            self.job(952, "prepare", resumed, "prepare")
        self.assertEqual(self.outputs["review_only"], "false")
        self.assertFalse(os.path.exists(os.path.join(prep_dir, "agent-in.tar")))
        self.assertEqual(len(self.prompts["author"]), 1)

    def test_a_new_work_base_move_holds_without_a_writer(self):
        self.case = json.loads(json.dumps(self.case))
        self.case["rounds"][0]["gate"] = {"verdict": "unavailable"}
        first = self.first_inputs()
        _next, archive, _verified = self.one_run(951, first)
        self.job(951, "finish", first, "kept", KEPT_ID="9511")
        (line,) = markers.kept_entries([c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], ACTIONS_BOT)
        resumed = dict(first, attempt=2, round=2, reason="resume",
                       prior=f"{line['run']}.{line['archive']}.{line['sha256']}.{line['head']}.{line['base']}.{line['contract']}")
        seed = os.path.join(self.tmp.name, "seed")
        sh(seed, "commit", "--allow-empty", "-q", "-m", "Default branch moved")
        sh(seed, "push", "-q", self.bare, "HEAD:main")
        self.job(952, "prepare", resumed, "preflight")
        prep_dir = os.path.join(self.tmp.name, "952", "prepare")
        os.makedirs(os.path.join(prep_dir, "prior"), exist_ok=True)
        shutil.copy(archive, os.path.join(prep_dir, "prior", "agent-out.tar"))
        with self.assertRaises(SystemExit):
            self.job(952, "prepare", resumed, "prepare")
        self.assertFalse(os.path.exists(os.path.join(prep_dir, "agent-in.tar")))
        self.assertEqual(len(self.prompts["author"]), 1)

    def test_a_pr_move_after_dispatch_preserves_the_saved_fix_without_writing(self):
        self.case = json.loads(json.dumps(self.case))
        self.case["rounds"][0]["gate"] = {"verdict": "unavailable"}
        base = sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "main").strip()
        sh(self.tmp.name, "--git-dir", self.bare, "branch", "agent/issue-7", base)
        pull = self.gh.add_pull("app", 12, 7, sha=base)
        first = dict(self.first_inputs(), mode="fix", pr=12, reason="review")
        _next, archive, _verified = self.one_run(951, first)
        self.job(951, "finish", first, "kept", KEPT_ID="9511")
        (line,) = markers.kept_entries([c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], ACTIONS_BOT)
        resumed = dict(first, attempt=2, round=2, reason="resume",
                       prior=f"{line['run']}.{line['archive']}.{line['sha256']}.{line['head']}.{line['base']}.none")
        seed = os.path.join(self.tmp.name, "seed")
        sh(seed, "commit", "--allow-empty", "-q", "-m", "Another push")
        sh(seed, "push", "-q", self.bare, "HEAD:agent/issue-7")
        pull["head"]["sha"] = sh(seed, "rev-parse", "HEAD").strip()
        self.job(952, "prepare", resumed, "preflight")
        prep_dir = os.path.join(self.tmp.name, "952", "prepare")
        os.makedirs(os.path.join(prep_dir, "prior"), exist_ok=True)
        shutil.copy(archive, os.path.join(prep_dir, "prior", "agent-out.tar"))
        with self.assertRaises(SystemExit):
            self.job(952, "prepare", resumed, "prepare")
        self.assertFalse(os.path.exists(os.path.join(prep_dir, "agent-in.tar")))
        self.assertEqual(len(self.prompts["author"]), 1)

    def test_a_second_outage_keeps_the_same_commits_again_without_a_writer(self):
        self.case = json.loads(json.dumps(self.case))
        for row in self.case["rounds"][:2]:
            row["gate"] = {"verdict": "unavailable"}
        first = self.first_inputs()
        _next, archive, verified = self.one_run(951, first)
        self.job(951, "finish", first, "kept", KEPT_ID="9511")
        (line,) = markers.kept_entries([c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], ACTIONS_BOT)
        resumed = dict(first, attempt=2, round=2, reason="resume",
                       prior=f"{line['run']}.{line['archive']}.{line['sha256']}.{line['head']}.{line['base']}.{line['contract']}")
        with mock.patch.dict(ENV, {"AGENT_ACCOUNT_COUNT": "0"}):
            _next, _archive, retried = self.one_run(952, resumed, archive, author_token="")
        self.assertEqual(len(self.prompts["author"]), 1)
        self.assertEqual(retried["head_sha"], verified["head_sha"])
        self.assertEqual(self.outputs.get("keep"), "true")

    def test_a_reviewer_that_cannot_answer_spends_no_attempt(self):
        self.case = json.loads(json.dumps(self.case))
        self.case["rounds"][0]["gate"] = {"verdict": "unavailable", "waited": 300}
        inputs, _kept, ver = self.one_run(951, self.first_inputs())
        self.assertIsNone(inputs, "no round: there is nothing to fix")
        record = [e[3] for e in self.gh.did("comment") if e[2] == 7][-1]
        self.assertIn("this start does not count", record)
        lines = markers.run_entries([c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], ACTIONS_BOT)
        (refund,) = [line for line in lines if line["kind"] == "refund"]
        self.assertEqual((refund["issue"], refund["run"]), (7, 951))
        plan = planner_with([fx.started("app", 7)] + [c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], [], (951,))
        self.assertEqual((len(plan.item("app", 7, EPOCH).starts), plan.rejections("app", 7, None)), (0, 0))
        self.assertNotIn(("add_labels", "app", 7, ("agent-stuck",)), self.gh.log)

    def test_a_dead_gateway_still_ends_in_a_person(self):
        refunds = [fx.comment(markers.run_marker("refund", "app", 7, EPOCH, run=951), user=ACTIONS_BOT) for _ in range(5)]
        plan = planner_with([fx.started("app", 7) for _ in range(6)] + refunds, [], (951,))
        self.assertEqual(len(plan.item("app", 7, EPOCH).starts), 6 - markers.MAX_REFUNDS)

    def test_time_waiting_for_the_gateway_is_not_the_rounds(self):
        self.case = json.loads(json.dumps(self.case))
        self.case["rounds"][0]["gate"]["waited"] = 1800
        self.control.jobs[952] = RoundPieces.jobs_that_ran((80, 80, 75), (75, 75, 1), (1, 0, None))
        inputs, _kept, _ver = self.one_run(952, self.first_inputs())
        self.assertIsNotNone(inputs, "79 minutes ran, 30 of them waiting for the gateway")
        self.assertEqual(int(inputs["timeout_minutes"]), 41)


class ReplayWorkflowChangedMidRun(Replay):
    """mehshell#5, 2026-11-30: fix round 2 was approved, then GitHub refused
    the push ("refusing to allow a GitHub App to create or update workflow
    .github/workflows/ci.yml") because mehshell#9 had changed ci.yml on the
    default branch meanwhile. The attempt goes on from the current default
    branch, through the checks and the reviewer again, and is not spent."""

    CASE = "acme-site-3136"

    def approved_then(self, round_two_files, main_files, round_one_files=None):
        spec = round_one_files or self.case["rounds"][1]["author"]["files"]
        self.case = {**self.case, "rounds": [
            {"author": {"files": spec, "out": self.case["rounds"][0]["author"]["out"]}, "gate": {"verdict": "approve", "risk": "low", "reasons": ["[ok] Fine."]}},
            {"author": {"files": round_two_files}, "gate": {"verdict": "approve", "risk": "low", "reasons": ["[ok] Still fine on the new base."]}},
        ]}
        real, refused = work.push_checked, []

        def push(check, inputs, url, token):
            if not refused:
                refused.append(check["head"])
                # The default branch changes a workflow while the run works.
                for path, text in {".github/workflows/ci.yml": "name: ci\non: push\n", **main_files}.items():
                    os.makedirs(os.path.dirname(os.path.join(self.tmp.name, "seed", path)), exist_ok=True)
                    with open(os.path.join(self.tmp.name, "seed", path), "w") as handle:
                        handle.write(text)
                sh(os.path.join(self.tmp.name, "seed"), "add", "-A")
                sh(os.path.join(self.tmp.name, "seed"), "commit", "-q", "-m", "ci: a new step")
                sh(os.path.join(self.tmp.name, "seed"), "push", "-q", self.bare, "main")
                return ("GitHub refused the push: ! [remote rejected] agent/issue-7 (refusing to allow a GitHub App to create or update workflow "
                        "`.github/workflows/ci.yml` without `workflows` permission)")
            return real(check, inputs, url, token)

        patcher = mock.patch.object(work, "push_checked", push)
        patcher.start()
        self.addCleanup(patcher.stop)
        return refused

    def test_an_approved_change_refused_for_a_workflow_goes_on_from_the_new_default_branch(self):
        refused = self.approved_then({}, {})
        self.replay()
        self.assertEqual(self.round_no, 2)
        (line,) = self.round_lines()
        self.assertEqual((line["round"], line["run"]), (2, 601))
        first = [entry[3] for entry in self.gh.did("comment") if entry[2] == 7][0]
        self.assertIn("refused the push because the default branch changed a workflow file", first)
        self.assertIn("this does not count as an attempt", first)
        self.assertIn("replayed your approved commits onto the current default branch (they applied cleanly)", self.prompts["author"][1])
        self.assertIn(f"A reviewer approved this change for commit {refused[0]}", self.prompts["gate"][1], "reviewed again, in full")
        self.assertNotIn("re-review", self.prompts["gate"][1])
        (pull,) = self.published()
        main = sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "main")
        self.assertEqual(sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "agent/issue-7^"), main, "on top of the current default branch")
        self.assertEqual(sh(self.tmp.name, "--git-dir", self.bare, "diff", "--name-only", "main", "agent/issue-7"), "e2e/cli-phone.spec.ts")
        # Not a start, so not a spent attempt; no rejection either.
        plan = planner_with([fx.started("app", 7)] + [c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs],
                            [c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], (601, 602))
        self.assertEqual((len(plan.item("app", 7, EPOCH).starts), plan.rejections("app", 7, None)), (1, 0))

    def test_with_no_time_left_to_go_on_the_start_is_taken_back(self):
        self.approved_then({}, {})
        self.control.jobs[601] = RoundPieces.jobs_that_ran((89, 89, 1), (1, 0, None))
        inputs, _kept, _ver = self.one_run(601, self.first_inputs())
        self.assertIsNone(inputs)
        record = [e[3] for e in self.gh.did("comment") if e[2] == 7][-1]
        self.assertIn("this start does not count", record)
        self.assertIn("less than 15 minutes", record)
        lines = markers.run_entries([c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], ACTIONS_BOT)
        self.assertEqual([line["kind"] for line in lines if line["kind"] in ("refund", "round")], ["refund"])

    def test_commits_that_no_longer_apply_are_made_again(self):
        # The default branch also changed the page the change touches: the
        # replay does not apply, and the author makes the change again.
        files = {**self.case["rounds"][1]["author"]["files"], "src/cli/page.tsx": "export const width = 'min(100%, 390px)';\n"}
        self.approved_then(files, {"src/cli/page.tsx": "export const width = '100vw';\n"}, round_one_files=files)
        self.replay()
        self.assertIn("did NOT apply cleanly to the current default branch", self.prompts["author"][1])
        (pull,) = self.published()
        self.assertEqual(sh(self.tmp.name, "--git-dir", self.bare, "show", "agent/issue-7:src/cli/page.tsx"), files["src/cli/page.tsx"].strip())
        self.assertEqual(sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "agent/issue-7^"), sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "main"))


class RoundPieces(Replay):
    """The guards of a fix round, one at a time, on the brodec#405 case."""

    CASE = "brodec-405"

    def first_round(self):
        inputs, kept, ver = self.one_run(801, self.first_inputs())
        self.assertEqual(inputs["round"], "2")
        return inputs, kept, ver

    def prepare_round(self, inputs, kept, run=802):
        fx.register(run, "work.yml", "work app#7 new a1", created=markers.iso(NOW), status="in_progress")
        prep_dir = os.path.join(self.tmp.name, str(run), "prepare")
        os.makedirs(os.path.join(prep_dir, "prior"), exist_ok=True)
        if kept:
            shutil.copy(kept, os.path.join(prep_dir, "prior", "agent-out.tar"))
        machine = os.path.join(self.tmp.name, str(run), "prepare")
        values = dict(ENV, RUNNER_TEMP=machine, GITHUB_RUN_ID=str(run), IN_TASK_HASH=self.task, GH_TOKEN="a-token", CONTROL_TOKEN="control-token")
        values.update({f"IN_{key.upper()}": str(value) for key, value in inputs.items() if key != "nonce"})
        with mock.patch.dict(os.environ, values, clear=True):
            self.outputs = {}
            return work.prepare()

    def test_the_round_is_dispatched_with_what_the_next_one_needs_and_the_time_left(self):
        inputs, kept, ver = self.first_round()
        parsed = work.parse_prior(inputs["prior"])
        self.assertEqual((parsed["runs"], parsed["artifact"], parsed["sha256"], parsed["head"]), ([801], 8011, ver["handoff_sha256"], ver["head_sha"]))
        self.assertEqual(parsed["contract"], work.contract_digest(self.case["rounds"][0]["author"]["out"]["acceptance.md"]))
        self.assertEqual(int(inputs["timeout_minutes"]), 90, "what is left of the limit")
        self.assertEqual(handoff.sha256(kept), parsed["sha256"])
        labels = [entry for entry in self.gh.log if entry[0] in ("remove_label", "add_labels")]
        self.assertEqual(labels[-2:], [("remove_label", "app", 7, "agent-working"), ("add_labels", "app", 7, ("agent-working",))], "the mark is renewed, not dropped")

    def test_an_archive_that_is_not_the_one_verify_hashed_is_not_read(self):
        inputs, kept, _ver = self.first_round()
        with open(kept, "ab") as handle:
            handle.write(b"\0" * 1024)
        with self.assertRaises(SystemExit):
            self.prepare_round(inputs, kept)
        # None at all (its retention ended, or it was removed): not a failed
        # job, but `prior_gone`, which the finish job takes the start back for.
        self.assertEqual(self.prepare_round(inputs, None, run=803), 0)
        self.assertEqual((self.outputs["status"], self.outputs["prior_gone"]), ("prior_gone", f"{work.parse_prior(inputs['prior'])['run']}/{work.parse_prior(inputs['prior'])['artifact']}"))

    def test_a_contract_that_is_not_the_one_the_attempt_began_with_stops_the_round(self):
        inputs, kept, _ver = self.first_round()
        changed = dict(inputs, prior=work.prior_text(*[work.parse_prior(inputs["prior"])[k] for k in ("runs", "artifact", "sha256", "head", "base")], "e" * 64))
        with self.assertRaises(SystemExit):
            self.prepare_round(changed, kept)

    def test_findings_missing_from_the_ledger_stop_the_round(self):
        inputs, kept, _ver = self.first_round()
        for key, comments in self.control.comment_map.items():
            self.control.comment_map[key] = [c for c in comments if "agent-review " not in c["body"]]
        with self.assertRaises(SystemExit):
            self.prepare_round(inputs, kept)

    @staticmethod
    def jobs_that_ran(*spans):
        """This run's jobs as the Actions API lists them: (minutes ago it
        was created, minutes ago a runner started it, minutes ago it ended or
        None while it runs)."""
        out = []
        for number, (created, started, ended) in enumerate(spans):
            at = lambda m: markers.iso(NOW - timedelta(minutes=m))
            out.append({"id": number, "name": f"job {number}", "created_at": at(created), "started_at": at(started),
                        "completed_at": at(ended) if ended is not None else None, "status": "completed" if ended is not None else "in_progress",
                        "runner_name": f"runner-{number}"})
        return out

    def test_time_a_job_waited_for_a_runner_does_not_count(self):
        # The other company, 2026-11-30: a runner outage kept the review job waiting an
        # hour; the jobs themselves ran 20 minutes. The round gets 70.
        self.control.jobs[903] = self.jobs_that_ran((90, 89, 87), (87, 86, 76), (76, 74, 73), (73, 13, 10), (10, 4, None)) + [
            {"id": 9, "name": "queued", "created_at": markers.iso(NOW), "started_at": markers.iso(NOW), "status": "queued", "runner_name": None}]
        self.started = int(time.time()) - 90 * 60
        inputs, _kept, _ver = self.one_run(903, self.first_inputs())
        self.started = None
        self.assertIsNotNone(inputs, "the wall clock says 90 minutes, the jobs ran 20")
        self.assertEqual(int(inputs["timeout_minutes"]), 70)
        # Without the job records: the wall clock, queue and all.
        self.round_no = 0
        self.control.fail["run_jobs"] = work.GitHubError(502, "GET", "jobs", "bad gateway")
        self.started = int(time.time()) - 80 * 60
        inputs, _kept, _ver = self.one_run(904, self.first_inputs())
        self.started = None
        del self.control.fail["run_jobs"]
        self.assertIsNone(inputs)

    def test_no_round_when_the_time_limit_or_the_round_limit_would_be_passed(self):
        self.control.jobs[901] = self.jobs_that_ran((80, 80, 75), (75, 75, 1), (1, 0, None))
        inputs, _kept, _ver = self.one_run(901, self.first_inputs())
        self.assertIsNone(inputs)
        self.assertIn("less than 15 minutes of the attempt's time limit were left", [e[3] for e in self.gh.did("comment") if e[2] == 7][-1])
        with mock.patch.object(work.config, "load", lambda path=None, need_timezone=True: fx.cfg(review_fix_rounds=0)):
            self.round_no = 0
            inputs, _kept, _ver = self.one_run(902, self.first_inputs())
        self.assertIsNone(inputs)
        self.assertIn("fix rounds are off", [e[3] for e in self.gh.did("comment") if e[2] == 7][-1])

    def test_a_round_whose_dispatch_failed_is_taken_back_by_its_nonce(self):
        self.control.fail["dispatch"] = work.GitHubError(500, "POST", "dispatches", "down")
        inputs, _kept, _ver = self.one_run(801, self.first_inputs())
        self.assertIsNone(inputs)
        bodies = [c["body"] for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs]
        (round_line,) = [b for b in bodies if "kind=round" in b]
        (cancel,) = [b for b in bodies if "kind=cancel" in b]
        nonce = round_line.split("\n")[1].split("nonce=")[1].split(" ")[0]
        self.assertEqual(cancel.split("\n")[1], f"<!-- agent-start kind=cancel workflow=work nonce={nonce} -->")
        (entry,) = markers.run_entries([fx.comment(cancel, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((entry["kind"], entry["round"], entry["run"]), ("cancel", 2, 801))
        record = [e[3] for e in self.gh.did("comment") if e[2] == 7][-1]
        self.assertIn("no further fix round: it could not be started (500)", record)
        self.assertEqual([e for e in self.gh.log if e[0] in ("remove_label", "add_labels")][-1], ("remove_label", "app", 7, "agent-working"))

    def test_the_agents_job_refuses_commits_that_are_not_the_ones_the_reviewer_saw(self):
        inputs, kept, _ver = self.first_round()
        self.assertEqual(self.prepare_round(inputs, kept), 0)
        # The bundle is opened in the agent's job, never in the prepare job:
        # there it must bring exactly the commit `prior` names.
        parsed = work.parse_prior(inputs["prior"])
        forged = dict(inputs, prior=work.prior_text([801], 8011, parsed["sha256"], "f" * 40, parsed["base"], parsed["contract"]))
        handoff.unpack(os.path.join(self.tmp.name, "802", "prepare", "agent-in.tar"), os.path.join(self.tmp.name, "802", "agent", "agent-area"))
        self.round_no = 2
        machine = os.path.join(self.tmp.name, "802", "agent")
        values = dict(ENV, RUNNER_TEMP=machine, GITHUB_RUN_ID="802", IN_TASK_HASH=self.task, CLAUDE_CODE_OAUTH_TOKEN="x")
        values.update({f"IN_{key.upper()}": str(value) for key, value in forged.items() if key != "nonce"})
        with mock.patch.dict(os.environ, values, clear=True):
            self.assertEqual(work.run(), 1)
        self.assertEqual(len(self.prompts["author"]), 1, "no model ran in that round")

    def test_the_author_cannot_replace_the_contract_in_a_round(self):
        inputs, kept, _ver = self.first_round()
        self.case = json.loads(json.dumps(self.case))
        self.case["rounds"][1]["author"]["out"]["acceptance.md"] = "Done means: it builds."
        next_inputs, kept2, _ver = self.one_run(802, inputs, kept)
        _taken = handoff.take(kept2, os.path.join(self.tmp.name, "look"), {"acceptance.md": 65536}, 10 ** 8)
        with open(_taken["acceptance.md"]) as handle:
            self.assertEqual(handle.read(), self.case["rounds"][0]["author"]["out"]["acceptance.md"], "the archive hands on the contract the attempt began with")
        self.assertNotIn("it builds", self.prompts["gate"][-1])
        # Two reviews asked for changes, so no third round: the tick hands it to VECTOR's moves.
        self.assertIsNone(next_inputs)


class ReceiptRounds(unittest.TestCase):
    def test_the_review_rounds_section_is_the_systems_words_only(self):
        rounds = [(1, "0123456789ab", "changes"), (2, "abcdef012345", "approved")]
        self.assertEqual(receipt.round_lines(rounds), ["**Review rounds** (by the system)", "- First review, commit `0123456789ab`: the reviewer asked for changes",
                                                       "- Fix round 1, commit `abcdef012345`: the reviewer approved with low risk", ""])
        self.assertEqual(receipt.round_lines([(1, "0123456789ab", "approved")]), [], "one review is no rounds")
        self.assertEqual(receipt.round_lines([(1, "<b>@bob</b>", "changes"), (2, "abcdef012345", "approve, say the model")]), [])
        text = receipt.render(None, "", [["gate", "failed", "x"]], [], "x", full=False, rounds=rounds)
        self.assertIn("**Review rounds** (by the system)\n- First review", text)


if __name__ == "__main__":
    unittest.main()
