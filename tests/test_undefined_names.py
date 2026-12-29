"""No function reads a name that nothing defines. Python tells only when the line runs: `now` in the store's `_attempt`
(2026-12-25) refused every append that opened a run without a time, a day after its tests passed. This reads each file as the
compiler does, runs none of it, and needs nothing but Python."""

from __future__ import annotations

import builtins
import glob
import os
import symtable
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOLDERS = ("broker", "lead", "mergequeue", "scripts", "sessions")
GIVEN = {*dir(builtins), "__file__", "__annotations__", "__conditional_annotations__", "__module__", "__qualname__", "__path__", "__classdict__"}


def _tables(table):
    yield table
    for child in table.get_children():
        yield from _tables(child)


def undefined(text: str, path: str) -> list[str]:
    """`path:line name (in what)` for each name the file reads as its own module's (or a builtin's) and never sets anywhere. The line is
    the one the function begins on."""
    top = symtable.symtable(text, path, "exec")
    tables = list(_tables(top))
    given = GIVEN | {s.get_name() for s in top.get_symbols() if s.is_local()}
    given |= {s.get_name() for table in tables for s in table.get_symbols() if s.is_declared_global() and s.is_assigned()}
    # `is_local` too: symtable takes a function that is itself called `top` for the module.
    return sorted({f"{path}:{table.get_lineno()} {s.get_name()} (in {table.get_name()})" for table in tables for s in table.get_symbols()
                   if s.is_referenced() and s.is_global() and not s.is_local() and s.get_name() not in given})


class UndefinedNames(unittest.TestCase):
    def test_no_function_reads_a_name_nothing_defines(self):
        files = sorted(p for folder in FOLDERS for p in glob.glob(os.path.join(ROOT, folder, "**", "*.py"), recursive=True))
        self.assertGreater(len(files), 100)
        found = []
        for path in files:
            with open(path, encoding="utf-8") as f:
                found += undefined(f.read(), os.path.relpath(path, ROOT))
        self.assertEqual(found, [])

    def test_one_is_seen_and_what_is_defined_is_not(self):
        self.assertEqual(undefined("def f(started, ended):\n    return (started or ended or\n            now)\n", "a.py"), ["a.py:1 now (in f)"])
        self.assertEqual(undefined("class A:\n    def f(self):\n        return [x for x in missing if x]\n", "a.py"), ["a.py:2 missing (in f)"])
        fine = ("import os.path\nfrom sys import argv as given\n"
                "def f(a, *b, **c):\n    global late\n    late = [x for x in b if len(c)]\n    def g():\n        return a, late, os, given, h, __name__, __file__\n    return g\n"
                "class A:\n    one = 1\n    two = one + 1\n    def m(self):\n        return A, __class__, super().m()\n"
                "def top(entries, now):\n    inner = [now for x in entries]\n    return inner\n"
                "try:\n    import json\nexcept ImportError as e:\n    json = str(e)\nh = lambda z: (y := z, y, json)\n")
        self.assertEqual(undefined(fine, "a.py"), [])


if __name__ == "__main__":
    unittest.main()
