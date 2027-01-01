"""Temp folders a test module makes and the module removes when it ends
(2026-12-16: test runs had left about 17,800 folders in the workstation's
/tmp, and tests/run_suite.py now fails a module that leaves any behind).

    from scratch import mkdtemp, tearDownModule  # noqa: F401  (unittest calls tearDownModule)

`mkdtemp` is tempfile.mkdtemp, remembered; `tearDownModule` removes every
folder made so far, so never make one with it as a module is imported
(another module may end first: use atexit). With a test case, `mkdtemp(test)` removes it when that
test ends instead. A test that can hold a TemporaryDirectory should
(self.enterContext(tempfile.TemporaryDirectory())); this is for helpers
and fixtures that only return a path."""

from __future__ import annotations

import shutil
import tempfile

MADE: list = []


def mkdtemp(test=None, **kwargs) -> str:
    path = tempfile.mkdtemp(**kwargs)
    if test is not None:
        test.addCleanup(shutil.rmtree, path, True)
    else:
        MADE.append(path)
    return path


def clean() -> None:
    while MADE:
        shutil.rmtree(MADE.pop(), ignore_errors=True)


def tearDownModule() -> None:
    clean()
