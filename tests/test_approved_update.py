"""The ghost's update of an approved pull request that fell behind or conflicts
with its base (agentlib/approvedupdate.py; ticket 2016, part 2 of control#887).

Every case runs real git: a bare repository stands for GitHub's copy of the
repository, and the pull request is a branch on it, approved at one head.
The push goes to that bare repository, so a refused push (a lease on the
approved head) is git's own refusal, not a stand-in's.
"""
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import approvedupdate  # noqa: E402

BRANCH = "agent/issue-7"
LONG = [f"line {n}" for n in range(1, 21)]


def sh(args, cwd):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.invalid", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    out = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
    if out.returncode != 0:
        raise AssertionError(f"git {args}: {out.stderr}")
    return out.stdout.strip()


def write(cwd, files):
    for path, lines in files.items():
        with open(os.path.join(cwd, path), "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")


def commit(cwd, files, words):
    write(cwd, files)
    sh(["add", "-A"], cwd)
    sh(["commit", "-q", "-m", words], cwd)
    return sh(["rev-parse", "HEAD"], cwd)


class Repo(unittest.TestCase):
    """A bare origin with main, and the helpers; no tests of its own."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        for key, value in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@example.invalid"), ("GIT_COMMITTER_NAME", "t"),
                           ("GIT_COMMITTER_EMAIL", "t@example.invalid"), ("GIT_CONFIG_GLOBAL", os.devnull), ("GIT_CONFIG_NOSYSTEM", "1")):
            self.addCleanup(self._restore, key, os.environ.get(key))
            os.environ[key] = value
        self.origin = os.path.join(self.root, "origin.git")
        sh(["init", "-q", "--bare", "-b", "main", self.origin], self.root)
        self.seed = os.path.join(self.root, "seed")
        sh(["clone", "-q", self.origin, self.seed], self.root)
        sh(["checkout", "-q", "-b", "main"], self.seed)
        commit(self.seed, {"a.txt": ["one", "two", "three"], "b.txt": ["bee"], "c.txt": LONG}, "start")
        sh(["push", "-q", "origin", "main"], self.seed)
        self.reviews = []

    @staticmethod
    def _restore(key, value):
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value

    def pull_request(self, files):
        """The pull request's branch with `files`, pushed; returns its head (the approved one)."""
        sh(["checkout", "-q", "-b", BRANCH, "main"], self.seed)
        head = commit(self.seed, files, "the change")
        sh(["push", "-q", "origin", BRANCH], self.seed)
        sh(["checkout", "-q", "main"], self.seed)
        return head

    def main_moves(self, files):
        tip = commit(self.seed, files, "main moves on")
        sh(["push", "-q", "origin", "main"], self.seed)
        return tip

    def checkout(self):
        """The ghost's own checkout of the pull request's branch."""
        work = os.path.join(self.root, "ghost")
        sh(["clone", "-q", "-b", BRANCH, self.origin, work], self.root)
        return work

    def remote_head(self):
        return sh(["rev-parse", f"refs/heads/{BRANCH}"], self.origin)

    def review(self, files, old, new):
        self.reviews.append((files, old, new))

    def conflicting(self):
        """An approved pull request that changes a.txt's second line, b.txt and
        c.txt's last line; main then changes a.txt's second line too, adds lines
        at the top of c.txt and adds d.txt."""
        approved = self.pull_request({"a.txt": ["one", "TWO from the change", "three"], "b.txt": ["bee", "more bee"],
                                      "c.txt": LONG[:-1] + ["line 20, changed"]})
        tip = self.main_moves({"a.txt": ["one", "two from main", "three"], "c.txt": ["header 1", "header 2"] + LONG,
                               "d.txt": ["only main"]})
        return approved, tip


