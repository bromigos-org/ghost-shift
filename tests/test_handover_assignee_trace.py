"""The assignee update docs/handover-assignee-trace.md documents (control#3427)
is one Python and the real broker parser take: its arguments are read from
the syntax tree by an allowlist (never run), a keyword written twice is
refused before binding, as Python refuses it, the call is bound to the real
`trackers.update` signature, and the update the real `parse_plane_updates`
takes names the ledger line's project and item and the recipient as assignee.
Every code name the trace writes without backticks (snake_case, or private
and dunder names such as `_reassign`) is defined in scripts/ or broker/."""

import ast
import inspect
import json
import os
import re
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for where in (os.path.join(ROOT, "broker"), os.path.join(ROOT, "scripts")):
    sys.path.insert(0, where)

import broker  # noqa: E402
from agentlib import planner, trackers  # noqa: E402

TRACE = os.path.join(ROOT, "docs", "handover-assignee-trace.md")
PROJECT = "66666666-6666-4666-8666-000000000001"
ITEM = "66666666-6666-4666-8666-000000000007"
RECIPIENT = "66666666-6666-4666-8666-000000000102"


def trace() -> str:
    with open(TRACE, encoding="utf-8") as handle:
        return handle.read()


def documented_call() -> str:
    """The `trackers.update(...)` call the trace documents, its placeholders
    filled from the trace's own key example."""
    text = trace()
    call = re.search(r"`(trackers\.update\([^`]*\))`", text).group(1)
    shape = re.search(r"for example `(handover/[^`]+)`", text).group(1)
    key = shape.replace("<repo>", "app").replace("<n>", "501").replace("<run>", "123").replace("<time>", "20261216T090000")
    return call.replace("<a new key per hand-over>", repr(key)).replace("<text>", repr("Designer took over."))


def unquoted_names(text: str) -> set[str]:
    """The code names a text writes without backticks, once quoted code and paths
    are taken out: snake_case words, and private or dunder names (`_reassign`,
    `__init__`), which a word-boundary scan starting at a letter would miss."""
    text = re.sub(r"`[^`]*`", " ", text)
    text = re.sub(r"\b(?:scripts|broker|tests|docs)/[\w/.:-]*", " ", text)
    return set(re.findall(r"(?<!\w)(?:_+[A-Za-z0-9]+(?:_+[A-Za-z0-9]+)*_*|[A-Za-z][A-Za-z0-9]*(?:_+[A-Za-z0-9]+)+_*)(?!\w)", text))


def defined_names() -> set[str]:
    """Every function, class, method and assigned name the Python files of
    scripts/ and broker/ define, read from their syntax trees."""
    names = set()
    for top in ("scripts", "broker"):
        for folder, _dirs, files in os.walk(os.path.join(ROOT, top)):
            for name in files:
                if not name.endswith(".py"):
                    continue
                with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as handle:
                    try:
                        tree = ast.parse(handle.read())
                    except SyntaxError:
                        continue
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        names.add(node.name)
                    elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                        names.add(node.id)
    return names


class Refused(AssertionError):
    """An expression the documented call may not hold."""


def interpret(node, names: dict):
    """The value of one argument, read by an allowlist, never by eval: a str or
    int literal; a known local (`names`, `self` excepted); a local dict
    subscripted by a str literal (`line["item"]`); or a call of a method
    `names["self"]` carries, on plain local names. Anything else is refused."""
    if isinstance(node, ast.Constant) and type(node.value) in (str, int):
        return node.value
    if isinstance(node, ast.Name) and node.id in names and node.id != "self":
        return names[node.id]
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id in names \
            and node.value.id != "self" and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
        held = names[node.value.id]
        if not isinstance(held, dict) or node.slice.value not in held:
            raise Refused(f"no {node.slice.value!r} in {node.value.id}")
        return held[node.slice.value]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) \
            and node.func.value.id == "self" and not node.func.attr.startswith("_") \
            and node.func.attr in vars(names["self"]) and not node.keywords \
            and all(isinstance(arg, ast.Name) for arg in node.args):
        return getattr(names["self"], node.func.attr)(*(interpret(arg, names) for arg in node.args))
    raise Refused(f"not an expression the trace may hold: {ast.unparse(node)}")


