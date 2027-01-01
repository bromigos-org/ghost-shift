"""The check before hand-in (agentlib/handincheck.py; docs/how-it-works.md,
"The check before hand-in").

On 24 December 2026, 38 of about 222 runs finished work that could not be
handed in. control#5037 handed in a commit already sent back four times, each
run told only to carry its kept work onto main; three tickets in public
repositories held a private word the writer learned of only after its run.
Now the writer is told once, while its session is still there: which commit
was sent back and why, or which commit, file and line holds a word that may
not be published, never the word. The guards stay as they are.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
import work
from agentlib import config, continuation as C, handincheck, markers, publicguard

TERMS = ("Blue Harbor", "zephyr.example", "duskwire")
PATTERNS = (r"(?i)\bquill\.example\b",)
# A private network address, put together here so this file holds none.
PRIVATE_IP = ".".join(("10", "1", "2", "3"))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def words():
    return handincheck.Words(TERMS, PATTERNS, "acme", ("agents",))


def git(*args, cwd, ends=(0,)):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": cwd, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@x", "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@x"}
    done = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
    if done.returncode not in ends:
        raise AssertionError(f"git {args[0]} ended {done.returncode}: {done.stderr.strip()}")
    return done.stdout.strip()


class TheWords(unittest.TestCase):
    SAMPLES = ("see blue-harbor now", "blueharbor", "Blue Harbor!", "blue_harbor", "blueharbors", "x zephyr.example y", "myzephyr.example",
               "DUSKWIRE", "duskwires", f"on {PRIVATE_IP} here", "control#12", "acme/agents", "quill.example", "fine text", "", "dusk wire")

    def test_they_match_as_the_public_guard_does(self):
        guard = type("C", (), {"public_terms": TERMS, "public_patterns": PATTERNS, "org": "acme"})()
        for text in self.SAMPLES:
            with self.subTest(text=text):
                self.assertEqual(words().hit(text), bool(publicguard.find(guard, text, private_repos=("agents",))))

    def test_no_word_is_held_as_text(self):
        held = words()
        seen = json.dumps({k: repr(v) for k, v in vars(held).items()}).lower()
        for term in TERMS:
            self.assertNotIn(term.lower(), seen)
            self.assertNotIn(term.lower().replace(" ", ""), seen)


class TheCopyOfBusinessYml(unittest.TestCase):
    """The lists go; nothing else does. A small file of its own: the public copy's business.yml has no words to take
    out (our own file's case is in tests/test_this_business.py)."""

    SMALL = """org: acme
public_guard:
  compare_code: true
  terms:
    - blue harbor     # a place
    # a comment in between

    - duskwire
  sites: [www]
  patterns:
      - '(?i)\\bquill\\.example\\b'
      - 'zz'
  notes: kept
other:
  terms:
    - stays
"""
    AFTER = """org: acme
public_guard:
  compare_code: true
  terms: []
  sites: [www]
  patterns: []
  notes: kept
other:
  terms:
    - stays
"""

    def scrubbed(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "business.yml")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            self.assertTrue(handincheck.scrub(path))
            with open(path, encoding="utf-8") as handle:
                return handle.read()

    def test_the_words_go_and_nothing_else_changes(self):
        self.assertEqual(self.scrubbed(self.SMALL), self.AFTER)

    def test_an_already_empty_list_stays_as_it_is(self):
        text = "org: acme\npublic_guard:\n  terms: []\n  patterns:\n    - 'zz'\nnext: 1\n"
        self.assertEqual(self.scrubbed(text), "org: acme\npublic_guard:\n  terms: []\n  patterns: []\nnext: 1\n")

    def test_a_file_that_cannot_be_read_is_left(self):
        self.assertFalse(handincheck.scrub(os.path.join(tempfile.gettempdir(), "no-such-dir-handin", "business.yml")))


class SentBack(unittest.TestCase):
    SENT = {"head": "a" * 40, "why": "no change since commit aaaaaaaaaaaa was sent back (standins, 2026-12-24 19:17 UTC): ... "
                                     "Still open: [new] A test that cannot fail: `tests/test_x.py:106`"}

    def test_the_same_commit_handed_in_is_told(self):
        found = handincheck.unchanged("a" * 40, self.SENT)
        text = handincheck.message(found)
        self.assertIn("A test that cannot fail", text)
        self.assertIn("does not test or review the same commit again", text)
        self.assertIn(handincheck.ENDED_ON_PURPOSE, text)

    def test_a_new_commit_or_nothing_sent_back_is_not(self):
        self.assertIsNone(handincheck.unchanged("b" * 40, self.SENT))
        self.assertIsNone(handincheck.unchanged("a" * 40, None))


class PrivateWord(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.repo, self.out = os.path.join(self.dir, "repo"), os.path.join(self.dir, "out")
        os.makedirs(self.repo)
        os.makedirs(self.out)
        git("init", "-q", "-b", "main", cwd=self.repo)
        self.write("README.md", "hello\n")
        self.base = self.commit("base")

    def write(self, name, text):
        with open(os.path.join(self.repo, name), "w", encoding="utf-8") as handle:
            handle.write(text)

    def commit(self, message):
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", message, cwd=self.repo)
        return git("rev-parse", "HEAD", cwd=self.repo)

    def found(self):
        head = git("rev-parse", "HEAD", cwd=self.repo)
        return handincheck.private(words(), os.path.join(self.repo, ".git"), head, self.base, self.out)

    def test_a_commit_that_brought_one_is_named_with_its_file_line_and_the_way_out(self):
        self.write("README.md", "hello\nthe duskwire box\n")
        bad = self.commit("one")
        self.write("README.md", "hello\nthe box\n")
        self.commit("taken out again")
        found = self.found()
        self.assertEqual((found["commit"], found["path"], found["line"], found["parent"]), (bad, "README.md", 2, self.base))
        text = handincheck.message(found)
        self.assertIn(f"commit {bad[:12]}, file README.md, line 2", text)
        self.assertIn(f"git reset --soft {self.base}", text)
        self.assertNotIn("duskwire", text.lower())

    def test_the_published_texts_are_read_too(self):
        self.write("README.md", "hello\nfine\n")
        self.commit("fine")
        with open(os.path.join(self.out, "pr-body.md"), "w", encoding="utf-8") as handle:
            handle.write("Tested on\nthe Blue Harbor rack\n")
        found = self.found()
        self.assertEqual((found["out"], found["line"]), ("pr-body.md", 2))
        self.assertNotIn("harbor", handincheck.message(found).lower())

    def test_a_clean_change_passes(self):
        self.write("README.md", "hello\nfine\n")
        self.commit("fine")
        self.assertIsNone(self.found())


class TheSession(unittest.TestCase):
    """session_writer runs it after the other checks, once."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name, value in (("restore_session", lambda inputs, home, checkout, harness, importer: ("", "first_round")),
                            ("save_session", lambda inputs, home, checkout, session_id, token, harness, exporter: "yes"),
                            ("contract_precheck", lambda checkout, out_dir, deadline, **_: None)):
            patcher = mock.patch.object(work, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_writer(self, check, stop_file="", base=None):
        texts = []
        if stop_file:
            open(os.path.join(self.dir.name, stop_file), "w").close()

        def call(text, resume="", timeout_s=None):
            texts.append((text, resume))
            return {"ok": True, "turns": 2, "session_id": f"id{len(texts)}", "subtype": "success"}
        keep = (C.Todos(), self.dir.name, time.time() + 3600, lambda: False, base, None, check)
        result, _writer = work.session_writer({"round": 1}, "claude", call, "prompt", "/checkout", "t", keep=keep)
        return texts, result["continuation"]

    def test_a_finding_goes_back_once(self):
        found = handincheck.unchanged("a" * 40, SentBack.SENT)
        texts, record = self.run_writer(lambda: found)
        self.assertEqual([resume for _t, resume in texts], ["", "id1"])
        self.assertIn("same commit an earlier run already sent back", texts[1][0])
        self.assertEqual((record["handin"], record["handin_kind"], record["handin_turns"]), ("resumed", "unchanged", 2))

    def test_nothing_found_ends_the_run(self):
        texts, record = self.run_writer(lambda: None)
        self.assertEqual((len(texts), record["handin"]), (1, "clean"))

    def test_the_checks_send_one_session_on_twice_at_most_between_them(self):
        """2026-12-24, with control#6270: the hand-over file's check, this one, the contract's and the tests-on-the-base
        check could send one session on five times. Two, between them (continuation.Budget)."""
        found = handincheck.unchanged("a" * 40, SentBack.SENT)
        failing = {"n": 1, "check": "true", "pass": "exit 0", "exit": 1, "output": "no"}
        with mock.patch.object(work, "contract_precheck", lambda checkout, out_dir, deadline, **_: failing):
            texts, record = self.run_writer(lambda: found, base=lambda: {"command": "t", "output": "OK", "reverted": ["a.py"]})
        self.assertEqual(len(texts), 1 + C.MAX_CHECK_TURNS)
        self.assertEqual((record["handin"], record["contract_precheck"], record["selfcheck"]), ("resumed", "resumed", "capped"))

    def test_a_writer_that_stopped_on_purpose_is_left_alone(self):
        texts, record = self.run_writer(lambda: {"kind": "unchanged", "head": "a" * 40, "why": "x"}, stop_file="blocked.md")
        self.assertEqual(len(texts), 1)
        self.assertNotEqual(record["handin"], "resumed")


class KeptWorkSentBack(unittest.TestCase):
    """control#5037: kept "awaiting review" after its own stand-in send-back, so every resume was told only to carry it on."""

    HEAD, BASE = "b314b7fda46ca978ee3d07b5c9cfaefaf00a37ec", "195f6fd31e513d87cefddccd4c1fe21d19f0c7a9"

    def line(self, error, verdict, at, reason):
        marker = (f"<!-- agent-review repo=agents issue=5037 verdict={verdict} risk=medium sha={self.HEAD} base={self.BASE} error={error} "
                  f"run=51641804772 round=1 writer=claude -->")
        return {"user": {"login": work.ACTIONS_BOT}, "created_at": at, "updated_at": at,
                "body": f"{marker}\nagents, issue #5037, commit {self.HEAD[:12]}: x (engine {error})\n- {reason}"}

    def record(self, comments):
        values = {"HANDOFF_SHA256": "e" * 64, "VERIFIED_HEAD": self.HEAD, "BASE_SHA": self.BASE}
        env = lambda name, default="": values.get(name, default)  # noqa: E731
        inputs = {"repo": "agents", "issue": 5037, "attempt": 1, "mode": "new", "round": 1, "subject": ""}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(work.runtime, "ledger_comments", lambda *a, **k: comments), \
                mock.patch.object(work.runtime, "run_id", lambda: 51641804772), \
                mock.patch.object(work, "reviews_used", lambda *a, **k: None), \
                mock.patch.object(work, "prior_of", lambda inputs: None), \
                mock.patch.object(work, "temp", lambda *parts: os.path.join(tmp, *parts)):
            return work.keep_record(SimpleCfg(), "control", None, inputs, env, {"acceptance.md": os.path.join(tmp, "none")}, pending=True)

    def test_a_head_sent_back_is_not_awaiting_review_and_keeps_its_finding(self):
        record = self.record([self.line("standins", "request_changes", "2026-12-24T19:17:31Z", "[new] A test that cannot fail: tests/x.py:106"),
                              self.line("engine", "unavailable", "2026-12-24T19:38:00Z", "no gate model could serve")])
        self.assertFalse(record["pending_review"])
        self.assertTrue(any("A test that cannot fail" in text for _state, text in record["findings"]))

    def test_a_head_nobody_sent_back_still_awaits_review(self):
        record = self.record([self.line("engine", "unavailable", "2026-12-24T19:38:00Z", "no gate model could serve")])
        self.assertTrue(record["pending_review"])


class EndingOnPurpose(unittest.TestCase):
    """An unchanged commit the writer explained ends as a stop with its reason, for the Lead, never "no change since"."""

    def taken(self, **files):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        out = {}
        for name, text in files.items():
            path = os.path.join(tmp, name.replace("_", "-") + ".md")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            out[name.replace("_", "-") + ".md"] = path
        return out

    REASON = f"{markers.UNCHANGED_SENDBACK} 8f98e19be7fa was sent back (gate, 2026-12-24 22:40 UTC): the same commit is not tested or reviewed again."

    def test_its_note_is_the_reason(self):
        taken = self.taken(note="The finding is about the pull request's text; no commit can answer it.")
        self.assertIn("pull request's text", work.unchanged_on_purpose("refused", self.REASON, "success", taken))
        self.assertIn("Lead", work.unchanged_on_purpose("refused", self.REASON, "success", self.taken(no_pr="A question for the Lead.")))

    def test_without_a_note_or_for_another_refusal_nothing_changes(self):
        self.assertEqual(work.unchanged_on_purpose("refused", self.REASON, "success", {}), "")
        self.assertEqual(work.unchanged_on_purpose("refused", "the change adds a private term", "success", self.taken(note="x")), "")
        self.assertEqual(work.unchanged_on_purpose("review", self.REASON, "success", self.taken(note="x")), "")


@dataclasses.dataclass
class SimpleCfg:
    control_repo: str = "agents"


if __name__ == "__main__":
    unittest.main()


import test_act_and_work as aw  # noqa: E402


class TheRunJobsGuardsKeepTheWords(aw.WorkRun):
    """The words leave business.yml's copy, never the job's settings: every guard the run job asks reads them there
    (restore_before's `brought_refused`, `not_open`). A guard asked with emptied settings would let earlier work with a
    private word back in."""

    def setUp(self):
        super().setUp()
        whole = dataclasses.replace(fx.cfg(clone_depth=3), public_terms=TERMS, public_patterns=PATTERNS)
        patcher = mock.patch.object(work.config, "load", lambda path=None: whole)
        patcher.start()
        self.addCleanup(patcher.stop)
        with open(os.path.join(self.tmp.name, "agent-area", work.OPENED_FILE), "w", encoding="utf-8") as handle:
            json.dump({"opened": [], "published": True}, handle)
        control = os.path.join(self.tmp.name, "agent-area", "control")
        os.makedirs(control, exist_ok=True)
        shutil.copy(os.path.join(ROOT, "business.yml"), os.path.join(control, "business.yml"))

    def test_every_guard_the_run_job_asks_gets_the_words(self):
        asked = []
        real_find, real_restore, real_open = publicguard.find, work.restore_before, work.not_open

        def find(cfg, *texts, **more):
            if isinstance(cfg, config.Config):
                asked.append(("publicguard.find", tuple(cfg.public_terms)))
            return real_find(cfg, *texts, **more)

        def restore(cfg, *rest, **more):
            asked.append(("restore_before", tuple(cfg.public_terms)))
            return real_restore(cfg, *rest, **more)

        def shut(cfg, *rest, **more):
            asked.append(("not_open", tuple(cfg.public_terms)))
            return real_open(cfg, *rest, **more)
        with mock.patch.object(publicguard, "find", find), mock.patch.object(work, "restore_before", restore), \
                mock.patch.object(work, "not_open", shut):
            code, _report = self.run_step()
        self.assertEqual(code, 0)
        self.assertEqual({name for name, _terms in asked} >= {"restore_before", "not_open"}, True, asked)
        self.assertEqual([name for name, terms in asked if terms != TERMS], [], "a guard got the words emptied")
        copy = config.parse(open(os.path.join(self.tmp.name, "agent-area", "control", "business.yml"), encoding="utf-8").read())
        self.assertEqual((copy.public_terms, copy.public_patterns), ((), ()), "and the copy the writer could read has none")

    def test_both_checks_get_the_default_branch_as_prepare_made_it(self):
        """control#5431. Read before the writer: a ref it moves, here onto its own commit, hides nothing of its own."""
        repo, told = os.path.join(self.tmp.name, "agent-area", "repo"), []
        git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=repo)
        main = git("rev-parse", "HEAD", cwd=repo)
        with open(os.path.join(self.tmp.name, "agent-area", work.OPENED_FILE), "w", encoding="utf-8") as handle:
            json.dump({"opened": [], "published": True, "default_branch": "main"}, handle)

        def writer(*_args, keep=None, **_more):
            git("commit", "-q", "--allow-empty", "-m", "own", cwd=repo)
            git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=repo)
            keep[-2]()
            return ({**self.result, "continuation": {"continued": 0, "continue_stopped": "no_open_todos", "continue_turns": 0,
                                                     "handin": "resumed", "handin_kind": "credential", "handin_turns": 2}},
                    {"state": "cold", "why": "first_round", "saved": "no"})

        def asked(kind):
            return lambda _finder, _git_dir, head, _base, _out, main="": told.append((kind, head != main, main))
        with mock.patch.object(work, "session_writer", writer), mock.patch.object(handincheck, "credential", asked("credential")), \
                mock.patch.object(handincheck, "private", asked("private")):
            _code, report = self.run_step(BASE_SHA=main)
        self.assertEqual(told, [("credential", True, main), ("private", True, main)])
        self.assertEqual((report["handin"], report["handin_kind"], report["handin_turns"]), ("resumed", "credential", 2),
                         "in the run's record, open todos or not")


    def test_the_job_asks_for_files_handed_over_that_it_may_change(self):
        """agentlib/handincheck.py `own_files`, from what the prepare job wrote down; and in the run's record."""
        with open(os.path.join(self.tmp.name, "agent-area", work.OPENED_FILE), "w", encoding="utf-8") as handle:
            json.dump({"opened": ["tests/test_a.py"], "published": True}, handle)
        found = []

        def writer(*_args, keep=None, **_more):
            with open(os.path.join(keep[1], "blocked.md"), "w", encoding="utf-8") as handle:
                handle.write("agent-may-edit: tests/test_a.py\n\nagent-may-edit: tests/test_b.py\n")
            found.append(keep[-1]())
            return ({**self.result, "continuation": {"continued": 0, "continue_stopped": "stopped_on_purpose", "continue_turns": 0,
                                                     "own_files": "resumed", "own_files_named": 1, "own_files_turns": 2}},
                    {"state": "cold", "why": "first_round", "saved": "no"})
        with mock.patch.object(work, "session_writer", writer):
            _code, report = self.run_step()
        self.assertEqual(found, [{"kind": "own_files", "paths": ["tests/test_a.py"], "rest": ["tests/test_b.py"]}])
        self.assertEqual((report["own_files"], report["own_files_named"], report["own_files_turns"]), ("resumed", 1, 2))


