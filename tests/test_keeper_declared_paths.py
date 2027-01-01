"""The project keeper's declared paths, checked against each project's file
list (ticket 3099, the rest of control#3477): the prepare job lists the files
of every project it covers (`_projectfiles.json`), and the file job names in
the digest each declared path that list does not hold, or could not check.
It decides nothing: a proposal goes on as before, and no repository is read
in the file job. The pathless half is tests/test_keeper_pathless.py."""

import copy
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import projecthealth  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402


class TreeGitHub:
    """GitHub's "Get a tree" as the client's `get` reaches it, and nothing
    else: GET /repos/{owner}/{repo}/git/trees/{tree_sha}
    (https://docs.github.com/rest/git/trees#get-a-tree; our client asks for
    X-GitHub-Api-Version 2022-11-28, scripts/agentlib/github.py:928), read
    on 2026-12-23 and again on 2026-12-24 from GitHub's own OpenAPI
    description as @octokit/openapi 24.0.0 ships it
    (generated/api.github.com.json). That operation's description,
    parameters, responses, schema and examples are kept word for word in
    tests/fixtures/github-get-a-tree.json, and `MatchesTheDescription` below
    holds this stand-in to it. What it says, and this stand-in does:

      * `tree_sha` is "the SHA1 value or ref (branch or tag) name of the
        tree", and may hold slashes (`x-multi-segment`): a branch, a tag, a
        commit or a tree sha resolve; anything else is 404, as is a
        repository it does not hold. The responses listed are 200, 404, 409
        (Conflict: here, a repository with no commit yet) and 422. The
        description names no input that gives 422, so none does here; the
        code under test treats every refusal alike (its status is said).
      * `recursive`: "Setting this parameter to any value returns the
        objects or subtrees referenced by the tree ... `0`, `1`, `"true"`,
        and `"false"`. Omit this parameter to prevent recursively returning
        objects or subtrees." So "0" and "false" recurse too; only leaving
        it out gives the tree's own entries alone.
      * The answer is {sha, url, tree, truncated}, all but `url` required;
        each entry has path, mode, type and sha, a blob its size too.
      * "The limit for the tree array is 100,000 entries with a maximum size
        of 7 MB when using the recursive parameter", and past it
        `truncated` is true and the array is cut.

    Every other address is 404: no route is served that the code does not
    ask for. `asked` keeps each call."""

    MOST_ENTRIES = 100_000
    MOST_BYTES = 7 * 1024 * 1024

    def __init__(self, repos: dict, org: str = "o"):
        # {name: {"files": [...], "submodules": [...], "branches": [...], "tags": [...]}, or None for one with no commit}
        self.repos, self.org, self.asked = repos, org, []

    @staticmethod
    def _sha(*parts) -> str:
        import hashlib
        return hashlib.sha1("/".join(parts).encode()).hexdigest()

    def get(self, path, **params):
        self.asked.append((path, dict(params)))
        found = re.fullmatch(rf"repos/{re.escape(self.org)}/([^/]+)/git/trees/(.+)", path)
        if found is None:
            raise GitHubError(404, "GET", path, "Not Found")
        name, ref = found.group(1), urllib.parse.unquote(found.group(2))
        if name not in self.repos:
            raise GitHubError(404, "GET", path, "Not Found")
        held = self.repos[name]
        if held is None:
            raise GitHubError(409, "GET", path, "Conflict")
        commit, tree = self._sha(name, "commit"), self._sha(name, "tree")
        if ref not in (*held.get("branches", ("main",)), *held.get("tags", ()), commit, tree):
            raise GitHubError(404, "GET", path, "Not Found")
        entries = self._entries(name, held, "recursive" in params)
        kept, size, cut = [], 0, False
        for entry in entries:
            size += len(json.dumps(entry))
            if len(kept) >= self.MOST_ENTRIES or size > self.MOST_BYTES:
                cut = True
                break
            kept.append(entry)
        return {"sha": tree, "url": f"https://api.github.com/repos/{self.org}/{name}/git/trees/{tree}", "tree": kept, "truncated": cut}

    def _entries(self, name: str, held: dict, recursive: bool) -> list:
        blobs = list(held.get("files", ()))
        links = list(held.get("submodules", ()))
        folders = {"/".join(p.split("/")[:n]) for p in blobs + links for n in range(1, p.count("/") + 1)}
        links = set(links)
        out = []
        for path in sorted(set(blobs) | links | folders):
            if not recursive and "/" in path:
                continue
            sha = self._sha(name, path)
            if path in folders:
                out.append({"path": path, "mode": "040000", "type": "tree", "sha": sha, "url": f"https://api.github.com/repos/{self.org}/{name}/git/trees/{sha}"})
            elif path in links:
                out.append({"path": path, "mode": "160000", "type": "commit", "sha": sha})
            else:
                out.append({"path": path, "mode": "100644", "type": "blob", "sha": sha, "size": 30,
                            "url": f"https://api.github.com/repos/{self.org}/{name}/git/blobs/{sha}"})
        return out


