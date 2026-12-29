"""The one write path of a ledger line (agentlib/ledgerwrite.py; docs/sessions.md,
"The store as the ledgers' record").

The store here is a small stand-in with the real one's rules (one line a key,
the interval stated must be the one in force, a kept key is `duplicate` even
after a move); tests/test_ledger_write_store.py runs the same writer against
the real store. The readers' own code (ledgersource.union) says what counts.

What these tests hold:

  * a ledger the configuration does not name asks nobody and is a comment, as before (`Unnamed`);
  * in each interval the line is written there, and a reader counts it once (`Where`);
  * a move while a line is being written neither loses nor doubles it (`Moves`);
  * GitHub or the store out of reach: the other holds the line where it may, and else the write fails, never silently (`Outage`);
  * each ask has a token of its own (`Tokens`).
"""

import contextlib
import http.client
import io
import itertools
import json
import os
import pathlib
import re
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx

from agentlib import brokerclient, ledgerdirect, ledgersource, ledgerstore, ledgerwrite, runtime
from agentlib.github import ACTIONS_BOT, GitHubError

REAL_POST = brokerclient.post

TITLE, NAME = "GitHub spend", "github_spend"
LINE = "<!-- agent-github-spend run=11 attempt=1 workflow=work jobs=finish -->\nspent"
MONTH = fx.markers.iso(fx.NOW)[:7]


def at(seconds: int) -> str:
    return fx.markers.iso(fx.NOW + timedelta(seconds=seconds))


class World:
    """GitHub, the store, and what goes wrong: `hooks` {(place, nth ask): what}."""

    def __init__(self):
        self.now, self.spans = 0, [{"source": "github", "from": None, "to": None}]
        self.comments, self.kept, self.asks, self.log = [], {}, 0, []
        self.github_down = self.store_down = False
        self.before, self.after = {}, {}         # nth ask of the store -> a function run before / after it is judged
        self.answer_lost, self.comment_lost = set(), False
        self.at_comment = {}                     # "before" or "after" the next comment is made -> a function

    def move(self, source: str) -> None:
        self.now += 60
        self.spans[-1]["to"] = at(self.now)
        self.spans.append({"source": source, "from": at(self.now), "to": None})
        self.now += 1

    def comment(self, gh, cfg, base, line, body=""):
        self.log.append("comment")
        self.now += 1
        self.at_comment.pop("before", lambda: None)()
        if self.github_down:
            raise GitHubError(502, "POST", "comments", "down")
        self.comments.append({"id": 100 + len(self.comments), "body": line, "created_at": at(self.now), "user": {"login": ACTIONS_BOT}})
        self.at_comment.pop("after", lambda: None)()
        if self.comment_lost:
            raise GitHubError(502, "POST", "comments", "the answer was lost")
        return self.comments[-1]

    def post(self, broker, path, bearer, body, wait_for=None, **_kw):
        self.asks += 1
        self.log.append(path.rsplit("/", 1)[1] + (" ask" if not body["lines"] else " line"))
        self.now += 1
        bearer()
        self.before.get(self.asks, lambda: None)()
        if self.store_down:
            raise brokerclient.NoToken("not usable")
        answer = {"schema": 1, "ledger": body["ledger"], "results": [self.judge(line, body["interval"]) for line in body["lines"]],
                  "interval": {"source": self.spans[-1]["source"], "from": self.spans[-1]["from"]}, "sources": [dict(span) for span in self.spans]}
        self.after.get(self.asks, lambda: None)()
        if self.asks in self.answer_lost:
            return self.post(broker, path, bearer, body, wait_for)       # brokerclient tries the same body again
        return 200, answer

    def judge(self, line, interval):
        current = self.spans[-1]
        held = self.kept.get(line["key"])
        if held:
            return {"key": line["key"], "result": "duplicate" if held["body"] == line["body"] else "differs", "seq": held["seq"]}
        if current["source"] == "github":
            return {"key": line["key"], "result": "refused", "why": "not_store_first"}
        if interval != {"source": current["source"], "from": current["from"]}:
            return {"key": line["key"], "result": "refused", "why": "source_moved"}
        self.kept[line["key"]] = dict(line, at=at(self.now), direct=True, seq=len(self.kept) + 1)
        return {"key": line["key"], "result": "kept", "seq": len(self.kept)}

    def read(self) -> list:
        copies = [{"key": f"gh-{c['id']}", "comment_id": c["id"], "body": c["body"], "at": c["created_at"], "author": c["user"]["login"]} for c in self.comments]
        return ledgersource.union(copies + list(self.kept.values()), self.spans)


