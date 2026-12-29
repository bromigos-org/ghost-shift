"""The outcome candidates' queue (ticket 2665; agentlib/outcomequeue.py,
scripts/outcome_queue.py): merged changes a later revert or fix-forward
undid, found in a real local git repository, queued with the pull request
that introduced them and their original diff, and kept out of the replay
set (replaycases.outcome_cases) until a person confirms attribution and
pre-merge visibility."""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import outcomequeue, replaycases  # noqa: E402

import outcome_queue  # noqa: E402

NOW = datetime.now(timezone.utc).replace(microsecond=0)
ORG = "acme"


def _day(days_ago: int) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat()


class Repo:
    """A throwaway git repository whose history is the fixture: squash-merge
    subjects ending in (#N), a revert made by `git revert` itself, and a
    fix-forward with its trailer."""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="outcome-queue-")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *args, at: str = "") -> str:
        env = {**os.environ, "GIT_AUTHOR_DATE": at or _day(0), "GIT_COMMITTER_DATE": at or _day(0)}
        return subprocess.run(["git", "-C", self.dir, *args], check=True, capture_output=True, text=True, env=env).stdout.strip()

    def commit(self, path: str, text: str, message: str, days_ago: int) -> str:
        with open(os.path.join(self.dir, path), "w", encoding="utf-8") as handle:
            handle.write(text)
        self.git("add", path)
        self.git("commit", "-q", "-m", message, at=_day(days_ago))
        return self.git("rev-parse", "HEAD")

    def revert(self, sha: str, subject: str, days_ago: int) -> str:
        # `git revert` writes "This reverts commit <sha>." in the body; the subject is the squash merge's.
        self.git("revert", "--no-edit", sha, at=_day(days_ago))
        body = self.git("log", "-1", "--format=%b")
        self.git("commit", "-q", "--amend", "-m", subject, "-m", body, at=_day(days_ago))
        return self.git("rev-parse", "HEAD")

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def history() -> tuple[Repo, dict]:
    repo = Repo()
    shas = {"first": repo.commit("README", "hello\n", "Start (#1)", 40)}
    shas["parser"] = repo.commit("parser.py", "def parse(text):\n    return text.split(',')\n", "Add the parser (#10)", 12)
    shas["cache"] = repo.commit("cache.py", "KEY = 'name'\n", "Add the cache (#11)", 11)
    shas["revert"] = repo.revert(shas["parser"], 'Revert "Add the parser (#10)" (#12)', 10)
    shas["fix"] = repo.commit("cache.py", "KEY = 'id'\n", "Key the cache by id (#13)\n\nThe name collided.\n\nFix-forward: #11", 9)
    shas["plain"] = repo.commit("README", "hello again\n", "Say hello again (#14)", 8)
    return repo, shas


