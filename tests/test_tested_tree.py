"""Main skips its tests only when the merge queue tested exactly its files, in a run of the same workflow that ended
well (scripts/tested_tree.py)."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import tested_tree  # noqa: E402

TREE, OTHER = "a" * 40, "b" * 40
QUEUE = {"login": "example-merge-queue[bot]"}


def run(**over):
    return {"id": 1, "path": ".github/workflows/broker.yml", "head_repository": {"full_name": "o/r"}, "actor": QUEUE, "triggering_actor": QUEUE,
            "event": "push", "status": "completed", "conclusion": "success", "head_branch": "merge-queue/main/pr-7", "head_commit": {"tree_id": TREE},
            "html_url": "https://github.com/o/r/actions/runs/1", **over}


class TestedTree(unittest.TestCase):
    def ask(self, runs, tree=TREE, attempt="1", error=None, business="merge_queue:\n  app: \"example-merge-queue[bot]\"\n", total=None, page=100, lines=None):
        asked = []

        def api(path):
            asked.append(path)
            if error:
                raise error
            if path.startswith("/commits?sha="):        # a queue commit's first-parent line, newest first
                return (lines or {}).get(path.split("sha=")[1].split("&")[0], [])
            at = (int(path.rsplit("page=", 1)[1]) - 1) * page
            return {"workflow_runs": runs[at:at + page], "total_count": len(runs) if total is None else total}
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            out, config = os.path.join(folder, "out"), os.path.join(folder, "business.yml")
            with open(config, "w", encoding="utf-8") as handle:
                handle.write(business)
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": out, "TREE": tree, "GITHUB_RUN_ATTEMPT": attempt, "GITHUB_REPOSITORY": "o/r"}):
                self.assertEqual(tested_tree.main("broker.yml", api, config), 0)
            with open(out, encoding="utf-8") as handle:
                return handle.read().strip(), asked

    def test_the_same_files_tested_well_in_the_queue(self):
        answer, asked = self.ask([run(id=2, head_commit={"tree_id": OTHER}), run()])
        self.assertEqual(answer, "same=yes")
        self.assertEqual(len(asked), 1)
        self.assertRegex(asked[0], r"^/actions/workflows/broker\.yml/runs\?event=push&status=success&created=%3E[0-9T:-]+Z&per_page=100&page=1$", "this very workflow's runs")

    def test_anything_less_tests_it_all(self):
        for what in ({"head_commit": {"tree_id": OTHER}}, {"head_commit": None}, {"conclusion": "failure"}, {"conclusion": None, "status": "in_progress"},
                     {"actor": {"login": "a-person"}}, {"actor": {"login": "example-agent[bot]"}}, {"actor": {"login": "other-merge-queue[bot]"}}, {"triggering_actor": {"login": "a-person"}}, {"actor": None},
                     {"actor": {"login": "merge-queue"}}, {"path": ".github/workflows/ci.yml"}, {"head_repository": {"full_name": "fork/r"}}, {"head_repository": None},
                     {"head_branch": "main"}, {"head_branch": "a/merge-queue/x"}, {"event": "pull_request"}):
            with self.subTest(what):
                self.assertEqual(self.ask([run(**what)])[0], "same=no")
        self.assertEqual(self.ask([run(head_commit={"tree_id": ""})], tree="")[0], "same=no")

    def test_more_than_one_tests_it_all(self):
        self.assertEqual(self.ask([run(), run(id=2)])[0], "same=no")
        self.assertEqual(self.ask([run(), run(id=3, head_commit={"tree_id": OTHER}), run(id=2)], page=1)[0], "same=no", "on a later page too")
        self.assertEqual(self.ask([run(), run(id=3, head_commit={"tree_id": OTHER})], page=1)[0], "same=yes")
        self.assertEqual(self.ask([run()], total=2)[0], "same=no", "a list that is not whole")

    def test_a_business_without_the_queues_app_tests_it_all(self):
        for business in ("name: x\n", "merge_queue:\n  app: \"\"\n", "merge_queue:\n  app: a-person\n"):
            self.assertEqual(self.ask([run(), run(id=2, actor={"login": ""}, triggering_actor={"login": ""})], business=business)[0], "same=no")

    def test_no_answer_tests_it_all(self):
        for error in (OSError("503"), ValueError("not JSON"), KeyError("workflow_runs")):
            self.assertEqual(self.ask([run()], error=error)[0], "same=no")
        self.assertEqual(self.ask(None)[0], "same=no")

    def line(self, *commits):
        """GitHub's commits list of a queue commit: (sha, tree, message) newest first, each the parent of the one before."""
        return [{"sha": sha, "commit": {"tree": {"sha": tree}, "message": message}, "parents": [{"sha": commits[i + 1][0]}] if i + 1 < len(commits) else [{"sha": "f" * 40}]}
                for i, (sha, tree, message) in enumerate(commits)]

    def test_a_tree_ahead_in_a_green_queue_commits_line_was_tested_there(self):
        """Tip-first (docs/merge-queue.md, "The last commit first"): #7 was never pushed by itself; #9's green commit holds it."""
        tip, eight, seven = "9" * 40, "8" * 40, "7" * 40
        line = self.line((tip, OTHER, "merge queue: #9 at x onto y"), (eight, "c" * 40, "merge queue: #8 at x onto y"), (seven, TREE, "merge queue: #7 at x onto main"))
        green = run(id=4, head_sha=tip, head_commit={"tree_id": OTHER}, head_branch="merge-queue/main/pr-9", created_at="2026-12-22T21:00:00Z")
        answer, asked = self.ask([green], lines={tip: line})
        self.assertEqual(answer, "same=yes")
        self.assertEqual(asked[1:], [f"/commits?sha={tip}&per_page=12"])
        for what, runs, lines in (("its run failed", [run(id=4, head_sha=tip, head_commit={"tree_id": OTHER}, conclusion="failure")], {tip: line}),
                                  ("another workflow's", [run(id=4, head_sha=tip, head_commit={"tree_id": OTHER}, path=".github/workflows/ci.yml")], {tip: line}),
                                  ("a person's push", [run(id=4, head_sha=tip, head_commit={"tree_id": OTHER}, actor={"login": "a-person"})], {tip: line}),
                                  ("not a queue commit", [green], {tip: self.line((tip, OTHER, "merge queue: #9 at x onto y"), (seven, TREE, "Landed on main (#7)"))}),
                                  ("too far back", [green], {tip: self.line((tip, OTHER, "merge queue: #9"), *((f"{n:040x}", "c" * 40, "merge queue: #1") for n in range(11, 23)),
                                                                            (seven, TREE, "merge queue: #7"))}),
                                  ("a line with a gap", [green], {tip: line[:1] + line[2:]})):
            with self.subTest(what):
                self.assertEqual(self.ask(runs, lines=lines)[0], "same=no")
        self.assertEqual(self.ask([green], lines={tip: line}, attempt="2"), ("same=no", []), "a re-run tests everything")
        self.assertEqual(self.ask([green], lines={tip: "not a list"})[0], "same=no", "an answer that is not one")

    def test_a_re_run_tests_it_all(self):
        self.assertEqual(self.ask([run()], attempt="2"), ("same=no", []))


if __name__ == "__main__":
    unittest.main()