TOOL = {"files": ["README.md", "main.go", "cmd/run.go", "cmd/run_test.go", "docs/flags.md"], "submodules": ["vendor/lib"],
        "branches": ["master", "release/1.x"], "tags": ["v0.2.6"]}


class StandIn(unittest.TestCase):
    """The stand-in refuses what GitHub's documentation says GitHub refuses."""

    def test_it_refuses_what_github_refuses(self):
        gh = TreeGitHub({"tool": TOOL, "blank": None})
        for path, status in (("repos/o/tool/git/trees/nope", 404), ("repos/o/gone/git/trees/master", 404),
                             ("repos/o/blank/git/trees/main", 409), ("repos/o/tool/contents", 404), ("repos/x/tool/git/trees/master", 404)):
            with self.subTest(path):
                with self.assertRaises(GitHubError) as caught:
                    gh.get(path, recursive="1")
                self.assertEqual(caught.exception.status, status)

    def test_without_recursive_only_the_top_level_and_every_ref_resolves(self):
        gh = TreeGitHub({"tool": TOOL})
        top = gh.get("repos/o/tool/git/trees/master")
        self.assertEqual([e["path"] for e in top["tree"]], ["README.md", "cmd", "docs", "main.go", "vendor"])
        whole = ["README.md", "cmd", "cmd/run.go", "cmd/run_test.go", "docs", "docs/flags.md", "main.go", "vendor", "vendor/lib"]
        for ref in ("master", "release/1.x", "v0.2.6", TreeGitHub._sha("tool", "commit"), TreeGitHub._sha("tool", "tree")):
            with self.subTest(ref):
                answer = gh.get(f"repos/o/tool/git/trees/{ref}", recursive="1")
                self.assertEqual([e["path"] for e in answer["tree"]], whole)
                self.assertFalse(answer["truncated"])


DESCRIPTION = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "github-get-a-tree.json")