class Credential(PrivateWord):
    """2026-12-25: lab-infra#2240 three runs and brodec#1494 two, refused after the run for a string shaped like a
    credential, with no file named. Now told in the run: commit, file and line, never the string."""

    TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"       # put together here so this file holds none

    def found_credential(self):
        head = git("rev-parse", "HEAD", cwd=self.repo)
        return handincheck.credential(lambda text, change: work.find_secret(text, change=change), os.path.join(self.repo, ".git"), head, self.base, self.out)

    def test_a_commit_that_brought_one_is_named_with_its_file_line_and_the_way_out(self):
        self.write("README.md", f"hello\nexport GITHUB_TOKEN={self.TOKEN}\n")
        bad = self.commit("one")
        self.write("README.md", "hello\nexport GITHUB_TOKEN=$TOKEN\n")
        self.commit("taken out again")
        found = self.found_credential()
        self.assertEqual((found["kind"], found["commit"], found["path"], found["line"], found["parent"]), ("credential", bad, "README.md", 2, self.base))
        text = handincheck.message(found)
        self.assertIn(f"commit {bad[:12]}, file README.md, line 2", text)
        self.assertIn("shaped like a credential", text)
        self.assertIn(f"git reset --soft {self.base}", text)
        self.assertNotIn(self.TOKEN, text)

    def test_a_file_name_that_is_the_finding_is_not_repeated(self):
        self.write(f"{self.TOKEN}.txt", "fine\n")
        bad = self.commit("a name")
        found = self.found_credential()
        self.assertEqual((found["path"], found["line"]), (f"{self.TOKEN}.txt", 0))
        text = handincheck.message(found)
        self.assertIn(f"a file's name in commit {bad[:12]}", text)
        self.assertNotIn(self.TOKEN, text)

    def test_the_published_texts_are_read_too(self):
        self.write("README.md", "hello\nfine\n")
        self.commit("fine")
        with open(os.path.join(self.out, "pr-body.md"), "w", encoding="utf-8") as handle:
            handle.write(f"Set it with\n{self.TOKEN}\n")
        found = self.found_credential()
        self.assertEqual((found["out"], found["line"]), ("pr-body.md", 2))

    def test_a_clean_change_passes(self):
        self.write("README.md", "hello\nfine\n")
        self.commit("fine")
        self.assertIsNone(self.found_credential())