class Case(unittest.TestCase):
    wanted = "dual"

    def setUp(self):
        self.world = World()
        self.cfg = mock.Mock(ledger_sources={NAME: self.wanted} if self.wanted else {})
        ledgerwrite._KNOWN.clear()
        ledgerwrite._SENT[0] = ""
        ledgerwrite._TOLD.clear()
        ledgerwrite._DOWN[0] = None
        self.addCleanup(ledgerwrite._DOWN.__setitem__, 0, None)
        self.addCleanup(ledgerwrite._KNOWN.clear)
        self.tokens = iter(f"token-{n}" for n in range(100))
        for patch in (mock.patch.object(ledgerwrite, "_comment", self.world.comment), mock.patch.object(brokerclient, "post", self.world.post),
                      mock.patch.object(ledgerwrite, "_IDENTITY", [lambda _b: next(self.tokens)]), mock.patch.object(ledgerwrite.time, "sleep"),
                      mock.patch.object(runtime, "now", lambda: fx.NOW + timedelta(seconds=self.world.now)),
                      mock.patch.dict(os.environ, {"AGENT_BROKER_URL": "http://broker.test:8080", "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token.test",
                                                   "GITHUB_WORKFLOW_REF": "o/agents/.github/workflows/work.yml@refs/heads/main"})):
            patch.start()
            self.addCleanup(patch.stop)

    def write(self, line=LINE):
        return ledgerwrite.append(None, self.cfg, TITLE, line)

    def counted(self) -> int:
        return len(self.world.read())


class Unnamed(Case):
    wanted = None

    def test_nobody_is_asked(self):
        self.world.move("store")
        self.assertEqual(self.write()["id"], 100)
        self.assertEqual(self.world.log, ["comment"])


class Where(Case):
    def test_each_interval_and_the_line_counts_once(self):
        for source, log, comments in (("github", ["write ask", "comment"], 1), ("dual", ["write ask", "comment", "write line"], 1), ("store", ["write ask", "write line"], 0)):
            with self.subTest(source):
                self.setUp()
                if source != "github":
                    self.world.move(source)
                written = self.write()
                self.assertEqual((self.world.log, len(self.world.comments), self.counted()), (log, comments, 1))
                self.assertEqual((written["body"], written["user"]["login"]), (LINE, ACTIONS_BOT))

    def test_dual_is_keyed_from_its_comment(self):
        self.world.move("dual")
        self.write()
        self.assertEqual(list(self.world.kept), [ledgerdirect.direct_key(100)])

    def test_the_second_line_of_a_process_asks_nothing_first(self):
        self.world.move("store")
        self.write()
        self.write(LINE + "2")
        self.assertEqual((self.world.log, self.counted()), (["write ask", "write line", "write line"], 2))

    def test_two_lines_that_say_the_same_are_two(self):
        for source in ("dual", "store"):
            with self.subTest(source):
                self.setUp()
                self.world.move(source)
                self.write()
                self.write()
                self.assertEqual(self.counted(), 2)

    def test_the_tick_writes_through_its_own_route(self):
        self.world.move("store")
        with mock.patch.dict(os.environ, {"GITHUB_WORKFLOW_REF": "o/agents/.github/workflows/tick.yml@refs/heads/main"}):
            self.write()
        self.assertEqual(self.world.log, ["ledger ask", "ledger line"])


