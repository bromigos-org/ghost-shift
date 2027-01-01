"""Reading a repository whose home is the lab forge (agentlib/forgeread.py)
means what reading it on GitHub means, and forge pull request 12 is never
GitHub's 12 (agentlib/pullkeys.py).

The stand-in answers with what a real Forgejo 15.0.13 answered
(tests/fixtures/forge-15.0.13.json, written by tests/forge_proof.py, which
runs these same checks, `meaning`, against the real one)."""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import pullkeys  # noqa: E402
from agentlib import forgeread  # noqa: E402
from agentlib.forgeread import ForgeError, LIST_SECONDS, SETTLE_SECONDS  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402


class Forge(forgeread.Forge):
    """One whose numbers start at 1, as a new repository's do on a forge of a test's own."""

    def __init__(self, ask, org, **more):
        super().__init__(ask, org, first=1, **more)


FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "forge-15.0.13.json")
X = "587be6b4c3f93f93c489c0111bba5596147a26cb"         # the blob of "x\n"
AT = f"http://forge/api/v1/repos/acme/app/contents/x?ref={'a' * 40}"
FUTURE, PAST = "2040-01-01T00:00:00Z", "2020-01-01T00:00:00Z"


def asked(path: str, params: dict) -> str:
    return path + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))


def key(number: int, repo: str = "app", place: str = "forge") -> pullkeys.PullKey:
    return pullkeys.PullKey(place, repo, number)


def named(files: list) -> dict:
    return {f["filename"]: f["status"] for f in files}


