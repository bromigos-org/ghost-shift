"""The Runs and Accounts ledgers when the store holds them (docs/sessions.md,
"The store as the ledgers' record").

What these tests hold:

  * a line of either that is written nowhere is an error in the job's log and
    fails the run afterwards, naming the ledger; one of another ledger, or one
    that was written, does not (`Lost`);
  * the words for people under a Runs line's marker never read as a field, so
    the store takes the line (`Words`);
  * a job without the ledger's copy says a start by hand once more rather than
    not at all (tests/test_starts.py), and the ChatGPT plan's reading crosses
    from the review job checked (`PlanReading`);
  * no script writes either ledger but by the one path, and a cache is not built
    when the line that says so is lost (`Writers`);
  * the copy to the store never sends back a line the store alone has, and the
    day's whole comparison reads GitHub (`Copy`).
"""

import contextlib
import http.client
import io
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import test_ledger_write as writes

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sessions"))

import ledger_lost  # noqa: E402
import repo_cache_rebuild  # noqa: E402
import review  # noqa: E402
import sandbox_lookup  # noqa: E402
import session_tick  # noqa: E402
import work  # noqa: E402
from agentlib import config, controlreads, ledgerread, ledgerstore, ledgerwrite, planner, runtime  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402

RUN_LINE = "<!-- agent-run kind=refund repo=app issue=7 epoch=1 run=11 -->\napp#7: this start does not count"