class Moves(Case):
    def test_every_move_at_every_moment(self):
        """From each source to each other, right before and right after each ask of the store: one line, always."""
        for start in ("github", "dual", "store"):
            for end in ("github", "dual", "store"):
                for when in ("before", "after"):
                    for nth in (1, 2, 3):
                        if start == end or (start, end) == ("github", "store"):
                            continue         # github -> store is never one step (ledger_sources.py)
                        with self.subTest(start=start, end=end, when=when, nth=nth):
                            self.setUp()
                            if start != "github":
                                self.world.move(start)
                            getattr(self.world, when)[nth] = lambda: self.world.move(end)
                            self.write()
                            self.assertEqual(self.counted(), 1, (self.world.log, self.world.spans))

    def test_any_two_or_three_moves_in_one_write_with_answers_lost_or_not(self):
        """Every way a ledger can move from each source (never straight to `store`, nor from it to `dual`), its moves put at
        every pair or three of the moments of a write, with GitHub's answer lost or not and the store's lost or not: a write
        that says it is done is one line to a reader, and one that fails (GitHub's answer lost while the ledger was its own:
        as before, nobody can say) is never two."""
        after = {"github": ("dual",), "dual": ("github", "store"), "store": ("github",)}
        moments = [("comment", "before"), ("comment", "after")] + [(when, nth) for nth in (1, 2, 3) for when in ("before", "after")]
        done = failed = 0
        for start in after:
            for many in (2, 3):
                chains = [()]
                for _ in range(many):
                    chains = [chain + (to,) for chain in chains for to in after[chain[-1] if chain else start]
                              if not (to == "store" and "dual" in chain)]        # `dual` lasts a day: never begun and left in one write
                for chain, places, lost, unheard in itertools.product(chains, itertools.combinations(moments, many), (False, True), (None, 2, 3)):
                    self.setUp()
                    if start != "github":
                        self.world.move("dual")
                    if start == "store":
                        self.world.move("store")
                    self.world.comment_lost = lost
                    self.world.answer_lost = {unheard}
                    # In the order the moments come: each does the chain's next move.
                    left = list(chain)
                    for kind, which in places:
                        hook = lambda: self.world.move(left.pop(0))
                        if kind == "comment":
                            self.world.at_comment[which] = hook
                        else:
                            getattr(self.world, kind)[which] = hook
                    with contextlib.redirect_stdout(io.StringIO()):
                        try:
                            self.write()
                        except (ledgerwrite.NotWritten, GitHubError):
                            failed += 1
                            self.assertTrue(lost, "nothing went wrong but the moves: it goes through")
                            self.assertLessEqual(self.counted(), 1, (start, chain, places, lost, unheard, self.world.log))
                            continue
                    done += 1
                    self.assertEqual(self.counted(), 1, (start, chain, places, lost, unheard, self.world.log))
        self.assertGreater(min(done, failed), 100, "both were tried")

    def test_a_comment_github_stamps_after_the_cutover_is_not_the_line(self):
        # GitHub's clock is ahead of the store's: no reader takes that comment, so the store must hold the line.
        for down in (False, True):
            with self.subTest(store_down=down):
                self.setUp()
                self.world.move("dual")
                write = self.world.comment

                def late(*args):
                    made = write(*args)
                    made["created_at"] = at(self.world.now + 600)
                    return made
                self.world.before[2] = lambda: self.world.move("store")
                self.world.before[3] = lambda: setattr(self.world, "store_down", down)
                with mock.patch.object(ledgerwrite, "_comment", late):
                    if down:
                        with self.assertRaises(ledgerwrite.NotWritten):
                            self.write()
                    else:
                        self.write()
                self.assertEqual(self.counted(), 0 if down else 1)

    def test_github_gave_no_answer_and_the_ledger_moved_back_to_it(self):
        # The comment may be there: a second one would be a second line. The caller is told, as when GitHub fails today.
        self.world.move("dual")
        self.world.comment_lost = True
        self.world.before[2] = lambda: self.world.move("github")
        with self.assertRaises(GitHubError):
            self.write()
        self.assertEqual(self.counted(), 1)

    def test_a_kept_line_whose_answer_was_lost_while_the_ledger_moved(self):
        for start in ("dual", "store"):
            for end in ("github", "dual", "store"):
                if start == end:
                    continue
                for nth in (1, 2):
                    with self.subTest(start=start, end=end, nth=nth):
                        self.setUp()
                        self.world.move(start)
                        self.world.answer_lost, self.world.after[nth] = {nth}, lambda: self.world.move(end)
                        self.write()
                        self.assertEqual(self.counted(), 1, (self.world.log, self.world.spans))


