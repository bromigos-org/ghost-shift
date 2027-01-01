"""No name hides another in the same class or module.

Two changes can each give the same name to something, and git merges them
without a conflict: the later one wins and the other is gone, with nothing
said. On 2026-12-16 control#3735 gave the shift doctor's collector a method
`required_checks` and control#3704 an attribute of that name, set in
`__init__`: merged, every call of the method would have failed. A test class
or a test defined twice is worse, since the first simply stops running.

In every Python file of the repository, within one class body or one module:

- a function or a class defined twice;
- a function or a class, and a plain name given the same name beside it;
- `self.<name> = ...` in a class that has a method of that name.

Not a clash: a property's setter, `@overload`, and one definition for each
side of an `if` or a `try` (only one of them runs). A case that is meant is
listed in MEANT by file and name, with why; the rule is never loosened for it.
"""

import ast
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", ".worktrees"}

# (file, name as the test says it): why it is meant.
MEANT = {
    ("tests/test_ghosts_notes_hook.py", "NotesHook.request"):
        "the stand-in broker: a test swaps it for one that answers otherwise, on its own instance alone",
}

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
DEFINITIONS = (*FUNCTIONS, ast.ClassDef)


def extends(node) -> bool:
    """A property's setter, getter or deleter, or an `@overload`: meant to share its name."""
    return any((isinstance(d, ast.Attribute) and d.attr in ("setter", "getter", "deleter", "overload", "register")) or (isinstance(d, ast.Name) and d.id == "overload")
               or (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr == "register")
               for d in getattr(node, "decorator_list", []))


def given(statement) -> list:
    """The plain names this statement gives a value."""
    targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target] if isinstance(statement, ast.AnnAssign) and statement.value else []
    flat = [e for t in targets for e in (t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t])]
    return [t.id for t in flat if isinstance(t, ast.Name)]


def own_nodes(body):
    """Every node under these statements but those of a class inside them, whose `self` is another."""
    stack = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.ClassDef):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def in_body(body, where: str) -> dict:
    found, first, plain = {}, {}, {}
    for node in body:
        if isinstance(node, DEFINITIONS) and not extends(node):
            if node.name in first:
                found[where + node.name] = f"line {node.lineno}: defined again (first at line {first[node.name]})"
            first.setdefault(node.name, node.lineno)
        for name in given(node):
            plain.setdefault(name, node.lineno)
    for name in set(first) & set(plain):
        found.setdefault(where + name, f"line {plain[name]}: a value and a definition (line {first[name]}) share the name")
    return found


def hidden(source: str) -> dict:
    """{name: what hides it} for one file's source."""
    tree = ast.parse(source)
    found = in_body(tree.body, "")
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        found.update(in_body(cls.body, f"{cls.name}."))
        methods = {n.name for n in cls.body if isinstance(n, FUNCTIONS) and not any(isinstance(d, ast.Name) and d.id in ("property", "cached_property")
                                                                                    for d in n.decorator_list) and not extends(n)}
        for node in own_nodes(cls.body):
            if (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and isinstance(node.value, ast.Name)
                    and node.value.id == "self" and node.attr in methods):
                found.setdefault(f"{cls.name}.{node.attr}", f"line {node.lineno}: self.{node.attr} hides the method")
    return found


def files() -> list:
    return sorted(p for p in ROOT.rglob("*.py") if not SKIP & set(p.relative_to(ROOT).parts))


class HiddenNames(unittest.TestCase):
    def test_no_name_hides_another(self):
        read = files()
        found = {(str(path.relative_to(ROOT)), name): why for path in read for name, why in hidden(path.read_text(encoding="utf-8")).items()}
        self.assertGreater(len(read), 100, "the repository's files were read")
        new = [f"{file}: {name}: {why}" for (file, name), why in sorted(found.items()) if (file, name) not in MEANT]
        self.assertEqual(new, [], "rename one of the two (two changes that merged cleanly may each have added it)")
        gone = [f"{file}: {name}" for file, name in MEANT if (file, name) not in found and (ROOT / file).is_file()]
        self.assertEqual(gone, [], "no longer there: take it out of MEANT")
        self.assertTrue(all(isinstance(why, str) and len(why) > 20 for why in MEANT.values()), "each says why it is meant")


class TheRule(unittest.TestCase):
    def names(self, source):
        return sorted(hidden(source))

    def test_the_clash_of_2026_12_16(self):
        self.assertEqual(self.names("class Collector:\n def __init__(self, required_checks=()):\n  self.required_checks: dict = {}\n"
                                    " def required_checks(self):\n  return None\n"), ["Collector.required_checks"])

    def test_defined_twice(self):
        self.assertEqual(self.names("def a(): pass\ndef b(): pass\ndef a(): pass\n"), ["a"])
        self.assertEqual(self.names("class T:\n def test_x(self): pass\n async def test_x(self): pass\n"), ["T.test_x"])
        self.assertEqual(self.names("class T: pass\nclass T: pass\n"), ["T"])

    def test_a_value_and_a_definition(self):
        self.assertEqual(self.names("def limit(): pass\nlimit = 3\n"), ["limit"])
        self.assertEqual(self.names("class A:\n size: int = 3\n def size(self): pass\n"), ["A.size"])
        self.assertEqual(self.names("class A:\n def f(self):\n  self.x, self.f = 1, 2\n"), ["A.f"])

    def test_what_is_no_clash(self):
        for source in (
                "class A:\n @property\n def x(self): pass\n @x.setter\n def x(self, v): pass\n",
                "from typing import overload\n@overload\ndef f(a): ...\n@overload\ndef f(b): ...\ndef f(c): pass\n",
                "try:\n def f(): pass\nexcept ImportError:\n def f(): pass\n",
                "class A:\n def f(self): pass\nclass B:\n def f(self): self.g = 1\n",
                "class A:\n def f(self):\n  class B:\n   def __init__(self): self.f = 1\n",
                "class A:\n def f(self, other): other.f = 1\n",
                "class A:\n size: int\n def f(self): f = 1\n"):
            self.assertEqual(self.names(source), [], source)


if __name__ == "__main__":
    unittest.main()