class Lost(writes.Case):
    wanted = "store"

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.output = os.path.join(folder.name, "output")
        self.enterContext(mock.patch.dict(os.environ, {"RUNNER_TEMP": folder.name, "GITHUB_OUTPUT": self.output}))
        self.cfg.ledger_sources = {"runs": "store", "accounts": "store", "github_spend": "store"}

    def write(self, title, line=RUN_LINE):
        with contextlib.redirect_stdout(io.StringIO()) as said, contextlib.suppress(ledgerwrite.NotWritten):
            ledgerwrite.append(None, self.cfg, title, line)
        return said.getvalue()

    def out(self) -> str:
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ledger_lost.main(["out"]), 0)
        with open(self.output, encoding="utf-8") as handle:
            return handle.read()

    def test_a_line_written_nowhere_is_said_and_handed_on_once(self):
        self.world.store_down = True
        for _ in range(2):
            self.assertRegex(self.write("Runs"), r"(?m)^::error::")
        self.assertRegex(self.write("Accounts", "account 1 usage x run=11"), r"(?m)^::error::")
        self.assertEqual(ledgerwrite.lost(), ["runs", "accounts"])
        self.assertIn("runs accounts", self.out())

    def test_another_ledger_s_or_a_written_one_is_not(self):
        self.world.store_down = True
        self.assertNotIn("::error::", self.write("GitHub spend", writes.LINE))
        self.world.store_down, ledgerwrite._DOWN[0] = False, None
        self.world.move("dual")
        self.world.move("store")
        self.assertNotIn("::error::", self.write("Runs", RUN_LINE + ", said run=99"))
        self.assertEqual([line["body"] for line in self.world.kept.values()], [RUN_LINE + ", said run:99"], "in the words the store takes")
        self.assertEqual(ledgerwrite.lost(), [])
        self.assertIn("lost", self.out())

    def test_what_an_earlier_try_wrote_in_other_words_is_not_lost(self):
        self.world.move("dual")
        self.world.move("store")
        for line in (RUN_LINE, RUN_LINE + " after all"):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(ledgerwrite.NotWritten):
                ledgerwrite.append(None, self.cfg, "Runs", line, once="refund of start 7")
        self.assertEqual((ledgerwrite.lost(), len(self.world.kept)), ([], 1))

    def test_a_comment_github_refuses_is_a_lost_line_once_the_ledger_is_named(self):
        self.world.github_down = True
        self.cfg.ledger_sources = {"runs": "github"}
        self.assertRegex(self.failing("Runs"), r"(?m)^::error::a line of the Runs ledger was not written: GitHub answered 502")
        self.assertEqual(ledgerwrite.lost(), ["runs"])
        self.assertNotIn("::error::", self.failing("Accounts"), "not named: as before, its caller says so")
        self.assertEqual(ledgerwrite.lost(), ["runs"])

    def test_an_answer_that_cannot_be_read_is_heard_as_a_refusal_is(self):
        for error in (OSError("the connection ended"), http.client.IncompleteRead(b"x"), ValueError("not JSON"), KeyError("id"), TypeError("null"), AttributeError("get"),
                      OverflowError("1e999")):
            with mock.patch.object(ledgerwrite, "_append", side_effect=error), self.assertRaises(ledgerwrite.NotWritten) as raised:
                ledgerwrite.append(None, self.cfg, "Runs", RUN_LINE)
            self.assertTrue(raised.exception.maybe)

    def test_a_line_the_store_kept_under_no_number_or_another_key_may_be_there(self):
        """Not a success, and nothing a second line may be written for."""
        self.world.move("dual")
        self.world.move("store")
        real = ledgerwrite._send
        for word in ("kept", "duplicate"):
            for wrong in ({"seq": None}, {"seq": float("inf")}, {"seq": 0}, {"seq": True}, {"seq": "4"}, {"key": "st-" + "0" * 32}, {"key": None}):
                def send(ledger, lines, *rest):
                    answer = real(ledger, lines, *rest)
                    return dict(answer, results=[{**answer["results"][0], "result": word, **wrong}]) if lines else answer
                with mock.patch.object(ledgerwrite, "_send", send), contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ledgerwrite.NotWritten) as raised:
                    ledgerwrite.append(None, self.cfg, "Runs", RUN_LINE)
                self.assertTrue(raised.exception.maybe, (word, wrong))
        self.assertEqual(ledgerwrite.lost(), ["runs"])

    def test_a_line_the_run_must_fail_for_fails_it_whether_or_not_the_ledger_is_named(self):
        with contextlib.redirect_stdout(io.StringIO()):
            ledgerwrite.fail_after("Accounts", "a limit")
        self.assertEqual(ledgerwrite.lost(), ["accounts"])

    def failing(self, title) -> str:
        with contextlib.redirect_stdout(io.StringIO()) as said, self.assertRaises(GitHubError):
            ledgerwrite.append(None, self.cfg, title, RUN_LINE)
        return said.getvalue()

    def test_a_line_that_is_written_once_whoever_writes_it_again(self):
        self.world.move("dual")
        self.world.move("store")
        for once in ("hand work 11", "hand work 11", "hand work 12"):
            ledgerwrite.append(None, self.cfg, "Runs", RUN_LINE, once=once)
        self.assertEqual(len(self.world.kept), 2)
        for _ in range(2):
            ledgerwrite.append(None, self.cfg, "Runs", RUN_LINE)
        self.assertEqual(len(self.world.kept), 4, "two lines that say the same are two")

    def test_the_caller_still_hears_of_it(self):
        self.world.store_down = True
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(GitHubError):
            ledgerwrite.append(None, self.cfg, "Runs", RUN_LINE)

    def test_the_job_after_it_fails_and_names_them(self):
        for lost, words in (("runs accounts", "Runs and Accounts"), ("accounts", "of the Accounts ledger"), ("x; echo", "(unnamed)"), ("", "(unnamed)")):
            with mock.patch.dict(os.environ, {"LOST": lost}), contextlib.redirect_stdout(io.StringIO()) as said:
                self.assertEqual(ledger_lost.main(["fail"]), 1)
            self.assertIn(words, said.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ledger_lost.main([]), 2)

    def test_without_a_note_none_is_lost_and_one_that_does_not_say_is_all_of_them(self):
        self.assertEqual(ledgerwrite.lost(), [])
        path = os.path.join(os.environ["RUNNER_TEMP"], ledgerwrite.LOST_FILE)
        for said in (b"\xff\xfe", b"", b"ru"):
            with open(path, "wb") as handle:
                handle.write(said)
            self.assertEqual(ledgerwrite.lost(), ["runs", "accounts"], said)
        os.unlink(path)
        os.mkdir(path)
        self.assertEqual(ledgerwrite.lost(), ["runs", "accounts"], "there, and not to be read")

    def test_a_note_that_could_not_be_made_is_made_at_the_step_s_end(self):
        """No room even for an empty one: once more when the step ends; still none, and the job's last word fails the job itself."""
        real, room = open, [False]

        def full(path, mode="r", **kwargs):
            if "a" in mode and not room[0]:
                raise OSError(28, "No space left on device")
            return real(path, mode, **kwargs)
        with mock.patch("builtins.open", full), mock.patch.object(ledgerwrite.atexit, "register") as later, contextlib.redirect_stdout(io.StringIO()):
            ledgerwrite.fail_after("Runs", "a line")
            self.assertEqual(ledgerwrite.lost(), [])
            with self.assertRaises(OSError):
                ledger_lost.main(["out"])
            room[0] = True
            ((again, *given),) = [call.args for call in later.call_args_list]
            again(*given)
        self.assertEqual(ledgerwrite.lost(), ["runs"])

    def test_a_note_the_disk_had_no_room_for_still_fails_the_run(self):
        real = open

        def full(path, mode="r", **kwargs):
            handle = real(path, mode, **kwargs)
            if "a" in mode:
                handle.close()
                raise OSError(28, "No space left on device")
            return handle
        with mock.patch("builtins.open", full), contextlib.redirect_stdout(io.StringIO()) as said:
            ledgerwrite.fail_after("Runs", "a line")
        self.assertIn("could not be noted", said.getvalue())
        self.assertEqual(ledgerwrite.lost(), ["runs", "accounts"])


