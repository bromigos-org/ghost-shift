"""The builder's write of a confirmed outcome case into the replay set's file
(ticket 5341; agentlib/outcomequeue.py `add_case`, scripts/outcome_queue.py
`admit --write`).

The candidate is a fixture, never a live one: a throwaway git repository
whose history holds a squash-merged change and the `git revert` that undid
it, queued by the real `prepare` and admitted by the real `admit`. What
takes the row is the real replay set (replaycases.outcome_cases), so the
test shows the case really enters it, and every refusal leaves the file
byte for byte as it was."""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import outcomequeue, replaycases  # noqa: E402

import outcome_queue  # noqa: E402

NOW = datetime.now(timezone.utc).replace(microsecond=0)
ORG = "acme"
# A case already in the file, shaped as data/outcome-cases.json's rows are.
KEPT = {"repo": "app", "pr": 3, "merged_sha": "a" * 40, "base": "b" * 40, "merged_at": (NOW - timedelta(days=30)).strftime("%Y-%m-%d"),
        "reverted_by": 4, "reverted_at": (NOW - timedelta(days=29)).strftime("%Y-%m-%d"), "how": "revert", "why": "It broke the build."}


# The fixture's folder: the revert took parser.py out again, and nothing else may appear (no temporary file).
LISTING = [".git", "README", "outcome-cases.json"]


def _day(days_ago: int) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat()