def meaning(t: unittest.TestCase, forge: Forge, s: dict, n: dict, wait, act) -> None:
    """What each read must say, in GitHub's words. `s`: the commits by name,
    `n`: the pull requests' numbers, `wait(seconds)`, and `act(what)`, which
    does one thing on the forge."""
    # Branches: the engine's are the fork's, everything else the home's.
    t.assertEqual(forge.branch_sha("acme", "app", "main"), s["main"])
    t.assertEqual(forge.branch_sha("acme", "app", "agent/issue-8"), s["eight"])
    t.assertIsNone(forge.branch_sha("acme", "app", "agent/issue-99"))
    t.assertIsNone(forge.branch_sha("acme", "app", "none"))
    # Commits: by sha, branch and HEAD, in the home or on the fork alone.
    for ref in (s["main"], "main", "HEAD"):
        t.assertEqual(forge.commit("acme", "app", ref)["sha"], s["main"])
    one = forge.commit("acme", "app", s["eight"])
    t.assertEqual((one["author"], one["committer"], one["parents"], one["commit"]["message"]),
                  ({"login": "ghost-builder@forge"}, {"login": "ghost-builder@forge"}, [{"sha": s["first"]}], "no pull request"))
    t.assertEqual(one["commit"]["committer"], {"name": "ghost-builder", "email": "ghost-builder@x.invalid", "date": "2026-12-01T17:00:00Z"})
    t.assertNotIn("files", one)
    t.assertNotIn("tree", one["commit"])                    # Forgejo names the commit there
    t.assertIsNone(forge.commit("acme", "app", s["stranger"])["author"])       # an address of nobody's here
    with t.assertRaises(ForgeError) as caught:
        forge.commit("acme", "app", "0" * 40)
    t.assertEqual(caught.exception.status, 404)
    # The commits of the default branch, by path and by time.
    t.assertEqual([c["sha"] for c in forge.commits_touching("acme", "app", "README.md")], [s["main"]])
    t.assertEqual(forge.commits_touching("acme", "app", "none.txt"), [])
    t.assertEqual(forge.commits_since("acme", "app", PAST, 2)[0]["sha"], s["main"])
    t.assertEqual(len(forge.commits_since("acme", "app", PAST, 2)), 2)
    t.assertEqual(forge.commits_since("acme", "app", FUTURE), [])
    t.assertTrue(forge.path_changed_since("acme", "app", "README.md", PAST))
    t.assertFalse(forge.path_changed_since("acme", "app", "README.md", FUTURE))
    # Trees and files.
    t.assertEqual(sorted(forge.tree_paths("acme", "app", s["first"])), ["README.md", "gone.txt", "pic.bin", "run.sh", "src/a b.py", "src/old.py"])
    t.assertIn("src/renamed.py", forge.tree_paths("acme", "app", "agent/issue-4"))
    for ref in ("none", "0" * 40):
        with t.assertRaises(ForgeError) as caught:
            forge.tree_paths("acme", "app", ref)
        t.assertEqual(caught.exception.status, 404)
    text, blob = forge.file_text("acme", "app", "src/a b.py", "main")
    t.assertEqual(text, "x = 1\n" * 30)
    t.assertRegex(blob, r"\A[0-9a-f]{40}\Z")
    t.assertEqual(forge.file_text("acme", "app", "eight.txt", "agent/issue-8")[0], "8\n")
    t.assertEqual(forge.file_text("acme", "app", "none.py", "main"), (None, None))
    t.assertEqual(forge.file_text("acme", "app", "README.md", "none"), (None, None))
    with t.assertRaises(ForgeError):
        forge.file_text("acme", "app", "src", "main")
    t.assertEqual(forge.file_bytes("acme", "app", "pic.bin", s["first"], 1000), bytes(range(256)))
    t.assertIsNone(forge.file_bytes("acme", "app", "pic.bin", s["first"], 255))
    t.assertIsNone(forge.file_bytes("acme", "app", "none.bin", "main", 1000))
    # Comparisons: the status, the counts and the net change.
    for base, head, status in (("first", "main", "ahead"), ("main", "first", "behind"), ("main", "main", "identical"), ("main", "eight", "diverged"), ("eight", "main", "diverged"),
                               ("first", "eight", "ahead"), ("eight", "clean", "diverged")):
        t.assertEqual(forge.compare_status("acme", "app", s[base], s[head]), status, (base, head))
    found = forge.compare("acme", "app", s["main"], s["eight"])
    t.assertEqual((found["ahead_by"], found["total_commits"], found["merge_base_commit"], named(found["files"])), (1, 1, {"sha": s["first"]}, {"eight.txt": "added"}))
    t.assertGreater(found["behind_by"], 0)
    t.assertEqual(named(forge.compare("acme", "app", "main", "agent/issue-4")["files"]),
                  {"gone.txt": "removed", "pic.bin": "modified", "run.sh": "modified", "src/a b.py": "modified", "src/old.py": "removed", "src/renamed.py": "added"})
    # A branch that took main in and undid a change of its own: its own net change, and nothing of main's.
    found = forge.compare("acme", "app", s["main"], s["tookin"])
    t.assertEqual((found["status"], found["merge_base_commit"], named(found["files"])), ("ahead", {"sha": s["main"]}, {"nine.txt": "added"}))
    t.assertEqual([c["commit"]["message"] for c in found["commits"]], ["a change", "takes main in", "undoes it"])
    t.assertEqual(forge.compare("acme", "app", s["main"], s["first"])["files"], [])
    with t.assertRaises(ForgeError) as caught:
        forge.compare("acme", "app", "0" * 40, s["main"])
    t.assertEqual(caught.exception.status, 404)
    # The diff, as git writes it: from where the two part, a rename as one, no bytes of a picture, and what is too long is cut.
    diff, cut = forge.compare_diff("acme", "app", "main", s["eight"], 100_000)
    t.assertEqual((diff, cut), ("diff --git a/eight.txt b/eight.txt\nnew file mode 100644\nindex 0000000..45a4fb7\n--- /dev/null\n+++ b/eight.txt\n@@ -0,0 +1 @@\n+8\n", False))
    diff, cut = forge.compare_diff("acme", "app", "main", "agent/issue-4", 100_000)
    t.assertFalse(cut)
    for line in ("rename from src/old.py", "rename to src/renamed.py", "deleted file mode 100644", "Binary files a/pic.bin and b/pic.bin differ", "diff --git a/src/a b.py b/src/a b.py", "new mode 100755"):
        t.assertIn(f"{line}\n", diff)
    t.assertEqual(forge.compare_diff("acme", "app", "main", "agent/issue-4", 50), (diff[:50], True))
    t.assertEqual(forge.compare_diff("acme", "app", s["main"], s["first"], 50), ("", False))
    # Pull requests: whose, from where, and their state.
    clean = forge.pull("acme", "app", key(n["clean"]))
    t.assertEqual((clean["number"], clean["place"], clean["key"], clean["state"], clean["draft"], clean["merged"], clean["merged_at"], clean["user"], clean["body"], clean["title"]),
                  (n["clean"], "forge", f"forge:app!{n['clean']}", "open", False, False, None, {"login": "ghost-builder@forge"}, "body clean", "Ticket clean"))
    t.assertEqual(clean["labels"], [{"name": "agent"}])
    t.assertEqual((clean["head"]["ref"], clean["head"]["label"], clean["head"]["sha"], clean["base"]["ref"], clean["base"]["sha"]),
                  ("agent/issue-1", "acme:agent/issue-1", s["clean"], "main", s["main"]))
    # The engine's own fork reads as the repository; a stranger's never.
    t.assertEqual(clean["head"]["repo"]["full_name"], clean["base"]["repo"]["full_name"])
    foreign = forge.pull("acme", "app", key(n["foreign"]))
    t.assertEqual((foreign["head"]["ref"], foreign["head"]["repo"]["full_name"], foreign["head"]["label"]), ("agent/issue-1", "outsider/app", "outsider:agent/issue-1"))
    merged = forge.pull("acme", "app", key(n["merged"]))
    t.assertEqual((merged["state"], merged["merged"], merged["mergeable"], merged["head"]["ref"], merged["base"]["sha"]), ("closed", True, None, "agent/issue-3", s["first"]))
    t.assertEqual(merged["merged_by"], {"login": "root1@forge"})
    t.assertEqual([p["merged_by"] for p in forge.closed_pulls("acme", "app") if p["merged"]], [None], "a list doesn't say who: the planner reads the one")
    t.assertEqual(forge.compare_status("acme", "app", merged["merge_commit_sha"], "main"), "ahead")
    closed = forge.pull("acme", "app", key(n["closed"]))
    t.assertEqual((closed["state"], closed["merged"], closed["merged_at"], closed["mergeable"], closed["merge_commit_sha"]), ("closed", False, None, None, None))
    t.assertRegex(closed["closed_at"], r"\A20[0-9-]{8}T[0-9:]{8}Z\Z")
    with t.assertRaises(ForgeError) as caught:
        forge.pull("acme", "app", key(999))
    t.assertEqual(caught.exception.status, 404)
    # Its files and commits.
    t.assertEqual(named(forge.pull_files("acme", "app", key(n["big"]), head=s["big"])),
                  {"gone.txt": "removed", "pic.bin": "modified", "run.sh": "modified", "src/a b.py": "modified", "src/old.py": "removed", "src/renamed.py": "added"})
    t.assertEqual(named(forge.pull_files("acme", "app", key(n["merged"]))), {"m.txt": "added"})
    with t.assertRaises(ForgeError):
        forge.pull_files("acme", "app", key(n["big"]), head=s["clean"])
    t.assertEqual([c["sha"] for c in forge.pull_commits("acme", "app", key(n["two"]))], [s["two-1"], s["two-2"]])
    # Lists.
    t.assertEqual([p["number"] for p in forge.pulls_for_branch("acme", "app", "agent/issue-1")], [n["clean"]])
    t.assertEqual([p["number"] for p in forge.pulls_for_branch("acme", "app", "agent/issue-3")], [n["merged"]])
    t.assertEqual(forge.pulls_for_branch("acme", "app", "agent/issue-3", state="open"), [])
    t.assertEqual(forge.pulls_for_branch("acme", "app", "agent/issue-8"), [])
    t.assertEqual({p["number"] for p in forge.open_pulls("acme", "app")}, set(n.values()) - {n["merged"], n["closed"]})
    t.assertEqual({p["number"] for p in forge.closed_pulls("acme", "app")}, {n["merged"], n["closed"]})
    t.assertTrue(all("mergeable" not in p for p in forge.open_pulls("acme", "app")))
    # `mergeable`: null until it is worked out, then yes, no, and never a no for a draft.
    wait(SETTLE_SECONDS + 1)
    said = {name: forge.pull("acme", "app", key(n[name])) for name in ("clean", "conflict", "draft")}
    t.assertEqual({name: (p["mergeable"], p["mergeable_state"]) for name, p in said.items()},
                  {"clean": (True, "clean"), "conflict": (False, "dirty"), "draft": (None, "draft")})
    # Main moves into a conflict: at once the forge still says yes, and here nothing is worked out yet.
    act("main takes new.txt")
    t.assertEqual(forge.pull("acme", "app", key(n["clean"]))["mergeable"], None)
    wait(SETTLE_SECONDS + 1)
    t.assertIs(forge.pull("acme", "app", key(n["clean"]))["mergeable"], False)
    # The branch moves out of it.
    act("agent/issue-1 lets go of new.txt")
    t.assertIsNone(forge.pull("acme", "app", key(n["clean"]))["mergeable"])
    wait(SETTLE_SECONDS + 1)
    t.assertIs(forge.pull("acme", "app", key(n["clean"]))["mergeable"], True)