class Outage(Case):
    def test_github_out_of_reach_in_dual_the_store_holds_the_line(self):
        self.world.move("dual")
        self.world.github_down = True
        self.assertGreaterEqual(self.write()["id"], 10 ** 15)
        self.assertEqual((len(self.world.comments), self.counted()), (0, 1))

    def test_an_answer_of_github_s_cut_short_is_github_out_of_reach(self):
        for error in (http.client.IncompleteRead(b"[", 9), json.JSONDecodeError("x", "[", 1), ConnectionResetError()):
            with self.subTest(type(error).__name__):
                self.setUp()
                self.world.move("dual")
                with mock.patch.object(ledgerwrite, "_comment", side_effect=error), contextlib.redirect_stdout(io.StringIO()):
                    self.write()
                self.assertEqual(self.counted(), 1)

    def test_a_comment_that_may_be_there_and_a_store_that_refuses_is_a_line_that_may_be_there(self):
        """Else a start would be taken back twice: work.py `take_back`."""
        for status, maybe in ((502, True), (0, True), (403, False)):
            for refused in ({"result": "differs"}, {"result": "refused", "why": "wrong_writer"}):
                self.setUp()
                self.world.move("dual")
                with mock.patch.object(ledgerwrite, "_comment", side_effect=GitHubError(status, "POST", "comments", "x")), \
                        mock.patch.object(self.world, "judge", side_effect=lambda line, _i, r=refused: dict(r, key=line["key"])), \
                        contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ledgerwrite.NotWritten) as raised:
                    self.write()
                self.assertEqual(raised.exception.maybe, maybe, (status, refused))

    def test_a_second_try_in_other_words_of_what_is_said_once_hears_that_it_is_kept(self):
        self.world.move("dual")
        self.world.move("store")
        ledgerwrite.append(None, self.cfg, TITLE, LINE, once="refund of start 7")
        with self.assertRaises(ledgerwrite.NotWritten) as raised:
            ledgerwrite.append(None, self.cfg, TITLE, LINE + " again", once="refund of start 7")
        self.assertEqual((raised.exception.before, raised.exception.maybe, self.counted()), (True, False, 1))

    def test_a_comment_made_though_its_answer_was_lost_is_one_line(self):
        self.world.move("dual")
        self.world.comment_lost = True
        self.write()
        self.assertEqual((len(self.world.comments), len(self.world.kept), self.counted()), (1, 1, 1))
        self.write()
        self.assertEqual(self.counted(), 2, "and the same text once more is a second line")

    def test_a_line_kept_without_a_comment_is_never_another_line_s_comment(self):
        for first in ("answered", "answer lost"):
            with self.subTest(first):
                self.setUp()
                self.world.move("dual")
                self.world.comment_lost = first == "answer lost"
                self.write()
                self.world.github_down = True
                self.write()
                self.assertEqual((len(self.world.comments), self.counted()), (1, 2))

    def test_github_out_of_reach_in_store_is_not_noticed(self):
        self.world.move("store")
        self.world.github_down = True
        self.write()
        self.assertEqual((self.world.log, self.counted()), (["write ask", "write line"], 1))

    def test_the_store_out_of_reach_in_dual_the_comment_stands(self):
        for when in ("from the start", "after the question"):
            with self.subTest(when):
                self.setUp()
                self.world.move("dual")
                if when == "from the start":
                    self.world.store_down = True
                else:
                    self.world.before[2] = lambda: setattr(self.world, "store_down", True)
                self.assertEqual(self.write()["id"], 100)
                self.assertEqual(self.counted(), 1)

    def test_both_out_of_reach_fails(self):
        self.world.move("dual")
        self.world.github_down = True
        self.world.before[2] = lambda: setattr(self.world, "store_down", True)
        with self.assertRaises(ledgerwrite.NotWritten):
            self.write()

    def test_the_store_out_of_reach_in_store_fails_and_leaves_no_comment_nobody_reads(self):
        for wanted in ("store", "github"):
            for first in (True, False):
                with self.subTest(wanted=wanted, first=first):
                    self.setUp()
                    self.cfg.ledger_sources = {NAME: wanted}
                    self.world.move("store")
                    if first:
                        self.world.store_down = True
                    else:
                        self.world.before[2] = lambda: setattr(self.world, "store_down", True)
                    if first and wanted == "github":
                        with contextlib.redirect_stdout(io.StringIO()) as said:
                            self.write()
                        self.assertIn("::warning::where the", said.getvalue(), "named `github`: the comment, for that is where it is or goes")
                        continue
                    with self.assertRaises(ledgerwrite.NotWritten):
                        self.write()
                    self.assertEqual(self.world.comments, [])

    def test_a_move_no_one_can_ask_about_is_not_called_written(self):
        """The comment is made right after a move to `store` this writer did not hear of, and the store is gone: with
        `store` configured and the day of `dual` over, it says it does not know."""
        for wanted, past, raises in (("store", True, True), ("store", False, False), ("dual", True, False)):
            with self.subTest(wanted=wanted, past=past):
                self.setUp()
                self.cfg.ledger_sources = {NAME: wanted}
                self.world.move("dual")
                self.world.now += 86400 if past else 0
                if past and wanted == "store":
                    self.world.at_comment["before"] = lambda: self.world.move("store")
                self.world.before[2] = lambda: setattr(self.world, "store_down", True)
                with contextlib.redirect_stdout(io.StringIO()):
                    if raises:
                        with self.assertRaises(ledgerwrite.NotWritten) as raised:
                            self.write()
                        self.assertTrue(raised.exception.maybe, "its comment is there: the next tick may find it")
                    else:
                        self.write()
                self.assertEqual(self.counted(), 0 if raises else 1)

    def test_a_comment_in_the_second_before_github_begins_again_is_made_once_more(self):
        """The store says `github` from its next whole second: a comment stamped before that is no reader's."""
        self.cfg.ledger_sources = {NAME: "github"}
        self.world.move("store")
        self.world.move("github")
        self.world.spans[-2]["to"] = self.world.spans[-1]["from"] = at(self.world.now + 5)

        def wait(seconds):
            self.world.now += int(seconds)
        made = self.world.comment

        def noted(gh, cfg, base, line, body=""):
            """As GitHub.comment does for the tick, whose notes are sent to the store later (ledgerdirect.py)."""
            written = made(gh, cfg, base, line)
            ledgerdirect.note(f"{TITLE} {MONTH}", written, line)
            return written
        self.addCleanup(ledgerdirect.OUTBOX.clear)
        with mock.patch.object(ledgerwrite.time, "sleep", wait), mock.patch.object(ledgerwrite, "_comment", noted):
            self.write()
        self.assertEqual((len(self.world.comments), self.counted()), (2, 1))
        self.assertEqual([entry["comment_id"] for entry in ledgerdirect.OUTBOX], [101], "the tick sends the one that counts")
        for entry in ledgerdirect.OUTBOX:
            self.world.kept[entry["key"]] = {"key": entry["key"], "body": entry["body"], "at": entry["at"], "author": ACTIONS_BOT, "direct": True, "seq": 9}
        self.assertEqual(self.counted(), 1)

    def test_a_job_with_no_right_to_an_identity_on_the_way_back(self):
        """`ledger_sources` says `github`: the comment, as before, though it cannot ask whether the ledger is back yet."""
        self.cfg.ledger_sources = {NAME: "github"}
        with mock.patch.object(brokerclient, "may_ask", lambda: False), contextlib.redirect_stdout(io.StringIO()):
            self.write()
        self.assertEqual((self.world.log, self.counted()), (["comment"], 1))

    def test_another_s_comment_with_the_same_text_is_nobody_s_line(self):
        self.world.move("dual")
        self.world.github_down = True
        self.write()
        self.world.comments.append({"id": 990, "body": LINE, "created_at": at(self.world.now), "user": {"login": "someone"}})
        lines = self.world.read()
        self.assertIn(True, [line.get("direct") for line in lines], "the bot's own line stands")

    def test_a_job_with_no_right_to_an_identity_keeps_to_github_and_says_so_once(self):
        self.world.move("dual")
        with mock.patch.dict(os.environ, {"ACTIONS_ID_TOKEN_REQUEST_URL": ""}), contextlib.redirect_stdout(io.StringIO()) as said:
            self.write()
            self.write()
            self.assertEqual((self.world.log, self.counted()), (["comment", "comment"], 2), "nobody is asked")
            self.assertEqual(said.getvalue().count("on GitHub alone"), 1)
            self.assertNotIn("::warning::", said.getvalue())
        with mock.patch.object(ledgerwrite, "_IDENTITY", [None]), contextlib.redirect_stdout(io.StringIO()):
            self.write()
            self.assertEqual(self.world.log[2:], ["comment"], "a script that gave no way to one: the library asks for none itself")
        with mock.patch.dict(os.environ, {"ACTIONS_ID_TOKEN_REQUEST_URL": ""}), contextlib.redirect_stdout(io.StringIO()):
            self.cfg.ledger_sources = {NAME: "store"}
            with self.assertRaisesRegex(ledgerwrite.NotWritten, "neither this run's pass nor"):
                self.write()
        self.assertEqual(len(self.world.comments), 3, "never a comment nobody would read")

    def test_a_job_that_may_not_write_there_fails_or_comments_never_both(self):
        with mock.patch.object(brokerclient, "post", lambda *_a, **_k: (403, {"error": "forbidden"})):
            self.assertEqual(self.write()["id"], 100, "dual, and never told where: GitHub, as before")
            self.cfg.ledger_sources = {NAME: "store"}
            with self.assertRaises(ledgerwrite.NotWritten):
                self.write()
        self.assertEqual(len(self.world.comments), 1)

    def test_a_line_the_store_refuses_fails(self):
        self.world.move("store")
        self.world.judge = lambda line, _i: {"key": line["key"], "result": "refused", "why": "screened"}
        with self.assertRaisesRegex(ledgerwrite.NotWritten, "screened"):
            self.write()