def through_the_broker(text: str) -> dict:
    """The update a written `trackers.update(...)` call makes, as the real broker
    parser (broker/broker.py `parse_plane_updates`) takes it. The assignee comes
    from the planner's real `tracker_account`, on a minimal planner state: one
    Plane document with assignment on and the recipient's account."""
    call = ast.parse(text, mode="eval").body
    if not isinstance(call, ast.Call) or ast.unparse(call.func) != "trackers.update" or \
            any(isinstance(arg, ast.Starred) for arg in call.args) or any(word.arg is None for word in call.keywords):
        raise AssertionError(f"not a trackers.update call: {text}")
    # ast.parse takes a repeated keyword; Python's compiler refuses it ("keyword
    # argument repeated"). A dict of keywords would keep only the last one, so
    # it is refused here, before anything is bound.
    words = [word.arg for word in call.keywords]
    repeated = sorted({word for word in words if words.count(word) > 1})
    if repeated:
        raise SyntaxError(f"keyword argument repeated: {', '.join(repeated)}")
    state = SimpleNamespace(docs={"plane": {"assignment": True, "accounts": {"designer": RECIPIENT}}})
    names = {"line": {"item": ITEM, "project": PROJECT}, "recipient": {"id": "designer"},
             "source": SimpleNamespace(kind="plane"),
             "self": SimpleNamespace(tracker_account=lambda source, ghost: planner._Planner.tracker_account(state, source, ghost))}
    args = [interpret(arg, names) for arg in call.args]
    kwargs = {word.arg: interpret(word.value, names) for word in call.keywords}
    inspect.signature(trackers.update).bind(*args, **kwargs)
    parsed = broker.parse_plane_updates(json.dumps({"updates": [trackers.update(*args, **kwargs)]}).encode())
    if not parsed:
        raise AssertionError(f"the broker refuses the update: {text}")
    (update,) = parsed
    return update


class Trace(unittest.TestCase):
    def test_the_documented_call_reaches_the_broker_with_its_project_and_assignee(self):
        parsed = through_the_broker(documented_call())
        self.assertEqual((parsed["project"], parsed["item"], parsed["key"], parsed["assignee"], parsed["as"]),
                         (PROJECT, ITEM, "handover/app/501/123-20261216T090000", RECIPIENT, "designer"))

    def test_each_unquoted_code_name_is_defined(self):
        known = defined_names()
        for name in sorted(unquoted_names(trace())):
            with self.subTest(name=name):
                self.assertIn(name, known)


class Guard(unittest.TestCase):
    def test_a_documented_call_with_a_repeated_keyword_is_refused_before_binding(self):
        """Python refuses a call that repeats a keyword; so does the guard,
        instead of keeping the last value. Binding is never reached."""
        repeated = documented_call().replace(", ghost=", ', assignee="someone-else", ghost=')
        self.assertIn('assignee="someone-else"', repeated)
        with self.assertRaisesRegex(SyntaxError, "keyword argument repeated"):
            compile(repeated, "<trace>", "eval")  # Python's own refusal; compiled, never run
        with mock.patch.object(inspect, "signature", side_effect=AssertionError("bound")), \
                self.assertRaisesRegex(SyntaxError, "keyword argument repeated: assignee"):
            through_the_broker(repeated)

    def test_the_guard_fails_when_the_trace_targets_another_project(self):
        """The trace's own check fails on a trace whose call sends the update
        to another project than the ledger line's."""
        text = trace()
        moved = text.replace('line["item"], line["project"], <a new key', 'line["item"], line["item"], <a new key')
        self.assertNotEqual(moved, text)
        with mock.patch(__name__ + ".trace", return_value=moved):
            self.assertEqual(through_the_broker(documented_call())["project"], ITEM)
            result = unittest.TestResult()
            Trace("test_the_documented_call_reaches_the_broker_with_its_project_and_assignee").run(result)
        self.assertEqual((len(result.failures), len(result.errors)), (1, 0), result.errors)

    def test_a_documented_call_with_an_unknown_keyword_fails(self):
        renamed = documented_call().replace("assignee=", "assign_to=")
        self.assertNotEqual(renamed, documented_call())
        with self.assertRaises(TypeError):
            through_the_broker(renamed)

    def test_arguments_are_read_by_an_allowlist_not_run(self):
        names = {"line": {"item": ITEM}, "recipient": {"id": "designer"}, "source": "plane",
                 "self": SimpleNamespace(tracker_account=lambda source, ghost: ghost["id"])}
        self.assertEqual(interpret(ast.parse('line["item"]', mode="eval").body, names), ITEM)
        self.assertEqual(interpret(ast.parse("self.tracker_account(source, recipient)", mode="eval").body, names), "designer")
        for text in ('__import__("os").getcwd()', 'open("/etc/hostname")', "line.__class__", 'line["item"] + "x"',
                     "self.__class__()", 'self.tracker_account(source, recipient["id"])', "print", "self",
                     'line["missing"]', "[name for name in line]", "lambda: 1", 'line.get("item")', "1.5"):
            with self.subTest(expression=text), self.assertRaises(Refused):
                interpret(ast.parse(text, mode="eval").body, names)

    def test_an_unquoted_private_name_is_scanned_and_an_unknown_one_fails(self):
        text = "Then _reassign keeps people, _reasign does not exist, and __init__ is a dunder (broker/broker.py:5528)."
        self.assertEqual(unquoted_names(text), {"_reassign", "_reasign", "__init__"})
        known = defined_names()
        self.assertIn("_reassign", known)
        self.assertNotIn("_reasign", known)
        result = unittest.TestResult()
        with mock.patch(__name__ + ".trace", return_value="Then _reasign replaces the bot assignees, as _reassign does."):
            Trace("test_each_unquoted_code_name_is_defined").run(result)
        self.assertEqual((len(result.failures), len(result.errors)), (1, 0), result.errors)
        self.assertIn("_reasign", str(result.failures))


if __name__ == "__main__":
    unittest.main()