class Discovery(unittest.TestCase):
    def setUp(self):
        self.repo, self.shas = history()
        self.addCleanup(self.repo.close)

    def found(self, days=outcomequeue.DAYS):
        return outcomequeue.prepare(self.repo.dir, "app", {"org": ORG, "cases": []}, NOW, days)

    def test_a_revert_naming_the_same_repo_under_a_different_owner_is_unmapped(self):
        sha = self.repo.commit("other.py", "x = 1\n",
                               'Revert "Add the parser (#10)" (#15)\n\nReverts other-owner/app#10', 2)
        prepared = self.found()
        self.assertNotIn(15, [row["undone_by"] for row in prepared["candidates"]])
        self.assertEqual([(row["sha"], row["how"]) for row in prepared["unmapped"]], [(sha, "revert")])

    def test_a_fix_forward_naming_the_same_repo_under_a_different_owner_is_unmapped(self):
        self.repo.commit("cache.py", "KEY = 'uid'\n", "Tune the cache (#15)\n\nFix-forward: other-owner/app#11", 2)
        self.repo.commit("cache.py", "KEY = 'key'\n", "Tune the cache, fix-forward for other-owner/app#11 (#16)", 2)
        prepared = self.found()
        self.assertEqual([row["undone_by"] for row in prepared["candidates"]], [13, 12])
        self.assertEqual([row["how"] for row in prepared["unmapped"]], ["fix-forward", "fix-forward"])

    def test_an_owner_qualified_reference_requires_a_configured_owner(self):
        self.repo.commit("cache.py", "KEY = 'uid'\n", "Tune the cache (#15)\n\nFix-forward: acme/app#11", 2)
        prepared = outcomequeue.prepare(self.repo.dir, "app", {}, NOW)
        self.assertNotIn(15, [row["undone_by"] for row in prepared["candidates"]])
        self.assertEqual([row["how"] for row in prepared["unmapped"]], ["fix-forward"])

    def test_prepare_reads_the_configured_branch_and_owner(self):
        self.repo.commit("cache.py", "KEY = 'uid'\n", "Fix the cache (#15)\n\nFix-forward: acme/app#11", 2)
        self.repo.git("checkout", "-qb", "other")
        self.repo.commit("cache.py", "KEY = 'key'\n", "Try another fix (#16)\n\nFix-forward: #11", 1)
        other_cases = {"org": "other-owner", "cases": [{"repo": "app", "pr": 11}]}
        prepared = outcomequeue.prepare(self.repo.dir, "app", other_cases, NOW, org=ORG, ref="refs/heads/main")
        self.assertEqual([row["undone_by"] for row in prepared["candidates"]], [15, 13, 12])

    def test_a_revert_is_queued_with_its_introducing_pull_request_and_original_diff(self):
        queued = {c["id"]: c for c in self.found()["candidates"]}
        case = queued["app#10"]
        self.assertEqual((case["how"], case["pr"], case["undone_by"], case["status"]), ("revert", 10, 12, "pending"))
        self.assertEqual((case["merged_sha"], case["base"], case["undone_sha"]), (self.shas["parser"], self.shas["first"], self.shas["revert"]))
        self.assertIn("+++ b/parser.py", case["diff"])
        self.assertIn("+    return text.split(',')", case["diff"])
        self.assertNotIn("cache.py", case["diff"])

    def test_a_fix_forward_is_queued_with_the_change_it_fixed(self):
        queued = {c["id"]: c for c in self.found()["candidates"]}
        case = queued["app#11"]
        self.assertEqual((case["how"], case["pr"], case["undone_by"], case["merged_sha"], case["base"]),
                         ("fix-forward", 11, 13, self.shas["cache"], self.shas["parser"]))
        self.assertIn("+KEY = 'name'", case["diff"])

    def test_only_reverts_and_fix_forwards_are_queued(self):
        self.assertEqual(sorted(c["id"] for c in self.found()["candidates"]), ["app#10", "app#11"])

    def test_an_undoing_older_than_the_window_is_not_queued(self):
        self.assertEqual([c["id"] for c in self.found(days=9)["candidates"]], ["app#11"])
        self.assertEqual(self.found(days=5)["candidates"], [])

    def test_a_revert_of_a_change_not_on_the_branch_is_listed_apart_with_why(self):
        self.repo.commit("other.py", "x = 1\n", 'Revert "Something old (#3)" (#15)\n\nReverts acme/app#3', 2)
        prepared = self.found()
        self.assertNotIn("app#3", [c["id"] for c in prepared["candidates"]])
        (row,) = prepared["unmapped"]
        self.assertEqual((row["how"], row["why"]), ("revert", "the change it undoes is not on this branch's history"))
        self.assertIn("Not mapped to the change they undo", outcomequeue.section(prepared))

    def test_a_case_already_in_the_replay_set_is_not_asked_again(self):
        data = {"org": ORG, "cases": [{"repo": "app", "pr": 10}]}
        prepared = outcomequeue.prepare(self.repo.dir, "app", data, NOW)
        self.assertEqual([c["id"] for c in prepared["candidates"]], ["app#11"])

    def test_a_long_diff_is_kept_whole(self):
        # A person confirms the defect was visible in it: a cut diff could leave the defect out.
        lines = "".join(f"+line {n}\n" for n in range(20000))
        self.repo.commit("big.py", lines.replace("+", ""), "Add a big table (#20)", 3)
        self.repo.revert(self.repo.git("rev-parse", "HEAD"), 'Revert "Add a big table (#20)" (#21)', 2)
        (case,) = [c for c in self.found()["candidates"] if c["id"] == "app#20"]
        self.assertGreater(len(case["diff"]), 100000)
        self.assertIn("+line 19999\n", case["diff"])
        self.assertNotIn("diff_cut", case)

    def test_a_fix_forward_naming_another_repositorys_pull_request_is_not_mapped_here(self):
        sha = self.repo.commit("cache.py", "KEY = 'uid'\n", "Tune the cache (#15)\n\nFix-forward: acme/other#11", 2)
        prepared = self.found()
        self.assertNotIn(15, [c["undone_by"] for c in prepared["candidates"]])
        (row,) = prepared["unmapped"]
        self.assertEqual((row["sha"], row["how"], row["why"]), (sha, "fix-forward", "it names a pull request of another repository (acme/other)"))

    def test_a_revert_naming_another_repositorys_pull_request_is_not_mapped_here(self):
        self.repo.commit("other.py", "x = 1\n", 'Revert "Add the parser (#10)" (#15)\n\nReverts acme/other#10', 2)
        prepared = self.found()
        self.assertNotIn(15, [c["undone_by"] for c in prepared["candidates"]])
        self.assertEqual([u["why"] for u in prepared["unmapped"]], ["it names a pull request of another repository (acme/other)"])

    def test_a_reference_to_this_repository_by_name_is_mapped(self):
        self.repo.commit("cache.py", "KEY = 'uid'\n", "Tune the cache (#15)\n\nFix-forward: Acme/App#11", 2)
        mapped = [c for c in self.found()["candidates"] if c["undone_by"] == 15]
        self.assertEqual([(c["id"], c["merged_sha"]) for c in mapped], [("app#11", self.shas["cache"])])

    def test_git_that_fails_raises_rather_than_reading_an_empty_history(self):
        with self.assertRaises(subprocess.CalledProcessError):
            outcomequeue.commits(self.repo.dir, "no-such-branch")


