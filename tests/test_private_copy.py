"""Private code copied into a public change (agentlib/privatecopy.py),
against real git repositories standing in for the lab's mirror."""

import dataclasses
import importlib.util
import json
import os
import subprocess
import tempfile
import time
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx
import test_publish_approved
import test_stopped_work
import work
from agentlib import config, markers, planner, privatecopy
from agentlib.github import ACTIONS_BOT

HERE = os.path.dirname(os.path.abspath(__file__))
SECRET_SAUCE = [f"    result_{n} = combine(result_{n - 1}, weight[{n}], table)" for n in range(1, 12)]
ORDINARY = [f"    print('step {n} of the public example is done now')" for n in range(1, 12)]


def git(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args], cwd=cwd, check=True,
                          capture_output=True, text=True, env={"PATH": os.environ["PATH"], "HOME": cwd, "GIT_CONFIG_NOSYSTEM": "1"}).stdout.strip()


def added(path, lines, first=1):
    return f"diff --git a/{path} b/{path}\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +{first},{len(lines)} @@\n" + "\n".join("+" + line for line in lines)


class Lines(unittest.TestCase):
    def test_a_removed_line_joins_and_a_kept_line_breaks_a_stretch(self):
        diff = "--- a/x\n+++ b/x\n@@ -1,3 +1,4 @@\n+one\n-gone\n+two\n kept\n+three\n"
        self.assertEqual(privatecopy.added_lines(diff), [("x", [(1, "one"), (2, "two")]), ("x", [(4, "three")])])

    def test_an_added_line_that_looks_like_a_header_is_a_line(self):
        diff = "--- a/x\n+++ b/x\n@@ -0,0 +1,3 @@\n+++ b/other\n+@@ -1 +1 @@\n+end\n--- a/y\n+++ b/y\n@@ -0,0 +7 @@\n+seven\n\\ No newline at end of file"
        self.assertEqual(privatecopy.added_lines(diff), [("x", [(1, "++ b/other"), (2, "@@ -1 +1 @@"), (3, "end")]), ("y", [(7, "seven")])])

    def test_short_blocks_and_marks_alone_are_nothing(self):
        self.assertEqual(privatecopy.windows([("x", list(enumerate(["}"] * 40)))]), {})
        self.assertEqual(privatecopy.windows([("x", list(enumerate([f"a{n}" for n in range(9)])))]), {}, "too few characters")