class Fixture:
    """A throwaway repository: Start (#1), Add the parser (#10), and its
    revert by `git revert` as Revert "Add the parser (#10)" (#12); plus the
    replay set's file holding one case already."""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="outcome-write-")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.start = self.commit("README", "hello\n", "Start (#1)", 40)
        self.parser = self.commit("parser.py", "def parse(text):\n    return text.split(',')\n", "Add the parser (#10)", 12)
        self.git("revert", "--no-edit", self.parser, at=_day(10))
        body = self.git("log", "-1", "--format=%b")
        self.git("commit", "-q", "--amend", "-m", 'Revert "Add the parser (#10)" (#12)', "-m", body, at=_day(10))
        self.cases = os.path.join(self.dir, "outcome-cases.json")
        self.write({"about": "The fixture's replay set.", "org": ORG, "cases": [KEPT]})
        os.chmod(self.cases, 0o644)

    def git(self, *args, at: str = "") -> str:
        env = {**os.environ, "GIT_AUTHOR_DATE": at or _day(0), "GIT_COMMITTER_DATE": at or _day(0)}
        return subprocess.run(["git", "-C", self.dir, *args], check=True, capture_output=True, text=True, env=env).stdout.strip()

    def commit(self, path: str, text: str, message: str, days_ago: int) -> str:
        with open(os.path.join(self.dir, path), "w", encoding="utf-8") as handle:
            handle.write(text)
        self.git("add", path)
        self.git("commit", "-q", "-m", message, at=_day(days_ago))
        return self.git("rev-parse", "HEAD")

    def write(self, data) -> None:
        with open(self.cases, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, indent=1) + "\n")

    def text(self) -> str:
        with open(self.cases, encoding="utf-8") as handle:
            return handle.read()

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class AddCase(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        with open(self.fx.cases, encoding="utf-8") as handle:
            data = json.load(handle)
        (self.candidate,) = outcomequeue.prepare(self.fx.dir, "app", data, NOW)["candidates"]
        self.confirmation = {"by": "maintainer", "at": NOW.strftime("%Y-%m-%d"), "attribution": True, "visible_before_merge": True,
                             "why": "The parser split on commas inside quotes."}
        self.row = outcomequeue.admit(self.candidate, self.confirmation, ORG)

    def refused(self, pattern: str, row=None, org: str = ORG) -> None:
        before = self.fx.text()
        with self.assertRaisesRegex(ValueError, pattern):
            outcomequeue.add_case(self.fx.cases, self.row if row is None else row, org)
        self.assertEqual(self.fx.text(), before)
        self.assertEqual(sorted(os.listdir(self.fx.dir)), LISTING)

    def test_the_fixture_candidate_is_pending_and_not_replayed_before_the_write(self):
        self.assertEqual((self.candidate["id"], self.candidate["undone_by"], self.candidate["merged_sha"]), ("app#10", 12, self.fx.parser))
        with open(self.fx.cases, encoding="utf-8") as handle:
            self.assertEqual([c["id"] for c in replaycases.outcome_cases(json.load(handle), ORG)], ["app#3"])

    def test_a_confirmed_row_is_added_and_the_replay_set_holds_it(self):
        # What the new row must be, written out from what the fixture itself made (its commits, the days it dated them,
        # the pull request numbers in their subjects and the person's confirmation), never from `admit`'s or add_case's
        # output: #10 merged onto the Start commit 12 days ago, and #12 reverted it 10 days ago.
        row = {"repo": "app", "pr": 10, "merged_sha": self.fx.parser, "base": self.fx.start,
               "merged_at": (NOW - timedelta(days=12)).strftime("%Y-%m-%d"), "reverted_by": 12,
               "reverted_at": (NOW - timedelta(days=10)).strftime("%Y-%m-%d"), "how": "revert",
               "why": "The parser split on commas inside quotes.",
               "confirmed": {"by": "maintainer", "at": NOW.strftime("%Y-%m-%d"), "attribution": True, "visible_before_merge": True}}
        before = self.fx.text()
        returned = outcomequeue.add_case(self.fx.cases, self.row, ORG)
        self.assertEqual(returned, {"about": "The fixture's replay set.", "org": ORG, "cases": [KEPT, row]})
        # The file's bytes, read back from disk: every byte of the file before, up to its last row, is kept; that row gains
        # a comma, the new row follows it, and the file closes as before.
        tail = "\n ]\n}\n"
        after = self.fx.text()
        self.assertTrue(before.endswith(tail) and after.endswith(tail))
        self.assertTrue(after.startswith(before[:-len(tail)] + ",\n"))
        self.assertEqual(json.loads(after[len(before) - len(tail) + 2:-len(tail)]), row)
        with open(self.fx.cases, encoding="utf-8") as handle:
            data = json.load(handle)
        cases = {c["id"]: c for c in replaycases.outcome_cases(data, ORG)}
        self.assertEqual(sorted(cases), ["app#10", "app#3"])
        self.assertEqual(replaycases.expected(cases["app#10"]), (self.candidate["base"], self.fx.parser, "request_changes"))
        self.assertEqual(data["cases"][-1]["confirmed"], {"by": "maintainer", "at": self.confirmation["at"], "attribution": True,
                                                         "visible_before_merge": True})
        self.assertEqual(stat.S_IMODE(os.stat(self.fx.cases).st_mode), 0o644)

    def test_a_case_already_in_the_file_is_not_added_twice(self):
        outcomequeue.add_case(self.fx.cases, self.row, ORG)
        self.refused("app#10 is already in")
        # The same merged commit under another pull request number is the same case.
        self.refused("is already in", row={**self.row, "pr": 99})

    def test_the_file_is_never_created(self):
        os.unlink(self.fx.cases)
        with self.assertRaisesRegex(ValueError, "does not exist"):
            outcomequeue.add_case(self.fx.cases, self.row, ORG)
        self.assertFalse(os.path.exists(self.fx.cases))

    def test_a_file_that_is_not_the_replay_sets_is_refused(self):
        with open(self.fx.cases, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        self.refused("is not JSON")
        for data in ([KEPT], {"org": ORG}, {"org": ORG, "cases": {}}):
            self.fx.write(data)
            self.refused("has no list of cases")

    def test_a_file_of_another_organisation_or_of_none_is_refused(self):
        self.refused("is for organisation acme, not other", org="other")
        self.refused(r"not \(none\)", org="")
        self.fx.write({"cases": [KEPT]})
        self.refused(r"is for organisation \(none\), not acme")

    def test_a_row_without_a_persons_two_confirmations_is_refused(self):
        confirmed = self.row["confirmed"]
        for broken in ({**confirmed, "by": "bromigos-agent[bot]"}, {**confirmed, "by": " "}, {**confirmed, "attribution": False},
                       {**confirmed, "visible_before_merge": "yes"}, None, "maintainer"):
            self.refused("not a person's confirmed case", row={**self.row, "confirmed": broken})
        self.refused("not a person's confirmed case", row={k: v for k, v in self.row.items() if k != "confirmed"})
        self.refused("no row was given", row="app#10")

    def test_a_row_the_replay_set_does_not_take_is_refused(self):
        late = (NOW + timedelta(days=replaycases.OUTCOME_DAYS + 30)).strftime("%Y-%m-%d")
        self.refused("the replay set does not take app#10", row={**self.row, "reverted_at": late})
        self.refused("the replay set does not take app#10", row={**self.row, "base": "not a commit"})

    def test_a_row_with_no_merged_commit_is_not_taken_for_one_already_there(self):
        # A kept row of another pull request that names no merged commit (the replay set skips it) is no match for a
        # new row that names none either: two missing commits are not the same case. The row is refused for what it is.
        self.fx.write({"about": "The fixture's replay set.", "org": ORG, "cases": [KEPT, {"repo": "app", "pr": 5, "why": "No commit."}]})
        row = {k: v for k, v in self.row.items() if k != "merged_sha"}
        self.refused("the replay set does not take app#10", row=row)

    def test_a_write_that_fails_leaves_the_file_whole_and_no_temporary_file(self):
        before = self.fx.text()
        with mock.patch.object(outcomequeue.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                outcomequeue.add_case(self.fx.cases, self.row, ORG)
        self.assertEqual(self.fx.text(), before)
        self.assertEqual(sorted(os.listdir(self.fx.dir)), LISTING)


class AdmitWrite(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.close)

    def run_main(self, *args) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = outcome_queue.main(["--repo-dir", self.fx.dir, "--repo", "app", "--cases", self.fx.cases, *args])
        return code, out.getvalue()

    def admit(self, *extra) -> tuple[int, str]:
        return self.run_main("admit", "app#10", "--by", "maintainer", "--attribution", "--visible-before-merge",
                             "--why", "It broke parsing.", *extra)

    def test_admit_write_adds_the_row_and_the_queue_no_longer_asks(self):
        code, text = self.admit("--write")
        self.assertEqual(code, 0)
        self.assertIn(f"Added app#10 to {self.fx.cases}.", text)
        with open(self.fx.cases, encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual([c["id"] for c in replaycases.outcome_cases(data, ORG)], ["app#3", "app#10"])
        self.assertEqual(data["cases"][-1]["reverted_by"], 12)
        # Now a replay case, it is not waiting any more: admitting it again refuses and writes nothing.
        before = self.fx.text()
        code, text = self.admit("--write")
        self.assertEqual((code, "is not waiting in the queue" in text, self.fx.text()), (1, True, before))
        code, text = self.run_main("list")
        self.assertNotIn("app#10", text)

    def test_admit_without_write_still_writes_nothing(self):
        before = self.fx.text()
        code, text = self.admit()
        self.assertEqual((code, "Added" in text, self.fx.text()), (0, False, before))

    def test_admit_write_without_both_checks_writes_nothing(self):
        before = self.fx.text()
        code, text = self.run_main("admit", "app#10", "--by", "maintainer", "--attribution", "--why", "It broke parsing.", "--write")
        self.assertEqual((code, self.fx.text()), (1, before))
        self.assertIn("Not admitted: pre-merge visibility is not confirmed", text)

    def test_admit_write_by_a_bot_writes_nothing(self):
        before = self.fx.text()
        code, text = self.run_main("admit", "app#10", "--by", "bromigos-agent[bot]", "--attribution", "--visible-before-merge",
                                   "--why", "It broke parsing.", "--write")
        self.assertEqual((code, "is a bot" in text, self.fx.text()), (1, True, before))

    def test_a_write_the_file_refuses_says_so_and_exits_1(self):
        # Only a file that changed between the queue's read and the write gets this far: the refusal is printed, never swallowed.
        before = self.fx.text()
        with mock.patch.object(outcomequeue, "add_case", side_effect=ValueError("the file changed")):
            code, text = self.admit("--write")
        self.assertEqual(code, 1)
        self.assertIn("Not written: the file changed.", text)
        self.assertEqual(self.fx.text(), before)


class TheCheckedInFile(unittest.TestCase):
    """The write against a copy of the real data/outcome-cases.json, not the
    fixture's: the fixture writes its own file in the format add_case writes,
    so only the checked-in file shows that its rows, keys and layout are kept
    and the new row is all that is added. A copy of the engine for another
    business carries no data/ (tests/make_copy.py), so there it has nothing
    to read; the fixture's tests above still run in the copy."""

    @unittest.skipUnless(os.path.isfile(os.path.join(ROOT, replaycases.OUTCOME_FILE)), "a copy of the engine without this business's data/")
    def test_a_row_written_to_a_copy_of_the_real_file_only_adds_that_row(self):
        real = os.path.join(ROOT, replaycases.OUTCOME_FILE)
        with open(real, encoding="utf-8") as handle:
            before = handle.read()
        data = json.loads(before)
        org = data["org"]
        cases = replaycases.outcome_cases(data, org)
        self.assertTrue(cases, "the checked-in file holds no replay case")
        # A new case shaped as `admit` makes it, fixed here and not taken from the file: a pull request and commits the
        # file does not hold, reverted a day after its merge.
        row = {"repo": "agents", "pr": 900001, "merged_sha": "1" * 40, "base": "2" * 40, "merged_at": "2026-12-20",
               "reverted_by": 900002, "reverted_at": "2026-12-21", "how": "revert", "why": "A test row.",
               "confirmed": {"by": "maintainer", "at": "2026-12-21", "attribution": True, "visible_before_merge": True}}
        self.assertNotIn(900001, {r.get("pr") for r in data["cases"] if isinstance(r, dict)})
        self.assertNotIn("1" * 40, {r.get("merged_sha") for r in data["cases"] if isinstance(r, dict)})
        folder = tempfile.mkdtemp(prefix="outcome-real-")
        self.addCleanup(shutil.rmtree, folder, True)
        copy = os.path.join(folder, "outcome-cases.json")
        shutil.copyfile(real, copy)
        outcomequeue.add_case(copy, row, org)
        with open(copy, encoding="utf-8") as handle:
            after = handle.read()
        # Every byte of the checked-in file up to its last row is kept; that row gains a comma, then exactly this text (the
        # file's own layout: indent 1, rows at two spaces), and the file closes as before.
        written = (
            '  {\n'
            '   "repo": "agents",\n'
            '   "pr": 900001,\n'
            '   "merged_sha": "1111111111111111111111111111111111111111",\n'
            '   "base": "2222222222222222222222222222222222222222",\n'
            '   "merged_at": "2026-12-20",\n'
            '   "reverted_by": 900002,\n'
            '   "reverted_at": "2026-12-21",\n'
            '   "how": "revert",\n'
            '   "why": "A test row.",\n'
            '   "confirmed": {\n'
            '    "by": "maintainer",\n'
            '    "at": "2026-12-21",\n'
            '    "attribution": true,\n'
            '    "visible_before_merge": true\n'
            '   }\n'
            '  }'
        )
        tail = "\n ]\n}\n"
        self.assertTrue(before.endswith(tail))
        self.assertEqual(after, before[:-len(tail)] + ",\n" + written + tail)
        self.assertEqual([c["id"] for c in replaycases.outcome_cases(json.loads(after), org)],
                         [c["id"] for c in cases] + ["control#900001"])

if __name__ == "__main__":
    unittest.main()
