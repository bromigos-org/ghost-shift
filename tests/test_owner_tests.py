"""The tests that hold what only the owner decides stay shut to a ticket
that `existing_tests: judged` alone opened (agentlib/ownertests.py;
docs/security.md, "The tests that hold what the owner decides").

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import ast
import dataclasses
import json
import os
import tempfile
import types
import unittest
from unittest import mock

import fake_github as fx

import work
from agentlib import config, ownertests, preflight, protected, task as tasks
from test_act_and_work import BASE_ENV, NEW, REAL_PATH, WorkBase, commit, sh

PLAIN = "parse('') returns [] and `make test` passes."
CHANGE = "the error now says `try again`."
FILE = '''"""Whose word counts."""
import json

WORDS = ("money", "legal")


def ask(word):
    return word in WORDS


class Asks(Base):
    """Every ask."""
    who = "alice"

    def setUp(self):
        self.n = 1

    def helper(self):
        return self.n

    def test_reserved(self):
        self.assertTrue(ask("money"))

    def test_other(self):
        self.assertEqual(self.helper(), 1)


class More(Base):
    def test_more(self):
        self.assertTrue(True)
'''
KEPT = {"tests/test_asks.py": ("Asks.test_reserved",), "tests/test_whole.py": ()}


class TheList(unittest.TestCase):
    def cfg(self, text, line="existing_tests: judged\n"):
        with tempfile.TemporaryDirectory() as folder:
            for name, words in (("business.yml", fx.BUSINESS + "\n" + line), (ownertests.LIST, text)):
                if words is not None:
                    with open(os.path.join(folder, name), "w", encoding="utf-8") as handle:
                        handle.write(words)
            return config.load(os.path.join(folder, "business.yml"))

    def test_judged_counts_only_in_the_repositories_it_names(self):
        cfg = self.cfg("# why\napp:\n  # whose\n  - tests/test_a.py A.test_one\n  - tests/test_a.py A.test_two\n  - tests/test_b.py\n  - tests/test_b.py B.test_x\nlab:\n  - t.py\n")
        self.assertEqual(cfg.owner_tests, {"app": {"tests/test_a.py": ("A.test_one", "A.test_two"), "tests/test_b.py": ()}, "lab": {"t.py": ()}})
        self.assertEqual([cfg.tests_judged(name) for name in ("app", "App", "lab", "site")], [True, True, True, False])
        self.assertFalse(self.cfg("app:\n  - t.py\n", line="").tests_judged("app"), "off, whatever the list says")

    def test_no_list_or_one_that_cannot_be_read_opens_nothing(self):
        for text in (None, "", "app:\n\t- t.py\n", "app: t.py\n", "- app\n", "app:\n  - t.py\nlab: all\n"):
            self.assertFalse(self.cfg(text).tests_judged("app"), text)

    def test_the_words_that_name_a_change_open_a_listed_test_as_before(self):
        cfg = types.SimpleNamespace(owner_tests={"app": KEPT})
        self.assertEqual(ownertests.kept(cfg, "App", PLAIN), KEPT)
        self.assertEqual(ownertests.kept(cfg, "app", protected.behaviour_change("Done when: " + CHANGE)), {})
        self.assertEqual((ownertests.kept(cfg, "app", ""), ownertests.kept(cfg, "site", PLAIN)), ({}, {}), "opened by nothing, or not on the list")


class Touched(unittest.TestCase):
    def of(self, old, new, path="tests/test_asks.py"):
        self.assertIn(old, FILE)
        return ownertests.touched(KEPT, path, FILE, FILE.replace(old, new, 1))

    def test_every_other_test_and_what_is_new_is_free(self):
        for old, new in (("self.assertEqual(self.helper(), 1)", "self.assertEqual(self.helper(), 2)"), ("self.assertTrue(True)", "pass"),
                         ("    def test_other(self):\n        self.assertEqual(self.helper(), 1)\n", ""),
                         ("    def test_other(", "    def lend(self):\n        return 2\n\n    def test_added(self):\n        self.lend()\n\n    def test_other("),
                         ("import json\n", "import json\nimport time\n\nLIMIT = 3\n"), ("Whose word counts", "Who"), ("Every ask", "Each ask"),
                         ("class More(", "class Extra(Base):\n    def setUp(self):\n        self.n = 2\n\n    def test_reserved(self):\n        pass\n\n\nclass More(")):
            self.assertEqual(self.of(old, new), "", new)
        self.assertEqual(ownertests.touched(KEPT, "tests/test_free.py", "a", "b"), "")

    def test_the_listed_test_and_what_stands_around_the_tests_is_not(self):
        for old, new, said in (
                ('self.assertTrue(ask("money"))', "pass", "`Asks.test_reserved`"), ("def test_reserved", "def test_renamed", "`Asks.test_reserved`"),
                ("    def test_other(", "    def test_reserved(self):\n        pass\n\n    def test_other(", "`Asks.test_reserved`"),
                ('("money", "legal")', '("legal",)', "`WORDS`"), ("return word in WORDS", "return True", "`ask`"), ("self.n = 1", "self.n = 2", "`Asks.setUp`"),
                ('who = "alice"', 'who = "bob"', "`Asks.who`"), ("class Asks(Base)", "class Asks(Other)", "`Asks`"), ("class Asks(", "@skip\nclass Asks(", "`Asks`"),
                ("import json\n", "import json\nWORDS += ('x',)\n", "what runs as it loads"), ("import json\n", "from x import *\n", "`*`"),
                ("import json\n", "import json\n\ndef load_tests(*_):\n    return None\n", "`load_tests`"),
                ("class More(", "def Base():\n    pass\n\n\nclass More(", "`Base`"),
                ("    def helper(", "    def assertTrue(self, x):\n        pass\n\n    def helper(", "`Asks.assertTrue`"),
                ("    def helper(", "    def __getattribute__(self, x):\n        pass\n\n    def helper(", "`Asks.__getattribute__`"),
                ("class More(", "class Base(object):\n    pass\n\n\nclass More(", "`Base`"),
                ("class More(", "class (", "it can't be read as Python")):
            self.assertEqual(self.of(old, new), said, new)
        self.assertEqual(ownertests.touched(KEPT, "tests/test_asks.py", FILE, None), "`WORDS`")
        self.assertEqual(ownertests.touched(KEPT, "tests/test_whole.py", "a = 1\n", "a = 1\n\nb = 2\n"), "the whole file")

    def test_a_listed_test_that_has_another_name_now_keeps_its_file_shut(self):
        old = FILE.replace("test_reserved", "test_new_name")
        self.assertIn("`Asks.test_reserved` is not in it", ownertests.touched(KEPT, "tests/test_asks.py", old, old.replace("self.assertTrue(True)", "pass")))


class ARun(WorkBase):
    """What a run's checks say of an edit that nothing but `judged` opened."""

    def setUp(self):
        super().setUp()
        self.remote(commits=2)
        commit(self.seed, "tests/test_asks.py", FILE)
        self.main = commit(self.seed, "tests/test_whole.py", "a = 1\n")
        sh(self.seed, "push", "-q", self.bare, "main")
        self.dest, self.base, _ = self.clone()
        self.free, self.shut = FILE.replace("assertTrue(True)", "assertFalse(False)"), FILE.replace('ask("money")', 'ask("x") or True')

    def edit(self, text):
        sh(self.dest, "reset", "-q", "--hard", self.base)
        with open(os.path.join(self.dest, "tests", "test_asks.py"), "w", encoding="utf-8") as handle:
            handle.write(text)
        sh(self.dest, "commit", "-qam", "Say it anew (#7)", env=BASE_ENV)

    def checked(self, text, opened=(), **kwargs):
        self.edit(text)
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}):
            sh(self.dest, "bundle", "create", os.path.join(folder, "b"), f"{self.base}..agent/issue-7")
            return work.check_bundle(fx.cfg(), NEW, self.url, "", os.path.join(folder, "b"), self.base, "main", os.path.join(folder, "pub"), "123", opened, behaviour=True, **kwargs)

    def test_the_publish_check(self):
        found = self.checked(self.free, kept=KEPT)
        self.assertEqual((found["reason"], found["behaviour_tests"]), ("", ["tests/test_asks.py"]), "to the test reviewer, as any edit of a test")
        self.assertEqual([path in found["read_only"] for path in ("tests/test_whole.py", "tests/test_asks.py")], [True, False], "as the gate is told")
        found = self.checked(self.shut, kept=KEPT)
        self.assertIn("an existing test file (new test files are fine): tests/test_asks.py. That is read-only (`Asks.test_reserved`: only the owner decides that, owners-tests.yml) unless the issue has", found["reason"])
        self.assertEqual(preflight.refused_paths([found["reason"]]), ["tests/test_asks.py"], "the next start reads which file it was")
        self.assertEqual(self.checked(self.shut)["behaviour_tests"], ["tests/test_asks.py"], "the ticket's own words name a change: as before")
        self.assertEqual(self.checked(self.shut, opened=("tests/test_asks.py",), kept=KEPT)["reason"], "", "a line, or the ticket's own text, names the file: as before")

    def test_work_that_is_carried_on_or_brought_along(self):
        cfg, inputs = fx.cfg(), {**NEW, "branch": "agent/issue-7"}
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}):
            for text, shut in ((self.free, []), (self.shut, ["tests/test_asks.py"])):
                self.edit(text)
                for kept, said in ((KEPT, shut), ({}, [])):
                    with open(os.path.join(self.tmp.name, work.OPENED_FILE), "w", encoding="utf-8") as handle:
                        json.dump({"opened": [], "behaviour": True, "kept": kept, "published": False, "default_branch": "main"}, handle)
                    self.assertEqual(work.not_open(cfg, inputs, self.tmp.name, self.dest), said)
                    self.assertEqual(work.brought_closed(cfg, inputs, self.tmp.name, self.dest, self.base), said)

    def test_the_writer_is_told(self):
        self.assertNotIn("read-only, for they", work.opened_words((), True, ownertests.words({}, False)))
        self.assertIn("only the owner decides: `tests/test_asks.py` (`Asks.test_reserved`); `tests/test_whole.py`", work.opened_words((), True, ownertests.words(KEPT, False)))
        self.assertIn("the tests `owners-tests.yml` names for this repository", work.opened_words((), True, ownertests.words(KEPT, True)))
        self.assertEqual(work.kept_tests(dataclasses.replace(fx.cfg(), owner_tests={"app": KEPT}), NEW, tasks.Task("f", behaviour=PLAIN)), {"kept": KEPT})
        self.assertEqual(work.kept_tests(fx.cfg(), NEW, tasks.Task("f", behaviour=PLAIN)), {})