class Tokens(Case):
    def held(self, value: str) -> dict:
        path = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "pass")
        with open(path, "w", encoding="ascii") as handle:
            handle.write(value)
        return {"LEDGER_PASS_FILE": path, "ACTIONS_ID_TOKEN_REQUEST_URL": ""}

    def test_a_job_with_the_runs_pass_writes_with_it_and_asks_for_no_token(self):
        sent, value = [], "p" * 43
        post = self.world.post
        with (mock.patch.dict(os.environ, self.held(value)), mock.patch.object(ledgerwrite, "_IDENTITY", [None]),
              mock.patch.object(brokerclient, "post", lambda broker, path, bearer, body, **kw: (sent.append(bearer()), post(broker, path, bearer, body, **kw))[1])):
            for source in ("dual", "store"):
                self.world.move(source)
                self.write()
        self.assertEqual((set(sent), self.counted()), ({value}, 2))

    def test_a_pass_that_is_none_or_refused_the_comment_until_the_store_alone(self):
        self.world.move("dual")
        with mock.patch.dict(os.environ, self.held("not a pass")), contextlib.redirect_stdout(io.StringIO()) as said:
            self.write()
        self.assertEqual((self.world.log, self.counted()), (["comment"], 1))
        self.assertIn("on GitHub alone", said.getvalue())
        with (mock.patch.dict(os.environ, self.held("p" * 43)), mock.patch.object(brokerclient, "post", lambda *_a, **_k: (403, {"error": "forbidden"})),
              contextlib.redirect_stdout(io.StringIO()) as said):
            self.write()
            self.assertEqual(self.counted(), 2)
            self.assertIn("::warning::", said.getvalue())
            self.cfg.ledger_sources = {NAME: "store"}
            with self.assertRaises(ledgerwrite.NotWritten):
                self.write()

    def test_a_pass_whose_run_is_over_is_told_so(self):
        self.world.move("store")
        self.world.judge = lambda line, _i: {"key": line["key"], "result": "refused", "why": "run_over"}
        with mock.patch.dict(os.environ, self.held("p" * 43)), self.assertRaisesRegex(ledgerwrite.NotWritten, "run_over"):
            self.write()

    def test_the_forge_gives_the_same_token_twice_in_a_second(self):
        given, sent = iter(["a", "a", "a", "b"]), []
        with mock.patch.object(ledgerwrite, "_IDENTITY", [lambda _b: next(given)]):
            sent = [ledgerwrite._token("http://b.test"), ledgerwrite._token("http://b.test")]
        self.assertEqual(sent, ["a", "b"])