class Words(unittest.TestCase):
    def test_a_quoted_field_under_the_marker_is_none_and_the_marker_stays(self):
        line = RUN_LINE + "\nthe job said run=99 and posted=5, prerun=3\n<!-- agent-start nonce=x run=11 -->"
        said = ledgerwrite._said("runs", line)
        self.assertEqual(said.split("\n"), [*RUN_LINE.split("\n"), "the job said run:99 and posted:5, prerun=3", "<!-- agent-start nonce=x run=11 -->"])
        self.assertEqual(ledgerwrite._said("accounts", line), line)
        self.assertEqual(ledgerwrite._said("runs", RUN_LINE), RUN_LINE)

    def test_the_store_takes_what_it_would_have_refused(self):
        import sessions
        line = RUN_LINE + "\nthe job said run=99"
        self.assertEqual((sessions._writer_field(line, 11), sessions._writer_field(ledgerwrite._said("runs", line), 11)), ("wrong_writer", ""))


    def test_the_store_takes_every_field_a_writer_of_ours_names(self):
        """A parked line's `sha256=` was one it did not take (found in review): the work it kept would never be resumed."""
        import sessions
        scripts = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "agentlib")
        names = set()
        for name in ("markers.py", "starts.py"):
            with open(os.path.join(scripts, name), encoding="utf-8") as handle:
                names.update(re.findall(r"[ \"']([A-Za-z0-9_-]+)=\{", handle.read()))
        self.assertLessEqual({"sha256", "run", "archive", "epoch"}, names)
        line = "<!-- agent-parked " + " ".join(f"{name}=x" for name in sorted(names - {"run", "posted"})) + " run=11 -->\nwords"
        self.assertEqual(sessions._writer_field(line, 11), "")
        for bad in ("256sha=x", "Sha=x", "sha-256=x", "sha256"):
            self.assertEqual(sessions._writer_field(line.replace("sha256=x", bad), 11), "no_writer_field", bad)


class PlanReading(unittest.TestCase):
    """The review job runs a model, so it may not write; `finish` writes its reading (work.py `note_plan_reading`)."""

    def written(self, text: str) -> list:
        lines = []
        with mock.patch.object(ledgerwrite, "append", lambda _gh, _cfg, base, line, body="": lines.append((base, line))), \
                mock.patch.object(runtime, "run_id", return_value=11), contextlib.redirect_stdout(io.StringIO()):
            work.note_plan_reading(None, None, text)
        return lines

    def test_a_reading_is_account_0_s_line(self):
        soon = datetime.now(timezone.utc) + timedelta(hours=2)
        windows = [{"window": "five_hour", "utilization": 0.3, "resets_at": int(soon.timestamp()), "status": "allowed"}, {"window": "run=99", "utilization": 5}]
        ((title, line),) = self.written(json.dumps(windows))
        self.assertEqual((title, line), (planner.ACCOUNTS_TITLE, "\n".join(review.plan_lines(windows, 11))))
        self.assertRegex(line, r"\Aaccount 0 [^\n]*run=11[^\n]*\Z", "what is no reading is left out")

    def test_nothing_or_what_is_no_reading_writes_nothing(self):
        for text in ("", "{", "null", "[]", "{}", '"x"', '{"five_hour": "run=99"}', "[1]", '[{"window": "x"}]', "[" * 100000,
                     '[{"window": "five_hour", "utilization": 1' + "0" * 400 + ', "resets_at": 1' + "0" * 400 + ', "status": "allowed"}]'):
            self.assertEqual(self.written(text), [], text)