class Compared(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repos, self.down, self.fetched = {}, set(), []
        self.repo("app", {"README.md": "\n".join(ORDINARY)})
        self.repo("vault", {"core/mix.py": "def mix(table, weight):\n" + "\n".join(SECRET_SAUCE)})

    def repo(self, name, files):
        at = os.path.join(self.tmp.name, name)
        os.makedirs(at, exist_ok=True)
        if name not in self.repos:
            git("init", "-q", "-b", "main", cwd=at)
        for path, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(at, path)) or at, exist_ok=True)
            with open(os.path.join(at, path), "w") as out:
                out.write(text)
        git("add", "-A", cwd=at)
        git("commit", "-q", "-m", "x", cwd=at)
        self.repos[name] = at

    def fetch(self, url, into):
        name = url.rsplit("/", 1)[1][: -len(".git")]
        self.fetched.append(name)
        return name not in self.down and privatecopy._fetch(self.repos[name], into)

    def compare(self, diff, texts=(), public=("app",), **over):
        return privatecopy.compare(diff, texts, **{
            "base": "http://git-mirror.git-mirror-acme.svc:8080", "org": "acme", "target": "app", "public": public,
            "before": (os.path.join(self.repos["app"], ".git"), "HEAD"), "area": self.tmp.name, "control": "control",
            "status": lambda base: {"repos": [{"repo": f"acme/{name}"} for name in self.repos]}, "fetch": self.fetch, "sleep": lambda s: None, **over})

    def test_a_copied_function_is_found_by_its_own_lines_alone(self):
        found = self.compare(added("lib/mix.py", ["import os", *SECRET_SAUCE, "done = True"]))
        self.assertEqual(found, [{"path": "lib/mix.py", "first": 2, "last": 12}])
        said = " ".join(privatecopy.findings(found))
        self.assertIn("`lib/mix.py`, lines 2 to 12", said)
        for word in ("vault", "core/mix.py", "combine"):
            self.assertNotIn(word, said, "never where else it is, nor the text")

    def test_new_spacing_blank_lines_and_braces_do_not_hide_it(self):
        moved = [part for line in SECRET_SAUCE for part in ("\t\t" + line.strip().replace(" = ", "   =  "), "", "}")]
        self.assertTrue(self.compare(added("lib/mix.js", moved)))
        self.assertTrue(self.compare(added("lib/mix.js", [line.replace(" = ", "=").replace(", ", ",") for line in SECRET_SAUCE])), "taken out, not only changed")

    def test_code_of_its_own_is_clean_and_so_is_a_short_block(self):
        self.assertEqual(self.compare(added("lib/new.py", [f"value_{n} = read_the_setting('{n}', default=None)" for n in range(30)])), [])
        self.assertEqual(self.compare(added("lib/mix.py", SECRET_SAUCE[:5])), [])

    def test_what_is_public_already_is_no_copy(self):
        self.repo("vault", {"docs/example.py": "\n".join(ORDINARY)})
        self.assertEqual(self.compare(added("more.md", ORDINARY)), [], "in this repository before the change")
        self.repo("other", {"mix.py": "\n".join(SECRET_SAUCE)})
        self.assertEqual(self.compare(added("lib/mix.py", SECRET_SAUCE), public=("app", "other")), [], "in another public one")
        self.assertTrue(self.compare(added("lib/mix.py", SECRET_SAUCE), public=("app",)), "which is not public any more")
        self.assertEqual(self.compare(added("lib/mix.py", SECRET_SAUCE), sites=("other",)), [], "or in a published site")

    def test_a_repository_nobody_says_is_public_is_private(self):
        self.assertTrue(self.compare(added("lib/mix.py", SECRET_SAUCE), public=()))

    def test_lock_files_and_licences_are_the_same_everywhere(self):
        self.repo("vault", {"web/package-lock.json": "\n".join(f'"name-{n}": "https://registry.example/some/package-{n}.tgz",' for n in range(30)),
                            "LICENSE": "\n".join(f"Permission number {n} is hereby granted to any person obtaining a copy" for n in range(20))})
        self.assertEqual(self.compare(added("package-lock.json", [f'"name-{n}": "https://registry.example/some/package-{n}.tgz",' for n in range(30)])), [])
        self.assertEqual(self.compare(added("LICENSE", [f"Permission number {n} is hereby granted to any person obtaining a copy" for n in range(20)])), [])

    def test_a_requirements_file_is_a_lock_file(self):
        """Public packages and their hashes (bromigOS#613, the replay of 22 December 2026)."""
        pins = [f"    --hash=sha256:{n:064x} \\" for n in range(1, 12)]
        self.repo("vault", {"images/mcp-requirements.txt": "\n".join(pins), "requirements_notes.py": "\n".join(SECRET_SAUCE)})
        self.assertEqual(self.compare(added("packaging/requirements.txt", pins)), [])
        self.assertTrue(self.compare(added("a.py", SECRET_SAUCE)))

    def test_code_named_like_a_licence_is_code(self):
        for path in ("src/LicenseManager.py", "src/NoticeService.java", "license-check.py", "licenses/keys.py", "notice.go"):
            self.assertIsNone(privatecopy._COMMON.search(path), path)
        for path in ("LICENSE", "LICENSE-MIT", "LICENSE-APACHE-2.0", "a/LICENCE.md", "COPYING.LESSER", "NOTICE.txt", "LICENSES/MIT.txt"):
            self.assertIsNotNone(privatecopy._COMMON.search(path), path)

    def test_a_large_file_is_compared_and_a_film_passed_over(self):
        self.repo("vault", {"film.bin": "\0" + "x" * 3_000_000, "core/mix.py": "gone", "data/z.sql": "-- filler\n" * 300_000 + "\n".join(SECRET_SAUCE)})
        self.assertTrue(self.compare(added("lib/mix.py", SECRET_SAUCE)))

    def test_a_name_that_is_no_repository_is_down(self):
        for bad in (None, "", "vault", "acme/", "acme/..", "acme/a/b", "acme/.github", 3):
            with self.assertRaises(privatecopy.Down):
                self.compare(added("lib/mix.py", SECRET_SAUCE), status=lambda base, bad=bad: {"repos": [{"repo": "acme/app"}, {"repo": bad}]})

    def test_a_read_that_hangs_ends_and_is_no_answer(self):
        real, at = subprocess.Popen, os.path.join(self.repos["vault"], ".git")

        def hangs(args, **more):
            return real(["sleep", "60"], **more) if "cat-file" in args else real(args, **more)
        began = time.monotonic()
        with mock.patch.object(privatecopy.subprocess, "Popen", hangs), self.assertRaises(privatecopy.BadTree):
            privatecopy.tree_hits(at, "HEAD", {("a",) * 6}, timeout=1)
        self.assertLess(time.monotonic() - began, 20)

    def test_the_engines_public_files_pass_and_its_private_ones_do_not(self):
        private = [f"note {n}: how this business runs its own lab, never published" for n in range(12)]
        self.repo("control", {"scripts/plan.py": "\n".join(SECRET_SAUCE), "docs/own.md": "\n".join(private)})
        self.repo("vault", {"core/mix.py": "gone"})
        for name in ("control", "copy"):
            if name == "copy":
                self.repo("control", {"scripts/plan.py": "gone", "docs/own.md": "gone"})
                self.repo("copy", {"scripts/plan.py": "\n".join(SECRET_SAUCE), "docs/own.md": "\n".join(private)})
            some = {"selected": lambda path: path.startswith("scripts/"), "copies_of_control": ("copy",)}
            self.assertEqual(self.compare(added("scripts/plan.py", SECRET_SAUCE), **some), [], name)
            self.assertTrue(self.compare(added("docs/a.md", private), **some), name)

    def test_what_is_said_about_the_change_is_compared_too(self):
        self.assertEqual(self.compare("", [("pr-body.md", "Here is how:\n" + "\n".join(SECRET_SAUCE))]), [{"path": "pr-body.md", "first": 2, "last": 12}])

    def test_what_an_earlier_commit_or_a_message_holds_is_a_copy_too(self):
        found = self.compare(added("lib/own.py", ["x = 1"]), history=privatecopy.added_lines(added("lib/mix.py", SECRET_SAUCE)), messages="Mix\n\n" + "\n".join(SECRET_SAUCE))
        self.assertEqual(found, [{"path": "commit message", "first": 3, "last": 13, "earlier": True}, {"path": "lib/mix.py", "first": 1, "last": 11, "earlier": True}])
        self.assertIn("as an earlier commit of yours has it", privatecopy.findings(found)[1])
        both = self.compare(added("lib/mix.py", SECRET_SAUCE), history=privatecopy.added_lines(added("lib/mix.py", SECRET_SAUCE)))
        self.assertEqual(both, [{"path": "lib/mix.py", "first": 1, "last": 11}], "named once, where it is now")

    def test_a_mirror_that_is_away_is_never_an_answer_of_no_copy(self):
        waits = []
        self.down = {"vault"}
        with self.assertRaises(privatecopy.Down):
            self.compare(added("lib/mix.py", SECRET_SAUCE), sleep=waits.append)
        self.assertEqual((self.fetched, waits), (["vault"] * 3, list(privatecopy.PAUSES)))
        for status in (lambda base: {}, lambda base: {"repos": []}, lambda base: [], lambda base: (_ for _ in ()).throw(OSError("away"))):
            with self.assertRaises(privatecopy.Down):
                self.compare(added("lib/mix.py", SECRET_SAUCE), status=status)
        with self.assertRaises(privatecopy.Down):
            self.compare(added("lib/mix.py", SECRET_SAUCE), base="")
        self.assertEqual(self.compare(added("x", ["one line"]), base=""), [], "nothing long enough to compare needs no mirror")

    def test_it_comes_back_within_the_tries(self):
        tries = []

        def flaky(url, into):
            tries.append(url)
            return len(tries) > 1 and self.fetch(url, into)
        self.assertTrue(self.compare(added("lib/mix.py", SECRET_SAUCE), fetch=flaky))


