"""No method name is defined twice across the planner and its mixins. Python
keeps the first silently: on 2026-12-25 a new `merged_waiting` took the place
of one in vectorasks.py, and only a far-off test noticed."""

from __future__ import annotations

import types
import unittest

from agentlib import planner

# Names one class overrides on purpose: {name: why}.
WANTED: dict = {}


def defined_twice(cls) -> dict:
    found: dict = {}
    for part in cls.__mro__[:-1]:
        for name, value in vars(part).items():
            if isinstance(value, (types.FunctionType, staticmethod, classmethod, property)) and not name.startswith("__"):
                found.setdefault(name, []).append(f"{part.__module__}.{part.__name__}")
    return {name: where for name, where in found.items() if len(where) > 1}


class Names(unittest.TestCase):
    def test_no_method_is_defined_twice(self):
        self.assertEqual({name: where for name, where in defined_twice(planner._Planner).items() if name not in WANTED}, {})

    def test_the_check_sees_one(self):
        mixin = type("Mixin", (), {"wait": lambda self: None})
        self.assertIn("wait", defined_twice(type("Both", (planner._Planner, mixin), {})))


if __name__ == "__main__":
    unittest.main()
