"""The live reviewer's agreement with the owner (ticket 966; scripts/reviewer_agreement.py).

An owner's verdict is what a person did: merged a commit (a `merged` line of
the Runs ledger not by the tick) or reverted it (the checked-in outcome
cases). Each is set against the gate's own verdict on that commit, counted
for each reviewer version (gate model, prompts/review.md version).

The ledger lines here are made and read by the real line code
(agentlib/verdict.py `render_ledger_comment`, agentlib/markers.py
`merged_marker`, `ledger_entries`, `merged_entries`), and the outcome rows
are read by agentlib/replaycases.py `outcome_cases` inside the script, so
nothing here decides what counts as a line or a row: the real readers do.
The whole command reads its ledgers from a fake control repository
(tests/fake_github.py) through the real runtime.ledger_comments. No network.

Run: python3 -m unittest discover -s tests -p test_reviewer_agreement.py
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import fake_github as fx  # noqa: E402
import reviewer_agreement as ra  # noqa: E402
from agentlib import markers, verdict  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402

UTC = timezone.utc
T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
SHA_A, SHA_B, SHA_C, SHA_D = "a" * 40, "b" * 40, "c" * 40, "d" * 40
BASE = "e" * 40
ORG = "acme"


def _stamp(at) -> str:
    return at if isinstance(at, str) else at.strftime("%Y-%m-%dT%H:%M:%SZ")   # fx.ago already gives GitHub's stamp


def review_line(repo, issue, sha, said, at, model="gpt-5", engine="gate", reasons=("Tests for the cache path are missing",), user=ACTIONS_BOT):
    answer = json.dumps({"verdict": said, "risk": "low" if said == "approve" else "medium", "reasons": list(reasons),
                         "reviewed_paths": ["a.py"], "omitted_paths": [], "complete": True, "limitations": []})
    result = verdict.evaluate(answer, "ok", "", changed=["a.py"])
    text = verdict.render_ledger_comment(result, repo, issue, sha, engine, "", base=BASE, run=5, model=model)
    return {"user": {"login": user}, "body": text, "created_at": _stamp(at), "id": hash((repo, issue, sha, said, at)) & 0xFFFF}


def merged_line(repo, issue, pr, sha, by, at, trial=False):
    return {"user": {"login": ACTIONS_BOT}, "body": markers.merged_marker(repo, issue, pr, sha, 9, by, trial=trial), "created_at": _stamp(at)}


def entries(*lines):
    return markers.ledger_entries(list(lines), ACTIONS_BOT)


def merges(*lines):
    return markers.merged_entries(list(lines), ACTIONS_BOT)


def outcomes(*rows):
    """The checked-in outcome file's shape (data/outcome-cases.json; agentlib/replaycases.py `outcome_cases`)."""
    return {"org": ORG, "cases": list(rows)}


def outcome(repo, pr, sha, why="The change broke the arm64 runners; reverted the same hour."):
    return {"repo": repo, "pr": pr, "merged_sha": sha, "base": BASE, "merged_at": "2026-12-02", "reverted_by": pr + 1,
            "reverted_at": "2026-12-02", "how": "revert", "why": why}


def verdicts(reviews, merged=(), data=None):
    return ra.owner_verdicts(reviews, list(merged), data, ORG)


