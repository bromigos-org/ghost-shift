"""Which existing tests stay read-only when only business.yml
`existing_tests: judged` would open them (docs/security.md, "The tests that
hold what the owner decides").

`judged` lets any "Done when" open the existing tests to a run, for two
models to agree on. A few tests are all that keeps something only the owner
decides: which questions are theirs alone, who may set the mail switches, who
may approve. `owners-tests.yml` beside business.yml names them, by repository.
For those the rule is what it was before `judged`: the ticket's "Done when"
names a change of behaviour, or a line or the ticket's own text names the
file. Nothing here is asked when a change lands, and nobody waits for it.

`judged` counts only in a repository the list has: elsewhere nobody looked
which tests are the owner's.
"""

from __future__ import annotations

import ast
import os
import re

from . import miniyaml

LIST = "owners-tests.yml"
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_HOOKS = ("load_tests", "setUpModule", "tearDownModule", "*")


def read(folder: str) -> dict:
    """{repository in small letters: {test file: its listed tests, `Class.test`, or () for the whole file}}. A list that
    is missing or can't be read names no repository, so `judged` opens nothing."""
    try:
        with open(os.path.join(folder, LIST), encoding="utf-8") as handle:
            data = miniyaml.loads(handle.read())
    except (OSError, UnicodeDecodeError, miniyaml.YamlError):
        return {}
    found: dict = {}
    for repo, lines in (data.items() if isinstance(data, dict) else ()):
        if not isinstance(lines, list):
            return {}
        files = found.setdefault(str(repo).lower(), {})
        for line in lines:
            path, _, test = str(line).partition(" ")
            files.setdefault(path, set()).add(test.strip())
    return {repo: {path: () if "" in tests else tuple(sorted(tests)) for path, tests in files.items()} for repo, files in found.items()}


def kept(cfg, repo: str, behaviour: str, filed: bool = False) -> dict:
    """The listed tests of this repository that a run may not edit; none when the ticket's "Done when" (`behaviour`,
    agentlib/task.py) names a change itself: that opened them before `judged` too. Not in a
    ticket the system filed (`filed`, agentlib/filedtests.py): there no words open them."""
    from . import protected
    return {} if not behaviour or protected.names_change(behaviour) and not filed else cfg.owner_tests.get(repo.lower(), {})


def words(kept: dict, here: bool) -> str:
    """The same for the writer. `here`: it works in the control repository, so it can read the list itself."""
    return f"the tests `{LIST}` names for this repository" if kept and here else "; ".join(f"`{path}`" + (f" ({', '.join(f'`{test}`' for test in tests)})" if tests else "") for path, tests in sorted(kept.items()))


def touched(kept: dict, path: str, before: str | None, after: str | None) -> str:
    """What an edit of this file changes that it may not, in words, or ''. Of a file with single tests on the list, those
    tests and everything around the tests stay as they are; every other test of it is free, and so is a new name."""
    if path not in kept:
        return ""
    if not kept[path]:
        return "the whole file"
    try:
        old, new = _pieces(before or "", kept[path]), _pieces(after or "", kept[path])
    except (SyntaxError, ValueError, RecursionError):
        return "it can't be read as Python"
    gone = missing(before or "", kept[path])
    if gone:
        return f"`{gone[0]}` is not in it under that name, so {LIST} needs the new one"
    from unittest import TestCase
    known = {"", *_HOOKS, *dir(TestCase), *re.findall(r"\w+", before or "")}
    for piece in sorted(set(old) | set(new)):
        holder, name = piece
        if holder and (holder, "") not in old:
            name = "" if name else holder       # a new class: its own name counts, what it holds is its own
            if not name:
                continue
        if old.get(piece) != new.get(piece) and (piece in old or name in known or name.startswith("__")):
            return f"`{'.'.join(part for part in piece if part)}`" if any(piece) else "what runs as it loads"
    return ""


def missing(text: str, tests: tuple) -> list:
    """The listed tests that this file has not."""
    have = _pieces(text, tests)
    return [test for test in tests if tuple(test.split(".", 1)) not in have]


def _pieces(text: str, tests: tuple) -> dict:
    """{(class or '', name): what stands there, without line numbers}, but for the tests that are not listed. A class's own
    line is (class, ''), what a file runs as it loads is ('', '')."""
    found: dict = {}

    def add(holder: str, name: str, part) -> None:
        found.setdefault((holder, name), []).append(part if isinstance(part, str) else ast.dump(part))

    def take(holder: str, body: list) -> None:
        for line in body:
            if isinstance(line, ast.Expr) and isinstance(line.value, ast.Constant):
                continue                                                    # a docstring
            if isinstance(line, ast.ClassDef) and not holder:
                add(line.name, "", ast.dump(ast.ClassDef(line.name, line.bases, line.keywords, [], line.decorator_list)))
                take(line.name, line.body)
            elif isinstance(line, _DEFS):
                if not (holder and line.name.startswith("test") and f"{holder}.{line.name}" not in tests):
                    add(holder, line.name, line)
            elif isinstance(line, (ast.Import, ast.ImportFrom)):
                for alias in line.names:
                    add(holder, (alias.asname or alias.name).split(".")[0], f"{getattr(line, 'level', 0)} {getattr(line, 'module', '')} {alias.name}")
            elif isinstance(line, ast.Assign) and all(isinstance(target, ast.Name) for target in line.targets):
                for target in line.targets:
                    add(holder, target.id, line)
            else:
                add(holder, "", line)
    take("", ast.parse(text).body)
    return found