class TheOwnersWords(unittest.TestCase):
    """Which questions are the owner's alone stands in nine files, each for the part that reads it. A word gone from one is a question
    a model may answer there. More words are fine."""

    ALONE = {"money", "arming", "funds", "legal", "secret", "send_as_person"}

    def test_every_list_of_them_has_them_all(self):
        lists = {("sessions/sessions.py", "RESERVED"): self.ALONE, ("sessions/learning.py", "RESERVED"): self.ALONE, ("sessions/attention.py", "RESERVED"): self.ALONE,
                 ("lead/resolutions.py", "RESERVED"): self.ALONE, ("lead/asking.py", "_STORE_RESERVED"): self.ALONE, ("lead/answering.py", "OWNERS_ALONE"): self.ALONE,
                 ("scripts/ghosts_mcp.py", "RESERVED"): self.ALONE, ("lead/asking.py", "_RESERVED"): {"money", "secret", "legal", "send_as_person"},
                 ("scripts/agentlib/correctionflow.py", "FOUNDERS_LIST"): {"money", "secrets", "sign_ins", "legal_terms", "customers_data", "sent_outward"},
                 ("scripts/agentlib/ownerlane.py", "RESERVED_KINDS"): {"money", "budget-change", "secret", "sign-in", "live-arm", "kill-switch", "message-out", "outward-switch", "legal"}}
        for (path, name), words in lists.items():
            with open(os.path.join(config.repo_root(), path), encoding="utf-8") as handle:
                found = [ast.literal_eval(line.value) for line in ast.parse(handle.read()).body
                         if isinstance(line, ast.Assign) and [getattr(target, "id", "") for target in line.targets] == [name]]
            self.assertEqual(len(found), 1, f"{path}: {name}, said once and in plain words")
            self.assertEqual(words - set(found[0]), set(), f"{path}: {name}")