class ManyLines(Case):
    """Act writes many lines in one step, and handles a failed one as it does GitHub's refusal."""
    wanted = "dual"

    def test_only_the_first_line_waits_out_a_store_that_is_down(self):
        waited = []
        post = self.world.post

        def noted(*args, wait_for=None, timeout=None, **kw):
            waited.append((wait_for, timeout))
            return post(*args, wait_for=wait_for, **kw)

        self.world.move("dual")
        self.world.store_down = True
        with mock.patch.object(brokerclient, "post", noted), mock.patch.dict(os.environ, {"AGENT_LEDGER_PATIENCE": "40"}), \
                contextlib.redirect_stdout(io.StringIO()), mock.patch.object(ledgerwrite.time, "monotonic", lambda: 1000 + self.world.now):
            for _ in range(3):
                self.write()
            self.assertEqual(waited, [(40, ledgerwrite.TRY_SECONDS)] + [(0, ledgerwrite.SHORT_SECONDS)] * 2, "one short try each, no wait")
            self.world.now += ledgerwrite.QUIET_SECONDS
            self.write()
            self.assertEqual(waited[-1][0], 40, "after a while it is waited for again")
            self.world.store_down = False
            self.write()
            self.world.store_down = True
            ledgerwrite._KNOWN.clear()
            self.write()
        self.assertEqual(waited[-1][0], 40, "and once it has answered")

    def test_a_line_takes_its_time_in_all_whatever_hangs(self):
        """The whole of `append`, with the broker client's own code: GitHub gives an identity token after 3 seconds, and the
        broker hangs until the end of every timeout, from the first ask or only once the line itself is sent."""
        clock, asks, hangs_from = [1000.0], [], [1]

        class Answer(io.BytesIO):
            status = 200

        def opened(request, timeout):
            if request.full_url.startswith("https://t.test"):
                clock[0] += min(3, timeout)
                if timeout < 3:
                    raise TimeoutError("slow")
                return Answer(json.dumps({"value": f"a.b.{int(clock[0] * 1000)}"}).encode())
            asks.append(timeout)
            if len(asks) >= hangs_from[0]:
                clock[0] += timeout
                raise TimeoutError("hangs")
            clock[0] += min(9, timeout)
            return Answer(json.dumps({"schema": 1, "results": [], "interval": {"source": "store", "from": "2026-12-01T00:00:00Z"}, "sources": [
                {"source": "github", "from": None, "to": "2026-12-01T00:00:00Z"}, {"source": "store", "from": "2026-12-01T00:00:00Z", "to": None}]}).encode())

        def sleep(seconds):
            clock[0] += seconds
        self.cfg.ledger_sources = {NAME: "store"}
        with mock.patch.dict(os.environ, {"AGENT_LEDGER_PATIENCE": "40", "ACTIONS_ID_TOKEN_REQUEST_URL": "https://t.test/?a=1", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "x",
                                          "AGENT_BROKER_URL": "http://broker.test:8080"}), mock.patch.object(ledgerwrite, "_IDENTITY", [brokerclient.identity_token]), \
                mock.patch.object(ledgerwrite, "_SENT", [""]), mock.patch.object(brokerclient, "post", REAL_POST), mock.patch.object(brokerclient, "_open", opened), \
                contextlib.redirect_stdout(io.StringIO()), mock.patch.object(brokerclient.time, "monotonic", lambda: clock[0]), mock.patch.object(brokerclient.time, "sleep", sleep), \
                mock.patch.object(REAL_POST, "__defaults__", (None, sleep, *REAL_POST.__defaults__[2:])):
            for first in (1, 2):
                with self.subTest(hangs_from=first):
                    hangs_from[0], ledgerwrite._DOWN[0] = first, None
                    asks.clear()
                    ledgerwrite._KNOWN.clear()
                    taken, tried = [], []
                    for _ in range(3):
                        before = clock[0]
                        with self.assertRaises(ledgerwrite.NotWritten) as raised:
                            self.write()
                        self.assertEqual(raised.exception.maybe, first == 2)
                        taken.append(clock[0] - before)
                        tried.append(len(asks))
                    self.assertGreater(tried[0], first, "the first line does try again")
                    self.assertLessEqual(taken[0], 40 + ledgerwrite.TRY_SECONDS)
                    self.assertLessEqual(max(taken[1:]), ledgerwrite.SHORT_SECONDS)
        self.assertIsNone(brokerclient._BY[0])

    def test_an_answer_cut_short_or_a_broken_one_may_have_kept_the_line(self):
        self.cfg.ledger_sources = {NAME: "store"}
        self.world.move("dual")
        self.world.move("store")
        post = self.world.post
        cut = http.client.IncompleteRead(b"{")
        for status, body, maybe in ((200, {}, True), (502, {"error": "failed"}, True), (403, {"error": "forbidden"}, False), (400, {"error": "refused"}, False),
                                    (200, {"results": []}, True), (200, {"results": [{"result": 7}]}, True), (cut, {}, True),
                                    (200, {"results": [{"result": "refused", "why": "screened"}]}, False)):
            with self.subTest(status=status, body=body):
                def answered(*args, **kw):
                    said = post(*args, **kw)
                    if not args[3]["lines"]:
                        return said
                    if status is cut:
                        raise cut
                    return status, {**said[1], **body} if "results" in body else body
                with mock.patch.object(brokerclient, "post", answered), self.assertRaises(ledgerwrite.NotWritten) as raised:
                    self.write()
                self.assertEqual(raised.exception.maybe, maybe)

    def test_whether_the_store_may_have_kept_a_line_it_never_answered_for(self):
        self.cfg.ledger_sources = {NAME: "store"}
        self.world.move("dual")
        self.world.move("store")
        self.world.before[1] = lambda: setattr(self.world, "store_down", True)
        with self.assertRaises(ledgerwrite.NotWritten) as asked:
            self.write()
        self.assertFalse(asked.exception.maybe, "only the question went")
        self.world.store_down = False
        self.world.asks = 0
        self.world.before = {}
        self.world.after[2] = lambda: (_ for _ in ()).throw(brokerclient.NoToken("the answer was lost"))
        with self.assertRaises(ledgerwrite.NotWritten) as lost:
            self.write()
        self.assertTrue(lost.exception.maybe)
        self.assertEqual(self.counted(), 1, "and it was kept")

    def test_a_line_not_written_is_an_error_every_caller_of_github_handles(self):
        error = ledgerwrite.NotWritten("a line was not written: why")
        self.assertIsInstance(error, GitHubError)
        self.assertFalse(error.maybe)
        self.assertEqual((error.status, error.message, str(error)), (503, "a line was not written: why", "a line was not written: why"))