class Recorded:
    """The forge as the recording has it: each ask's answers in their order,
    the last one again after that. An ask it never made fails the test."""

    def __init__(self, asks: dict):
        self.asks, self.turn, self.old_yes = asks, {}, 0

    def __call__(self, path, params):
        name = asked(path, params)
        if name not in self.asks:
            raise AssertionError(f"the recording has no {name}: run tests/forge_proof.py again")
        n = self.turn.get(name, 0)
        self.turn[name] = n + 1
        status, total, answer = self.asks[name][min(n, len(self.asks[name]) - 1)]
        return status, {} if total is None else {"X-Total-Count": total}, json.dumps(answer).encode()


class Meaning(unittest.TestCase):
    maxDiff = None

    def test_every_read_means_what_github_means(self):
        with open(FIXTURE, encoding="utf-8") as handle:
            kept = json.load(handle)
        now = [0.0]
        forge = Forge(Recorded(kept["asks"]), "acme", clock=lambda: now[0])
        meaning(self, forge, kept["shas"], kept["numbers"], lambda seconds: now.__setitem__(0, now[0] + seconds), lambda what: None)


def side(full: str, ref: str, sha: str) -> dict:
    return {"label": ref, "ref": ref, "sha": sha, "repo": {"full_name": full}}


def pull(number: int, head: str = "acme-work/app", ref: str = "agent/issue-12", **more) -> dict:
    return {"number": number, "title": "t", "body": "", "state": "open", "draft": False, "merged": False, "mergeable": True, "merged_at": None, "merge_commit_sha": None,
            "merge_base": "c" * 40, "created_at": "2026-12-22T07:00:00Z", "updated_at": "2026-12-22T07:00:00Z", "closed_at": None, "user": {"login": "ghost-builder"}, "labels": [],
            "head": side(head, ref, "a" * 40), "base": side("acme/app", "main", "b" * 40), **more}


