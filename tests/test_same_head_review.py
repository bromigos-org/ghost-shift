import copy
import io
import json
import os
import shutil
from dataclasses import replace
from pathlib import Path
from unittest import mock

import fake_github as fx
import test_rounds as rounds
import work
from agentlib import approvedhead, handoff, handoffnote, markers, planner
from agentlib.github import ACTIONS_BOT


# Its tests that build a plan, the only ones tests/test_batched_reads.py runs again with batched reads
# (fake_github.py: one that builds a plan and is not named here fails).
BATCHED_READS_ONLY = (
    "SameHeadReview.test_pending_review_still_obeys_delay_and_retry_limit",
    "SameHeadReview.test_planner_dispatch_keeps_the_authenticated_session_binding",
    "SameHeadReview.test_a_resume_that_left_no_outcome_is_carried_on_again",
    "SameHeadReview.test_a_resume_still_running_is_waited_for",
)


class SameHeadReview(rounds.Replay):
    CASE = "acme-admin-475"
    FINDING = "[prior] src/rebuttal.py must return seven for the supported input."
    NOTE = "src/rebuttal.py:1-2 already returns seven; the existing commit meets this requirement."

    def setUp(self) -> None:
        super().setUp()
        self.case = copy.deepcopy(self.case)
        self.limits["review_fix_rounds"] = 0
        self.case["rounds"] = [{
            "author": {"out": {"note.md": self.NOTE}},
            "gate": {"verdict": "request_changes", "risk": "medium", "reasons": [self.FINDING]},
        } for _ in range(3)]
        seed = Path(self.tmp.name, "seed")
        rounds.sh(seed, "checkout", "-q", "-b", "agent/issue-7")
        (seed / "src").mkdir(exist_ok=True)
        (seed / "src/rebuttal.py").write_text("def value():\n    return 7\n")
        rounds.sh(seed, "add", "src/rebuttal.py")
        identity = dict(rounds.GIT_ENV, GIT_AUTHOR_NAME=fx.BOT, GIT_COMMITTER_NAME=fx.BOT,
                        GIT_AUTHOR_EMAIL=f"123+{fx.BOT}@users.noreply.github.com",
                        GIT_COMMITTER_EMAIL=f"123+{fx.BOT}@users.noreply.github.com")
        self.identity = identity
        rounds.sh(seed, "commit", "-q", "-m", "Implement the requested value", env=identity)
        self.head = rounds.sh(seed, "rev-parse", "HEAD")
        rounds.sh(seed, "push", "-q", self.bare, "HEAD:agent/issue-7")
        self.pull = self.gh.add_pull("app", 12, 7, sha=self.head)
        self.gh.branch_pulls[("app", "agent/issue-7")] = [self.pull]
        self.inputs = dict(self.first_inputs(), mode="fix", pr=12, reason="review")
        self.artifacts = {}

        def delete(owner, name, run_id, keep=()):
            held = self.artifacts.get(int(run_id), {})
            for artifact in set(held) - set(keep):
                del held[artifact]
            return 0

        patch = mock.patch.object(self.control, "delete_run_artifacts", delete)
        patch.start()
        self.addCleanup(patch.stop)

    def prior_review(self, second: bool = False) -> None:
        fx.register(940, "work.yml", "work app#7 fix a1")
        rows = [fx.ledger("app", 7, self.head, "approve" if second else "request_changes",
                          "low" if second else "medium", reasons=[] if second else [self.FINDING], run=940, engine="gate")]
        if second:
            rows.append(fx.ledger("app", 7, self.head, "request_changes", "medium", reasons=[self.FINDING], run=940, engine="second"))
        self.control.state_issue("Reviews", 2, rows)

    def assert_reviewed_existing_head(self) -> None:
        _next, archive, verified = self.one_run(951, self.inputs)
        self.assertEqual(verified["head_sha"], self.head)
        self.assertEqual([(entry.sha, entry.verdict) for entry in self.reviews() if entry.run == 951],
                         [(self.head, "request_changes")])
        self.assertEqual(rounds.sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "agent/issue-7"), self.head)
        prompt = self.prompts["gate"][-1]
        self.assertIn(self.FINDING, prompt)
        self.assertIn(self.NOTE, prompt)
        self.assertEqual(self.outputs.get("keep"), "true")
        self.assertEqual(set(self.artifacts[951]), {9511, 9512})
        taken = handoff.take(archive, str(Path(self.tmp.name, "checked-output")), work.OUT_FILES, 1024 * 1024)
        self.assertEqual(Path(taken["note.md"]).read_text(), self.NOTE)
        self.assertEqual(self.gh.did("create_pull"), [])

    def test_existing_head_rebuttal_reaches_review_and_retention(self) -> None:
        self.prior_review()
        self.assert_reviewed_existing_head()

    def test_second_rejection_is_preserved_after_gate_approval(self) -> None:
        self.prior_review(second=True)
        self.assert_reviewed_existing_head()

    def test_merge_tip_snapshot_reaches_review_without_rewriting_history(self) -> None:
        seed = Path(self.tmp.name, "seed")
        rounds.sh(seed, "checkout", "-q", "-b", "side")
        (seed / "src/side.py").write_text("SIDE = 1\n")
        rounds.sh(seed, "add", "src/side.py")
        rounds.sh(seed, "commit", "-qm", "Add the companion value", env=self.identity)
        rounds.sh(seed, "checkout", "-q", "agent/issue-7")
        rounds.sh(seed, "merge", "--no-ff", "-qm", "Integrate the companion", "side", env=self.identity)
        rounds.sh(seed, "push", "-q", self.bare, "HEAD:agent/issue-7")
        self.head = rounds.sh(seed, "rev-parse", "HEAD")
        self.pull["head"]["sha"] = self.head
        self.prior_review()
        self.assert_reviewed_existing_head()

    def test_shallow_tip_snapshot_reaches_review(self) -> None:
        self.prior_review()
        prep = self.candidate()
        checkout = Path(self.agent_machine(951), "agent-area/repo")
        rounds.sh(checkout, "fetch", "-q", "--depth=1", self.url, "refs/heads/agent/issue-7")
        self.assertEqual(rounds.sh(checkout, "rev-parse", "--is-shallow-repository"), "true")
        verified = self.verify_candidate(prep)
        self.assertEqual(verified["state"], "review", verified.get("reason"))
        self.assertEqual(verified["head_sha"], self.head)

    def test_unchanged_pr_paths_still_require_the_configured_second_reviewer(self) -> None:
        self.prior_review(second=True)
        with mock.patch.object(work.config.Config, "high_risk", return_value=True):
            verified = self.verify_candidate(self.candidate())
        self.assertEqual(verified["state"], "review")
        self.assertEqual(verified["second"], "true")

    def test_second_reviewer_executes_on_the_same_sha_and_can_reject(self) -> None:
        self.prior_review(second=True)
        self.case["rounds"][0]["gate"] = {"verdict": "approve", "risk": "low", "reasons": []}
        cfg = replace(fx.cfg(**self.limits), high_risk_paths=("src/rebuttal.py",), review_second="gateway")
        original_job = self.job

        def workflow(run, name, inputs, step, **env):
            if step == "gate":
                env["SECOND"] = "true"
            return original_job(run, name, inputs, step, **env)

        def second(cfg, prompt, key, model, **kwargs):
            answer = json.loads(self.gate(cfg, prompt, key)[2])
            answer.update(verdict="request_changes", risk="medium", reasons=[self.FINDING])
            return json.dumps(answer), {"status": "ok", "note": "", "model": "claude-reviewer", "review_context": "fresh"}

        with mock.patch.object(work.config, "load", return_value=cfg), mock.patch.object(self, "job", side_effect=workflow), \
                mock.patch.object(work.reviewing, "gateway_second", side_effect=second) as reviewer:
            self.one_run(951, self.inputs)
            reviewer.assert_called_once()
        taken = handoff.take(str(Path(self.tmp.name, "951/gate/gate-out.tar")), str(Path(self.tmp.name, "second-answer")), {"gate.json": 128 * 1024}, 128 * 1024)
        answer = json.loads(Path(taken["gate.json"]).read_text())
        self.assertEqual((answer["result"]["verdict"], answer["second"]["result"]["verdict"]), ("approve", "request_changes"))
        self.assertEqual([(e.sha, e.engine, e.verdict) for e in self.reviews() if e.run == 951],
                         [(self.head, "second", "request_changes")])
        self.assertEqual(self.outputs["keep"], "true")

    def test_full_pr_size_limit_is_kept_on_an_unchanged_head(self) -> None:
        seed = Path(self.tmp.name, "seed")
        with (seed / "src/rebuttal.py").open("a") as handle:
            handle.write("\n".join(f"VALUE_{i} = {i}" for i in range(20)) + "\n")
        rounds.sh(seed, "commit", "-qam", "Complete the existing implementation", env=self.identity)
        rounds.sh(seed, "push", "-q", self.bare, "HEAD:agent/issue-7")
        self.head = rounds.sh(seed, "rev-parse", "HEAD")
        self.pull["head"]["sha"] = self.head
        self.limits["max_changed_lines"] = 10
        self.prior_review()
        verified = self.verify_candidate(self.candidate())
        self.assertEqual(verified["state"], "too_large")
        self.assertEqual(self.prompts["gate"], [])

    def approved(self, **over) -> None:
        """The gate approved this commit, then a check of it went red and this fix run was started for that (brodec#1455)."""
        self.inputs = dict(self.inputs, reason="checks")
        fx.register(940, "work.yml", "work app#7 new a1")
        self.control.repos = [r for r in self.control.repos if r["name"] != fx.CONTROL] + [fx.repo(fx.CONTROL)]
        self.approval = fx.ledger("app", 7, self.head, "approve", over.pop("risk", "low"), reasons=[], run=940, engine="gate", **over)
        self.control.state_issue("Reviews", 2, [self.approval])

    def test_nothing_to_change_on_an_approved_commit_writes_no_verdict(self) -> None:
        self.approved()
        self.case["rounds"][0]["verify"] = "approved"
        _next, _archive, verified = self.one_run(951, self.inputs)
        self.assertEqual((verified["state"], verified["head_sha"]), ("approved", self.head))
        self.assertEqual([(e.run, e.verdict) for e in self.reviews()], [(940, "approve")], "no approval and no refusal of this run's")
        self.assertEqual(self.prompts["gate"], [])
        (note,) = [e["note"] for e in handoffnote.entries(self.control.comment_map[(fx.CONTROL, 2)], ACTIONS_BOT)]
        self.assertIsNotNone(approvedhead.said_at([{**note, "at": markers.iso(rounds.NOW)}], self.head), note["ended"])
        self.assertIsNone(approvedhead.said_at([{**note, "at": markers.iso(rounds.NOW)}], "b" * 40), "said of that commit alone")
        self.assertEqual(self.control.did("dispatch"), [])
        self.assertEqual(rounds.sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "agent/issue-7"), self.head)

    def test_a_run_that_left_no_note_ends_the_same_way(self) -> None:
        self.approved()
        self.case["rounds"][0]["author"]["out"] = {}
        self.assertEqual(self.verify_candidate(self.candidate())["state"], "approved")

    def test_an_approval_that_does_not_count_right_now_stays_a_refusal(self) -> None:
        """What is unclear is no: a finding that came later, a risk that is not low, an edited line, a draft, a run nobody
        knows, a ledger or a run that can't be read, a start for another reason."""
        prep = None
        away = work.GitHubError(502, "GET", "runs/940", "away")
        for name, change in {
            "a finding after it": lambda: self.control.comment_map[(fx.CONTROL, 2)].append(
                fx.ledger("app", 7, self.head, "request_changes", "medium", reasons=[self.FINDING], run=941, engine="tests", error="tests")),
            "the system's refusal after it": lambda: self.control.comment_map[(fx.CONTROL, 2)].append(
                fx.ledger("app", 7, self.head, "request_changes", "medium", reasons=["x"], run=941, error="checks")),
            "edited": lambda: self.approval.update(updated_at="2027-01-01T00:00:00Z"),
            "a risk": lambda: self.approved(risk="medium"),
            "no run of ours": lambda: self.approval.update(body=self.approval["body"].replace("run=940", "run=939")),
            "a draft": lambda: self.pull.update(draft=True),
            "not for red checks": lambda: self.inputs.update(reason="conflict"),
            "unread": lambda: mock.patch.object(self.control, "workflow_run", side_effect=away).start(),
        }.items():
            with self.subTest(name):
                self.pull["draft"] = False
                self.approved()
                fx.register(941, "work.yml", "work app#7 fix a1")
                prep = prep or self.candidate()
                self.assertEqual(self.verify_candidate(prep)["state"], "approved", "as it was before that")
                change()
                self.addCleanup(mock.patch.stopall)
                self.assertEqual(self.verify_candidate(prep)["state"], "refused")
                self.assertEqual([e.verdict for e in self.reviews() if e.run == 951], ["request_changes"])

    def test_later_approval_does_not_resurrect_resolved_findings(self) -> None:
        self.prior_review(second=True)
        fx.register(941, "work.yml", "work app#7 fix a1")
        self.control.comment_map[(fx.CONTROL, 2)].append(
            fx.ledger("app", 7, self.head, "approve", "low", reasons=[], run=941, engine="gate"))
        verified = self.verify_candidate(self.candidate())
        self.assertEqual(verified["state"], "refused")
        self.assertEqual(self.prompts["gate"], [])

    def keep_run(self, run: int, inputs: dict) -> dict:
        held = self.artifacts[run]
        folder = Path(self.tmp.name, str(run), "durable")
        folder.mkdir()
        held[run * 10 + 3] = shutil.copy(held[run * 10 + 1], folder / "agent-out.tar")
        session = held.get(run * 10 + 2)
        if session:
            held[run * 10 + 4] = shutil.copy(session, folder / work.SESSION_TAR)
        self.job(run, "finish", inputs, "kept", KEPT_ID=str(run * 10 + 3),
                 KEPT_SESSION_ID=str(run * 10 + 4) if session else "")
        lines = markers.kept_entries([c for (name, _), comments in self.control.comment_map.items()
                                      if name == fx.CONTROL for c in comments], ACTIONS_BOT)
        return next(line for line in lines if line["run"] == run)

    def test_two_unavailable_reviews_preserve_rebuttal_then_review_without_writer(self) -> None:
        self.prior_review(second=True)
        for row in self.case["rounds"][:2]:
            row["gate"] = {"verdict": "unavailable"}
        self.case["rounds"][2]["gate"] = {"verdict": "approve", "risk": "low", "reasons": []}
        inputs = self.inputs
        archive = None
        session_bytes = None
        for run in (951, 952):
            _next, archive, verified = self.one_run(run, inputs, archive, author_token="token" if run == 951 else "")
            self.assertEqual(verified["head_sha"], self.head)
            self.assertEqual(self.outputs.get("keep"), "true")
            line = self.keep_run(run, inputs)
            self.assertTrue(line["pending_review"])
            self.assertIn(self.FINDING, str(line["findings"]))
            self.assertIsNotNone(line["session"])
            session_path = Path(self.artifacts[run][line["session"]["artifact"]])
            self.assertEqual(handoff.sha256(str(session_path)), line["session"]["sha256"])
            if session_bytes is None:
                session_bytes = session_path.read_bytes()
            self.assertEqual(session_path.read_bytes(), session_bytes)
            inputs = dict(self.inputs, attempt=2, round=2, reason="resume",
                          prior=work.prior_text([run], line["archive"], line["sha256"], line["head"], line["base"], "none", line["session"]))
        self.one_run(953, inputs, archive, author_token="")
        self.assertEqual(len(self.prompts["author"]), 1)
        self.assertEqual(len(self.prompts["gate"]), 3)
        for prompt in self.prompts["gate"]:
            self.assertIn(self.NOTE, prompt)
            self.assertIn(self.FINDING, prompt)
        self.assertEqual([(e.sha, e.verdict) for e in self.reviews() if e.run in (951, 952, 953)],
                         [(self.head, "unavailable"), (self.head, "unavailable"), (self.head, "approve")])
        self.assertEqual(rounds.sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "agent/issue-7"), self.head)
        receipt = "\n".join(e[3] for e in self.gh.did("comment") if e[2] == 12)
        self.assertIn("re-reviewed the unchanged pull request head", receipt)
        self.assertIn("no new commits", receipt)
        self.assertIn("approved by the reviewer", receipt)

    def test_the_run_says_approved_only_when_a_reviewer_approved(self) -> None:
        """lab-infra#2078, 2026-12-25: "re-reviewed the unchanged pull request head; approved", of a review no model had answered."""
        self.prior_review(second=True)
        for row in self.case["rounds"][:3]:
            row["gate"] = {"verdict": "unavailable"}
        with mock.patch.object(work, "unanswered_out_of_tries", return_value=True):
            self.one_run(951, self.inputs)
        self.assertEqual([e.verdict for e in self.reviews() if e.run == 951], ["unavailable"])
        said = "\n".join(e[3] for e in self.gh.did("comment") + self.control.did("comment"))
        self.assertIn("re-reviewed the unchanged pull request head", said)
        self.assertIn("no reviewer could answer in any try", said)
        self.assertNotIn("; approved", said)
        self.assertNotIn("approved by the reviewer", said)

    def pending_fix(self) -> tuple[dict, str, dict]:
        self.prior_review(second=True)
        self.case["rounds"][0]["gate"] = {"verdict": "unavailable"}
        self.control.run_ledger(fx.comment(markers.run_marker("start", "app", 7, rounds.EPOCH, "fix", 1, self.task,
                                                            run=fx.TICK_RUN, family="claude"), user=ACTIONS_BOT))
        _next, archive, _verified = self.one_run(951, self.inputs)
        line = self.keep_run(951, self.inputs)
        resumed = dict(self.inputs, attempt=2, round=2, reason="resume",
                       prior=work.prior_text([951], line["archive"], line["sha256"], line["head"], line["base"], "none", line["session"]))
        return resumed, archive, line

    def pending_plan(self, **limits: int) -> dict:
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready")]
        self.gh.checks[("app", self.head)] = [fx.check()]
        self.gh.control_issues = self.control.control_issues
        self.gh.comment_map.update(self.control.comment_map)
        return planner.build_plan(fx.cfg(**limits), self.gh, rounds.NOW, 2, ())

    def test_planner_dispatch_keeps_the_authenticated_session_binding(self) -> None:
        _resumed, _archive, line = self.pending_fix()
        planned = self.pending_plan(review_retry_minutes=0)
        self.assertEqual(len([a for a in planned["actions"] if a["type"] == "work"]), 1, planned)
        (action,) = [a for a in planned["actions"] if a["type"] == "work"]
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor = rounds.act.Actor(fx.cfg(review_retry_minutes=0), self.gh, self.control, "main")
            actor.run({"actions": [action]})
        self.assertEqual(actor.failed, 0)
        ((_, workflow, _, resumed),) = self.control.did("dispatch")
        self.assertEqual((workflow, resumed["reason"]), ("work.yml", "resume"))
        self.assertEqual(work.parse_prior(resumed["prior"])["session"], line["session"])

    def test_pending_review_still_obeys_delay_and_retry_limit(self) -> None:
        self.pending_fix()
        for limits in ({"review_retry_minutes": 30}, {"review_retry_minutes": 0, "review_tries": 1}):
            with self.subTest(limits=limits):
                planned = self.pending_plan(**limits)
                self.assertEqual([a for a in planned["actions"] if a["type"] == "work"], [])
        self.assertEqual(len(self.prompts["author"]), 1)
        self.assertEqual(set(self.artifacts[951]), {9511, 9512, 9513, 9514})

    def lost_resume(self) -> None:
        """The kept work's resume started (a start line after the kept line) and left no outcome:
        no new kept line, no refund (2026-12-12: seven tickets, nine cards at review for two days)."""
        _resumed, _archive, line = self.pending_fix()
        self.control.run_ledger(fx.comment(markers.run_marker("start", "app", 7, rounds.EPOCH, "fix", 2, self.task,
                                                            run=fx.TICK_RUN, family="claude"), user=ACTIONS_BOT,
                                           at=markers.iso(rounds.NOW + planner.timedelta(seconds=1))))
        return line

    def test_a_resume_that_left_no_outcome_is_carried_on_again(self) -> None:
        line = self.lost_resume()
        planned = self.pending_plan(review_retry_minutes=0)
        works = [a for a in planned["actions"] if a["type"] == "work"]
        self.assertEqual(len(works), 1, planned.get("waiting"))
        self.assertEqual(works[0].get("reason"), "resume")
        self.assertIn(line["head"], str(works[0]))
        self.assertFalse(any("no longer eligible" in str(w.get("why")) for w in planned.get("waiting") or []))
        self.assertTrue(any("left no outcome" in w for w in planned.get("warnings") or []), planned.get("warnings"))

    def test_a_resume_still_running_is_waited_for(self) -> None:
        self.lost_resume()
        self.gh.runs = [fx.run("work app#7 fix a2")]
        planned = self.pending_plan(review_retry_minutes=0)
        self.assertEqual([a for a in planned["actions"] if a["type"] == "work"], [])

    def session_retry(self, change: str | dict) -> None:
        resumed, archive, line = self.pending_fix()
        self.case["rounds"][1]["gate"] = {"verdict": "unavailable"}
        session = line["session"]
        path = Path(self.artifacts[951][session["artifact"]])
        if change == "missing":
            del self.artifacts[951][session["artifact"]]
        elif change == "hash":
            path.write_bytes(b"not the saved session")
        else:
            folder = Path(self.tmp.name, "changed-session")
            taken = handoff.take(str(path), str(folder), {work.SESSION_FILE: work.MAX_SESSION_BYTES, work.SESSION_META: 4096}, work.MAX_SESSION_BYTES + 8192)
            meta_path = Path(taken[work.SESSION_META])
            meta_path.write_text(json.dumps(dict(json.loads(meta_path.read_text()), **change)))
            handoff.pack(str(folder), str(path))
            digest = handoff.sha256(str(path))
            for comments in self.control.comment_map.values():
                for comment in comments:
                    comment["body"] = comment["body"].replace(session["sha256"], digest)
            resumed["prior"] = resumed["prior"].replace(session["sha256"], digest)
        with mock.patch.object(work, "restore_session", side_effect=AssertionError("review must not import a session")), \
                mock.patch.object(work, "save_session", side_effect=AssertionError("review must not export a session")):
            self.one_run(952, resumed, archive, author_token="")
        line = self.keep_run(952, resumed)
        self.assertIsNone(line["session"])
        self.assertEqual(len(self.prompts["author"]), 1)
        self.assertIn(self.NOTE, self.prompts["gate"][-1])
        self.assertIn(self.FINDING, self.prompts["gate"][-1])
        self.assertTrue(Path(self.artifacts[951][9512]).is_file())
        self.assertFalse(Path(self.agent_machine(952), work.SESSION_TAR).exists())
        report = json.loads(Path(self.agent_machine(952), "agent-run.json").read_text())
        expected = "gone" if change == "missing" else "hash" if change == "hash" else "ticket"
        self.assertEqual(report["review_session"], expected)

    def test_missing_session_does_not_invoke_writer_or_claim_renewal(self) -> None:
        self.session_retry("missing")

    def test_changed_session_bytes_are_not_renewed(self) -> None:
        self.session_retry("hash")

    def test_foreign_ticket_session_is_not_renewed(self) -> None:
        self.session_retry({"repo": "other", "issue": 8})

    def test_changed_epoch_session_is_not_renewed(self) -> None:
        self.session_retry({"epoch": "20261126T190000Z"})

    def test_changed_task_session_is_not_renewed(self) -> None:
        self.session_retry({"task": "a" * 64})

    def test_session_suffix_must_match_the_trusted_kept_record(self) -> None:
        resumed, archive, line = self.pending_fix()
        resumed["prior"] = resumed["prior"].replace(f".r{line['session']['artifact']}.", ".r9999.")
        with mock.patch("sys.stdout", new_callable=io.StringIO) as output:
            with self.assertRaises(work.runtime.Stop):
                self.one_run(952, resumed, archive, author_token="")
            self.assertIn("session is not the one its trusted kept line names", output.getvalue())
        self.assertEqual(len(self.prompts["author"]), 1)
        self.assertEqual(len(self.prompts["gate"]), 1)

    def candidate(self, **over: str) -> dict:
        self.round_no = 1
        inputs = dict(self.inputs, **over)
        self.inputs = inputs
        fx.register(951, "work.yml", "work app#7 fix a1", created=markers.iso(fx.NOW), status="in_progress")
        self.job(951, "prepare", inputs, "preflight")
        folder, prep = self.job(951, "prepare", inputs, "prepare")
        handoff.unpack(str(Path(folder, "agent-in.tar")), str(Path(self.agent_machine(951), "agent-area")))
        self.job(951, "agent", inputs, "run", CLAUDE_CODE_OAUTH_TOKEN="token")
        return prep

    def verify_candidate(self, prep: dict) -> dict:
        self.job(951, "agent", self.inputs, "collect", BASE_SHA=prep["base_sha"])
        archive = str(Path(self.agent_machine(951), "agent-out.tar"))
        _, verified = self.job(951, "verify", self.inputs, "verify", HANDOFF_TAR=archive,
                               PREPARE_STATUS="ready", BASE_SHA=prep["base_sha"], LEAD_SCOPE=prep["lead_scope"])
        return verified

    def test_empty_note_does_not_turn_an_empty_fix_into_review(self) -> None:
        self.prior_review()
        self.case["rounds"][0]["author"]["out"] = {"note.md": " \n"}
        self.assertEqual(self.verify_candidate(self.candidate())["state"], "none")

    def test_dirty_work_is_not_an_unchanged_head_rebuttal(self) -> None:
        self.prior_review()
        prep = self.candidate()
        Path(self.agent_machine(951), "agent-area/repo/src/rebuttal.py").write_text("def value():\n    return 8\n")
        self.assertEqual(self.verify_candidate(prep)["state"], "none")

    def test_pr_movement_before_verification_cannot_review_the_old_head(self) -> None:
        self.prior_review()
        prep = self.candidate()
        seed = Path(self.tmp.name, "seed")
        (seed / "src/rebuttal.py").write_text("def value():\n    return 9\n")
        rounds.sh(seed, "commit", "-qam", "Another writer moved the PR")
        rounds.sh(seed, "push", "-q", self.bare, "HEAD:agent/issue-7")
        moved = rounds.sh(seed, "rev-parse", "HEAD")
        self.pull["head"]["sha"] = moved
        self.assertEqual(self.verify_candidate(prep)["state"], "refused")
        self.assertEqual(rounds.sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "agent/issue-7"), moved)

    def test_unavailable_history_does_not_discard_findings_and_approve(self) -> None:
        self.prior_review()
        self.control.comment_map[(fx.CONTROL, 2)][0]["user"] = {"login": "untrusted-person"}
        verified = self.verify_candidate(self.candidate())
        self.assertEqual(verified["state"], "refused")
        self.assertEqual(self.prompts["gate"], [])

    def test_finished_or_limited_writer_cannot_offer_an_unchanged_head(self) -> None:
        self.prior_review()
        prep = self.candidate()
        report_path = Path(self.agent_machine(951), "agent-run.json")
        report = json.loads(report_path.read_text())
        for changes in ({"outcome": "stopped"}, {"outcome": "finished"}, {"limited": True}):
            with self.subTest(changes=changes):
                report_path.write_text(json.dumps(dict(report, **changes)))
                self.assertEqual(self.verify_candidate(prep)["state"], "none")

    def test_foreign_or_closed_pr_cannot_use_rebuttal(self) -> None:
        self.prior_review()
        prep = self.candidate()
        for changes in ({"user": {"login": "another-person"}}, {"state": "closed"},
                        {"head": {"sha": self.head, "ref": "agent/issue-7", "repo": {"full_name": "foreign/app"}}}):
            with self.subTest(changes=changes), mock.patch.dict(self.pull, changes):
                with self.assertRaises(SystemExit):
                    self.verify_candidate(prep)
        self.assertEqual(self.prompts["gate"], [])

    def test_task_edit_holds_rebuttal_before_review(self) -> None:
        self.prior_review()
        prep = self.candidate()
        self.gh.items["app"][0]["body"] += "\nA newly requested behavior."
        self.assertEqual(self.verify_candidate(prep)["state"], "edited")

    def test_pr_movement_after_review_cannot_publish_old_head(self) -> None:
        self.prior_review()
        self.case["rounds"][0]["gate"] = {"verdict": "approve", "risk": "low", "reasons": []}
        original_job = self.job
        moved = []

        def race(run, name, inputs, step, **env):
            if step == "finish":
                seed = Path(self.tmp.name, "seed")
                (seed / "src/rebuttal.py").write_text("def value():\n    return 9\n")
                rounds.sh(seed, "commit", "-qam", "PR moved during review")
                rounds.sh(seed, "push", "-q", self.bare, "HEAD:agent/issue-7")
                moved.append(rounds.sh(seed, "rev-parse", "HEAD"))
                self.pull["head"]["sha"] = moved[-1]
            return original_job(run, name, inputs, step, **env)

        with mock.patch.object(self, "job", side_effect=race):
            self.one_run(951, self.inputs)
        self.assertEqual(rounds.sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "agent/issue-7"), moved[0])
        self.assertNotEqual(moved[0], self.head)
        self.assertEqual(self.control.did("dispatch"), [])

    def test_base_movement_after_review_holds_unchanged_head_publication(self) -> None:
        self.prior_review()
        self.case["rounds"][0]["gate"] = {"verdict": "approve", "risk": "low", "reasons": []}
        original_job = self.job

        def race(run, name, inputs, step, **env):
            if step == "finish":
                seed = Path(self.tmp.name, "seed")
                rounds.sh(seed, "checkout", "-q", "main")
                (seed / "README.md").write_text("The default branch moved during review.\n")
                rounds.sh(seed, "add", "README.md")
                rounds.sh(seed, "commit", "-qm", "Advance the base")
                rounds.sh(seed, "push", "-q", self.bare, "HEAD:main")
            return original_job(run, name, inputs, step, **env)

        with mock.patch.object(self, "job", side_effect=race), mock.patch.object(work, "push_checked", wraps=work.push_checked) as push:
            self.one_run(951, self.inputs)
            push.assert_not_called()
        self.assertEqual(rounds.sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "agent/issue-7"), self.head)
