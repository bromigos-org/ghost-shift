"""A ledger line taken back, as the readers and the copy see it
(docs/sessions.md, "Taking a line back"). The store's
half: sessions/tests/test_ledger_revoke.py; the broker's:
broker/tests/test_ledger_write.py.

What these tests hold:

  * Once a ledger whose lines can end left GitHub, no reader takes a line that
    was taken back, by whichever of its two places it was named (`Read`).
  * Such a ledger is never read without the list of them, nor from a copy
    made without its comments' edit times, nor from GitHub alone (`Read`).
  * A line that stands passes every reader's own check for an edit (`Read`).
  * An edit on GitHub after the copy still ends a line in `dual` (`Read`).
  * The strict reader asks nothing of GitHub once the ledger is the store's
    alone (`Strict`).
  * The copy takes back what was edited or deleted on GitHub, whole the first
    time, and says so only when all of it was (`Copy`).

No network: GitHub, the broker and the store are fakes."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import timedelta
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import fake_github as fx  # noqa: E402
import session_tick  # noqa: E402
from agentlib import effectivescope, ledgerdirect, ledgerread, ledgersource, ledgerstore, markers, planner, runtime  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402
from test_ledger_sources import ISSUE, KEY, MONTHS, NOW, OTHER, Tail, at, comment, copy, direct, spans  # noqa: E402

REVIEW = "<!-- agent-review repo=app pr={} sha=abc verdict=approve run={} -->\nfine"
ISSUES = [{"number": ISSUE, "title": f"Reviews {MONTHS[0]}", "updated_at": at(0), "created_at": f"{MONTHS[0]}-01T00:00:00Z"}]
DUAL, STORE = (("github", 0), ("dual", 600)), (("github", 0), ("dual", 3000), ("store", 1500))


def part(lines, watermark, sources=DUAL, revokes=(), edits=MONTHS, **more):
    complete = {"at": at(5), "watermark": watermark, "months": MONTHS, "refused": [], **({"edits": list(edits)} if edits is not None else {})}
    return {"schema": 1, "ledger": "reviews", "months": MONTHS, "lines": lines, "complete": complete, "sources": spans(*sources),
            **({"revokes": [{"key": key, "by": "founder", "at": at(1)} for key in revokes]} if revokes is not None else {}), **more}


@mock.patch.dict("agentlib.ledgerread.AWAY")       # what a ledger missed here is for no later test
class Read(unittest.TestCase):
    def read(self, document, tail=()):
        return ledgerread.read(document, ISSUES, Tail(tail), NOW, 5, ledger="reviews")

    def ids(self, document, tail=()):
        found, info = self.read(document, tail)
        self.assertIsNotNone(found, info)
        return [c["id"] for c in found]

    def test_who_ever_wrote_for_a_ticket_is_never_taken_back(self):
        """A start no reader took any more would hide a family that may have written part of the change, and that family could
        then approve it (planner `writers`). No Runs line can be taken back in the store; here none would go if one were."""
        self.assertNotIn("runs", ledgerstore.EDIT_SENSITIVE)
        line = "<!-- agent-run kind={} repo=app issue=7 epoch={} mode=new run={} family={} -->\nx"
        lines = [direct(KEY, 1, 60, line.format("start", fx.EPOCH, 11, "gpt")), direct("st-" + "b" * 32, 2, 50, line.format("cancel", fx.EPOCH, 11, "gpt")),
                 direct("st-" + "c" * 32, 3, 40, line.format("start", fx.EPOCH, 12, "claude"))]
        p = planner._Planner(fx.cfg(), fx.FakeGitHub(), NOW, 2, [])
        p.open_issues = {"app": {7: dict(fx.issue(7), created_at=at(90))}}
        for revokes in ((), (KEY,), None):
            found, info = ledgerread.read(dict(part(lines, 0, STORE, revokes=revokes), ledger="runs"), [], Tail([]), NOW, 5, ledger="runs")
            self.assertIsNotNone(found, info)
            p.run_lines, p.runs_edited = markers.run_entries(found, ACTIONS_BOT), markers.newest_edited(found, ACTIONS_BOT)
            self.assertEqual((p.writers("app", 7), p.runs_edited), ({"gpt", "claude"}, ""), "nobody edits a line there, so nobody is unknown either")

    def test_a_line_taken_back_by_either_of_its_names_is_gone(self):
        text = REVIEW.format(1, 11)
        pair = [copy(7, 60, text), direct(ledgerdirect.direct_key(7), 1, 60, text), direct(KEY, 2, 30, REVIEW.format(2, 12))]
        self.assertEqual(self.ids(part(pair, 7)), [7, 10 ** 15 + 2])
        for name in ("gh-7", ledgerdirect.direct_key(7)):
            self.assertEqual(self.ids(part(pair, 7, revokes=[name])), [10 ** 15 + 2], name)
        self.assertEqual(self.ids(part(pair, 7, revokes=[KEY])), [7])
        self.assertEqual(self.ids(part(pair, 7, revokes=[OTHER])), [7, 10 ** 15 + 2], "a key of a line that is not here")

    def test_one_the_writer_never_heard_github_made(self):
        """The comment and the line of the same text under a key of its own are one: either name ends it."""
        text = REVIEW.format(1, 11)
        pair = [copy(7, 61, text), direct(KEY, 1, 60, text)]
        self.assertEqual(self.ids(part(pair, 7)), [7])
        for name in ("gh-7", KEY):
            self.assertEqual(self.ids(part(pair, 7, revokes=[name])), [], name)

    def test_a_pair_across_the_edge_of_the_last_days_has_one_end(self):
        """The part holds the last days alone (ledgerstore.DAYS_KEPT). Its comment is just past the edge, the line its writer kept just
        inside: taken back by the comment's name, the line is no approval again. Nor is any line before the edge given out."""
        text = REVIEW.format(1, 11)
        pair = [copy(7, 121, text), direct(KEY, 1, 119, text), copy(8, 30, REVIEW.format(2, 12))]
        self.assertEqual(self.ids(part(pair, 8)), [7, 8])
        self.assertEqual(self.ids(part(pair, 8, since=at(120))), [10 ** 15 + 1, 8])
        for name in ("gh-7", KEY):
            self.assertEqual(self.ids(part(pair, 8, since=at(120), revokes=[name])), [8], name)
        # A reader's own window inside it stands; one beyond it is cut to it.
        for minutes, ids in ((60, [8]), (900, [10 ** 15 + 1, 8])):
            found, _info = ledgerread.read(part(pair, 8, since=at(120)), ISSUES, Tail(()), NOW, 5, ledger="reviews", since=NOW - timedelta(minutes=minutes))
            self.assertEqual([c["id"] for c in found], ids)
        # Nothing written in all those days: the last comment is not in the part, and no reason to read GitHub whole.
        self.assertEqual(self.ids(part([], 8, since=at(120))), [])
        for wrong in ("yesterday", 5, ""):
            self.assertEqual(self.read(part(pair, 8, since=wrong))[1]["why_code"], "bad_file")

    def test_a_new_line_of_the_same_words_stands(self):
        """A second approval in the same words as the one taken back, an hour later: only the first ended."""
        text = REVIEW.format(1, 11)
        lines = [copy(7, 120, text), direct(ledgerdirect.direct_key(7), 1, 120, text), copy(8, 60, text), direct(ledgerdirect.direct_key(8), 2, 60, text), direct(KEY, 3, 8, text)]
        self.assertEqual(self.ids(part(lines, 8, revokes=["gh-7"])), [8, 10 ** 15 + 3])
        self.assertEqual(self.ids(part(lines, 8, revokes=[KEY])), [7, 8])

    def test_a_keyed_twin_s_end_is_its_own_comment_s_alone(self):
        """Two comments of the same words close together, one of them with its direct line: that one ends, whichever half is named."""
        text = REVIEW.format(1, 11)
        lines = [copy(7, 60, text), copy(8, 55, text), direct(ledgerdirect.direct_key(8), 1, 55, text)]
        for key in ("gh-8", ledgerdirect.direct_key(8)):
            self.assertEqual(self.ids(part(lines, 8, revokes=[key])), [7])

    def test_a_line_of_the_store_alone_is_nobody_s_twin(self):
        text = REVIEW.format(1, 11)
        lines = [copy(7, 600, text), direct(ledgerdirect.direct_key(7), 1, 600, text)]
        self.assertEqual(self.ids(part(lines, 7, STORE, revokes=["gh-7"])), [10 ** 15 + 1])

    def test_a_comment_copied_and_in_the_tail_ends_one_line(self):
        text = REVIEW.format(1, 11)
        lines = [copy(7, 60, text), direct(KEY, 1, 60, text), direct(OTHER, 2, 58, text)]
        self.assertEqual(ledgerread._ended(lines, [comment(7, 60, text)], ledgersource.intervals(part(lines, 6), "reviews"), {"gh-7"}), {"gh-7", KEY})

    def test_a_comment_whose_writer_never_heard_of_it_edited_before_it_was_copied(self):
        text, spanned = REVIEW.format(1, 11), lambda lines: ledgersource.intervals(part(lines, 6), "reviews")
        there = dict(direct(OTHER, 3, 59, text), writer={"workflow": "review.yml", "run": 11, "place": "forge"})
        lines = [direct(KEY, 1, 60, text), there]
        self.assertEqual(ledgerread._ended(lines, [comment(7, 60, text + " (no)")], spanned(lines), {"gh-7"}), {"gh-7", KEY})
        self.assertEqual(ledgerread._ended(lines, [comment(7, 60, REVIEW.format(1, 12))], spanned(lines), {"gh-7"}), {"gh-7"}, "another run's")
        self.assertEqual(ledgerread._ended(lines, [comment(7, 60, "gone")], spanned(lines), {"gh-7"}), {"gh-7", KEY}, "it says nothing any more")
        self.assertEqual(ledgerread._ended(lines, [comment(7, 200, text + " (no)")], spanned(lines), {"gh-7"}), {"gh-7"}, "long before")
        self.assertEqual(ledgerread._ended(lines, [comment(7, 60, text), comment(8, 60, text + " (no)")], spanned(lines), {"gh-8"}), {"gh-8"}, "the line is another comment's")

    def test_a_refused_line_a_person_edited_on_github_is_no_line(self):
        """The store never had it, so its edit is seen where it is read alone from GitHub."""
        for updated, counted in ((60, [7, 8]), (30, [8])):
            document = part([copy(8, 50, REVIEW.format(2, 12))], 8)
            document["complete"]["refused"] = [{"id": 7, "issue": ISSUE, "month": MONTHS[0], "at": at(60), "why": "screen"}]
            ledgerread.resolve_refused(document, lambda _id: dict(comment(7, 60, REVIEW.format(1, 11)), updated_at=at(updated)))
            self.assertEqual(self.ids(document), counted)

    def test_one_the_copy_has_not_reached(self):
        text = REVIEW.format(1, 11)
        lines = [copy(7, 60, REVIEW.format(2, 12)), direct(ledgerdirect.direct_key(9), 1, 2, text)]
        self.assertEqual(self.ids(part(lines, 7), [comment(9, 2, text)]), [7, 9])
        self.assertEqual(self.ids(part(lines, 7, revokes=[ledgerdirect.direct_key(9)]), [comment(9, 2, text)]), [7])

    def test_never_without_the_list_and_never_from_a_copy_that_did_not_look_at_edits(self):
        lines = [copy(7, 60, REVIEW.format(1, 11))]
        for revokes in (None, "x", [{"key": "gh-7x"}], [{"by": "founder"}], ["gh-7"]):
            document = part(lines, 7, revokes=None)
            if revokes is not None:
                document["revokes"] = revokes
            self.assertEqual(self.read(document)[1]["why_code"], "no_revokes", revokes)
        for edits in (None, [], MONTHS[:1], "all"):
            document = part(lines, 7, edits=None)
            document["complete"]["edits"] = edits
            self.assertEqual(self.read(document)[1]["why_code"], "edits_unread", edits)

    def test_a_month_written_to_the_store_alone_had_no_comment_to_edit(self):
        began = [{"source": "github", "from": None, "to": f"{MONTHS[1]}-02T00:00:00Z"}, {"source": "dual", "from": f"{MONTHS[1]}-02T00:00:00Z", "to": f"{MONTHS[0]}-01T00:00:00Z"},
                 {"source": "store", "from": f"{MONTHS[0]}-01T00:00:00Z", "to": None}]
        document = part([direct(KEY, 1, 60, REVIEW.format(1, 11))], 0, edits=[MONTHS[1]])
        document["sources"] = began
        self.assertEqual(self.ids(document), [10 ** 15 + 1])
        document["complete"]["edits"] = []
        self.assertEqual(self.read(document)[1]["why_code"], "edits_unread", "last month's lines were comments")

    def test_one_that_stands_was_never_edited_to_every_reader(self):
        found, _ = self.read(part([copy(7, 60, REVIEW.format(1, 11)), direct(KEY, 1, 50, REVIEW.format(2, 12))], 7))
        for line in found:
            self.assertEqual(line["updated_at"], line["created_at"])
            self.assertTrue(effectivescope.unedited(line))

    def test_an_edit_on_github_since_the_copy_ends_it_at_once(self):
        lines = [copy(7, 6, REVIEW.format(1, 11)), copy(8, 6, REVIEW.format(2, 12))]
        edited = dict(comment(7, 6, "struck"), updated_at=at(1))
        self.assertEqual(self.ids(part(lines, 8), [edited]), [8])
        new = dict(comment(9, 3, REVIEW.format(3, 13)), updated_at=at(1))
        self.assertEqual(self.ids(part(lines, 8), [new]), [7, 8], "and one the copy never had")

    def test_a_machine_ledger_is_read_as_before(self):
        document = dict(part([copy(7, 60)], 7, revokes=None, edits=None), ledger="runs")
        found, info = ledgerread.read(document, ISSUES, Tail(), NOW, 5, ledger="runs")
        self.assertEqual(([c["id"] for c in found], "updated_at" in found[0]), ([7], False))

    def test_all_github_s_is_as_before_too(self):
        document = part([copy(7, 60, REVIEW.format(1, 11))], 7, revokes=None, edits=None)
        del document["sources"]
        self.assertEqual(self.ids(document), [7])

    def test_github_alone_is_never_all_of_it_once_it_left(self):
        cfg = mock.Mock(ledger_sources={"reviews": "dual", "runs": "dual"})
        with self.assertRaises(ledgerread.NoCopy):
            ledgerread.only_github(cfg, "reviews", None, NOW, 2)
        with self.assertRaises(ledgerread.NoCopy):
            ledgerread.only_github(cfg, "reviews", part([], 0), NOW, 2)
        # Taken back to GitHub long before what is asked for: a comment made since can be taken back in the store all the same.
        old = part([], 0, (("github", 0), ("dual", 200000), ("github", 190000)))
        with self.assertRaises(ledgerread.NoCopy):
            ledgerread.only_github(cfg, "reviews", old, NOW, 2)
        ledgerread.only_github(cfg, "runs", dict(old, ledger="runs"), NOW, 2)
        ledgerread.only_github(cfg, "runs", None, NOW, 2)
        ledgerread.only_github(mock.Mock(ledger_sources={}), "reviews", None, NOW, 2)