class GitHubRevertWording(unittest.TestCase):
    """GitHub's Revert button writes `Revert "<title>"` and `Reverts <owner>/<repo>#N`, with no reverted commit."""

    def commit(self, sha, subject, body, days_ago, parent):
        return {"sha": sha * 40, "parents": [parent * 40] if parent else [], "at": NOW - timedelta(days=days_ago), "subject": subject, "body": body}

    def test_the_pull_request_line_maps_it(self):
        history_ = [self.commit("c", 'Revert "Add the parser (#10)" (#12)', "Reverts acme/app#10", 1, "b"),
                    self.commit("b", "Add the parser (#10)", "", 2, "a"), self.commit("a", "Start (#1)", "", 3, "")]
        (case,), unmapped = outcomequeue.candidates(history_, "app", NOW, org=ORG)
        self.assertEqual((case["pr"], case["undone_by"], case["merged_sha"], case["base"], unmapped), (10, 12, "b" * 40, "a" * 40, []))

    def test_an_undoing_with_no_pull_request_of_its_own_is_not_a_candidate(self):
        history_ = [self.commit("c", 'Revert "Add the parser (#10)"', "", 1, "b"),
                    self.commit("b", "Add the parser (#10)", "", 2, "a"), self.commit("a", "Start (#1)", "", 3, "")]
        found, (row,) = outcomequeue.candidates(history_, "app", NOW)
        self.assertEqual((found, row["why"]), ([], "it names no pull request of its own"))