class ApprovedUpdate(Repo):
    def test_conflicting_approved_pr_is_updated_and_rereviewed_for_changed_files_only(self):
        approved, tip = self.conflicting()
        pull = {"state": "open", "draft": False, "head": {"sha": approved}, "mergeable": False, "mergeable_state": "dirty"}
        self.assertEqual(approvedupdate.needs_update(pull, approved), "conflict")
        seen = []

        def resolve(cwd, paths):
            seen.append(paths)
            write(cwd, {"a.txt": ["one", "TWO from the change", "two from main", "three"]})
            return True

        work = self.checkout()
        result = approvedupdate.update(work, BRANCH, "main", approved, resolve, self.review, check=lambda cwd: True)

        self.assertEqual(result.status, "updated", result.why)
        self.assertEqual(seen, [["a.txt"]])
        self.assertEqual(result.conflicts, ["a.txt"])
        # The branch on the remote moved to the update: a merge of the approved head and main's tip.
        self.assertEqual(self.remote_head(), result.new_head)
        self.assertNotEqual(result.new_head, approved)
        parents = sh(["rev-list", "--parents", "-n", "1", result.new_head], self.origin).split()[1:]
        self.assertEqual(parents, [approved, tip])
        merged = sh(["show", f"{result.new_head}:a.txt"], self.origin)
        self.assertEqual(merged.splitlines(), ["one", "TWO from the change", "two from main", "three"])
        self.assertEqual(sh(["show", f"{result.new_head}:d.txt"], self.origin), "only main")
        # Re-review only for the file whose proposed change differs: not b.txt or c.txt (their change merged in
        # unchanged, c.txt's only at other line numbers), not d.txt (only main changed it).
        self.assertEqual(result.rereview, ["a.txt"])
        self.assertTrue(result.reviewed)
        self.assertEqual(self.reviews, [(["a.txt"], approved, result.new_head)])

    def test_clean_behind_update_with_unchanged_diff_asks_no_review(self):
        approved = self.pull_request({"b.txt": ["bee", "more bee"]})
        tip = self.main_moves({"d.txt": ["only main"]})
        pull = {"state": "open", "draft": False, "head": {"sha": approved}, "mergeable": True, "mergeable_state": "behind"}
        self.assertEqual(approvedupdate.needs_update(pull, approved), "behind")

        def resolve(cwd, paths):
            raise AssertionError("no conflict, so no resolver")

        result = approvedupdate.update(self.checkout(), BRANCH, "main", approved, resolve, self.review)
        self.assertEqual(result.status, "updated", result.why)
        self.assertEqual(self.remote_head(), result.new_head)
        self.assertEqual(sh(["merge-base", "--is-ancestor", tip, result.new_head], self.origin), "")
        self.assertEqual(result.rereview, [])
        self.assertFalse(result.reviewed)
        self.assertEqual(self.reviews, [])

    def test_behind_update_that_changes_the_proposed_diff_is_rereviewed(self):
        # Main makes the same change to b.txt: after the update the pull request no longer changes it at all.
        approved = self.pull_request({"b.txt": ["bee", "more bee"], "e.txt": ["new"]})
        self.main_moves({"b.txt": ["bee", "more bee"]})
        result = approvedupdate.update(self.checkout(), BRANCH, "main", approved, lambda cwd, paths: False, self.review)
        self.assertEqual(result.status, "updated", result.why)
        self.assertEqual(result.rereview, ["b.txt"])
        self.assertEqual(self.reviews, [(["b.txt"], approved, result.new_head)])

    def test_unresolved_conflict_pushes_nothing_and_asks_no_review(self):
        approved, _ = self.conflicting()
        work = self.checkout()
        result = approvedupdate.update(work, BRANCH, "main", approved, lambda cwd, paths: False, self.review)
        self.assertEqual(result.status, "unresolved")
        self.assertEqual(self.remote_head(), approved)
        self.assertEqual(sh(["rev-parse", "HEAD"], work), approved)
        self.assertEqual(sh(["status", "--porcelain"], work), "")
        self.assertEqual(self.reviews, [])

    def test_conflict_markers_left_in_place_are_refused(self):
        approved, _ = self.conflicting()
        result = approvedupdate.update(self.checkout(), BRANCH, "main", approved, lambda cwd, paths: True, self.review)
        self.assertEqual(result.status, "unresolved")
        self.assertIn("conflict markers", result.why)
        self.assertEqual(self.remote_head(), approved)
        self.assertEqual(self.reviews, [])

    def test_a_resolver_that_fails_pushes_nothing(self):
        approved, _ = self.conflicting()

        def resolve(cwd, paths):
            raise OSError("the writer stopped")

        result = approvedupdate.update(self.checkout(), BRANCH, "main", approved, resolve, self.review)
        self.assertEqual(result.status, "unresolved")
        self.assertIn("the writer stopped", result.why)
        self.assertEqual(self.remote_head(), approved)

    def test_failing_check_pushes_nothing(self):
        approved = self.pull_request({"b.txt": ["bee", "more bee"]})
        self.main_moves({"d.txt": ["only main"]})
        work = self.checkout()
        result = approvedupdate.update(work, BRANCH, "main", approved, lambda cwd, paths: True, self.review, check=lambda cwd: False)
        self.assertEqual(result.status, "failed")
        self.assertEqual(self.remote_head(), approved)
        self.assertEqual(sh(["rev-parse", "HEAD"], work), approved)
        self.assertEqual(self.reviews, [])

    def test_branch_that_moved_during_the_update_is_not_overwritten(self):
        approved = self.pull_request({"b.txt": ["bee", "more bee"]})
        self.main_moves({"d.txt": ["only main"]})
        other = os.path.join(self.root, "other")

        def someone_pushes(cwd):
            sh(["clone", "-q", "-b", BRANCH, self.origin, other], self.root)
            commit(other, {"f.txt": ["someone else"]}, "a person's commit")
            sh(["push", "-q", "origin", BRANCH], other)
            return True

        result = approvedupdate.update(self.checkout(), BRANCH, "main", approved, lambda cwd, paths: True, self.review, check=someone_pushes)
        self.assertEqual(result.status, "failed")
        self.assertIn("push was refused", result.why)
        self.assertEqual(self.remote_head(), sh(["rev-parse", "HEAD"], other))
        self.assertEqual(self.reviews, [])

    def test_branch_not_at_the_approved_head_is_left_alone(self):
        approved = self.pull_request({"b.txt": ["bee", "more bee"]})
        self.main_moves({"d.txt": ["only main"]})
        work = self.checkout()
        commit(work, {"g.txt": ["unreviewed"]}, "after the approval")
        sh(["push", "-q", "origin", BRANCH], work)
        result = approvedupdate.update(work, BRANCH, "main", approved, lambda cwd, paths: True, self.review)
        self.assertEqual(result.status, "failed")
        self.assertIn("approved head", result.why)
        self.assertEqual(self.reviews, [])

    def test_needs_update_only_for_an_approved_open_head_that_is_behind_or_conflicts(self):
        sha, other = "a" * 40, "b" * 40
        base = {"state": "open", "draft": False, "head": {"sha": sha}}
        cases = [
            ({**base, "mergeable": False, "mergeable_state": "dirty"}, sha, "conflict"),
            ({**base, "mergeable": True, "mergeable_state": "behind"}, sha, "behind"),
            ({**base, "mergeable": True, "mergeable_state": "clean"}, sha, ""),
            ({**base, "mergeable": None, "mergeable_state": "unknown"}, sha, ""),
            ({**base, "mergeable": False, "mergeable_state": "dirty"}, other, ""),
            ({**base, "draft": True, "mergeable": False, "mergeable_state": "dirty"}, sha, ""),
            ({**base, "state": "closed", "mergeable": False, "mergeable_state": "dirty"}, sha, ""),
            ({**base, "head": {}, "mergeable": False}, "", ""),
        ]
        for pull, approved, want in cases:
            with self.subTest(pull=pull, approved=approved):
                self.assertEqual(approvedupdate.needs_update(pull, approved), want)