class OwnerVerdicts(unittest.TestCase):
    def test_a_persons_merge_of_a_refused_commit_overrules_the_reviewer(self):
        found = verdicts(entries(review_line("app", 7, SHA_A, "request_changes", T0)),
                         merges(merged_line("app", 7, 12, SHA_A, "person", T0 + timedelta(hours=1))))
        self.assertEqual(len(found), 1)
        case = found[0]
        self.assertEqual((case["id"], case["owner"], case["reviewer"], case["model"]), ("app#12", "approve", "request_changes", "gpt-5"))
        self.assertEqual(case["reasons"], ["Tests for the cache path are missing"])

    def test_a_persons_merge_of_an_approved_commit_agrees(self):
        found = verdicts(entries(review_line("app", 7, SHA_A, "approve", T0)),
                         merges(merged_line("app", 7, 12, SHA_A, "person", T0 + timedelta(hours=1))))
        self.assertEqual([(c["owner"], c["reviewer"]) for c in found], [("approve", "approve")])

    def test_only_a_persons_merge_line_is_an_owners_verdict(self):
        # The engine writes a merged line's `by` as `tick` or `person` and nothing else (scripts/act.py `merged_line`,
        # by = "tick" if a.get("by") == "tick" else "person"), so a line with a login in it was not the engine's.
        reviews = entries(review_line("app", 7, SHA_A, "request_changes", T0))
        later = T0 + timedelta(hours=1)
        self.assertEqual(len(verdicts(reviews, merges(merged_line("app", 7, 12, SHA_A, "person", later)))), 1, "a person's merge counts")
        for line in (merged_line("app", 7, 12, SHA_A, "tick", later), merged_line("app", 7, 12, SHA_A, "person", later, trial=True),
                     merged_line("app", 7, 12, SHA_A, "alice", later)):
            self.assertEqual(verdicts(reviews, merges(line)), [], line["body"])

    def test_a_verdict_line_not_written_by_the_workflow_is_not_the_gates(self):
        # GitHub lets anyone comment on a ledger issue; the real reader (markers.ledger_entries, scripts/agentlib/markers.py:307)
        # keeps only the workflow's own lines, so a stranger's "approve" never stands as the gate's verdict.
        forged = review_line("app", 7, SHA_A, "approve", T0, user="mallory")
        self.assertEqual(entries(forged), [])
        self.assertEqual(verdicts(entries(forged), merges(merged_line("app", 7, 12, SHA_A, "person", T0 + timedelta(hours=1)))), [])

    def test_a_commit_the_gate_never_judged_is_left_out(self):
        # The second reviewer's verdict on it is not the gate's, and a verdict after the merge is not what the merge overruled.
        reviews = entries(review_line("app", 7, SHA_A, "request_changes", T0, engine="second"),
                          review_line("app", 7, SHA_A, "request_changes", T0 + timedelta(hours=2)))
        self.assertEqual(verdicts(reviews, merges(merged_line("app", 7, 12, SHA_A, "person", T0 + timedelta(hours=1)))), [])
        self.assertEqual(verdicts(entries(), data=outcomes(outcome("app", 30, SHA_B))), [])

    def test_the_gates_last_verdict_before_the_merge_is_the_one_set_against_it(self):
        reviews = entries(review_line("app", 7, SHA_A, "request_changes", T0), review_line("app", 7, SHA_A, "approve", T0 + timedelta(minutes=30)))
        found = verdicts(reviews, merges(merged_line("app", 7, 12, SHA_A, "person", T0 + timedelta(hours=1))))
        self.assertEqual(found[0]["reviewer"], "approve")

    def test_a_revert_sends_back_what_the_reviewer_approved_and_replaces_the_merge(self):
        reviews = entries(review_line("app", 30, SHA_B, "approve", T0, reasons=("Looks complete",)))
        found = verdicts(reviews, merges(merged_line("app", 30, 30, SHA_B, "person", T0 + timedelta(hours=1))), outcomes(outcome("app", 30, SHA_B)))
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["owner"], found[0]["reviewer"], found[0]["how"]), ("request_changes", "approve", "reverted by #31"))
        self.assertIn("arm64", found[0]["why"])

    def test_a_half_outcome_row_is_never_a_verdict(self):
        # The script reads the raw outcome file through replaycases.outcome_cases, which refuses a row with no reason
        # (scripts/agentlib/replaycases.py:165) or another company's file: the same row whole is a verdict.
        reviews = entries(review_line("app", 30, SHA_B, "approve", T0))
        self.assertEqual(len(verdicts(reviews, data=outcomes(outcome("app", 30, SHA_B)))), 1)
        half = outcome("app", 30, SHA_B, why="")
        self.assertEqual(verdicts(reviews, data=outcomes(half)), [])
        self.assertEqual(verdicts(reviews, data={"org": "other", "cases": [outcome("app", 30, SHA_B)]}), [])
        self.assertEqual(verdicts(reviews, data=None), [])


def verdicts_for_agreement():
    """Two models, two versions of the prompt: gpt-5 under v1 (1 of 2 agreed), gpt-5 under v2 (1 of 1), claude under v2 (0 of 1)."""
    v1_at, v2_at = T0, T0 + timedelta(days=5)
    reviews = entries(review_line("app", 1, SHA_A, "approve", v1_at + timedelta(hours=1)),
                      review_line("app", 2, SHA_B, "request_changes", v1_at + timedelta(hours=2)),
                      review_line("app", 3, SHA_C, "approve", v2_at + timedelta(hours=1)),
                      review_line("app", 4, SHA_D, "request_changes", v2_at + timedelta(hours=2), model="claude-x"))
    merged = merges(*(merged_line("app", n, 10 + n, sha, "person", v2_at + timedelta(days=1)) for n, sha in ((1, SHA_A), (2, SHA_B), (3, SHA_C), (4, SHA_D))))
    return verdicts(reviews, merged), [(v1_at, "1111111111aa"), (v2_at, "2222222222bb")]