class Asked:
    """A forge made up by a test: `answers[path]` is (status, answer[, total]) or a call of the params."""

    def __init__(self, answers: dict):
        self.answers, self.seen = answers, []

    def __call__(self, path, params):
        self.seen.append((path, params))
        found = self.answers.get(path, (404, {}))
        found = found(params) if callable(found) else found
        if isinstance(found, Exception):
            raise found
        status, answer, *total = found
        return status, {"x-total-count": str(total[0])} if total else {}, answer if isinstance(answer, bytes) else json.dumps(answer).encode()


class NeverAGuess(unittest.TestCase):
    """What can't be read whole is an error every caller of the GitHub client already holds on."""

    def refused(self, answers: dict, read, status: int = 0) -> ForgeError:
        with self.assertRaises(ForgeError) as caught:
            read(Forge(Asked(answers), "acme"))
        self.assertIsInstance(caught.exception, GitHubError)
        self.assertEqual(caught.exception.status, status)
        return caught.exception

    def test_a_forge_that_is_away_or_refuses(self):
        path = "repos/acme/app/pulls/12"
        for found, status in ((OSError("down"), 0), ((502, {}), 502), ((401, {}), 401), ((200, b"{\"number\": 12"), 0), ((200, []), 0)):
            error = self.refused({path: found}, lambda f: f.pull("acme", "app", key(12)), status)
            self.assertIn("the lab forge", str(error))
            self.assertNotIn("down", str(error))

    def test_a_repository_it_may_not_see_is_not_a_branch_nobody_pushed(self):
        for read in (lambda f: f.branch_sha("acme", "app", "main"), lambda f: f.branch_sha("acme", "app", "agent/issue-1"), lambda f: f.file_text("acme", "app", "x", "a" * 40),
                     lambda f: f.commits_touching("acme", "app", "x"), lambda f: f.pull("acme", "app", key(12)), lambda f: f.repo("acme", "app")):
            self.refused({}, read)
        forge = Forge(Asked({"repos/acme/app": (200, {"full_name": "acme/app", "default_branch": "main"})}), "acme")
        self.assertIsNone(forge.branch_sha("acme", "app", "main"))
        self.assertEqual(forge.commits_touching("acme", "app", "x"), [])
        with self.assertRaises(ForgeError):
            forge.branch_sha("acme", "app", "agent/issue-1")        # the fork's, which it is not shown
        forge._ask.answers.clear()                                  # and once it was shown, and is no more
        with self.assertRaises(ForgeError):
            forge.branch_sha("acme", "app", "main")

    def test_a_list_that_is_not_whole(self):
        path = "repos/acme/app/pulls"
        whole = [pull(n) for n in range(1, 61)]
        page = lambda rows, total: lambda p: (200, rows[(p["page"] - 1) * p["limit"]:p["page"] * p["limit"]], total)  # noqa: E731
        self.assertEqual(len(Forge(Asked({path: page(whole, 60)}), "acme").open_pulls("acme", "app")), 60)
        self.refused({path: page(whole, 61)}, lambda f: f.open_pulls("acme", "app"))
        self.refused({path: page(whole, 59)}, lambda f: f.open_pulls("acme", "app"))
        self.refused({path: lambda p: (200, whole[:20] if p["page"] == 1 else whole[20:60], 60)}, lambda f: f.closed_pulls("acme", "app"))      # a page cut short, then a whole one
        calls = []

        def swapped(p):         # between the pages 10 closed and 61 opened, so 51 is never listed
            calls.append(p)
            now = whole if len(calls) == 1 else whole[:9] + whole[10:] + [pull(61)]
            return page(now, 60)(p)
        self.refused({path: swapped}, lambda f: f.open_pulls("acme", "app"))
        self.refused({path: (200, whole[:3])}, lambda f: f.open_pulls("acme", "app"))           # no count: it could be a first page
        self.refused({path: page(whole[:30] + whole[:30], 60)}, lambda f: f.pulls_for_branch("acme", "app", "agent/issue-12"))

    def test_a_tree_or_a_comparison_that_is_not_whole(self):
        sha, other = "a" * 40, "b" * 40
        row = {"path": "x", "type": "blob", "mode": "100644", "sha": "d" * 40}
        self.refused({f"repos/acme/app/git/trees/{sha}": lambda p: (200, {"sha": sha, "tree": [row] if p["page"] == 1 else [], "total_count": 2})},
                     lambda f: f.tree_paths("acme", "app", sha))
        self.refused({f"repos/acme/app/git/trees/{sha}": lambda p: (200, {"sha": sha, "tree": [row], "total_count": 2})},       # one page twice
                     lambda f: f.tree_paths("acme", "app", sha))
        self.refused({f"repos/acme/app/compare/{other}...{sha}": (200, {"total_commits": 300, "commits": []})},
                     lambda f: f.compare_status("acme", "app", other, sha))
        # Two different commits with nothing between them: neither answer can be believed.
        same = (200, {"total_commits": 0, "commits": []})
        self.refused({f"repos/acme/app/compare/{other}...{sha}": same, f"repos/acme/app/compare/{sha}...{other}": same},
                     lambda f: f.compare_status("acme", "app", other, sha))

    def test_a_bare_number_is_the_forge_s_only_from_where_its_own_begin(self):
        moved = pull(100001)
        forge = forgeread.Forge(Asked({"repos/acme/app/pulls/100001": (200, moved)}), "acme")
        self.assertEqual(forge.pull("acme", "app", 100001)["key"], "forge:app!100001")
        self.assertEqual(forge.pull("acme", "app", key(100001))["user"], {"login": "ghost-builder@forge"})
        for old in (12, 100000, True, "100001"):
            with self.assertRaises(ForgeError):
                forge.pull("acme", "app", old)

    def test_a_branch_that_moves_while_it_is_compared(self):
        base, head = "a" * 40, "b" * 40
        tips = iter((head, "c" * 40))
        self.refused({f"repos/acme/app/compare/{base}...{head}": (200, {"total_commits": 1, "commits": [{"sha": head, "commit": {}, "parents": [{"sha": base}]}]}),
                      f"repos/acme/app/compare/{head}...{base}": (200, {"total_commits": 0, "commits": []}),
                      "repos/acme/app/branches/main": lambda p: (200, {"name": "main", "commit": {"id": next(tips)}})}, lambda f: f.compare_status("acme", "app", base, "main"))

    def test_which_pull_requests_conflict_counts_after_its_moment_and_is_never_said_of_a_draft(self):
        at, now = "repos/acme/app/pulls", [100.0]
        rows = [pull(12, mergeable=False), pull(13), pull(14, draft=True, mergeable=False)]
        forge = Forge(Asked({at: (200, rows, 3), **{f"{at}/{row['number']}": (200, row) for row in rows}}), "acme")
        forge._clock = lambda: now[0]
        first = forge.pull_conflicts("acme", "app")
        self.assertEqual(sorted(first.values()), ["DRAFT", "UNKNOWN", "UNKNOWN"])
        now[0] += forgeread.SETTLE_SECONDS
        found = forge.pull_conflicts("acme", "app")
        self.assertEqual([found[forge._at("app", number)] for number in (12, 13, 14)], ["CONFLICTING", "MERGEABLE", "DRAFT"])
        self.refused({at: (200, rows, 3)}, lambda f: f.pull_conflicts("acme", "app"))         # one of them away: none is guessed

    def test_how_far_behind_and_the_texts_of_files_one_by_one(self):
        class There(Forge):
            def compare(self, _owner, _repo, base, head, files=True, whole=True):
                assert not files and not whole
                return {"behind_by": {"main": 3, "old": 0}[base]}

            def file_text(self, _owner, _repo, path, ref):
                if path == "away":
                    raise ForgeError(0, path, "down")
                return ("x" if path == "a" else "" if path == "empty" else None), ref
        forge = There(Asked({}), "acme")
        self.assertEqual(forge.behind_many("acme", "app", [("main", "a"), ("old", "a"), ("main", "a")]), {("main", "a"): 3, ("old", "a"): 0})
        self.assertEqual(forge.files_many("acme", "app", "r", ["a", "empty", "gone"]), {"a": "x", "empty": ""})
        with self.assertRaises(ForgeError):
            forge.files_many("acme", "app", "r", ["a", "away"])

    def test_a_comparison_that_leaves_a_commit_out(self):
        """The count agrees with the list, and a commit in between, or the head itself, is not in it."""
        base, middle, head, other = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
        made = lambda sha, parent: {"sha": sha, "commit": {}, "parents": [{"sha": parent}]}  # noqa: E731
        said = lambda *rows: (200, {"total_commits": len(rows), "commits": list(rows)})  # noqa: E731
        at = "repos/acme/app/compare/"
        # One side's own commit is what the other builds on.
        self.refused({f"{at}{other}...{head}": said(made(head, middle), made(middle, base)), f"{at}{head}...{other}": said(made(other, middle))}, lambda f: f.compare("acme", "app", other, head))
        for ahead in (said(made(head, middle)), said(made(middle, base))):
            self.refused({f"{at}{base}...{head}": ahead, f"{at}{head}...{base}": said(), f"{at}{base}...{middle}": said(made(middle, base))},
                         lambda f: f.compare("acme", "app", base, head))
        self.refused({f"{at}{other}...{head}": said(made(head, middle)), f"{at}{head}...{other}": said(made(other, base)), f"{at}{other}...{middle}": said(made(middle, base))},
                     lambda f: f.compare("acme", "app", other, head))

    def test_a_pull_requests_files_and_commits_are_those_of_one_head(self):
        """Worked out from the two commits it names; a head the caller did not read is an error."""
        base, head = "b" * 40, "a" * 40
        row = lambda path, sha: {"path": path, "type": "blob", "mode": "100644", "sha": sha * 40}  # noqa: E731
        tree = lambda sha, *rows: (200, {"sha": sha, "tree": list(rows), "total_count": len(rows)})  # noqa: E731
        answers = {"repos/acme/app/pulls/12": lambda p: (200, pull(12)),
                   f"repos/acme/app/compare/{base}...{head}": (200, {"total_commits": 1, "commits": [{"sha": head, "commit": {}, "parents": [{"sha": base}]}]}),
                   f"repos/acme/app/compare/{head}...{base}": (200, {"total_commits": 0, "commits": []}),
                   f"repos/acme/app/git/trees/{base}": tree(base, row("secret/plan.txt", "1"), row("same", "2")), f"repos/acme/app/git/trees/{head}": tree(head, row("open/plan.txt", "1"), row("same", "2"))}
        forge = Forge(Asked(answers), "acme")
        for asked_of in (None, head):
            self.assertEqual(named(forge.pull_files("acme", "app", key(12), head=asked_of)), {"secret/plan.txt": "removed", "open/plan.txt": "added"}, "a move shows where it came from")
            self.assertEqual([c["sha"] for c in forge.pull_commits("acme", "app", key(12), head=asked_of)], [head])
        for read in ("pull_files", "pull_commits"):
            self.refused(answers, lambda f: getattr(f, read)("acme", "app", key(12), head="e" * 40))
            for moved in ("head", "base"):          # while they are read
                turn = iter((pull(12), dict(pull(12), **{moved: dict(pull(12)[moved], sha="e" * 40)})))
                self.refused({**answers, "repos/acme/app/pulls/12": lambda p: (200, next(turn))}, lambda f: getattr(f, read)("acme", "app", key(12)))
            # A commit in between left out, and the count with it.
            self.refused({**answers, f"repos/acme/app/compare/{base}...{head}": (200, {"total_commits": 1, "commits": [{"sha": head, "commit": {}, "parents": [{"sha": "d" * 40}]}]})},
                         lambda f: getattr(f, read)("acme", "app", key(12)))

    def test_no_commits_of_its_own_is_not_taken_for_behind(self):
        """Two sides that parted, and one of the two answers came empty."""
        base, head = "a" * 40, "b" * 40
        said = lambda *rows: (200, {"total_commits": len(rows), "commits": list(rows)})  # noqa: E731
        parted = {"sha": base, "commit": {}, "parents": [{"sha": "c" * 40}]}
        at = "repos/acme/app/compare/"
        self.refused({f"{at}{base}...{head}": said(), f"{at}{head}...{base}": said(parted)}, lambda f: f.compare_status("acme", "app", base, head))
        self.refused({f"{at}{head}...{base}": said(), f"{at}{base}...{head}": said()}, lambda f: f.compare_status("acme", "app", base, head))
        self.refused({f"{at}{head}...{base}": said(parted), f"{at}{base}...{head}": said()}, lambda f: f.compare_status("acme", "app", head, base))

    def test_what_does_not_say_all_of_itself(self):
        sha = "a" * 40
        for parents in (None, [{}], [{"sha": "b" * 7}]):
            self.refused({f"repos/acme/app/git/commits/{sha}": (200, {"sha": sha, "commit": {}, "parents": parents})}, lambda f: f.commit("acme", "app", sha))
        closed = pull(12, state="closed", merge_base="")
        self.refused({"repos/acme/app/pulls/12": (200, closed)}, lambda f: f.pull("acme", "app", key(12)))
        self.refused({"repos/acme/app": (200, {"full_name": "acme/other", "default_branch": "main"})}, lambda f: f.branch_sha("acme", "app", "none"))
        whole = {"sha": sha, "tree": [], "total_count": 0, "truncated": True}
        self.refused({f"repos/acme/app/git/trees/{sha}": (200, whole)}, lambda f: f.tree_paths("acme", "app", sha))
        dated = lambda one, date: {"sha": one * 40, "commit": {"committer": {"date": date}}, "parents": []}  # noqa: E731
        older_first = {"repos/acme/app/commits": (200, [dated("a", "2026-01-01T00:00:00Z"), dated("b", "2026-12-01T00:00:00Z")], 2)}
        forge = Forge(Asked(older_first), "acme")
        self.assertTrue(forge.path_changed_since("acme", "app", "x", "2026-11-01T00:00:00Z"), "a newest commit with an old date hides none under it")
        self.assertEqual([c["sha"] for c in forge.commits_since("acme", "app", "2026-11-01T00:00:00Z", 1)], ["b" * 40])
        undated = {"repos/acme/app/commits": (200, [{"sha": sha, "commit": {}, "parents": []}], 1)}
        self.refused(undated, lambda f: f.path_changed_since("acme", "app", "x", PAST))
        self.refused(undated, lambda f: f.commits_since("acme", "app", PAST))
        for name in ("draft", "merged", "labels", "state"):
            found = pull(12)
            del found[name]
            self.refused({"repos/acme/app/pulls/12": (200, found)}, lambda f: f.pull("acme", "app", key(12)))
        self.refused({"repos/acme/app": (200, {"full_name": "acme/other", "default_branch": "main"})}, lambda f: f.repo("acme", "app"))
        self.refused({"repos/acme/app/branches/main": (200, {"name": "other", "commit": {"id": "a" * 40}})}, lambda f: f.branch_sha("acme", "app", "main"))
        sha, row = "a" * 40, {"path": "x", "type": "blob", "mode": "100644", "sha": "d" * 40}
        for name in row:
            self.refused({f"repos/acme/app/git/trees/{sha}": (200, {"sha": sha, "tree": [{k: v for k, v in row.items() if k != name}], "total_count": 1})}, lambda f: f.tree_paths("acme", "app", sha))
        two = lambda p: (200, {"sha": sha, "tree": [dict(row, path=str(p["page"]))], "total_count": 4 - p["page"]})  # noqa: E731
        self.refused({f"repos/acme/app/git/trees/{sha}": two}, lambda f: f.tree_paths("acme", "app", sha))

    def test_another_commit_or_pull_request_than_the_one_asked_for(self):
        sha = "a" * 40
        self.refused({f"repos/acme/app/git/commits/{sha}": (200, {"sha": "b" * 40, "commit": {}, "parents": []})}, lambda f: f.commit("acme", "app", sha))
        self.refused({"repos/acme/app/pulls/12": (200, pull(13))}, lambda f: f.pull("acme", "app", key(12)))

    def test_a_file_cut_short(self):
        sha = "a" * 40
        self.refused({"repos/acme/app/contents/x": (200, {"path": "x", "url": AT, "type": "file", "size": 5, "encoding": "base64", "content": "eAo=", "sha": X})},
                     lambda f: f.file_text("acme", "app", "x", sha))

    def test_another_file_than_the_one_asked_for(self):
        for wrong in ({"path": "y"}, {"url": AT.replace("a" * 40, "b" * 40)}, {"url": None}, {"sha": "d" * 40}, {"content": "eQo="}):
            found = {"path": "x", "url": AT, "type": "file", "size": 2, "encoding": "base64", "content": "eAo=", "sha": X}
            self.assertEqual(Forge(Asked({"repos/acme/app/contents/x": (200, found)}), "acme").file_text("acme", "app", "x", "a" * 40), ("x\n", X))
            self.refused({"repos/acme/app/contents/x": (200, found | wrong)}, lambda f: f.file_text("acme", "app", "x", "a" * 40))

    def test_a_large_file_comes_from_its_blob(self):
        answers = {"repos/acme/app/contents/x": (200, {"path": "x", "url": AT, "type": "file", "size": 2, "encoding": None, "content": None, "sha": X}),
                   f"repos/acme/app/git/blobs/{X}": (200, {"encoding": "base64", "content": "eAo=", "size": 2})}
        self.assertEqual(Forge(Asked(answers), "acme").file_bytes("acme", "app", "x", "a" * 40, 10), b"x\n")

    def test_only_this_companys_repositories(self):
        for owner, repo in (("other", "app"), ("acme-work", "app"), ("acme", "../x"), ("acme", ".."), ("acme", "a/b")):
            seen = Asked({})
            with self.assertRaises(ForgeError):
                Forge(seen, "acme").repo(owner, repo)
            self.assertEqual(seen.seen, [])

    def test_a_pull_request_into_another_repository(self):
        self.refused({"repos/acme/app/pulls/12": (200, pull(12, base=side("acme-work/app", "main", "b" * 40)))}, lambda f: f.pull("acme", "app", key(12)))