class MainMergedIn(PrivateWord):
    """control#5431, 2026-12-26: the run merged main in, as the system had asked, and was told that a fixture in one of
    main's own commits is a credential; the way out it was given would have made all of main its own change. Both checks
    read what the verify job reads (work.py `check_bundle`): the run's own commits, a merge's own lines among them."""

    TOKEN = Credential.TOKEN

    def setUp(self):
        super().setUp()
        self.write("shared.txt", "one\ntwo\n")
        fork = self.commit("shared")
        self.write("fixture.txt", f"key = {self.TOKEN}\n")
        self.write("shared.txt", "one\nmain's two\n")
        self.commit("main's fixture")
        self.write("words.txt", "the duskwire box\n")
        self.main = self.commit("main's word")
        git("checkout", "-q", "-b", "work", fork, cwd=self.repo)
        self.write("shared.txt", "one\nthe work's two\n")
        self.base = self.commit("an earlier run's work")

    def merge(self, solution="one\nboth\n"):
        git("merge", "-q", "--no-commit", self.main, cwd=self.repo, ends=(0, 1))       # 1: a conflict, solved below
        self.assertEqual(git("rev-parse", "MERGE_HEAD", cwd=self.repo), self.main, "the merge is under way")
        self.write("shared.txt", solution)
        return self.commit("main merged in")

    def both(self, main=None):
        main = self.main if main is None else main
        head, where = git("rev-parse", "HEAD", cwd=self.repo), os.path.join(self.repo, ".git")
        return (handincheck.credential(lambda text, change: work.find_secret(text, change=change), where, head, self.base, self.out, main),
                handincheck.private(words(), where, head, self.base, self.out, main))

    def found(self):
        return self.both()[1]

    def test_what_main_brought_is_not_the_runs(self):
        self.merge()
        self.write("own.txt", "fine\n")
        self.commit("own work")
        self.assertEqual(self.both(), (None, None))
        self.assertTrue(all(self.both(main="")), "without the default branch's commit both read main's lines, as they did")

    def test_a_conflicts_solution_is_the_runs_own(self):
        """The verify job's own reader takes a merge the same way (commitlines.added), so nothing here is newly let by."""
        for at, line in ((0, f"both, with {self.TOKEN}"), (1, "both on the duskwire")):
            with self.subTest(line=at):
                git("reset", "-q", "--hard", self.base, cwd=self.repo)
                merge = self.merge(f"one\n{line}\n")
                self.write("shared.txt", "one\nboth\n")
                self.commit("taken out again")
                found = self.both()
                self.assertEqual((found[at]["commit"], found[at]["path"], found[at]["line"]), (merge, "shared.txt", 2))
                self.assertIsNone(found[1 - at])
                head = git("rev-parse", "HEAD", cwd=self.repo)
                refused = work.history_refusal(self.business(), os.path.join(self.repo, ".git"), head, handincheck.own(self.base, self.main), True)
                self.assertTrue(refused, "the verify job refuses the same line")

    def business(self):
        return SimpleNamespace(public_terms=TERMS, public_patterns=PATTERNS, org="acme", control_repo="agents")

    def test_a_line_put_in_beside_mains_own_file_is_found(self):
        """Main's file with one more line of the run's: only that line is the run's."""
        self.merge()
        self.write("words.txt", "the duskwire box\nand the blue harbor\n")
        self.commit("own")
        self.assertEqual((self.found()["path"], self.found()["line"]), ("words.txt", 2))

    def test_the_way_out_keeps_mains_changes_its_own(self):
        """The commands of the message, run as they stand: before, at and after the merge."""
        def early():
            self.write("own.txt", f"{self.TOKEN}\n")
            self.commit("own, before the merge")
            self.merge()

        def at():
            self.merge(f"one\n{self.TOKEN}\n")
        for case, make in (("before", early), ("at", at)):
            with self.subTest(case=case):
                git("reset", "-q", "--hard", self.base, cwd=self.repo)
                make()
                found = self.both()[0]
                text = handincheck.message(found)
                self.assertNotIn("reset --soft", text)
                self.assertNotIn(self.TOKEN, text)
                for command in re.findall(r"`git ([^`]+)`", text):
                    git(*command.split(), cwd=self.repo)
                self.write(found["path"], "fine\n")
                head = self.commit("made again")
                self.assertEqual(self.both(), (None, None))
                self.assertEqual(git("rev-list", "--parents", "-n", "1", head, cwd=self.repo).split()[1:], [self.base, self.main])
                self.assertEqual(git("diff", "--name-only", self.main, head, cwd=self.repo).split(), sorted({found["path"], "shared.txt"}))

    def test_after_the_merge_the_short_way_is_right(self):
        merge = self.merge()
        self.write("own.txt", f"{self.TOKEN}\n")
        self.commit("own, after the merge")
        self.assertIn(f"git reset --soft {merge}", handincheck.message(self.both()[0]))