@mock.patch.dict("agentlib.ledgerread.AWAY")       # what a ledger missed here is for no later test
class Strict(unittest.TestCase):
    def matching(self, document, wanted="store"):
        self.addCleanup(setattr, runtime, "STORE_LEDGERS", runtime.STORE_LEDGERS)
        runtime.STORE_LEDGERS = {"reviews": document} if document is not None else {}
        cfg = fx.cfg()
        object.__setattr__(cfg, "ledger_sources", {"reviews": wanted})
        gh = mock.Mock(spec=[])
        with mock.patch.object(runtime, "now", return_value=NOW), mock.patch.object(ledgerread, "_resolved", side_effect=lambda gh, cfg, part: part), \
                mock.patch.object(runtime, "state_issues", side_effect=AssertionError("GitHub was asked for the issues")), \
                mock.patch.object(ledgerread, "one_comment", side_effect=AssertionError("GitHub was asked for a comment")), \
                mock.patch.object(runtime, "ledger_comments", side_effect=AssertionError("GitHub was read whole")):
            return [c["id"] for c in ledgerread.matching(gh, cfg, "Reviews", "sha=abc ")]

    def test_the_store_alone_asks_github_nothing(self):
        lines = [copy(7, 2000, REVIEW.format(1, 11)), direct(KEY, 1, 60, REVIEW.format(2, 12)), direct(OTHER, 2, 50, REVIEW.format(3, 13).replace("sha=abc", "sha=abd"))]
        self.assertEqual(self.matching(part(lines, 7, STORE)), [7, 10 ** 15 + 1])
        self.assertEqual(self.matching(part(lines, 7, STORE, revokes=["gh-7"])), [10 ** 15 + 1])

    def test_an_issue_read_whole_brings_none_back(self):
        """One renamed or relabelled into the ledger, or whose history nobody can say, is read whole from GitHub as well."""
        texts = {7: REVIEW.format(1, 11), 8: REVIEW.format(2, 12), 9: REVIEW.format(3, 13)}
        lines = [copy(7, 60, texts[7]), copy(8, 50, texts[8]), direct(KEY, 1, 51, texts[8])]
        cfg = fx.cfg()
        object.__setattr__(cfg, "ledger_sources", {"reviews": "dual"})
        gh = mock.Mock(spec=["comments"])
        gh.comments.return_value = [comment(n, 61 - n, text) for n, text in texts.items()]
        for revokes, stand in ((["gh-7"], [8, 9]), ([ledgerdirect.direct_key(7)], [8, 9]), ([KEY], [7, 9]), ([], [7, 8, 9])):
            with mock.patch.object(ledgerread, "_born_in_ledger", return_value=False), mock.patch.object(ledgerread, "issue_comments", return_value=[]), \
                    mock.patch.object(ledgerread, "one_comment", side_effect=lambda gh, cfg, cid: comment(cid, 60, texts[cid])):
                found = ledgerread._store_matching(gh, cfg, part(lines, 8, revokes=revokes), ISSUES, "sha=abc ", NOW, "Reviews", 2)
            self.assertEqual(sorted(c["id"] for c in found), stand, revokes)
        # And one the copy has not reached, whose writer never heard of it.
        with mock.patch.object(ledgerread, "_born_in_ledger", return_value=False), mock.patch.object(ledgerread, "issue_comments", return_value=[]), \
                mock.patch.object(ledgerread, "one_comment", side_effect=lambda gh, cfg, cid: comment(cid, 60, texts[cid])):
            found = ledgerread._store_matching(gh, cfg, part([*lines, direct(OTHER, 2, 52, texts[9])], 8, revokes=[OTHER]), ISSUES, "sha=abc ", NOW, "Reviews", 2)
        self.assertEqual(sorted(c["id"] for c in found), [7, 8])
        # One edited since the copy, which has not said so yet.
        edited = [dict(c, updated_at=at(1)) if c["id"] == 7 else c for c in gh.comments.return_value]
        for tail in (edited, gh.comments.return_value):         # the tail had the edit too, or was read just before it
            with mock.patch.object(ledgerread, "_born_in_ledger", return_value=False), mock.patch.object(ledgerread, "issue_comments", return_value=tail), \
                    mock.patch.object(gh, "comments", return_value=edited), mock.patch.object(ledgerread, "one_comment", side_effect=lambda gh, cfg, cid: comment(cid, 60, texts[cid])):
                found = ledgerread._store_matching(gh, cfg, part(lines, 8), ISSUES, "sha=abc ", NOW, "Reviews", 2)
            self.assertEqual(sorted(c["id"] for c in found), [8, 9])
        # One record of a comment the copy has not reached and its direct line, whichever way that is keyed.
        for key in (OTHER, ledgerdirect.direct_key(9)):
            with mock.patch.object(ledgerread, "_born_in_ledger", return_value=False), mock.patch.object(ledgerread, "issue_comments", return_value=[]), \
                    mock.patch.object(ledgerread, "one_comment", side_effect=lambda gh, cfg, cid: comment(cid, 60, texts[cid])):
                found = ledgerread._store_matching(gh, cfg, part([*lines, direct(key, 2, 52, texts[9])], 8), ISSUES, "sha=abc ", NOW, "Reviews", 2)
            self.assertEqual(sorted(c["id"] for c in found), [7, 8, 9], key)

    def test_no_copy_is_no_answer(self):
        for document in (None, part([], 0, STORE, revokes=None)):
            with self.assertRaises(ledgerread.NoCopy):
                self.matching(document)