def write_bytes(cwd, files):
    for path, data in files.items():
        with open(os.path.join(cwd, path), "wb") as handle:
            handle.write(data)


class ApprovedUpdateGuards(Repo):
    """The review round's findings on the first version: each case fails on it."""

    def test_dirty_checkout_is_refused_and_keeps_its_changes(self):
        approved = self.pull_request({"b.txt": ["bee", "more bee"]})
        self.main_moves({"d.txt": ["only main"]})
        work = self.checkout()
        write(work, {"b.txt": ["someone's unsaved edit"]})
        result = approvedupdate.update(work, BRANCH, "main", approved, lambda cwd, paths: True, self.review, check=lambda cwd: False)
        self.assertEqual(result.status, "failed")
        self.assertIn("not clean", result.why)
        with open(os.path.join(work, "b.txt"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "someone's unsaved edit\n")
        self.assertEqual(self.remote_head(), approved)

    def test_other_local_branch_at_the_approved_commit_is_refused(self):
        approved = self.pull_request({"b.txt": ["bee", "more bee"]})
        self.main_moves({"d.txt": ["only main"]})
        work = self.checkout()
        sh(["checkout", "-q", "-b", "someone-elses"], work)
        result = approvedupdate.update(work, BRANCH, "main", approved, lambda cwd, paths: True, self.review)
        self.assertEqual(result.status, "failed")
        self.assertIn(BRANCH, result.why)
        self.assertEqual(sh(["rev-parse", "refs/heads/someone-elses"], work), approved)
        self.assertEqual(self.remote_head(), approved)

    def test_resolver_that_drops_the_approved_head_pushes_nothing(self):
        approved, tip = self.conflicting()

        def resolve(cwd, paths):
            sh(["merge", "--abort"], cwd)
            sh(["reset", "-q", "--hard", tip], cwd)
            write(cwd, {"a.txt": ["one", "rewritten", "three"]})
            return True

        result = approvedupdate.update(self.checkout(), BRANCH, "main", approved, resolve, self.review)
        self.assertEqual(result.status, "failed")
        self.assertIn("approved head", result.why)
        self.assertEqual(self.remote_head(), approved)
        self.assertEqual(self.reviews, [])

    def test_binary_file_resolved_to_new_content_is_rereviewed(self):
        write_bytes(self.seed, {"bin.dat": b"\x00start\x00", "keep.dat": b"\x00keep\x00"})
        sh(["add", "-A"], self.seed)
        sh(["commit", "-q", "-m", "binaries"], self.seed)
        sh(["push", "-q", "origin", "main"], self.seed)
        sh(["checkout", "-q", "-b", BRANCH, "main"], self.seed)
        write_bytes(self.seed, {"bin.dat": b"\x00from the change\x00", "keep.dat": b"\x00kept change\x00"})
        sh(["add", "-A"], self.seed)
        sh(["commit", "-q", "-m", "the change"], self.seed)
        approved = sh(["rev-parse", "HEAD"], self.seed)
        sh(["push", "-q", "origin", BRANCH], self.seed)
        sh(["checkout", "-q", "main"], self.seed)
        write_bytes(self.seed, {"bin.dat": b"\x00from main\x00"})
        sh(["add", "-A"], self.seed)
        sh(["commit", "-q", "-m", "main moves on"], self.seed)
        sh(["push", "-q", "origin", "main"], self.seed)

        def resolve(cwd, paths):
            write_bytes(cwd, {"bin.dat": b"\x00resolved, new bytes\x00"})
            return True

        result = approvedupdate.update(self.checkout(), BRANCH, "main", approved, resolve, self.review)
        self.assertEqual(result.status, "updated", result.why)
        self.assertEqual(result.conflicts, ["bin.dat"])
        self.assertEqual(result.rereview, ["bin.dat"])
        self.assertEqual(self.reviews, [(["bin.dat"], approved, result.new_head)])

    def test_nearby_base_edit_does_not_send_an_unchanged_edit_back(self):
        approved = self.pull_request({"c.txt": LONG[:9] + ["line 10, changed"] + LONG[10:]})
        self.main_moves({"c.txt": LONG[:7] + ["line 8, changed on main"] + LONG[8:]})
        result = approvedupdate.update(self.checkout(), BRANCH, "main", approved, lambda cwd, paths: False, self.review)
        self.assertEqual(result.status, "updated", result.why)
        self.assertEqual(result.rereview, [])
        self.assertEqual(self.reviews, [])

    def test_pathspec_characters_in_a_conflicted_name_stage_only_that_file(self):
        self.main_moves({"x*.txt": ["start"]})
        approved = self.pull_request({"x*.txt": ["from the change"]})
        self.main_moves({"x*.txt": ["from main"]})

        def resolve(cwd, paths):
            write(cwd, {"x*.txt": ["both"], "xnotes.txt": ["the resolver's scratch file"]})
            return True

        result = approvedupdate.update(self.checkout(), BRANCH, "main", approved, resolve, self.review)
        self.assertEqual(result.status, "updated", result.why)
        tree = sh(["ls-tree", "--name-only", result.new_head], self.origin).splitlines()
        self.assertIn("x*.txt", tree)
        self.assertNotIn("xnotes.txt", tree)
        self.assertEqual(result.rereview, ["x*.txt"])

    def test_custom_width_conflict_markers_left_in_place_are_refused(self):
        self.main_moves({".gitattributes": ["a.txt conflict-marker-size=10"]})
        approved, _ = self.conflicting()
        work = self.checkout()
        result = approvedupdate.update(work, BRANCH, "main", approved, lambda cwd, paths: True, self.review)
        self.assertEqual(result.status, "unresolved", result.why)
        self.assertIn("conflict markers", result.why)
        self.assertEqual(self.remote_head(), approved)
        self.assertEqual(self.reviews, [])

    def test_failed_review_request_is_reported_and_can_be_asked_again(self):
        approved, _ = self.conflicting()

        def resolve(cwd, paths):
            write(cwd, {"a.txt": ["one", "both", "three"]})
            return True

        def broken(files, old, new):
            raise ConnectionError("the reviewer could not be reached")

        work = self.checkout()
        result = approvedupdate.update(work, BRANCH, "main", approved, resolve, broken)
        self.assertEqual(result.status, "review_failed")
        self.assertIn("could not be reached", result.why)
        self.assertEqual(self.remote_head(), result.new_head)
        self.assertEqual(result.rereview, ["a.txt"])
        files = approvedupdate.review_update(work, result.base, approved, result.new_head, self.review)
        self.assertEqual(files, ["a.txt"])
        self.assertEqual(self.reviews, [(["a.txt"], approved, result.new_head)])

    def test_rollback_that_fails_is_reported(self):
        approved = self.pull_request({"b.txt": ["bee", "more bee"]})
        self.main_moves({"d.txt": ["only main"]})
        work = self.checkout()

        def lock_and_fail(cwd):
            with open(os.path.join(cwd, ".git", "index.lock"), "w", encoding="utf-8"):
                pass
            return False

        result = approvedupdate.update(work, BRANCH, "main", approved, lambda cwd, paths: True, self.review, check=lock_and_fail)
        self.assertEqual(result.status, "failed")
        self.assertFalse(result.restored)
        self.assertIn("not restored", result.why)
        self.assertEqual(self.remote_head(), approved)

class ApprovedUpdateRegressions(Repo):
    def test_edit_moved_to_a_different_occurrence_is_reviewed(self):
        original = ["repeat", *LONG, "repeat"]
        self.main_moves({"repeated.txt": original})
        approved = self.pull_request({"repeated.txt": ["changed", *original[1:]]})
        tip = self.main_moves({"d.txt": ["base edit"]})
        work = self.checkout()
        sh(["merge", "--no-commit", "origin/main"], work)
        updated = commit(work, {"repeated.txt": [*original[:-1], "changed"]}, "move the edit")
        self.assertEqual(approvedupdate.rereview_files(work, tip, approved, tip, updated), ["repeated.txt"])

    def test_equal_binary_deltas_with_different_blob_pairs_are_reviewed(self):
        original = bytearray(random.Random(3).randbytes(10000))
        original[0] = 0

        def blob(*offsets):
            data = original.copy()
            for offset in offsets:
                data[offset] ^= 1
            return data

        def stage_binary(cwd, *offsets):
            write_bytes(cwd, {"bin.dat": blob(*offsets)})
            sh(["add", "bin.dat"], cwd)

        stage_binary(self.seed)
        self.main_moves({"d.txt": ["base with binary"]})
        sh(["checkout", "-b", BRANCH], self.seed)
        stage_binary(self.seed, 5000)
        approved = commit(self.seed, {}, "change binary")
        sh(["push", "origin", BRANCH], self.seed)
        sh(["checkout", "main"], self.seed)
        stage_binary(self.seed, 9000)
        self.main_moves({"d.txt": ["different base binary"]})

        def resolve(cwd, paths):
            write_bytes(cwd, {"bin.dat": blob(5000, 9000)})
            return True

        result = approvedupdate.update(self.checkout(), BRANCH, "main", approved, resolve, self.review)
        self.assertEqual(result.status, "updated", result.why)
        self.assertEqual(self.reviews, [(["bin.dat"], approved, result.new_head)])

    def test_ignored_file_at_an_incoming_path_is_preserved(self):
        self.main_moves({".gitignore": ["local.txt"]})
        approved = self.pull_request({"b.txt": ["approved"]})
        write(self.seed, {"local.txt": ["base file"]})
        sh(["add", "-f", "local.txt"], self.seed)
        self.main_moves({})
        work = self.checkout()
        write(work, {"local.txt": ["ignored local work"]})
        result = approvedupdate.update(work, BRANCH, "main", approved, None, self.review)
        self.assertEqual(result.status, "failed", result.why)
        self.assertEqual(self.remote_head(), approved)
        with open(os.path.join(work, "local.txt"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "ignored local work\n")

    def test_clean_status_during_an_operation_is_refused(self):
        approved = self.pull_request({"b.txt": ["approved"]})
        sh(["checkout", "-b", "empty-pick"], self.seed)
        sh(["commit", "--allow-empty", "-m", "empty"], self.seed)
        pick = sh(["rev-parse", "HEAD"], self.seed)
        sh(["checkout", "main"], self.seed)
        self.main_moves({"d.txt": ["incoming"]})
        work = self.checkout()
        sh(["fetch", self.seed, "empty-pick"], work)
        with self.assertRaises(AssertionError):
            sh(["cherry-pick", pick], work)
        self.assertEqual(sh(["status", "--porcelain"], work), "")
        result = approvedupdate.update(work, BRANCH, "main", approved, None, self.review)
        self.assertEqual(result.status, "failed", result.why)
        self.assertIn("operation", result.why)
        self.assertEqual(sh(["rev-parse", "CHERRY_PICK_HEAD"], work), pick)

    def test_marker_width_cannot_be_changed_by_the_resolver(self):
        self.main_moves({".gitattributes": ["a.txt conflict-marker-size=10"]})
        approved, _ = self.conflicting()

        def resolve(cwd, paths):
            write(cwd, {".gitattributes": ["a.txt conflict-marker-size=7"]})
            return True

        result = approvedupdate.update(self.checkout(), BRANCH, "main", approved, resolve, self.review)
        self.assertEqual(result.status, "unresolved", result.why)
        self.assertIn("conflict markers", result.why)
        self.assertEqual(self.remote_head(), approved)

    def test_marker_width_used_by_git_survives_an_incoming_attributes_change(self):
        self.main_moves({".gitattributes": ["a.txt conflict-marker-size=10"]})
        approved = self.pull_request({"a.txt": ["one", "from the change", "three"]})
        self.main_moves({"a.txt": ["one", "from main", "three"],
                         ".gitattributes": ["a.txt conflict-marker-size=12"]})
        result = approvedupdate.update(self.checkout(), BRANCH, "main", approved,
                                       lambda cwd, paths: True, self.review)
        self.assertEqual(result.status, "unresolved", result.why)
        self.assertIn("conflict markers", result.why)
        self.assertEqual(self.remote_head(), approved)

    def test_resolver_can_stage_a_deletion(self):
        approved, _ = self.conflicting()

        def resolve(cwd, paths):
            sh(["rm", "-f", "--", *paths], cwd)
            return True

        result = approvedupdate.update(self.checkout(), BRANCH, "main", approved, resolve, self.review)
        self.assertEqual(result.status, "updated", result.why)
        self.assertNotIn("a.txt", sh(["ls-tree", "--name-only", result.new_head], self.origin).splitlines())
        self.assertEqual(self.reviews, [(["a.txt"], approved, result.new_head)])

    def test_unreadable_staged_blob_fails_verification(self):
        approved, _ = self.conflicting()

        def resolve(cwd, paths):
            write(cwd, {"a.txt": ["resolution"]})
            sh(["add", "a.txt"], cwd)
            oid = sh(["rev-parse", ":a.txt"], cwd)
            os.chmod(os.path.join(cwd, ".git", "objects", oid[:2], oid[2:]), 0o600)
            write_bytes(cwd, {f".git/objects/{oid[:2]}/{oid[2:]}": b"damaged Git object"})
            return True

        result = approvedupdate.update(self.checkout(), BRANCH, "main", approved, resolve, self.review)
        self.assertEqual(result.status, "failed", result.why)
        self.assertIn("git cat-file", result.why)
        self.assertEqual(self.remote_head(), approved)

    def test_rollback_leaves_the_other_branch_tip_intact(self):
        approved, tip = self.conflicting()
        work = self.checkout()

        def resolve(cwd, paths):
            sh(["merge", "--abort"], cwd)
            sh(["switch", "-c", "other-work", tip], cwd)
            return False

        result = approvedupdate.update(work, BRANCH, "main", approved, resolve, self.review)
        self.assertFalse(result.restored)
        self.assertEqual(sh(["rev-parse", "HEAD"], work), tip)
        self.assertEqual(sh(["rev-parse", BRANCH], work), approved)
        self.assertEqual(self.remote_head(), approved)

    def test_rollback_does_not_report_a_checkout_with_scratch_files_as_restored(self):
        approved, _ = self.conflicting()
        work = self.checkout()

        def resolve(cwd, paths):
            write(cwd, {"scratch.txt": ["resolver work"]})
            return False

        result = approvedupdate.update(work, BRANCH, "main", approved, resolve, self.review)
        self.assertFalse(result.restored)
        self.assertTrue(os.path.exists(os.path.join(work, "scratch.txt")))
        self.assertEqual(self.remote_head(), approved)

    def test_staging_failure_is_reported_through_rollback(self):
        approved, _ = self.conflicting()
        work = self.checkout()

        def resolve(cwd, paths):
            write(cwd, {"a.txt": ["resolved"]})
            write(cwd, {".git/index.lock": ["lock held"]})
            return True

        result = approvedupdate.update(work, BRANCH, "main", approved, resolve, self.review)
        self.assertEqual(result.status, "failed")
        self.assertIn("git add", result.why)
        self.assertFalse(result.restored)
        self.assertEqual(self.remote_head(), approved)

    def test_pathnames_with_distinct_invalid_utf8_bytes_stay_distinct(self):
        approved = self.pull_request({"b.txt": ["approved"]})
        tip = self.main_moves({"d.txt": ["base"]})
        work = self.checkout()
        sh(["merge", "--no-commit", "origin/main"], work)
        paths = [os.fsdecode(b"change-\xfe"), os.fsdecode(b"change-\xff")]
        updated = commit(work, dict.fromkeys(paths, ["new"]), "two separate paths")
        self.assertEqual(approvedupdate.rereview_files(work, tip, approved, tip, updated), paths)

    def test_distinct_invalid_utf8_edit_bytes_are_reviewed(self):
        base = sh(["rev-parse", "HEAD"], self.seed)
        write_bytes(self.seed, {"a.txt": b"one\nchanged \xff\nthree\n"})
        before = commit(self.seed, {}, "approved bytes")
        sh(["switch", "--detach", base], self.seed)
        write_bytes(self.seed, {"a.txt": b"one\nchanged \xfe\nthree\n"})
        after = commit(self.seed, {}, "different bytes")
        self.assertEqual(approvedupdate.rereview_files(self.seed, base, before, base, after), ["a.txt"])

    def test_malformed_approval_head_is_refused(self):
        for head in ["a" * 40 + "\n", 123]:
            with self.subTest(head=head):
                pull = {"state": "open", "draft": False, "head": {"sha": head},
                        "mergeable": False, "mergeable_state": "dirty"}
                self.assertEqual(approvedupdate.needs_update(pull, head), "")


if __name__ == "__main__":
    unittest.main()
