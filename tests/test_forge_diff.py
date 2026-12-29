"""The diff of two trees, made by git from the files alone (agentlib/forgediff.py)."""

from __future__ import annotations

import hashlib
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
from agentlib import forgediff  # noqa: E402


def blob(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def side(files: dict) -> dict:
    return {path: ("blob", "100644", blob(data)) for path, data in files.items()}


def between(before: dict, after: dict, limit: int = 10_000):
    held = {blob(data): data for files in (before, after) for data in files.values()}
    return forgediff.between(side(before), side(after), lambda _path, sha: held[sha], limit)


class ForgeDiff(unittest.TestCase):
    def test_a_change_an_added_file_and_one_that_went(self):
        diff, cut = between({"a": b"1\n", "gone": b"x\n"}, {"a": b"2\n", "wörld b": b"new\n"})
        self.assertFalse(cut)
        for line in ("-1", "+2", "+new", "deleted file mode 100644", "new file mode 100644"):
            self.assertIn(line, diff.splitlines())

    def test_a_change_of_bytes_that_are_no_text_is_said(self):
        self.assertIn("-\ufffd\n+\ufffd", between({"a": b"\xe9\n"}, {"a": b"\xe8\n"})[0])
        self.assertIn("Binary files a/a and b/a differ", between({"a": b"\0"}, {"a": b"\0\0"})[0])          # as GitHub's diff has it

    def test_attributes_of_the_change_hide_nothing(self):
        self.assertIn("+2", between({"a": b"1\n"}, {"a": b"2\n", ".gitattributes": b"* -diff binary\n"})[0].splitlines())

    def test_a_name_git_leaves_out_is_an_error(self):
        for name in ("foo/../x", ".git/config", "/x", "a//b"):
            with self.assertRaises(forgediff.Unmade, msg=name):
                between({"a": b"1\n"}, {"a": b"2\n", name: b"hidden\n"})

    def test_content_that_is_not_what_its_name_says(self):
        with self.assertRaises(forgediff.Unmade):
            forgediff.between({}, side({"a": b"1\n"}), lambda _path, _sha: b"2\n", 100)


if __name__ == "__main__":
    unittest.main()