class StartedFromASentBackCommit(unittest.TestCase):
    """2026-12-25: seven runs with no earlier round (an earlier attempt's branch, work a stopped one handed on) handed in
    a commit already sent back, and nothing had told them (control#4095, #4606, bromigos.org#214)."""

    def setUp(self):
        self.area = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.area, True)
        repo = os.path.join(self.area, "repo")
        os.makedirs(repo)
        git("init", "-q", "-b", "main", cwd=repo)
        with open(os.path.join(repo, "a.txt"), "w") as handle:
            handle.write("x\n")
        git("add", "-A", cwd=repo)
        git("commit", "-q", "-m", "start", cwd=repo)
        self.head = git("rev-parse", "HEAD", cwd=repo)

    def said(self, inputs, why):
        with mock.patch.object(work, "unchanged_sendback_of", lambda control, cfg, inputs_, head: why if head == self.head else None):
            return work.sent_back_at_start("control", None, inputs, self.area)

    def test_the_brief_and_the_check_both_learn_of_it(self):
        words = self.said({"mode": "new", "reason": "resume"}, "no change since commit x was sent back (tests, ...): Still open: [new] Line 5 fails")
        self.assertIn("The commit you start from was sent back", words)
        self.assertIn("Line 5 fails", words)
        with open(os.path.join(self.area, handincheck.SENT_BACK_FILE), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["head"], self.head)

    def test_nothing_when_it_was_not_or_for_a_fix_or_a_rebase(self):
        self.assertEqual(self.said({"mode": "new", "reason": "new"}, None), "")
        self.assertEqual(self.said({"mode": "fix", "reason": "checks"}, "x"), "")
        self.assertEqual(self.said({"mode": "new", "reason": "rebase"}, "x"), "")
        self.assertFalse(os.path.exists(os.path.join(self.area, handincheck.SENT_BACK_FILE)))