class Copy(unittest.TestCase):
    def run_copy(self, comments, complete=None, held=(), sources=DUAL, answer="revoked", deleted=(), ledger="reviews"):
        sent = []

        def post(broker, path, body):
            sent.append((path, body))
            if path.endswith("/read"):
                return {"schema": 1, "lines": [{"key": key, "sha256": "0" * 64} for key in held], "next": 1, "more": False, "check": {"complete": complete},
                        "sources": spans(*sources) if sources else []}
            if path.endswith("/revoke"):
                if isinstance(answer, Exception):
                    raise answer
                return {"schema": 1, "result": answer}
            return {"schema": 1, "results": [{"key": line["key"], "result": "kept"} for line in body["lines"]]}

        def one(gh, cfg, cid):
            if isinstance(deleted, Exception):
                raise deleted
            return None if cid in deleted else {"id": cid}
        reader = mock.Mock(cfg=mock.Mock(ledger_sources={ledger: "dual"}), now=NOW, backfill=False, failed=set(), warnings=[], quiet=[],
                           whole=NOW.hour == session_tick.WHOLE_READ_HOUR_UTC, asked=False, unlike={})
        reader.comments_since.return_value = reader.comments.return_value = comments
        with mock.patch.object(session_tick, "ledger_post", post), mock.patch.object(session_tick.ledgerread, "one_comment", one), \
                mock.patch.object(session_tick.runtime, "state_issues", return_value=ISSUES):
            words = session_tick.copy_ledger(reader, "http://broker.test", ledger)
        self.reader, self.words = reader, words
        self.asked = {body["key"]: body["why"] for path, body in sent if path.endswith("/revoke")}
        return next(body["check"] for path, body in sent if body.get("check"))

    def edited(self, cid, minutes_ago=60, later=30, **more):
        return dict(comment(cid, minutes_ago, REVIEW.format(cid, cid)), updated_at=at(minutes_ago - later), **more)

    def test_the_first_time_whole_and_each_edited_one_taken_back(self):
        plain, edited = comment(7, 60, REVIEW.format(7, 7)), self.edited(8)
        person = dict(self.edited(9), user={"login": "someone"})
        slack = dict(comment(10, 60, REVIEW.format(10, 10)), updated_at=markers.iso(NOW - timedelta(minutes=60) + timedelta(seconds=2)))
        check = self.run_copy([plain, edited, person, slack])
        self.assertEqual((set(self.asked), check["edits"]), ({"gh-8"}, sorted(MONTHS)))
        self.assertIn("edited on GitHub", self.asked["gh-8"])
        self.assertIn("1 taken back", self.words)
        self.assertEqual(markers.iso(self.reader.comments_since.call_args.args[1]), f"{MONTHS[-1]}-01T00:00:00Z")
        self.reader.comments.assert_not_called()

    def test_the_first_copy_is_made_though_nothing_could_read_the_ledger_before_it(self):
        """sandbox-control, 2026-12-24: a run reads Reviews for its events first. With no copy that looked at edits yet that
        read is refused, and the copy that would end it was left out for it, in every run."""
        def read(gone):
            gh = mock.Mock(spec=["comments", "repo"])
            gh.repo.return_value = {"default_branch": "main"}
            reader = session_tick.Reader(gh, fx.cfg(), NOW, False)
            object.__setattr__(reader.cfg, "ledger_sources", {"reviews": "store"})
            reader.broker, gh.comments.return_value, gh.comments.side_effect = "http://broker.test", [], gone
            sent = []

            def post(broker, path, body):
                sent.append(body)
                return {"schema": 1, "lines": [], "next": 1, "more": False, "check": {"complete": None}, "sources": spans(*DUAL), "results": []}
            with mock.patch.object(session_tick, "ledger_post", post), mock.patch.object(session_tick.runtime, "state_issues", return_value=ISSUES), \
                    mock.patch.object(session_tick.ledgers_fetch, "fetch_ledger", return_value=part([], 0, edits=None)), \
                    mock.patch.object(session_tick.ledgers_fetch, "attach_refused"), mock.patch.dict(ledgerread.AWAY, clear=True):
                self.assertEqual(reader.comments("Reviews"), [])
                self.assertEqual(ledgerread.AWAY, {"Reviews": "edits_unread"})
                self.assertIn("Reviews", reader.failed)
                words = session_tick.copy_ledger(reader, reader.broker, "reviews")
            return words, [body["check"] for body in sent if body.get("check")]
        _words, (check,) = read(None)
        self.assertEqual(check["edits"], sorted(MONTHS))
        words, checks = read(GitHubError(502, "GET", "x", "away"))
        self.assertEqual(checks, [], "its own read failed: no copy")
        self.assertIn("could not be read", words)

    def test_after_that_since_the_last_copy_that_looked(self):
        self.run_copy([], complete={"at": at(20), "watermark": 7, "edits": MONTHS})
        self.assertEqual(markers.iso(self.reader.comments_since.call_args.args[1]), at(30))
        self.run_copy([], complete={"at": at(20), "watermark": 7})
        self.assertEqual(markers.iso(self.reader.comments_since.call_args.args[1]), f"{MONTHS[-1]}-01T00:00:00Z", "that one did not look")
        self.run_copy([], complete={"at": at(20), "watermark": 7, "edits": MONTHS[1:]})
        self.assertEqual(markers.iso(self.reader.comments_since.call_args.args[1]), f"{MONTHS[-1]}-01T00:00:00Z", "nor at this month, which began before it")
        self.run_copy([], complete={"at": f"{MONTHS[0]}-01T00:05:00Z", "watermark": 7, "edits": MONTHS[1:]})
        self.assertEqual(markers.iso(self.reader.comments_since.call_args.args[1]), markers.iso(markers.parse_time(f"{MONTHS[0]}-01T00:05:00Z") - ledgerstore.WINDOW_SKEW),
                         "a month begun since is whole in the window")

    def test_it_says_so_only_when_all_of_them_were(self):
        for answer in (session_tick.NotSent("away"), "too_many", "on_github"):
            check = self.run_copy([self.edited(8)], answer=answer)
            self.assertNotIn("edits", check, answer)
            self.assertTrue(self.reader.warnings, answer)
        for answer in ("same", "no_such_line"):
            self.assertIn("edits", self.run_copy([self.edited(8)], answer=answer), answer)

    def test_one_whose_text_is_not_the_copy_s_was_edited_however_soon(self):
        soon = dict(comment(8, 60, REVIEW.format(8, 8)), updated_at=markers.iso(NOW - timedelta(minutes=60) + timedelta(seconds=1)))
        self.run_copy([soon], held=["gh-8"])
        self.assertEqual(set(self.asked), {"gh-8"})

    def test_a_deleted_comment_is_asked_for_by_its_number(self):
        check = self.run_copy([], held=["gh-5", "gh-6"], deleted=[5])
        self.assertEqual((self.asked, "edits" in check), ({"gh-5": "its comment was deleted on GitHub"}, True), "one the list left out is still there")
        check = self.run_copy([], held=["gh-5"], deleted=GitHubError(502, "GET", "x", "away"))
        self.assertEqual((self.asked, "edits" in check), ({}, False))
        check = self.run_copy([], held=[f"gh-{n}" for n in range(1, session_tick.GONE_MOST + 2)], deleted=range(1, 1000))
        self.assertEqual((self.asked, "edits" in check), ({}, False), "that many is no person's doing")

    def test_once_a_day_whole_so_an_old_comment_s_deletion_is_seen(self):
        complete = {"at": at(5), "watermark": 7, "months": MONTHS, "edits": MONTHS}
        begins = markers.parse_time(f"{MONTHS[-1]}-01T00:00:00Z")
        for hour, whole in ((session_tick.WHOLE_READ_HOUR_UTC, True), ((session_tick.WHOLE_READ_HOUR_UTC + 1) % 24, False)):
            with mock.patch(f"{__name__}.NOW", NOW.replace(hour=hour)):
                self.run_copy([], complete=complete)
            self.assertIs(self.reader.comments_since.call_args[0][1] == begins, whole, hour)

    def test_nothing_of_it_before_the_ledger_left_github_and_nothing_of_a_machine_ledger(self):
        self.assertNotIn("edits", self.run_copy([self.edited(8)], sources=(("github", 0),)))
        self.assertEqual(self.asked, {})
        with mock.patch.object(session_tick, "take_back_edited", side_effect=AssertionError("no line of these ends")):
            self.assertNotIn("edits", self.run_copy([self.edited(8)], ledger="waits"))