class OneWay(unittest.TestCase):
    """No script comments on the issue of a ledger that may be the store's alone: its line would be lost there."""

    TITLES = {"github_spend": "ghspend.TITLE", "plan_cost": "plancost.PLAN_COST_TITLE", "waits": "markers.WAITS_TITLE", "schedule_events": "schedevents.TITLE",
              "admin_proposals": "adminrequests.TITLE", "acts": "actrequests.TITLE", "runs": "planner.RUNS_TITLE", "accounts": "planner.ACCOUNTS_TITLE", "reviews": "planner.REVIEWS_TITLE",
              "lead": "leadtickets.TITLE", "tracker": "trackeritems.TITLE", "choices": "choices.TITLE", "triage": "triage.TITLE", "lanes": "triage.LANES_TITLE", "split": "sizecheck.TITLE",
              "keeper": "keeper.TITLE", "unstick": "unstick_mod.TITLE", "grants": "grants_mod.TITLE", "ghost_tickets": "ghosttickets.TITLE", "messages": "ghostmessages.TITLE",
              "experiments": "experiments.TITLE", "quick_trial": "quicktrial.TITLE", "stalls": "stall_mod.TITLE", "security_accepted": "secaccept.TITLE",
              "planted_defects": "defects.TITLE", "findings": "schedroute.FINDINGS_TITLE", "model_trials": "comparison.TITLE", "trials": "ghosttrials.TITLE",
              # One writer for both (agentlib/trackers.py SOURCES).
              "plane": "source.title", "linear": "source.title"}

    def test_every_ledger_that_may_go_to_the_store_is_written_by_append(self):
        self.assertEqual(set(self.TITLES), set(ledgerstore.MOVABLE), "a ledger more: name it here")
        scripts = pathlib.Path(__file__).resolve().parent.parent / "scripts"
        seen = {name: 0 for name in ledgerstore.MOVABLE}
        for path in sorted(scripts.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            for name in ledgerstore.MOVABLE:
                title = self.TITLES[name]
                short = title.split(".", 1)[1]
                self.assertIsNone(re.search(rf"(?:state_issue|titled_issue)\([^\n]*\b(?:{re.escape(title)}|{short if short not in ('TITLE', 'title') else re.escape(title)})\b", text),
                                  f"{path.name} takes the {name} ledger's issue to comment on it: ledgerwrite.append is the one way")
                seen[name] += len(re.findall(rf"(?:ledgerwrite\.append|self\.keyed_line|self\.line)\([^\n]*\b{re.escape(title)}\b", text))
        self.assertTrue(all(seen.values()), seen)

    def test_the_reviews_ledger_too_before_it_may(self):
        """Its lines in a work or review run."""
        scripts = pathlib.Path(__file__).resolve().parent.parent / "scripts"
        for name in ("work.py", "review.py"):
            text = (scripts / name).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"control\.comment\(|state_issue\([^\n]*REVIEWS_TITLE", name)
            written = re.findall(r"ledgerwrite\.append\(control, cfg, planner\.REVIEWS_TITLE,", text)
            self.assertGreaterEqual(len(written), 4, name)


