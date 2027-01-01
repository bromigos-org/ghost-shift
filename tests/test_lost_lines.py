"""scripts/lost_lines.py: what a merge took from the branch below."""
from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import lost_lines  # noqa: E402

ENV = {"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "HOME": os.devnull,
       **{f"GIT_{who}_{what}": "t@x.invalid" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}}


class LostLines(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        self.git("init", "-q", "-b", "main")
        self.commit("start", a="one\ntwo\nthree\n", b="x\n")
        self.git("checkout", "-q", "-b", "mine")
        self.commit("mine", a="one\nmine\nthree\n")
        self.git("checkout", "-q", "main")
        self.commit("theirs", a="one\ntheirs\nguard\nthree\n", b="x\ny\n")
        self.git("checkout", "-q", "mine")

    def git(self, *arguments, ok=True):
        done = subprocess.run(["git", *arguments], env=ENV, capture_output=True, text=True)
        if ok:
            self.assertEqual(done.returncode, 0, done.stderr)

    def commit(self, words, **files):
        for name, text in files.items():
            with open(name, "w", encoding="utf-8") as handle:
                handle.write(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", words)

    def merge(self, **settled):
        self.git("merge", "main", ok=False)
        self.commit("merge", **settled)

    def run_it(self, *arguments):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = lost_lines.main(list(arguments))
        return code, out.getvalue()

    def test_one_side_taken(self):
        self.merge(a="one\nmine\nthree\n")
        self.assertEqual(lost_lines.lost("main", "HEAD"), {"a": ["theirs", "guard"]})
        code, said = self.run_it("main")
        self.assertEqual((code, said.splitlines()[:3]), (1, ["a: 2", "  - theirs", "  - guard"]))

    def test_both_kept_or_taken_out_on_purpose(self):
        self.merge(a="one\ntheirs\nguard\nmine\nthree\n")
        self.assertEqual(self.run_it("main", "HEAD"), (0, "Nothing of main is lost in HEAD.\n"))
        self.commit("not needed any more", a="one\ntheirs\nmine\nthree\n", b="y\n")
        self.assertEqual(self.run_it("main")[0], 0, "a commit of its own says it")

    def test_one_of_two_alike_and_a_whole_file(self):
        self.git("checkout", "-q", "main")
        self.commit("twice", b="x\ny\ny\n", c="new\n")
        self.git("checkout", "-q", "mine")
        self.git("merge", "main", ok=False)
        os.unlink("c")
        self.commit("merge", a="one\ntheirs\nguard\nmine\nthree\n", b="x\ny\n")
        self.assertEqual(lost_lines.lost("main", "HEAD"), {"b": ["y"], "c": ["new"]})

    def test_a_line_only_moved_or_indented_is_not_lost(self):
        self.merge(a="guard\none\n    theirs\nmine\nthree\n")
        self.assertEqual(lost_lines.lost("main", "HEAD"), {})

    def test_what_it_cannot_say(self):
        self.assertEqual(self.run_it("main"), (2, "could not look: the base is not all in this head: merge it first\n"))
        self.assertEqual(self.run_it("nowhere")[0], 2)
        self.assertEqual(self.run_it("--all")[0], 2)
        self.assertEqual(self.run_it("a", "b", "c")[0], 2)


if __name__ == "__main__":
    unittest.main()
