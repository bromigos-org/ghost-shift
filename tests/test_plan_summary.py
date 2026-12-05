"""The tick's plan summary renders for every kind of action the planner can
make. The plan step writes the summary before Act runs, so an action the
summary cannot name (KeyError) fails the whole tick: an `edit_schedule`
with no `repo` once did, on every tick while an owner's choice waited. This
reads the planner's own code for each action it makes and the fields it
gives it, so a new kind the summary cannot name fails here, not live.
No network."""

from __future__ import annotations

import ast
import dataclasses
import os
import unittest

import fake_github as fx
from fake_github import NOW, FakeGitHub

import plan as plan_script
from agentlib import planner, trackers

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCES = [os.path.join(ROOT, "scripts", "agentlib", name) for name in ("planner.py", "sizeplan.py")]


class Anything(dict):
    """A field's value whatever the summary does with it: empty (so `or {}`
    and `.get` work), and printed as a word."""

    def __str__(self) -> str:
        return "x"

    __repr__ = __str__

    def __format__(self, spec: str) -> str:
        return "x"

    def __hash__(self) -> int:
        return 0


def made_actions() -> list[tuple[str, str, set[str]]]:
    """(where in the code, kind, the fields it is given) for every action
    the planner's code makes: each `self.act(kind, why, field=...)` and
    each `{"type": kind, ...}` it appends itself."""
    found = []
    source_kinds = [source.action for source in trackers.SOURCES]
    for path in SOURCES:
        tree = ast.parse(open(path).read(), path)
        for node in ast.walk(tree):
            at = f"{os.path.basename(path)}:{getattr(node, 'lineno', 0)}"
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "act"
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "self" and node.args):
                fields = {k.arg for k in node.keywords if k.arg}
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    found.append((at, first.value, fields))
                elif isinstance(first, ast.Attribute) and first.attr == "action":
                    found += [(at, kind, fields) for kind in source_kinds]
                else:
                    raise AssertionError(f"{at}: an action whose kind this test cannot read; name it here")
            elif isinstance(node, ast.Dict):
                keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
                if "type" in keys and "why" in keys:
                    kind = node.values[keys.index("type")]
                    if isinstance(kind, ast.Constant) and isinstance(kind.value, str):
                        found.append((at, kind.value, set(keys) - {"type", "why"}))
    return found


class EveryActionKind(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.plan = planner.build_plan(dataclasses.replace(fx.cfg()), self.gh, NOW, 2, [])

    def test_the_planners_actions_are_all_found(self):
        kinds = {kind for _, kind, _ in made_actions()}
        for kind in ("work", "review", "merge", "schedule", "edit_schedule", "choice", "size", "stuck", "note"):
            self.assertIn(kind, kinds, "the reading of the planner's code missed a kind it surely makes")

    def test_the_summary_names_every_action_with_the_fields_the_planner_gives_it(self):
        for at, kind, fields in made_actions():
            action = {"type": kind, "why": "because", **{field: Anything() for field in fields}}
            with self.subTest(at=at, kind=kind):
                summary = plan_script.render_summary(dict(self.plan, actions=[action]))
                self.assertIn("### Decisions", summary)

    def test_an_action_without_a_repo_and_no_case_of_its_own_fails_here(self):
        with self.assertRaises(KeyError):
            plan_script.where({"type": "a_new_kind", "why": "because"})


if __name__ == "__main__":
    unittest.main()