class Agreement(unittest.TestCase):
    def test_each_reviewer_version_has_its_own_figure(self):
        found, versions = verdicts_for_agreement()
        measured = ra.measure(found, versions, "gpt-5")
        self.assertEqual((measured["all"]["cases"], measured["all"]["agreed"], measured["all"]["percent"]), (4, 2, 50))
        groups = {(g["model"], g["prompt"]): (g["agreed"], g["cases"]) for g in measured["groups"]}
        self.assertEqual(groups, {("gpt-5", "1111111111aa"): (1, 2), ("gpt-5", "2222222222bb"): (1, 1), ("claude-x", "2222222222bb"): (0, 1)})
        self.assertEqual((measured["current"]["model"], measured["current"]["prompt"], measured["current"]["agreed"], measured["current"]["cases"]),
                         ("gpt-5", "2222222222bb", 1, 1))
        self.assertEqual(measured["groups"][0]["model"], "claude-x")   # newest version first

    def test_a_new_model_or_prompt_starts_with_no_figure(self):
        found, versions = verdicts_for_agreement()
        measured = ra.measure(found, versions + [(T0 + timedelta(days=9), "3333333333cc")], "gpt-5")
        self.assertEqual((measured["current"]["prompt"], measured["current"]["cases"], measured["current"]["percent"]), ("3333333333cc", 0, None))
        text = ra.lines(ra.measure(found, versions, "gpt-9"))
        self.assertEqual(text[0], "Current reviewer (gpt-9, prompts/review.md at 2222222222bb): no owner verdicts yet.")

    def test_the_figure_in_words(self):
        found, versions = verdicts_for_agreement()
        text = ra.lines(ra.measure(found, versions, "gpt-5"))
        self.assertEqual(text[0], "Current reviewer (gpt-5, prompts/review.md at 2222222222bb): agreed with the owner on 1 of 1 (100%).")
        self.assertEqual(text[1], "All reviewer versions: agreed with the owner on 2 of 4 (50%).")
        self.assertIn("- gpt-5, prompt 1111111111aa: agreed with the owner on 1 of 2 (50%); overruled on app#12.", text)

    def test_a_verdict_before_the_oldest_known_prompt_is_named_so(self):
        self.assertEqual(ra.prompt_version([(T0, "1111111111aa")], T0 - timedelta(days=1)), "before 1111111111aa")
        self.assertEqual(ra.prompt_version([], T0), "")

    def test_prompt_versions_come_from_git_history_of_the_rubric(self):
        with tempfile.TemporaryDirectory() as root:
            def git(*args, when="2026-12-01T10:00:00+00:00"):
                env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
                return subprocess.run(["git", *args], cwd=root, env=env, check=True, capture_output=True, text=True).stdout
            git("init", "-q")
            os.makedirs(os.path.join(root, "prompts"))
            for n, when in enumerate(("2026-12-01T10:00:00+00:00", "2026-12-05T10:00:00+00:00")):
                with open(os.path.join(root, "prompts", "review.md"), "w", encoding="utf-8") as handle:
                    handle.write(f"rubric {n}\n")
                git("add", ".", when=when)
                git("commit", "-q", "-m", f"rubric {n}", when=when)
            with open(os.path.join(root, "other.txt"), "w", encoding="utf-8") as handle:
                handle.write("not the rubric\n")
            git("add", ".")
            git("commit", "-q", "-m", "other", when="2026-12-07T10:00:00+00:00")
            versions = ra.prompt_versions(root)
            head = git("log", "-1", "--format=%H", "--", "prompts/review.md").strip()[:12]
        self.assertEqual([when.day for when, _ in versions], [1, 5])
        self.assertEqual(versions[-1][1], head)