class Admission(unittest.TestCase):
    """A queued candidate is never a replay case until a person confirms both checks."""

    def setUp(self):
        repo, _ = history()
        self.addCleanup(repo.close)
        self.queued = {c["id"]: c for c in outcomequeue.prepare(repo.dir, "app", {}, NOW)["candidates"]}
        self.ok = {"by": "maintainer", "at": NOW.strftime("%Y-%m-%d"), "attribution": True, "visible_before_merge": True,
                   "why": "The parser split on commas inside quotes."}

    def test_pending_candidates_are_not_in_the_replay_set(self):
        data = {"org": ORG, "cases": []}
        self.assertEqual(replaycases.outcome_cases(data, ORG), [])
        # Even put in the file as the queue holds them, unconfirmed, the replay set does not take them.
        data["cases"] = list(self.queued.values())
        self.assertEqual(replaycases.outcome_cases(data, ORG), [])

    def test_a_confirmed_candidate_becomes_a_replay_case_as_it_merged(self):
        row = outcomequeue.admit(self.queued["app#10"], self.ok, ORG)
        (case,) = replaycases.outcome_cases({"org": ORG, "cases": [row]}, ORG)
        self.assertEqual((case["id"], case["set"], case["reverted_by"], case["how"]), ("app#10", "outcome", 12, "revert"))
        self.assertEqual(replaycases.expected(case), (self.queued["app#10"]["base"], self.queued["app#10"]["merged_sha"], "request_changes"))
        self.assertEqual(row["confirmed"], {"by": "maintainer", "at": self.ok["at"], "attribution": True, "visible_before_merge": True})

    def test_a_fix_forward_is_admitted_too(self):
        row = outcomequeue.admit(self.queued["app#11"], self.ok, ORG)
        self.assertEqual([c["id"] for c in replaycases.outcome_cases({"org": ORG, "cases": [row]}, ORG)], ["app#11"])

    def test_without_attribution_it_is_refused(self):
        with self.assertRaisesRegex(ValueError, "attribution is not confirmed"):
            outcomequeue.admit(self.queued["app#10"], {**self.ok, "attribution": False}, ORG)

    def test_without_pre_merge_visibility_it_is_refused(self):
        for value in (False, None, "yes"):
            with self.assertRaisesRegex(ValueError, "pre-merge visibility is not confirmed"):
                outcomequeue.admit(self.queued["app#10"], {**self.ok, "visible_before_merge": value}, ORG)

    def test_a_bot_or_nobody_cannot_confirm(self):
        with self.assertRaisesRegex(ValueError, "is a bot"):
            outcomequeue.admit(self.queued["app#10"], {**self.ok, "by": "bromigos-agent[bot]"}, ORG)
        with self.assertRaisesRegex(ValueError, "names nobody"):
            outcomequeue.admit(self.queued["app#10"], {**self.ok, "by": " "}, ORG)

    def test_a_confirmation_without_what_broke_or_a_date_is_refused(self):
        with self.assertRaisesRegex(ValueError, "says nothing"):
            outcomequeue.admit(self.queued["app#10"], {**self.ok, "why": ""}, ORG)
        with self.assertRaisesRegex(ValueError, "YYYY-MM-DD"):
            outcomequeue.admit(self.queued["app#10"], {**self.ok, "at": "yesterday"}, ORG)

    def test_a_case_undone_later_than_the_replay_set_takes_is_refused(self):
        late = {**self.queued["app#10"], "undone_at": (NOW + timedelta(days=replaycases.OUTCOME_DAYS + 30)).strftime("%Y-%m-%d")}
        with self.assertRaisesRegex(ValueError, "does not take it"):
            outcomequeue.admit(late, self.ok, ORG)