class TheStatusStep(unittest.TestCase):
    def test_its_lines_can_go_to_the_store(self):
        """2026-12-23, the first round with Findings on `dual`: "written on GitHub alone here: this job has neither this run's
        pass nor a right to an identity token". It had the right, and never said how to ask. It writes Tracker and Grants too."""
        import status
        seen = []

        def writes(*_args):
            asked = ledgerwrite.bearer("http://broker.test:8080")
            seen.append(asked and asked())

        with tempfile.TemporaryDirectory() as folder:
            plan = os.path.join(folder, "plan.json")
            with open(plan, "w", encoding="utf-8") as handle:
                handle.write("{}")
            with (mock.patch.dict(os.environ, {"ACTIONS_ID_TOKEN_REQUEST_URL": "http://token.test"}), mock.patch.object(ledgerwrite, "_IDENTITY", [None]),
                  mock.patch.object(brokerclient, "identity_token", side_effect=["one", "two"]), mock.patch.object(status, "acts_on_digests"),
                  mock.patch.object(status, "findings_ledger", writes), mock.patch.object(status, "capped_items", writes),
                  mock.patch.object(status.config, "load", side_effect=RuntimeError("stop here")), contextlib.redirect_stdout(io.StringIO())):
                self.assertEqual(status.update(plan), 0)
        self.assertEqual(seen, ["one", "two"])


if __name__ == "__main__":
    unittest.main()