class WhoseBranch(unittest.TestCase):
    def test_only_the_fork_of_the_same_name_is_the_engines(self):
        for full, ours in (("acme-work/app", True), ("acme/app", True), ("acme-work/other", False), ("outsider/app", False), ("acme-workx/app", False), ("xacme-work/app", False)):
            rows = Forge(Asked({"repos/acme/app/pulls": (200, [pull(12, head=full)], 1)}), "acme").pulls_for_branch("acme", "app", "agent/issue-12")
            self.assertEqual(bool(rows), ours, full)
            if rows:
                self.assertEqual(rows[0]["head"]["repo"]["full_name"], "acme/app")

    def test_a_fork_that_is_gone_is_nobodys(self):
        head = dict(side("", "agent/issue-12", "a" * 40), repo=None)
        found = Forge(Asked({"repos/acme/app/pulls/12": (200, pull(12, head=head) | {"head": head})}), "acme").pull("acme", "app", key(12))
        self.assertIsNone(found["head"]["repo"])


class Mergeable(unittest.TestCase):
    def setUp(self):
        self.now, self.answer = 100.0, pull(12)
        self.forge = Forge(Asked({"repos/acme/app/pulls/12": lambda p: (200, copy.deepcopy(self.answer)), "repos/acme/app/pulls": lambda p: (200, [copy.deepcopy(self.answer)], 1)}),
                           "acme", clock=lambda: self.now)

    def read(self):
        return self.forge.pull("acme", "app", key(12))["mergeable"]

    def test_counts_only_for_a_head_and_base_seen_before(self):
        self.assertIsNone(self.read())
        self.now += SETTLE_SECONDS - 0.1
        self.assertIsNone(self.read())
        self.now += 0.2
        self.assertIs(self.read(), True)
        for moved in ("head", "base"):
            self.answer[moved]["sha"] = "e" * 40
            self.assertIsNone(self.read(), moved)
            self.now += SETTLE_SECONDS
            self.assertIs(self.read(), True)

    def test_a_list_read_before_counts_as_seen(self):
        self.forge.open_pulls("acme", "app")
        self.now += SETTLE_SECONDS
        self.assertIs(self.read(), True)

    def test_a_branchs_list_is_never_older_than_a_minute(self):
        def branch(owner="acme"):
            return self.forge.pulls_for_branch(owner, "app", "agent/issue-12")[0]["head"]["sha"]
        self.assertEqual(branch(), "a" * 40)
        self.answer["head"]["sha"] = "e" * 40
        self.now += LIST_SECONDS - 1
        self.assertEqual(branch(), "a" * 40)
        with self.assertRaises(ForgeError):
            branch("other")
        self.now += 1
        self.assertEqual(branch(), "e" * 40)
        self.answer["head"]["sha"] = "d" * 40
        self.read()
        self.assertEqual(branch(), "d" * 40, "one pull request read afresh says the list is old")
        self.answer["head"]["sha"] = "f" * 40
        self.forge.forget_pulls()
        self.assertEqual(branch(), "f" * 40)

    def test_settles_within_the_planners_re_reads(self):
        from agentlib import planner
        self.assertLessEqual(SETTLE_SECONDS, sum(planner.MERGEABLE_REREADS))


