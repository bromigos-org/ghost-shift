"""The grants from before the move, each asked of GitHub once
(agentlib/grantcheck.py; docs/security.md, "Grants the tick makes").

Run: python3 -m unittest discover -s tests -p 'test_grantcheck.py'
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import os
import sys
import unittest
from datetime import timedelta
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import fake_github as fx  # noqa: E402
import status  # noqa: E402
from agentlib import grantcheck, grants, ledgerread, ledgerstore, ledgerwrite, markers  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402
from test_ledger_sources import MONTHS, NOW, at, copy, direct, spans  # noqa: E402

MOVED = (("github", 0), ("dual", 3000), ("store", 1500))
RUN = fx.register(70_001, "tick.yml", "tick", event="schedule", created=markers.iso(NOW - timedelta(hours=1)), updated=markers.iso(NOW + timedelta(hours=1)))
WORK = fx.register(70_002, "work.yml", "work", created=markers.iso(NOW - timedelta(hours=1)), updated=markers.iso(NOW + timedelta(hours=1)))


def grant(path: str = "jest.config.js", issue: int = 7) -> str:
    return grants.line("app", issue, fx.EPOCH, path, fx.TICK_RUN, "a check refused it")


def answer(number: int, text: str, edited: bool = False, run: int = RUN, seq: int = 1, **more) -> dict:
    return {**direct("st-" + f"{seq:032x}", seq, 3, grantcheck.line(number, text, edited, run)), **more}


class Case(unittest.TestCase):
    def setUp(self):
        self.gh, self.lines, self.sources, self.edits, self.copied, self.revokes = fx.FakeGitHub(), [], MOVED, MONTHS, 5, []
        self.gh.add_repo(fx.CONTROL)
        self.cfg = dataclasses.replace(fx.cfg(), ledger_sources={"grants": "store"})
        self.theirs: dict = {}
        self.written: list = []
        for patch in (mock.patch.object(ledgerread, "one_comment", lambda _gh, _cfg, number: self.theirs.get(number)),
                      mock.patch.object(ledgerwrite, "append", self.append)):
            patch.start()
            self.addCleanup(patch.stop)

    def append(self, _gh, _cfg, title, line, body="", once=""):
        self.assertEqual((title, body, bool(once)), (grants.TITLE, grants.BODY, True))
        self.written.append(line)
        self.lines.append({**direct("st-" + f"{len(self.lines) + 900:032x}", len(self.lines) + 900, 1, line)})

    def old(self, number: int, text: str, **theirs):
        """A grant copied from a comment, and what GitHub has of it now."""
        self.lines.append(copy(number, 4000, text))
        self.theirs[number] = {"id": number, "node_id": f"IC_{number}", "body": text, "user": {"login": ACTIONS_BOT}, "created_at": at(4000), "updated_at": at(4000), **theirs}

    def ledgers(self) -> dict:
        marks = [line["comment_id"] for line in self.lines if line["comment_id"] < ledgerread.DIRECT_ID_BASE]
        return {"grants": {"schema": 1, "ledger": "grants", "months": MONTHS, "lines": list(self.lines), "sources": spans(*self.sources),
                           "revokes": [{"key": key, "by": "history", "at": at(4)} for key in self.revokes],
                           "complete": {"at": at(self.copied), "watermark": max(marks, default=0), "months": MONTHS, "refused": [], "edits": list(self.edits)}}}

    def record(self) -> str:
        return grantcheck.record(self.gh, self.cfg, self.ledgers(), NOW, RUN)

    def checked(self) -> dict:
        return grantcheck.checked(self.gh, self.cfg, ledgerstore.as_comments(self.lines))


@mock.patch.dict("agentlib.ledgerread.AWAY")       # what a ledger missed here is for no later test
class Record(Case):
    def test_each_old_grant_is_asked_once_and_its_answer_read_back(self):
        self.old(5, grant())
        self.old(6, grant("pytest.ini"))
        self.gh.edited_nodes = ("IC_6",)
        self.lines.append(direct("st-" + "d" * 32, 40, 30, grant("setup.cfg")))      # the engine's own line in the store
        self.assertEqual(self.record(), "2 old grants checked now (1 edited), 0 left")
        self.assertEqual(self.checked(), {5: True, 6: False})
        self.theirs.clear()             # GitHub is not asked about them again
        self.assertEqual(self.record(), "all 2 old grants are checked (1 edited)")
        self.assertEqual(len(self.written), 2)

    def test_a_comment_that_is_not_the_store_s_line_any_more_is_edited(self):
        for number, theirs in enumerate(({"body": grant("pytest.ini")}, {"body": grant() + "\r\n"}, {"user": {"login": "mallory"}}, {"created_at": at(3999)}, {"node_id": None}), 5):
            self.old(number, grant(), **theirs)
        self.old(20, grant())
        self.theirs[20] = None          # deleted
        self.record()
        self.assertEqual(self.checked(), dict.fromkeys((5, 6, 7, 8, 9, 20), False))

    def test_a_line_with_other_line_endings_is_the_same_line_in_both(self):
        text = grant() + "\r\nwords of its own\r\n"
        self.old(5, text)
        self.lines[-1] = {**self.lines[-1], **{k: v for k, v in ledgerstore.mirror_lines([dict(self.theirs[5], issue_url="/issues/3")])[0].items() if k != "month"}}
        self.record()
        self.assertEqual(self.checked(), {5: True})

    def test_not_before_every_comment_is_in_the_store_with_its_edit_time(self):
        self.old(5, grant())
        for change in ({"sources": MOVED[:2]}, {"sources": MOVED[:1]}, {"copied": 1495}, {"edits": MONTHS[:1]}, {"cfg": fx.cfg()},
                       {"cfg": dataclasses.replace(fx.cfg(), ledger_sources={"grants": "dual"})}):
            before = {key: getattr(self, key) for key in change}
            self.__dict__.update(change)
            with self.subTest(change=str(change)[:80]):
                if "edits" in change:
                    with self.assertRaises(GitHubError):       # (the reader's own: a moved ledger is never GitHub's alone)
                        self.record()
                else:
                    self.assertIn(self.record()[:9], ("not begun", ""))
            self.__dict__.update(before)
        self.assertEqual(self.written, [])
        self.assertEqual(grantcheck.record(self.gh, self.cfg, None, NOW, RUN)[:9], "not begun")

    def test_a_grant_that_was_taken_back_is_not_asked_about(self):
        self.old(5, grant())
        self.revokes = ["gh-5"]
        self.assertEqual((self.record(), self.written), ("", []))

    def test_the_next_tick_goes_on_where_one_stopped(self):
        for number in range(5, 10):
            self.old(number, grant(issue=number))
        with mock.patch.object(grantcheck, "MOST", 3):
            self.assertEqual(self.record(), "3 old grants checked now (0 edited), 2 left")
            self.gh.fail["edited_comments"] = GitHubError(502, "POST", "graphql", "no")
            with self.assertRaises(GitHubError):
                self.record()
            self.assertEqual(len(self.written), 3, "nothing is written that GitHub did not say")
            self.gh.fail.clear()
            self.assertEqual(self.record(), "2 old grants checked now (0 edited), 0 left")
        self.assertEqual(self.checked(), dict.fromkeys(range(5, 10), True))


class Checked(Case):
    def test_only_a_line_the_store_itself_holds_is_an_answer(self):
        """As a comment, whoever can edit the grant could edit the answer."""
        text = grant()
        self.old(5, text)
        self.assertEqual(self.checked(), {})
        for wrong in (copy(6, 3, grantcheck.line(5, text, False, RUN)), answer(5, text, author="mallory"), answer(5, text, run=WORK), answer(5, text, run=1),
                      answer(5, text, at=at(300)), answer(5, text, body=grantcheck.line(5, text, False, RUN) + "\nmore"), answer(9, text)):
            with self.subTest(wrong=str(wrong)[:160]):
                self.lines[1:] = [wrong]
                self.assertEqual(self.checked(), {})
        self.lines[1:] = [answer(5, text)]
        self.assertEqual(self.checked(), {5: True})

    def test_an_answer_is_for_one_text_and_a_no_stands(self):
        text = grant()
        self.old(5, text)
        for answers, counts in (([answer(5, grant("pytest.ini"))], False), ([answer(5, text, True)], False),
                                ([answer(5, text, seq=1), answer(5, text, True, seq=2)], False), ([answer(5, text, True, seq=1), answer(5, text, seq=2)], False),
                                ([answer(5, text, seq=1), answer(5, text, seq=2)], True)):
            self.lines[1:] = answers
            self.assertEqual(self.checked(), {5: counts})

    def test_a_run_that_cannot_be_read_is_no_answer_either_way(self):
        self.old(5, grant())
        self.lines.append(answer(5, grant()))
        with mock.patch.object(self.gh, "workflow_run", side_effect=GitHubError(502, "GET", "x", "no")), self.assertRaises(GitHubError):
            self.checked()

    def test_no_reader_of_grants_takes_an_answer_for_one(self):
        self.assertEqual(grants.lines([dict(c, updated_at=c["created_at"]) for c in ledgerstore.as_comments([answer(5, grant())])], ACTIONS_BOT), [])


class OnTheForge(Case):
    """There GitHub can't be asked: an old grant counts by its answer, and only by it."""

    def count(self, comments=True, branch: str = "main") -> list:
        read = [dict(c, updated_at=c["created_at"]) for c in ledgerstore.as_comments(self.lines)]
        nobody = mock.Mock(side_effect=AssertionError("GitHub was asked"))
        # (A run there has its branch from its own variables, and is on main; CI's own is another.)
        place = {"AGENT_RUN_PLACE": "forge", "GITHUB_REF_NAME": branch}
        with mock.patch.dict(os.environ, place), mock.patch.object(ledgerread, "one_comment", nobody), mock.patch.object(self.gh, "edited_comments", nobody):
            return [g["path"] for g in grants.never_edited(self.gh, self.cfg, grants.lines(read, ACTIONS_BOT), read if comments else None)]

    def test_by_its_recorded_answer(self):
        text = grant()
        self.old(5, text)
        self.assertEqual(self.count(), [], "no answer")
        for given, counts in ((answer(5, text), True), (answer(5, text, True), False), (answer(5, grant("pytest.ini")), False), (answer(6, text), False),
                              (answer(5, text, run=WORK), False), (answer(5, text, author="mallory"), False), (copy(6, 3, grantcheck.line(5, text, False, RUN)), False)):
            with self.subTest(given=str(given)[:160]):
                self.lines[1:] = [given]
                self.assertEqual(self.count(), ["jest.config.js"] if counts else [])
        self.lines[1:] = [answer(5, text)]
        self.assertEqual(self.count(comments=False), [], "a caller that gives no ledger opens nothing")
        self.assertEqual(self.count(branch="agent/issue-7"), [], "the answer's run was on main, and this one is not")

    def test_what_github_s_tick_recorded_counts_there_beside_the_store_s_own(self):
        self.old(5, grant())
        self.old(6, grant("pytest.ini"))
        self.gh.edited_nodes = ("IC_6",)
        self.lines.append(direct("st-" + "d" * 32, 40, 30, grant("setup.cfg")))
        self.record()
        self.assertEqual(sorted(self.count()), ["jest.config.js", "setup.cfg"])

    def test_a_run_that_cannot_be_read_is_said(self):
        self.old(5, grant())
        self.lines.append(answer(5, grant()))
        with mock.patch.object(self.gh, "workflow_run", side_effect=GitHubError(502, "GET", "x", "no")), self.assertRaises(GitHubError):
            self.count()


class Tick(Case):
    def tick(self, place: str = "") -> str:
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": place, "GITHUB_RUN_ID": str(RUN)}), contextlib.redirect_stdout(io.StringIO()) as said:
            status.old_grants(self.gh, self.cfg, self.ledgers(), NOW)
        return said.getvalue()

    def test_github_s_tick_asks_and_the_forge_s_never_does(self):
        self.old(5, grant())
        self.assertEqual((self.tick("forge"), self.written), ("", []))
        self.assertEqual(self.tick(), "Grants from before the move: 1 old grants checked now (0 edited), 0 left.\n")

    def test_what_goes_wrong_is_a_warning(self):
        self.old(5, grant())
        self.gh.fail["edited_comments"] = GitHubError(502, "POST", "graphql", "no")
        self.assertIn("::warning::the grants from before the move were not all checked", self.tick())


if __name__ == "__main__":
    unittest.main()