class MatchesTheDescription(unittest.TestCase):
    """The stand-in against GitHub's own description of the call, kept word
    for word in tests/fixtures/github-get-a-tree.json (its `source` and
    `read` say where from and when)."""

    @classmethod
    def setUpClass(cls):
        with open(DESCRIPTION, encoding="utf-8") as handle:
            cls.held = json.load(handle)
        cls.params = {p["name"]: p for p in cls.held["parameters"]}

    def test_any_value_of_recursive_recurses_and_only_leaving_it_out_does_not(self):
        said = self.params["recursive"]["description"]
        self.assertIn("Setting this parameter to any value returns the objects or subtrees", said)
        self.assertIn("Omit this parameter to prevent recursively returning objects or subtrees.", said)
        gh = TreeGitHub({"tool": TOOL})
        whole = [e["path"] for e in gh.get("repos/o/tool/git/trees/master", recursive="1")["tree"]]
        self.assertIn("cmd/run.go", whole)
        for value in ("0", "1", "true", "false"):
            with self.subTest(recursive=value):
                self.assertIn(f"`{value}`" if value in ("0", "1") else f'`"{value}"`', said)
                self.assertEqual([e["path"] for e in gh.get("repos/o/tool/git/trees/master", recursive=value)["tree"]], whole)
        self.assertFalse(self.params["recursive"]["required"])
        top = [e["path"] for e in gh.get("repos/o/tool/git/trees/master")["tree"]]
        self.assertFalse([p for p in top if "/" in p], "left out: the tree's own entries alone")

    def test_tree_sha_may_be_a_ref_name_and_every_refusal_is_one_it_lists(self):
        self.assertIn("ref (branch or tag) name", self.params["tree_sha"]["description"])
        self.assertTrue(self.params["tree_sha"]["required"])
        gh = TreeGitHub({"tool": TOOL, "blank": None})
        for path in ("repos/o/tool/git/trees/nope", "repos/o/blank/git/trees/main", "repos/o/gone/git/trees/master"):
            with self.subTest(path), self.assertRaises(GitHubError) as caught:
                gh.get(path, recursive="1")
            self.assertIn(str(caught.exception.status), self.held["responses"])

    def test_the_answer_has_the_described_shape(self):
        schema = self.held["schema"]
        item = schema["properties"]["tree"]["items"]
        example = self.held["examples"]["default-response"]
        gh = TreeGitHub({"tool": {"files": ["file.rb", "exec_file", "subdir/file.txt"]}})
        answer = gh.get("repos/o/tool/git/trees/main")
        self.assertEqual(set(answer), set(example))
        self.assertLessEqual(set(schema["required"]), set(answer))
        self.assertIsInstance(answer["truncated"], bool)
        for entry in answer["tree"]:
            self.assertLessEqual(set(item["required"]), set(entry))
            self.assertLessEqual(set(entry), set(item["properties"]))
        # The described example's entries, by path and type, and which carry a size.
        shown = lambda tree: sorted((e["path"], e["type"], "size" in e) for e in tree)
        self.assertEqual(shown(answer["tree"]), shown(example["tree"]))

    def test_the_limit_it_states_is_the_one_the_stand_in_keeps(self):
        self.assertIn("100,000 entries with a maximum size of 7 MB when using the `recursive` parameter", self.held["description"])
        self.assertEqual((TreeGitHub.MOST_ENTRIES, TreeGitHub.MOST_BYTES), (100_000, 7 * 1024 * 1024))
        self.assertIn("If `truncated` is `true` in the response then the number of items in the `tree` array exceeded our maximum limit", self.held["description"])


class FileList(unittest.TestCase):
    def test_a_whole_tree_gives_its_files_and_submodules_sorted(self):
        gh = TreeGitHub({"tool": TOOL})
        record = projecthealth.files(gh, "o", "tool", "master")
        self.assertEqual(record, {"project": "tool", "branch": "master", "complete": True, "why": "",
                                  "paths": ["README.md", "cmd/run.go", "cmd/run_test.go", "docs/flags.md", "main.go", "vendor/lib"]})
        self.assertEqual(gh.asked, [("repos/o/tool/git/trees/master", {"recursive": "1"})], "one recursive read of the branch")

    def test_a_branch_with_a_slash_is_asked_for_as_it_is(self):
        gh = TreeGitHub({"tool": TOOL})
        self.assertTrue(projecthealth.files(gh, "o", "tool", "release/1.x")["complete"])
        self.assertEqual(gh.asked[0][0], "repos/o/tool/git/trees/release/1.x")

    def test_a_tree_github_cut_short_is_never_complete(self):
        many = [f"src/module_{n:06d}/a_rather_long_file_name_{n:06d}.go" for n in range(40_000)]
        gh = TreeGitHub({"big": {"files": many}})
        answer = gh.get("repos/o/big/git/trees/main", recursive="1")
        self.assertTrue(answer["truncated"], "the stand-in cuts at 7 MB, as GitHub does")
        record = projecthealth.files(gh, "o", "big", "main")
        self.assertFalse(record["complete"])
        self.assertEqual(record["why"], "was cut short by GitHub")
        self.assertTrue(record["paths"])
        self.assertLessEqual(len(record["paths"]), projecthealth.MAX_FILES)

    def test_a_list_over_the_cap_is_kept_in_part_and_said(self):
        many = [f"f{n}" for n in range(projecthealth.MAX_FILES + 1)]
        gh = TreeGitHub({"wide": {"files": many}})
        self.assertFalse(gh.get("repos/o/wide/git/trees/main", recursive="1")["truncated"])
        record = projecthealth.files(gh, "o", "wide", "main")
        self.assertFalse(record["complete"])
        self.assertEqual(len(record["paths"]), projecthealth.MAX_FILES)
        self.assertEqual(record["why"], f"holds {projecthealth.MAX_FILES + 1:,} files, of which the first {projecthealth.MAX_FILES:,} were kept")

    def test_what_cannot_be_read_says_why_and_lists_nothing(self):
        gh = TreeGitHub({"tool": TOOL, "blank": None})
        cases = {("tool", "nope"): "could not be read (GitHubError 404)", ("blank", "main"): "could not be read (GitHubError 409)",
                 ("gone", "main"): "could not be read (GitHubError 404)"}
        for (name, branch), why in cases.items():
            with self.subTest(name=name):
                self.assertEqual(projecthealth.files(gh, "o", name, branch),
                                 {"project": name, "branch": branch, "complete": False, "why": why, "paths": []})

    def test_no_connection_and_an_answer_out_of_shape(self):
        class Down:
            def get(self, path, **params):
                raise urllib.error.URLError("no route")

        class Odd:
            def __init__(self, answer):
                self.answer = answer

            def get(self, path, **params):
                return self.answer

        self.assertEqual(projecthealth.files(Down(), "o", "tool", "main")["why"], "could not be read (URLError)")
        for answer in ([], None, {"tree": "x", "truncated": False}):
            with self.subTest(answer=answer):
                record = projecthealth.files(Odd(answer), "o", "tool", "main")
                self.assertEqual((record["complete"], record["why"]), (False, "came back out of shape"))
        # An answer that does not say it is whole is taken as cut.
        self.assertEqual(projecthealth.files(Odd({"tree": [{"path": "a", "type": "blob"}]}), "o", "tool", "main")["why"], "was cut short by GitHub")


