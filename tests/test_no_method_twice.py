"""No class defines a method twice: the second silently replaces the first.

On 2026-12-17 a new planner method took the name of the one that decides
whose start label counts, and only the whole suite showed it. The same for
a module's own names: until 2026-12-23 the broker's limit for one call to
Plane also held for the tick's whole answer, which then had no room for the
text of any item a ghost holds; and a writer that went on in its own
conversation read the words meant for a new attempt."""

import ast
import collections
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOLDERS = ("scripts", "broker", "lead", "mergequeue", "sessions", "controller", "desk", "deskview")


def twice(text: str) -> list:
    """`Class.method` for each plain method its class defines again (a property's setter, or any decorated one, is meant)."""
    found = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.ClassDef):
            names = collections.Counter(f.name for f in node.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and not f.decorator_list)
            found += [f"{node.name}.{name}" for name, count in names.items() if count > 1]
    return found


def set_twice(text: str) -> list:
    """The names a module sets, or defines, again at its top level; one built from its own earlier value is meant."""
    names = collections.Counter()
    for node in ast.parse(text).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not node.decorator_list:
            names[node.name] += 1
        elif isinstance(node, ast.Assign):
            uses = {part.id for part in ast.walk(node.value) if isinstance(part, ast.Name)}
            names.update(target.id for target in node.targets if isinstance(target, ast.Name) and target.id not in uses)
    return sorted(name for name, count in names.items() if count > 1)


class NoMethodTwice(unittest.TestCase):
    def test_in_the_engine_and_its_services(self):
        self.assertEqual(self.found(FOLDERS, twice), [])

    def test_no_module_sets_a_name_twice(self):
        self.assertEqual(self.found(FOLDERS, set_twice), [])

    def found(self, folders: tuple, clashes) -> list:
        found = []
        for start in folders:
            for folder, dirs, files in os.walk(os.path.join(ROOT, start)):
                dirs[:] = [d for d in dirs if d != "node_modules"]
                for name in files:
                    if name.endswith(".py"):
                        path = os.path.join(folder, name)
                        with open(path, encoding="utf-8") as file:
                            found += [f"{os.path.relpath(path, ROOT)}: {clash}" for clash in clashes(file.read())]
        return found

    def test_it_would_see_one(self):
        self.assertEqual(set_twice("A = 1\nB = 2\nA = 3\ndef f(): pass\nclass f: pass\n"), ["A", "f"])
        self.assertEqual(set_twice("A = 1\nA = A + 1\nif A:\n    B = 1\nelse:\n    B = 2\n"), [])
        self.assertEqual(twice("class A:\n    def f(self): pass\n    def f(self, x): pass\n"), ["A.f"])
        self.assertEqual(twice("class A:\n    @property\n    def f(self): pass\n    @f.setter\n    def f(self, x): pass\n"), [])


if __name__ == "__main__":
    unittest.main()