class Keys(unittest.TestCase):
    """Forge pull request 12 against GitHub's issue 12 and pull request 12."""

    def test_no_two_twelves_are_one(self):
        forge, github, issue = key(12), key(12, place="github"), pullkeys.IssueKey("app", 12)
        self.assertEqual(len({forge, github, issue, 12, ("app", 12), "app#12"}), 6)
        self.assertEqual((str(forge), str(github), str(issue)), ("forge:app!12", "github:app!12", "app#12"))
        for one in (forge, github):
            self.assertEqual(pullkeys.parse(str(one)), one)

    def test_an_old_record_is_githubs_and_a_bare_number_nobodys(self):
        self.assertEqual(pullkeys.parse("app#12"), key(12, place="github"))
        self.assertNotEqual(pullkeys.parse("app#12"), key(12))
        for text in ("12", "#12", "!12", 12, None, "app!12", "forge:app#12", "lab:app!12", "forge:app!0", "forge:app!12 ", "acme/app#12", "forge:app!12\n"):
            with self.assertRaises(ValueError, msg=repr(text)):
                pullkeys.parse(text)
        for place, repo, number in (("", "app", 12), ("forge", "", 12), ("forge", "app", 0), ("forge", "app", True), ("forge", "app", "12"), ("forge", "app", None)):
            with self.assertRaises(ValueError):
                pullkeys.PullKey(place, repo, number)

    def test_what_a_client_answered_says_where_it_lives(self):
        self.assertEqual(pullkeys.of("app", {"number": 12}), key(12, place="github"))
        found = Forge(Asked({"repos/acme/app/pulls/12": (200, pull(12))}), "acme").pull("acme", "app", key(12))
        self.assertEqual(pullkeys.of("app", found), key(12))
        for half in ({"number": 12, "key": "forge:app!12"}, {"number": 12, "place": "forge"}, dict(found, key="forge:app!13"), dict(found, number=13), dict(found, place="github")):
            with self.assertRaises(ValueError):
                pullkeys.of("app", half)

    def test_the_forge_is_asked_only_by_its_own_key(self):
        asks = Asked({"repos/acme/app/pulls/12": (200, pull(12))})
        forge = Forge(asks, "acme")
        for wrong in (0, "12", key(12, place="github"), key(12, repo="other"), pullkeys.IssueKey("app", 12), pullkeys.parse("app#12")):
            for read in (forge.pull, forge.pull_files, forge.pull_commits):
                with self.assertRaises(ForgeError):
                    read("acme", "app", wrong)
        self.assertEqual(asks.seen, [])
        self.assertEqual(forge.pull("acme", "app", key(12))["key"], "forge:app!12")


if __name__ == "__main__":
    unittest.main()