def listing(paths, complete=True, why=""):
    return {"project": "tool", "branch": "master", "complete": complete, "why": why, "paths": list(paths)}


PROPOSAL = {"title": "Report a missing config file by its name", "why": "A missing config file crashes the tool.",
            "acceptance": "Done when a test shows the file's name in the error.", "kind": "fix", "repo": "tool", "size": 30,
            "evidence": ["main.go:14"]}


class DeclaredPaths(unittest.TestCase):
    def test_paths_the_list_holds_say_nothing(self):
        listings = {"tool": listing(TOOL["files"] + TOOL["submodules"])}
        for paths in (["main.go"], ["cmd"], ["cmd/*.go"], ["**/run_test.go"], ["docs/**"], ["vendor/lib"], ["README.md", "cmd/run.go"]):
            with self.subTest(paths=paths):
                self.assertEqual(projecthealth.unverified([dict(PROPOSAL, paths=paths)], listings), [])

    def test_a_path_a_complete_list_lacks_is_named(self):
        listings = {"tool": listing(TOOL["files"])}
        notes = projecthealth.unverified([dict(PROPOSAL, paths=["main.go", "config.go", "internal/*.go"])], listings)
        self.assertEqual(notes, ['"Report a missing config file by its name": not on tool\'s default branch: `config.go`, `internal/*.go` '
                                 '(a file the change adds, or a wrong path)'])

    def test_a_list_cut_short_names_what_it_could_not_check(self):
        listings = {"tool": listing(["main.go"], complete=False, why="was cut short by GitHub")}
        notes = projecthealth.unverified([dict(PROPOSAL, paths=["main.go", "config.go"])], listings)
        self.assertEqual(notes, ['"Report a missing config file by its name": paths not checked, as tool\'s file list was cut short by GitHub: `config.go`'])

    def test_with_no_list_every_declared_path_is_unchecked(self):
        unread = {"tool": listing([], complete=False, why="could not be read (GitHubError 404)")}
        self.assertEqual(projecthealth.unverified([dict(PROPOSAL, paths=["main.go"])], unread),
                         ['"Report a missing config file by its name": paths not checked, as tool\'s file list could not be read (GitHubError 404): `main.go`'])
        self.assertEqual(projecthealth.unverified([dict(PROPOSAL, paths=["main.go"])], None),
                         ['"Report a missing config file by its name": paths not checked, as no file list reached the file job: `main.go`'])
        self.assertEqual(projecthealth.unverified([dict(PROPOSAL, repo="other", paths=["main.go"])], {"tool": listing(["main.go"])}),
                         ['"Report a missing config file by its name": paths not checked, as other is not among today\'s projects\' file lists: `main.go`'])

    def test_the_project_is_found_whatever_its_case(self):
        self.assertEqual(projecthealth.unverified([dict(PROPOSAL, repo="Tool", paths=["main.go"])], {"tool": listing(["main.go"])}), [])

    def test_only_paths_of_the_ticket_shape_are_read(self):
        # None, an empty list, a path the shape refuses, a repeat or more
        # than its limit: the ticket shape drops them, so the proposal is a
        # pathless one (held before this, tests/test_keeper_pathless.py).
        listings = {"tool": listing(["main.go"])}
        for paths in (None, [], ["../outside"], ["a b"], ["x.go", "x.go"], [f"f{n}.go" for n in range(21)], "main.go"):
            with self.subTest(paths=paths):
                entry = dict(PROPOSAL) if paths is None else dict(PROPOSAL, paths=paths)
                self.assertEqual(projecthealth.unverified([entry], listings), [])
        self.assertEqual(projecthealth.unverified(["text", 3, None, {"repo": "tool", "paths": ["x"]}], listings), [])

    def test_it_decides_nothing(self):
        raw = [dict(PROPOSAL, paths=["config.go"]), dict(PROPOSAL, title="Another", paths=["main.go"])]
        before = copy.deepcopy(raw)
        notes = projecthealth.unverified(raw, {"tool": listing(["main.go"])})
        self.assertEqual(raw, before, "every proposal goes on as it was")
        self.assertEqual(len(notes), 1)

    def test_the_title_is_one_line_and_capped(self):
        notes = projecthealth.unverified([dict(PROPOSAL, title="Line one\nline two " + "x" * 200, paths=["config.go"])], {"tool": listing(["main.go"])})
        self.assertTrue(notes[0].startswith('"Line one line two x'))
        self.assertNotIn("\n", notes[0])
        self.assertLessEqual(len(notes[0].split('": ', 1)[0]), 81)