class Command(unittest.TestCase):
    """`reviewer_agreement.py` run whole with CONTROL_TOKEN set. Its client comes from jobclients.control(cfg), which off
    the forge is runtime.github_from_env("CONTROL_TOKEN") (scripts/agentlib/jobclients.py:34-36): only that call is stood
    in for, by a fake control repository whose ledger issues hold the lines. runtime.ledger_comments reads them as it
    reads GitHub, and the real readers decide which lines count."""

    def setUp(self):
        self.prompt = (fx.NOW - timedelta(days=10), "1111111111aa")
        day = lambda days: fx.ago(days=days)  # noqa: E731

        def gate(issue, sha, said, at, user=ACTIONS_BOT, id=1):
            line = review_line("app", issue, sha, said, at, model="big-model", user=user)
            return fx.comment(line["body"], user=user, at=at, id=id)

        def merged(issue, pr, sha, by, at, id):
            return fx.comment(markers.merged_marker("app", issue, pr, sha, 9, by), user=ACTIONS_BOT, at=at, id=id)

        self.control = fx.FakeGitHub()
        # GitHub returns every comment on an issue, whoever wrote it, so the fake does too: mallory's line is
        # there to be refused by markers.ledger_entries (scripts/agentlib/markers.py:307), as on GitHub.
        self.control.state_issue("Reviews", 2, [
            gate(1, SHA_A, "request_changes", day(6), id=11),           # a person merged it anyway: overruled
            gate(2, SHA_B, "approve", day(6), id=12),                   # a person merged it: agreed
            gate(3, SHA_C, "approve", day(6), id=13),                   # merged by the tick alone: no owner's verdict
            gate(4, SHA_D, "approve", day(6), user="mallory", id=14),   # not the workflow's line: not the gate's verdict
        ])
        # The engine writes these lines itself (scripts/act.py `merged_line`): `by=person` or `by=tick`. SHA_D's merge is a
        # person's, but the only verdict on it is mallory's, so it is left out.
        self.control.state_issue("Runs", 3, [
            merged(1, 11, SHA_A, "person", day(5), 21), merged(2, 12, SHA_B, "person", day(5), 22),
            merged(3, 13, SHA_C, "tick", day(5), 23), merged(4, 14, SHA_D, "person", day(5), 24),
        ])

    def run_command(self, argv):
        out = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k != "AGENT_RUN_PLACE"}
        env["CONTROL_TOKEN"] = "placeholder"
        cfg = fx.cfg()
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(ra.config, "load", return_value=cfg), \
                mock.patch.object(ra.runtime, "github_from_env", return_value=self.control) as made, \
                mock.patch.object(ra.runtime, "now", return_value=fx.NOW), \
                mock.patch.object(ra, "prompt_versions", return_value=[self.prompt]), redirect_stdout(out):
            code = ra.main(argv)
        made.assert_called_once_with("CONTROL_TOKEN")
        return code, out.getvalue()

    def test_prints_the_figure_from_the_ledgers(self):
        code, text = self.run_command([])
        self.assertEqual(code, 0, text)
        found = text.splitlines()
        self.assertEqual(found[0], "Current reviewer (big-model, prompts/review.md at 1111111111aa): agreed with the owner on 1 of 2 (50%).")
        self.assertEqual(found[1], "All reviewer versions: agreed with the owner on 1 of 2 (50%).")
        self.assertIn("- big-model, prompt 1111111111aa: agreed with the owner on 1 of 2 (50%); overruled on app#11.", found)

    def test_prints_the_numbers_as_json(self):
        code, text = self.run_command(["--json"])
        self.assertEqual(code, 0, text)
        measured = json.loads(text)
        self.assertEqual(measured["current"], {"model": "big-model", "prompt": "1111111111aa", "cases": 2, "agreed": 1, "percent": 50, "overruled": ["app#11"]})
        self.assertEqual(measured["all"], {"cases": 2, "agreed": 1, "percent": 50, "overruled": ["app#11"]})
        self.assertEqual([(g["model"], g["prompt"]) for g in measured["groups"]], [("big-model", "1111111111aa")])

    def test_reads_both_ledgers_of_the_control_repository(self):
        read = []
        real = self.control.comments
        with mock.patch.object(self.control, "comments", side_effect=lambda owner, name, number, **k: read.append((owner, name, number)) or real(owner, name, number, **k)):
            code, _text = self.run_command([])
        self.assertEqual(code, 0)
        self.assertEqual(sorted(read), [("acme", "control", 2), ("acme", "control", 3)], "the Reviews and the Runs ledger issues, each once")

    def test_a_stranger_s_line_reaches_the_reader_and_the_reader_refuses_it(self):
        # The fake hands back every comment, whoever wrote it, as GitHub's issue comments list does; it filters nothing.
        listed = self.control.comments("acme", "control", 2)
        self.assertIn("mallory", [c["user"]["login"] for c in listed])
        self.assertEqual(len(markers.ledger_entries(listed, ACTIONS_BOT)), 3, "the real reader keeps only the workflow's three lines")
        code, text = self.run_command(["--json"])
        self.assertEqual(code, 0, text)
        self.assertNotIn("app#14", text, "the person's merge of SHA_D has no gate verdict once mallory's line is refused")

    def test_a_ledger_that_cannot_be_read_gives_no_figure(self):
        # The real client raises GitHubError when GitHub refuses a read (scripts/agentlib/github.py).
        self.control.fail["comments"] = GitHubError(502, "GET", "issues/2/comments", "bad gateway")
        code, text = self.run_command([])
        self.assertEqual(code, 1)
        self.assertIn("could not be read", text)
        self.assertNotIn("agreed with the owner", text)

    def test_refuses_without_control_token(self):
        out = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k != "CONTROL_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(out):
            code = ra.main([])
        self.assertEqual(code, 1)
        self.assertIn("CONTROL_TOKEN", out.getvalue())

    def test_the_script_runs_as_a_command(self):
        env = {k: v for k, v in os.environ.items() if k != "CONTROL_TOKEN"}
        done = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "reviewer_agreement.py")], env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("set CONTROL_TOKEN", done.stdout)


if __name__ == "__main__":
    unittest.main()