class Rules(unittest.TestCase):
    def test_an_edit_is_what_each_ledger_s_reader_says(self):
        import importlib
        soon = dict(comment(7, 60), updated_at=markers.iso(NOW - timedelta(minutes=60) + timedelta(seconds=2)))
        late = dict(comment(7, 60), updated_at=markers.iso(NOW - timedelta(minutes=60) + timedelta(seconds=3)))
        readers = {"choices": "choices", "experiments": "experiments", "messages": "ghostmessages", "ghost_tickets": "ghosttickets"}
        for ledger, module in readers.items():
            theirs = importlib.import_module(f"agentlib.{module}")._edited
            for entry in (soon, late, comment(7, 60)):
                self.assertEqual(ledgerstore.edited(entry, ledger), theirs(entry), (ledger, entry["updated_at"]))
        for entry in (soon, late, comment(7, 60)):
            self.assertEqual(ledgerstore.edited(entry, "reviews"), not effectivescope.unedited(entry))
        self.assertTrue(ledgerstore.edited(soon, "grants"))
        # A narrowed review's reader takes any edit (markers.ledger_entries).
        scoped = REVIEW.format(1, 11).replace("pr=1 sha=abc", f"issue=7 risk=low sha={'a' * 40} scope={'a' * 64}", 1)
        for entry, counts in ((dict(soon, body=scoped), 0), (dict(comment(7, 60), body=scoped), 1)):
            self.assertEqual((len(markers.ledger_entries([entry], entry["user"]["login"])), ledgerstore.edited(entry, "reviews")), (counts, not counts))
        self.assertTrue(ledgerstore.edited(dict(soon, updated_at="soon"), "reviews"))


if __name__ == "__main__":
    unittest.main()