class ExperimentsJob(unittest.TestCase):
    """What the Experiments job prepares (`prepare`) and prints (`section`)."""

    def test_the_section_lists_each_candidate_waiting_for_a_person(self):
        repo, _ = history()
        self.addCleanup(repo.close)
        text = outcomequeue.section(outcomequeue.prepare(repo.dir, "app", {}, NOW))
        self.assertTrue(text.startswith(f"## {outcomequeue.SECTION}\n"))
        self.assertIn("- app#10 (", text)
        self.assertIn("revert by #12", text)
        self.assertIn("fix-forward by #13", text)
        self.assertIn("None is replayed until a person confirms", text)

    def test_nothing_waiting_is_no_section(self):
        self.assertEqual(outcomequeue.section({"candidates": [], "unmapped": []}), "")
        self.assertEqual(outcomequeue.section(None), "")

    def test_a_queue_that_could_not_be_read_says_so(self):
        text = outcomequeue.section({"schema": 1, "error": "git log failed"})
        self.assertEqual(text, f"## {outcomequeue.SECTION}\n\nThe queue could not be read: git log failed.")


class Command(unittest.TestCase):
    def setUp(self):
        self.repo, _ = history()
        self.addCleanup(self.repo.close)
        self.cases = os.path.join(self.repo.dir, "cases.json")
        with open(self.cases, "w", encoding="utf-8") as handle:
            json.dump({"org": ORG, "cases": []}, handle)

    def run_main(self, *args) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = outcome_queue.main(["--repo-dir", self.repo.dir, "--repo", "app", "--cases", self.cases, *args])
        return code, out.getvalue()

    def test_list_prints_the_queue(self):
        code, text = self.run_main("list")
        self.assertEqual(code, 0)
        self.assertIn(outcomequeue.SECTION, text)
        self.assertIn("app#10", text)

    def test_list_json_carries_the_diffs(self):
        code, text = self.run_main("list", "--json")
        self.assertEqual(code, 0)
        self.assertIn("+++ b/parser.py", {c["id"]: c for c in json.loads(text)["candidates"]}["app#10"]["diff"])

    def test_admit_prints_the_row_and_writes_nothing(self):
        code, text = self.run_main("admit", "app#10", "--by", "maintainer", "--attribution", "--visible-before-merge", "--why", "It broke parsing.")
        self.assertEqual(code, 0)
        self.assertEqual(replaycases.outcome_cases({"org": ORG, "cases": [json.loads(text)]}, ORG)[0]["id"], "app#10")
        with open(self.cases, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["cases"], [])

    def test_admit_of_a_pull_request_undone_twice_needs_the_undoing_named(self):
        self.repo.commit("cache.py", "KEY = 'uid'\n", "Key the cache by uid (#16)\n\nFix-forward: #11", 2)
        code, text = self.run_main("admit", "app#11", "--by", "maintainer", "--attribution", "--visible-before-merge", "--why", "Keys collided.")
        self.assertEqual(code, 1)
        self.assertIn("was undone by more than one change (#16, #13): say which with --undone-by", text)
        for undoing in (13, 16):
            code, text = self.run_main("admit", "app#11", "--undone-by", str(undoing), "--by", "maintainer", "--attribution",
                                       "--visible-before-merge", "--why", "Keys collided.")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(text)["reverted_by"], undoing)
        code, text = self.run_main("admit", "app#11", "--undone-by", "99", "--by", "maintainer", "--attribution", "--visible-before-merge",
                                   "--why", "x")
        self.assertEqual((code, "app#11 undone by #99 is not waiting in the queue" in text), (1, True))

    def test_admit_without_both_checks_refuses(self):
        code, text = self.run_main("admit", "app#10", "--by", "maintainer", "--attribution", "--why", "It broke parsing.")
        self.assertEqual(code, 1)
        self.assertIn("Not admitted: pre-merge visibility is not confirmed", text)

    def test_admit_of_a_candidate_not_waiting_refuses(self):
        code, text = self.run_main("admit", "app#14", "--by", "maintainer", "--attribution", "--visible-before-merge", "--why", "x")
        self.assertEqual((code, "is not waiting in the queue" in text), (1, True))


if __name__ == "__main__":
    unittest.main()
