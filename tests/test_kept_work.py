"""A pull request must not quietly undo work merged on main just before it
(scripts/kept_work.py, ci.yml's `test` job, docs/kept-work.md). Real git in a
temporary repository; no network."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import fake_github  # noqa: F401  (sets up the import path)

import kept_work

ROOT = Path(__file__).resolve().parents[1]
DAY = 24 * 3600
START = 1_796_000_000


class Repo:
    """A main branch of squash merges, each subject ending `(#n)` as GitHub writes them."""

    def __init__(self, path: str):
        self.path = path
        self.clock = START
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        stamp = f"@{self.clock} +0000"
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp,
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        return subprocess.run(["git", *args], cwd=self.path, env=env, check=True, capture_output=True, text=True).stdout

    def write(self, files: dict[str, str | None]) -> None:
        for name, body in files.items():
            target = Path(self.path, name)
            if body is None:
                target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")

    def commit(self, subject: str, files: dict[str, str | None], hours: float = 1) -> str:
        self.clock += int(hours * 3600)
        self.write(files)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject)
        return self.head()

    def head(self, ref: str = "HEAD") -> str:
        return self.git("rev-parse", ref).strip()


def lines(prefix: str, count: int) -> str:
    return "".join(f"{prefix} {n}\n" for n in range(count))


class KeptWork(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        repo = self.repo = Repo(self.tmp.name)
        self.old = repo.commit("Start (#1)", {"run.py": lines("run", 20), "docs.md": lines("doc", 10)}, hours=0)
        # Merged on main in the hours before the pull request below: new code, a new file,
        # and lines in a file the pull request also changes.
        self.alerts = repo.commit("Alert notices (#2475)", {"run.py": lines("run", 20) + lines("alert", 12),
                                                             "alerts.py": lines("notice", 30)}, hours=30 * 24)
        self.plans = repo.commit("Plans kept a day (#2463)", {"plan.py": lines("plan", 8), "docs.md": lines("doc", 10) + lines("kept", 4)})

    def lost(self, main: str, head: str) -> list:
        """As CI asks: from the pull request's merge base with main to its head."""
        base = self.repo.git("merge-base", main, head).strip()
        return kept_work.lost_work(base, head, cwd=self.repo.path)

    def run_check(self, main: str, head: str, body: str) -> tuple[int, str]:
        """The command as a person runs it, with the pull request's description."""
        path = os.path.join(self.tmp.name, "body.md")
        Path(path).write_text(body, encoding="utf-8")
        here = os.getcwd()
        os.chdir(self.repo.path)
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = kept_work.main(["--base", main, "--head", head, "--body-file", path])
        finally:
            os.chdir(here)
        return code, out.getvalue()

    def branch(self, name: str, at: str) -> None:
        self.repo.git("checkout", "-q", "-b", name, at)

    def test_a_branch_made_from_an_older_copy_names_each_pull_request_it_undoes(self):
        """#2525's shape: one commit on top of main whose files come from before two merges."""
        self.branch("runner", self.plans)
        self.repo.commit("Unit-test runner", {"run.py": lines("run", 20) + "sized\n", "alerts.py": None, "plan.py": None,
                                              "docs.md": lines("doc", 10)})
        lost = self.lost(self.plans, self.repo.head())
        self.assertEqual([m.name for m in lost], ["#2475", "#2463"])
        alerts = lost[0]
        self.assertEqual((alerts.lost, alerts.added), (42, 42))
        self.assertEqual(alerts.files, {"alerts.py": 30, "run.py": 12})
        words = kept_work.message(lost)
        self.assertIn("- #2475 (Alert notices): 42 of the 42 lines it added are removed, in alerts.py, run.py", words)
        self.assertIn("- #2463 (Plans kept a day): 12 of the 12 lines it added are removed", words)
        self.assertNotIn("(#2475)", words)

    def test_a_merge_of_main_resolved_with_the_old_files_is_caught_too(self):
        self.branch("stale", self.alerts)
        self.repo.commit("Docs", {"other.md": "x\n"})
        self.repo.git("merge", "-q", "-s", "ours", "-m", "Merge main", "main")
        self.assertEqual([m.name for m in self.lost(self.repo.head("main"), self.repo.head())], ["#2463"])

    def test_a_plain_old_branch_loses_nothing_since_the_merge_keeps_mains_lines(self):
        self.branch("old", self.old)
        self.repo.commit("Docs", {"other.md": "x\n"})
        self.assertEqual(self.lost(self.repo.head("main"), self.repo.head()), [])

    def test_a_change_to_a_few_of_those_lines_is_not_flagged(self):
        self.branch("follow", self.plans)
        self.repo.commit("Follow-up", {"alerts.py": lines("notice", 25) + "better\n", "plan.py": lines("plan", 6)})
        self.assertEqual(self.lost(self.plans, self.repo.head()), [])

    def test_an_undoes_line_for_each_lets_a_deliberate_removal_through_and_lists_it(self):
        self.branch("replace", self.plans)
        self.repo.commit("Replace the alerts and the plans", {"alerts.py": None, "plan.py": None})
        head = self.repo.head()
        code, out = self.run_check("main", head, "Replaces both.\n\nUndoes: #2475 (the standards watch sends these now)\nUndoes: #2463\n")
        self.assertEqual(code, 0, out)
        self.assertIn("Undoes work merged on main before it, as its description says (`Undoes:`):", out)
        self.assertIn("- #2475 (Alert notices): 30 of the 42 lines it added are removed, in alerts.py. Why: the standards watch sends these now.", out)
        self.assertIn("- #2463 (Plans kept a day): 8 of the 12 lines it added are removed, in plan.py.", out)

    def test_without_an_undoes_line_for_each_it_fails_and_says_when_the_line_is_allowed(self):
        self.branch("replace", self.plans)
        self.repo.commit("Replace the alerts and the plans", {"alerts.py": None, "plan.py": None})
        head = self.repo.head()
        for body in ("Replaces #2475's notices and #2463's plans.",        # a mention is not a declaration
                     "Undoes: #24750\nUndoes: #2463",                       # another number
                     "Undoes: #2475 (replaced)"):                          # one of the two left out
            code, out = self.run_check("main", head, body)
            self.assertEqual(code, 1, body)
            self.assertIn("would undo work merged on main before it, and its description does not say so", out)
            self.assertIn("- #2463 (Plans kept a day): 8 of the 12 lines", out)
            self.assertIn("Only when removing that work is the point of the change, add one line per pull request "
                          "to the description, `Undoes: #1234 (why)`. Never add it to get past this check", out)
        self.assertIn("Its description says it undoes these on purpose:\n- #2475 (Alert notices): 30 of the 42 lines it added are removed, "
                      "in alerts.py. Why: replaced.", out)

    def test_undoes_lines_are_read_one_or_several_to_a_line_with_or_without_why(self):
        self.assertEqual(kept_work.undoes("Text #9\nUndoes: #2475 (moved to (its) own repo)\n- **Undoes:** no\n"
                                          "* Undoes: #2463, #2472\nundoes: 6bcd3b0f9\nNot undoes: #1\n"),
                         {"#2475": "moved to (its) own repo", "#2463": "", "#2472": "", "6bcd3b0f9": ""})
        self.assertEqual(kept_work.undoes(""), {})

    def test_work_older_than_the_window_is_not_counted(self):
        self.branch("trim", self.plans)
        self.repo.commit("Trim the runner", {"run.py": lines("alert", 12)})   # removes #1's 20 lines, a month old
        self.assertEqual(self.lost(self.plans, self.repo.head()), [])

    def test_a_shallow_clones_oldest_commit_is_never_blamed_as_recent(self):
        self.branch("trim", self.plans)
        self.repo.commit("Trim the plan", {"plan.py": None})
        head = self.repo.head()
        shallow = os.path.join(self.tmp.name, "shallow")
        subprocess.run(["git", "clone", "-q", "--no-local", "--depth", "2", "--branch", "trim", f"file://{self.tmp.name}", shallow],
                       check=True, capture_output=True)
        # #2463 is the clone's oldest commit: every line of plan.py blames to it, so it
        # cannot be told apart from older work, and is not counted.
        self.assertEqual(kept_work.lost_work(self.plans, head, cwd=shallow), [])
        self.assertEqual([m.name for m in self.lost(self.plans, head)], ["#2463"])

    def test_in_ci_it_reads_the_pull_requests_merge_commit_and_text(self):
        self.branch("runner", self.plans)
        self.repo.commit("Unit-test runner", {"alerts.py": None})
        pr = self.repo.head()
        self.repo.git("checkout", "-q", "--detach", "main")
        self.repo.git("merge", "-q", "--no-ff", "-m", "Merge pr into main", pr)
        event = os.path.join(self.tmp.name, "event.json")
        Path(event).write_text(json.dumps({"pull_request": {"title": "Unit-test runner", "body": "Sizes workers."}}), encoding="utf-8")
        here = os.getcwd()
        os.chdir(self.repo.path)
        self.addCleanup(os.chdir, here)
        env = {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": event}
        with unittest.mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(kept_work.main(["--github"]), 1)
        self.assertIn("#2475 (Alert notices): 30 of the 42 lines", out.getvalue())
        Path(event).write_text(json.dumps({"pull_request": {"title": "Undoes: #2475", "body": "Drops #2475's file."}}), encoding="utf-8")
        with unittest.mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(kept_work.main(["--github"]), 1, "only the description's own line counts")
        Path(event).write_text(json.dumps({"pull_request": {"title": "Unit-test runner", "body": "Drops the file.\r\n\r\nUndoes: #2475 (gone)\r\n"}}),
                               encoding="utf-8")
        with unittest.mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(kept_work.main(["--github"]), 0)
        self.assertIn("#2475 (Alert notices): 30 of the 42 lines it added are removed, in alerts.py. Why: gone.", out.getvalue())
        with unittest.mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "push"}), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(kept_work.main(["--github"]), 0)
        self.assertIn("nothing to compare", out.getvalue())

    def test_in_ci_a_branch_older_than_the_history_checked_out_is_not_compared(self):
        self.branch("runner", self.plans)
        self.repo.commit("Unit-test runner", {"alerts.py": None})
        self.repo.commit("And its docs", {"runner.md": "x\n"})
        pr = self.repo.head()
        self.repo.git("checkout", "-q", "--detach", "main")
        self.repo.git("merge", "-q", "--no-ff", "-m", "Merge pr into main", pr)
        shallow = os.path.join(self.tmp.name, "shallow")
        subprocess.run(["git", "clone", "-q", "--no-local", "--depth", "2", f"file://{self.tmp.name}", shallow], check=True, capture_output=True)
        merge = self.repo.head()
        subprocess.run(["git", "fetch", "-q", "--depth", "2", "origin", merge], cwd=shallow, check=True, capture_output=True)
        subprocess.run(["git", "checkout", "-q", "--detach", merge], cwd=shallow, check=True, capture_output=True)
        event = os.path.join(self.tmp.name, "event.json")
        Path(event).write_text(json.dumps({"pull_request": {"title": "t", "body": ""}}), encoding="utf-8")
        here = os.getcwd()
        os.chdir(shallow)
        self.addCleanup(os.chdir, here)
        with unittest.mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": event}), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(kept_work.main(["--github"]), 0)
        self.assertIn("not compared", out.getvalue())


class Wired(unittest.TestCase):
    def test_the_unit_test_job_runs_it_with_history_to_compare(self):
        text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        test = text[text.index("\n  test:\n"):text.index("\n  copy:\n")]
        self.assertIn("run: python3 scripts/kept_work.py --github", test)
        self.assertIn("fetch-depth: 500", test)
        self.assertLess(test.index("fetch-depth: 500"), test.index("kept_work.py"))


if __name__ == "__main__":
    unittest.main()