LEAK = """def settle(orders, book, now):
    waiting = [o for o in orders if o.due <= now and not o.held]
    waiting.sort(key=lambda o: (o.priority, o.due))
    done = []
    for order in waiting:
        price = book.price(order.item, order.size)
        if price is None or price > order.limit:
            order.held = True
            continue
        book.take(order.item, order.size)
        done.append((order.id, price, order.size))
    return done


def owed(done, rates):
    total = 0
    for _id, price, size in done:
        total += price * size
    return round(total * rates["fee"], 2)
"""


class WhatItCatches(Compared):
    """Changes that do copy private code: which are stopped, and which are
    not. The second list is as much a promise as the first (docs/security.md)."""

    for _name in [n for n in dir(Compared) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def setUp(self):
        super().setUp()
        self.repo("vault", {"desk/settle.py": LEAK})
        self.whole = LEAK.splitlines()
        self.one = self.whole[:12]

    def caught(self, lines, path="src/helper.py"):
        return bool(self.compare(added(path, lines)))

    def test_stopped(self):
        renamed = [line.replace("def settle(", "def finish_up(") for line in self.one]
        for what, lines in (("the whole file", self.whole), ("one function", self.one), ("one function under another name", renamed),
                            ("in a class of its own, indented", ["class Desk:"] + ["    " + line for line in self.one]),
                            ("with an empty line after each", [x for line in self.one for x in (line, "")]),
                            ("half of it, the rest new", self.one[:7] + ["        return None"])):
            with self.subTest(what):
                self.assertTrue(self.caught(lines))
        self.assertTrue(self.caught(self.whole, "docs/notes.md"), "whatever the file is called")

    def test_missed(self):
        words = {"waiting": "queue", "order": "job", "done": "out", "price": "cost", "book": "ledger"}
        renamed = []
        for line in self.one:
            for old, new in words.items():
                line = line.replace(old, new)
            renamed.append(line)
        commented = [x for n, line in enumerate(self.one, 1) for x in ([line, "    # and then"] if n % 5 == 0 else [line])]
        for what, lines in (("every variable renamed", renamed), ("a comment put in after every fifth line", commented), ("a function of five lines", self.whole[14:19])):
            with self.subTest(what):
                self.assertFalse(self.caught(lines))


class InTheChannel(unittest.TestCase):
    NOW = datetime(2026, 12, 22, 19, 0, tzinfo=timezone.utc)

    def line(self, *rows, still_open=lambda repo, issue: True):
        made = [markers.ReviewEntry(repo, issue, "a" * 40, "request_changes", "medium", error=error, at=self.NOW - timedelta(hours=hours)) for repo, issue, error, hours in rows]
        return privatecopy.channel_line(made, self.NOW, still_open)

    def test_the_open_tickets_of_the_last_day_once_each(self):
        self.assertEqual(self.line(), "")
        self.assertEqual(self.line(("app", 7, "tests", 1), ("app", 8, "copied", 30)), "")
        said = self.line(("app", 7, "copied", 1), ("app", 7, "copied", 2), ("game", 3, "copied", 5))
        self.assertTrue(said.endswith("app#7, game#3"), said)
        self.assertEqual(self.line(("app", 7, "copied", 1), still_open=lambda *a: False), "")
        self.assertLessEqual(len(self.line(*[("a-long-repository-name", n, "copied", 1) for n in range(10, 30)])), 200)

    def test_the_tick_says_it_from_lines_that_count(self):
        entry = markers.ReviewEntry("app", 7, "a" * 40, "request_changes", "medium", error="copied", at=self.NOW - timedelta(hours=1))
        for counts, told in (([entry], 1), ([], 0)):
            tick = types.SimpleNamespace(review_lines=[entry], verdicts=lambda repo, issue: counts, now=self.NOW, open_issues={"app": {7: {}}}, notices=[],
                                         cfg=types.SimpleNamespace(tz=timezone.utc))
            planner._Planner.copied_notice(tick)
            self.assertEqual([(n["kind"], n["date"]) for n in tick.notices], [("private_copy", "2026-12-22")] * told)

    def test_the_store_takes_the_word(self):
        spec = importlib.util.spec_from_file_location("keeping", os.path.join(os.path.dirname(HERE), "sessions", "keeping.py"))
        keeping = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(keeping)
        self.assertIn("private_copy", keeping.NOTICE_KINDS)
        self.assertTrue(keeping.NOTICE_KEY_RE.fullmatch("keeper/notice/private_copy/2026-12-22"))


class Config(unittest.TestCase):
    def test_off_unless_said_and_strict(self):
        on = config.parse(fx.BUSINESS + "public_guard:\n  compare_code: true\n  engine_copies: [Copy]\n")
        self.assertEqual((on.public_compare_code, on.public_engine_copies), (True, ("copy",)))
        self.assertFalse(config.parse(fx.BUSINESS).public_compare_code)
        for bad in ("compare_code: 1", "engine_copies: x", "engine_copies: [a b]"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(fx.BUSINESS + f"public_guard:\n  {bad}\n")



class InARun(test_publish_approved.PublishApproved):
    """Whole runs, with real commits, on a public repository. (Its parent's
    own tests run in their own file.)"""

    test_the_approved_commits_are_kept_and_the_next_attempt_publishes_them_without_writer_or_review = None
    test_the_tick_carries_it_on_with_no_writer_and_says_why = None
    test_without_the_approval_in_the_ledger_the_gate_is_asked = None
    test_only_an_approval_is_kept_for_its_publish = None
    test_the_kept_line_reads_back = None

    COPY = [{"path": "src/mix.py", "first": 3, "last": 14}]

    def setUp(self):
        super().setUp()
        self.answers, self.asked, self.verified, self.reviewed, self.finished = [("clean", [])], [], {}, {}, {}

        def compared(cfg, gh, repo, diff, bare, fork, texts=(), history=(), messages=""):
            self.assertTrue(history, "each commit's own changes go with it")
            self.assertTrue(messages.strip())
            self.asked.append((repo["name"], bool(diff), os.path.isdir(bare), len(fork), [name for name, _ in texts]))
            return self.answers[min(len(self.asked), len(self.answers)) - 1]
        load = work.config.load
        for patch in (mock.patch.object(work, "copied_code", compared),
                      mock.patch.object(work.config, "load", lambda *a, **k: __import__("dataclasses").replace(load(*a, **k), public_compare_code=True)),
                      mock.patch.object(work.policies, "repo_public", lambda repo: True)):
            patch.start()
            self.addCleanup(patch.stop)

    def job(self, run, name, inputs, step, **env):
        if name == "finish":
            env.update(REVIEW_CAUSE=self.reviewed.get("cause", ""))
        if name in ("review", "finish"):
            env.update(COPIED=self.verified.get("copied", ""), **({"COPIES": self.verified.get("copies", "")} if name == "review" else {}))
        machine, outputs = super().job(run, name, inputs, step, **env)
        if name == "verify":
            self.verified = outputs
        if name == "review":
            self.reviewed = outputs
        if name == "finish":
            self.finished = outputs
        return machine, outputs

    def refunds(self):
        return [e for e in markers.run_entries(self.control_comments(), ACTIONS_BOT) if e["kind"] == "refund"]

    def test_clean_is_published(self):
        self.one_run(701, self.first_inputs())
        self.assertEqual(self.asked[0], ("app", True, True, 40, ["pr-title.txt", "pr-body.md", "note.md", "no-pr.md"]))
        self.assertEqual(len(self.published()), 1)

    def test_a_copy_goes_back_to_the_writer_with_its_own_lines(self):
        self.answers = [("found", self.COPY)]
        nxt, _archive, _ver = self.one_run(701, self.first_inputs())
        self.assertIsNotNone(nxt, "a fix round, not a dead end")
        self.assertEqual(self.published(), [])
        (line,) = self.reviews()
        said = " ".join(line.reasons)
        self.assertIn("lines 3 to 14", said)
        self.assertIn("another way", said)
        self.assertNotIn("meant to be public", said, "there is no permission to ask for")
        self.assertEqual((line.error, line.error in markers.PRE_GATE_ERRORS), ("copied", True), "no reviewer's round is spent on it")
        said_in_public = "\n".join(str(entry) for entry in self.gh.log if entry[0] == "comment")
        self.assertIn(privatecopy.ON_THE_TICKET, said_in_public)
        self.assertNotIn("vault", said_in_public)

    def test_a_mirror_that_is_away_keeps_the_work_and_names_the_cause(self):
        self.answers = [("down", [])]
        nxt, _archive, _ver = self.one_run(701, self.first_inputs())
        self.assertEqual((nxt, self.published(), self.reviews()), (None, [], []), "nothing is held against the change")
        (refund,) = self.refunds()
        self.assertEqual(refund["infra"], "mirror_down", "the shift doctor and the hold on the path read it from here")
        self.assertEqual(self.finished.get("keep"), "true", "its commits go up as kept work, and the next attempt needs no writer")

    def test_nothing_uncompared_is_published_even_when_the_word_is_lost(self):
        self.answers = [("", [])]
        self.one_run(701, self.first_inputs())
        self.assertEqual(self.published(), [])


class Stopped(test_stopped_work.PushStopped):
    """A stopped attempt's branch on a public repository."""

    def test_it_is_pushed_only_when_compared_and_clean(self):
        for word, pushed in (("found", False), ("down", False), ("clean", True), ("", False)):
            with self.subTest(word):
                dest, base, _ = self.fresh()
                test_stopped_work.agent(dest, f"src/half{word}.py")
                seen = []

                def compare(diff, bare, fork, history, messages, word=word, seen=seen):
                    seen.append((f"half{word}" in diff and f"half{word}" in str(history) and bool(messages.strip()), os.path.isdir(bare), len(fork)))
                    return word
                inputs = dict(test_stopped_work.NEW, attempt=len(word) + 1)
                with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": test_stopped_work.REAL_PATH}):
                    out = work.push_stopped(fx.cfg(), inputs, self.url, "", self.bundle(dest, base), base, "main", os.path.join(self.tmp.name, f"c{self.n}"), "123",
                                            public=True, compare=compare)
                self.assertEqual((out["pushed"], seen), (pushed, [(True, True, 40)]))
                self.assertEqual(bool(out["why"]), not pushed)


class History(test_stopped_work.PushStopped):
    """What each commit adds, with real commits: also what a later one took out."""

    def history(self, dest, base):
        return work.own_history(os.path.join(dest, ".git"), "HEAD", ["--not", base])

    def test_a_block_a_later_commit_removed_is_still_seen_and_one_commit_ends_it(self):
        dest, base, _ = self.fresh()
        test_stopped_work.agent(dest, "src/mix.py", "\n".join(SECRET_SAUCE) + "\n")
        test_stopped_work.sh(dest, "rm", "-q", "src/mix.py")
        test_stopped_work.agent(dest, "src/own.py", "own = 1\n")
        self.assertTrue(privatecopy.windows(self.history(dest, base)))
        test_stopped_work.sh(dest, "reset", "--soft", base)
        test_stopped_work.agent(dest, "src/more.py", "more = 1\n")
        self.assertEqual(privatecopy.windows(self.history(dest, base)), {})
        head = test_stopped_work.sh(dest, "rev-parse", "HEAD")
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": test_stopped_work.REAL_PATH}):
            checked = work.check_bundle(dataclasses.replace(fx.cfg(), public_compare_code=True), test_stopped_work.NEW, self.url, "", self.bundle(dest, base), base, "main", os.path.join(self.tmp.name, "h"), "123", public=True)
        self.assertEqual((checked["ok"], checked["head"], checked["reason"]), (True, head, ""), "the way out the writer is told is one the checks take")
        self.assertIn("own = 1", str(checked["history"]))

    def test_a_block_put_together_over_two_commits_is_seen(self):
        dest, base, _ = self.fresh()
        half = len(SECRET_SAUCE) // 2
        test_stopped_work.agent(dest, "src/mix.py", "\n".join(SECRET_SAUCE[:half][:5]) + "\n")
        self.assertEqual(privatecopy.windows(self.history(dest, base)), {})
        test_stopped_work.agent(dest, "src/mix.py", "\n".join(SECRET_SAUCE[:half][:5] + SECRET_SAUCE[half:][:5]) + "\n")
        test_stopped_work.sh(dest, "rm", "-q", "src/mix.py")
        test_stopped_work.agent(dest, "src/own.py", "own = 1\n")
        self.assertTrue(privatecopy.windows(self.history(dest, base)))

    def test_what_a_merge_adds_beyond_itself_is_seen(self):
        dest, base, _ = self.fresh()
        test_stopped_work.agent(dest, "src/one.py", "a = 1\n")
        test_stopped_work.sh(dest, "checkout", "-q", "-b", "side", base)
        test_stopped_work.agent(dest, "src/two.py", "b = 2\n")
        test_stopped_work.sh(dest, "checkout", "-q", "agent/issue-7")
        test_stopped_work.sh(dest, "merge", "-q", "--no-commit", "--no-ff", "side")
        with open(os.path.join(dest, "src/two.py"), "w") as out:
            out.write("\n".join(SECRET_SAUCE) + "\n")
        test_stopped_work.agent(dest, "src/three.py")
        self.assertTrue(privatecopy.windows(self.history(dest, base)))

    def test_a_history_that_cannot_be_read_is_none(self):
        dest, _base, _ = self.fresh()
        self.assertIsNone(self.history(dest, "0" * 40))


for _name in [n for n in dir(test_stopped_work.PushStopped) if n.startswith("test_")]:
    setattr(Stopped, _name, None)
    setattr(History, _name, None)          # its parent's own tests run in their own file
del _name


class AskedOfGitHub(unittest.TestCase):
    """work.copied_code: when it compares, and what it does not take for an answer."""

    def ask(self, *, on=True, private=False, listed=None, compare=None):
        class GitHub:
            def paginate(self, path, params=None, **_):
                if listed is None:
                    raise work.GitHubError(500, "GET", path, "away")
                return listed
        cfg = config.parse(fx.BUSINESS + "public_guard:\n  compare_code: true\n") if on else fx.cfg()
        with mock.patch.object(work.privatecopy, "compare", compare or (lambda *a, **k: [])), mock.patch.dict(os.environ, {"RUNNER_TEMP": "/nonexistent"}):
            return work.copied_code(cfg, GitHub(), {"name": "app", "private": private}, "diff", "bare", "f" * 40)

    def test_only_a_public_repository_with_the_switch_on(self):
        self.assertEqual(self.ask(on=False), ("", []))
        self.assertEqual(self.ask(private=True), ("", []))
        self.assertEqual(self.ask(listed=[]), ("clean", []))

    def test_no_list_from_github_or_no_mirror_is_down(self):
        self.assertEqual(self.ask(), ("down", []))

        def away(*_a, **_k):
            raise privatecopy.Down("away")
        self.assertEqual(self.ask(listed=[], compare=away), ("down", []))

    def test_a_private_repository_in_the_answer_is_not_taken_for_public(self):
        seen = {}
        self.ask(listed=[{"name": "open", "private": False}, {"name": "shut", "private": True}, {"name": "odd"}], compare=lambda *a, **k: seen.update(k) or [])
        self.assertEqual(seen["public"], ["open"])

    def test_what_the_writer_is_told_survives_a_broken_list(self):
        for value in ("", "x", "[1]", json.dumps([{"path": 1}])):
            self.assertTrue(work.copied_red(value)["reasons"])


if __name__ == "__main__":
    unittest.main()