class ListFileOnDisk(unittest.TestCase):
    def setUp(self):
        self.dest = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dest, True)

    def test_written_and_read_back_with_its_index_line(self):
        gh = TreeGitHub({"Tool": TOOL, "blank": None})
        records = [projecthealth.files(gh, "o", "Tool", "master"), projecthealth.files(gh, "o", "blank", "main")]
        projecthealth.write_files(records, self.dest)
        with open(os.path.join(self.dest, projecthealth.FILES), encoding="utf-8") as handle:
            held = json.load(handle)
        self.assertEqual(held, {"schema": 1, "max_files": projecthealth.MAX_FILES, "projects": records})
        with open(os.path.join(self.dest, "index.md"), encoding="utf-8") as handle:
            self.assertIn(f"## `{projecthealth.FILES}`", handle.read())
        read = projecthealth.read_files(self.dest)
        self.assertEqual(sorted(read), ["blank", "tool"])
        self.assertEqual(read["tool"]["paths"], records[0]["paths"])
        notes = projecthealth.unverified([dict(PROPOSAL, repo="Tool", paths=["main.go", "config.go"]),
                                          dict(PROPOSAL, title="Blank one", repo="blank", paths=["x.go"])], read)
        self.assertEqual(notes, ['"Report a missing config file by its name": not on Tool\'s default branch: `config.go` (a file the change adds, or a wrong path)',
                                 '"Blank one": paths not checked, as blank\'s file list could not be read (GitHubError 409): `x.go`'])

    def test_a_missing_or_broken_file_reads_as_no_list(self):
        self.assertIsNone(projecthealth.read_files(self.dest))
        path = os.path.join(self.dest, projecthealth.FILES)
        for text in ("{not json", "[]", '{"projects": {}}'):
            with self.subTest(text=text):
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(text)
                self.assertIsNone(projecthealth.read_files(self.dest))

    def test_a_record_out_of_shape_is_left_out(self):
        with open(os.path.join(self.dest, projecthealth.FILES), "w", encoding="utf-8") as handle:
            json.dump({"schema": 1, "projects": [listing(["a"]), {"project": "odd", "complete": "yes", "paths": []},
                                                 {"project": "bad", "complete": True, "paths": [3]}, "x"]}, handle)
        self.assertEqual(list(projecthealth.read_files(self.dest)), ["tool"])


if __name__ == "__main__":
    unittest.main()