class Writers(unittest.TestCase):
    """Every writer of the two ledgers goes through ledgerwrite.append, and what a lost line was to hold back does not happen."""

    def test_nothing_comments_on_either_ledger_by_itself(self):
        scripts = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
        found = []
        for folder, _folders, files in os.walk(scripts):
            for name in files:
                if name.endswith(".py"):
                    with open(os.path.join(folder, name), encoding="utf-8") as handle:
                        if re.search(r"\b(RUNS_BODY|ACCOUNTS_BODY)\b", handle.read()):
                            found.append(name)
        self.assertEqual(sorted(found), ["ledgerwrite.py", "markers.py"], "who makes the month's issue would comment on it")

    def test_a_cache_is_not_built_when_its_line_is_not_kept(self):
        """The line is what stops the next run from building it too."""
        entry = {"ecosystem": "go", "dir": ".", "arch": "amd64", "key": "a" * 64}
        for module, reader in ((repo_cache_rebuild, repo_cache_rebuild.repocache), (sandbox_lookup, sandbox_lookup.sandboxsnap)):
            control = mock.Mock()
            with mock.patch.object(reader, "read_announcement", return_value={"repo": "app", "missing": [entry]}), mock.patch.object(module, "to_build", return_value=[entry]), \
                    mock.patch.object(runtime, "ledger_comments", return_value=[]), mock.patch.object(ledgerwrite, "append", side_effect=ledgerwrite.NotWritten("no store")) as append:
                with self.assertRaises(ledgerwrite.NotWritten):
                    module.rebuild(control, mock.Mock(), "x", "lane-amd64", "main", datetime(2026, 12, 22, tzinfo=timezone.utc), 4242)
                self.assertEqual((append.call_count, control.dispatch.call_count), (1, 0), module.__name__)
                append.side_effect = None
                self.assertEqual(module.rebuild(control, mock.Mock(), "x", "lane-amd64", "main", datetime(2026, 12, 22, tzinfo=timezone.utc), 4242), [entry])
                self.assertEqual((append.call_args.args[2], control.dispatch.call_count), ("Runs", 1), module.__name__)

    def test_both_read_the_run_s_own_copy_of_the_ledger(self):
        for module, argv, environ in ((repo_cache_rebuild, (), {"REPO_CACHE": "x"}), (sandbox_lookup, (["sandbox_lookup.py", "rebuild"],), {"SANDBOX_SNAPSHOT": "x"})):
            with mock.patch.dict(os.environ, {**environ, "LEDGERS_FILE": "/x/ledgers.json", "LEDGERS_SHA256": "b" * 64, "GITHUB_RUN_ID": "4242"}), \
                    mock.patch.object(module, "rebuild", side_effect=GitHubError(503, "GET", "x", "no copy")), mock.patch.object(controlreads, "from_env"), \
                    mock.patch.object(config, "load"), mock.patch.object(ledgerread, "remember") as remember, mock.patch.object(ledgerread, "forget") as forget, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(module.main(*argv), 0, "a warning, never a failed job")
            remember.assert_called_once_with("/x/ledgers.json", 4242, job="ledgers_publish", sha256="b" * 64)
            forget.assert_called_once_with()


class Copy(unittest.TestCase):
    def test_a_line_the_store_alone_has_is_no_comment(self):
        comment = {"id": 5, "body": RUN_LINE, "created_at": "2026-11-27T10:00:00Z", "user": {"login": ACTIONS_BOT}}
        found = ledgerstore.mirror_lines([comment, {**comment, "id": ledgerstore.DIRECT_ID_BASE}, {**comment, "id": ledgerstore.DIRECT_ID_BASE + 7}])
        self.assertEqual([line["key"] for line in found], ["gh-5"])

    def test_a_moved_ledger_s_whole_comparison_reads_github(self):
        """`Reader.comments` takes a moved ledger from the store: compared with that, the store would always match itself."""
        for moved, hour, backfill, whole in ((True, session_tick.WHOLE_READ_HOUR_UTC, False, True), (True, session_tick.WHOLE_READ_HOUR_UTC + 1, False, False),
                                             (True, session_tick.WHOLE_READ_HOUR_UTC + 1, True, True), (False, session_tick.WHOLE_READ_HOUR_UTC, False, False)):
            reader = mock.Mock(cfg=mock.Mock(ledger_sources={"runs": "dual"} if moved else {}), now=datetime(2026, 12, 22, hour, 5, tzinfo=timezone.utc), backfill=backfill,
                               failed={"Runs"}, whole=backfill or hour == session_tick.WHOLE_READ_HOUR_UTC, unlike={})
            session_tick.copy_ledger(reader, "http://broker.test", "runs")
            self.assertEqual((reader.comments_since.called, reader.comments.called), (whole, not whole), (moved, hour, backfill))
            if whole:
                self.assertEqual(reader.comments_since.call_args.args[1], datetime(2026, 11, 1, tzinfo=timezone.utc), "from the start of its oldest month")

    def test_the_two_bases_are_one(self):
        import sessions
        self.assertEqual(ledgerstore.DIRECT_ID_BASE, sessions.DIRECT_ID_BASE)


if __name__ == "__main__":
    unittest.main()
