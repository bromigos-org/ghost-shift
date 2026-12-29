"""No function or class is defined twice in one place: two branches that each
add a method of the same name merge without a conflict, and the later one
silently wins (control#4990 and #5011, `GitHub.edited_comments`, 2026-12-22).

Run: python3 -m unittest tests.test_defined_once -v
"""

import ast
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOLDERS = ("scripts", "scripts/agentlib", "broker", "lead", "mergequeue", "sessions")


def meant(decorator, name: str) -> bool:
    if isinstance(decorator, ast.Attribute):
        return decorator.attr == "overload" or decorator.attr in ("getter", "setter", "deleter") and isinstance(decorator.value, ast.Name) and decorator.value.id == name
    return isinstance(decorator, ast.Name) and decorator.id == "overload"


def twice(tree) -> list:
    """`name (line)` of each function or class defined again in the same body.
    A property's setter or deleter is meant to replace the first (`@x.setter`),
    and so is an `@overload`'s last."""
    found = []
    for body in [tree] + [node for node in ast.walk(tree) if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))]:
        seen = set()
        for node in body.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not any(meant(d, node.name) for d in node.decorator_list):
                found += [f"{node.name} (line {node.lineno})"] if node.name in seen else []
                seen.add(node.name)
    return found


class DefinedOnce(unittest.TestCase):
    def test_no_name_is_defined_twice(self):
        read = 0
        for folder in FOLDERS:
            place = os.path.join(ROOT, folder)
            for name in sorted(os.listdir(place)) if os.path.isdir(place) else ():
                if name.endswith(".py"):
                    with open(os.path.join(place, name), encoding="utf-8") as file:
                        self.assertEqual(twice(ast.parse(file.read())), [], f"{folder}/{name}: the second one silently wins")
                    read += 1
        self.assertGreater(read, 50)

    def test_it_sees_one(self):
        self.assertEqual(twice(ast.parse("class A:\n def b(self): pass\n def c(self): pass\n def b(self): pass\n")), ["b (line 4)"])
        self.assertEqual(twice(ast.parse("class A:\n @property\n def b(self): pass\n @b.setter\n def b(self, x): pass\n")), [])
        self.assertEqual(twice(ast.parse("class A:\n @staticmethod\n def b(): pass\n @staticmethod\n def b(): pass\n")), ["b (line 5)"])
        self.assertEqual(twice(ast.parse("class A:\n @property\n def b(self): pass\n def b(self): pass\n")), ["b (line 4)"])
        self.assertEqual(twice(ast.parse("def a():\n def b(): pass\n def b(): pass\n")), ["b (line 3)"])


if __name__ == "__main__":
    unittest.main()
