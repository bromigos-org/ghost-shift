"""Every label name the code or business.yml gives a meaning is on the list of those that decide something
(agentlib/decidinglabels.py), or here with what it is instead. On the forge any job can make and give a label that isn't on
that list. A name the code puts together somewhere else, or reads from a file, is not seen here."""
import ast
import collections
import dataclasses
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import fake_github  # noqa: E402
from agentlib import decidinglabels  # noqa: E402

FOLDERS = ("scripts", "lead", "broker", "sessions", "desk")
# Whole files whose labels are never a ticket's or a pull request's.
OTHERS = {
    "broker/mail_desk.py": "Gmail's", "lead/mailing.py": "Gmail's", "broker/google_desk.py": "a call's", "broker/labalerts.py": "Prometheus's", "broker/labreads.py": "Prometheus's", "broker/pubsub.py": "Gmail's",
    "broker/eventsetup.py": "Google Cloud's",     "broker/gcp.py": "Google Cloud's", "scripts/agentlib/paidbudget.py": "a runner's", "scripts/agentlib/lanes.py": "a runner's", "scripts/agentlib/citations.py": "a report's words",
    "scripts/agentlib/comparison.py": "a comparison's sides", "scripts/agentlib/trial.py": "a comparison's sides", "sessions/pages.py": "a page's fields", "lead/asking.py": "an answer's text",
}
# Names that change nothing that happens to a ticket or pull request in a repository. A tracker item's are the tracker's own:
# they come through the broker, and no job on the forge can touch them.
TRACKERS = "a tracker item's"
INSTEAD = {
    **dict.fromkeys(("board:", "check", "from:", "high", "kind:", "link-only", "medium", "meeting:", "mirror", "needs-", "not-now", "ready", "repo:", "shipping:", "size:", "suggested:", "this-first",
                     "urgent"), TRACKERS),
    "bug": "counted in a project's numbers", "goal:": "what the goal keeper takes as asked for already", "has-pr": "a word in a report",
    **dict.fromkeys(("Healthy", "Synced", "LokiStoresNothing", "PlaneWebhookNotDelivering", "false", "copilot-"), "Prometheus's"),
    **dict.fromkeys(("aarch64", "arm", "blacksmith-"), "a runner's"),
    **dict.fromkeys(("Kind", "color", "description", "github-actions[bot]", "item", "key", "links", "name", "project", "state", "text"), "a field's or a person's, not a label's name"),
    "Waits for the owner's yes": "the heading of a line in a part's document (splitparts.py `owners_parts`)",
    "labeled": "GitHub's word for the event of giving a label",
}
# Settings with "label" in their name that name no ticket's label.
SETTINGS = {"cfg.shell_sets.label": "a runner's", "cfg.plane.ready_label": TRACKERS, "cfg.linear.ready_label": TRACKERS}
_ASKS = ("startswith", "endswith", "isdisjoint", "intersection", "issubset", "issuperset", "removeprefix")
_LABELS = re.compile(r"_?(labels?|\w+_labels?|labels?_\w+|labelled)")


class Code:
    """What the code compares with labels: names -> where."""

    def __init__(self, files: dict):
        self.trees = {path: ast.parse(text) for path, text in files.items()}
        self.modules = {os.path.basename(path)[:-3]: path for path in self.trees}
        self.imported = {path: self._imports(tree) for path, tree in self.trees.items()}
        self.constants = {path: {} for path in self.trees}
        for _ in range(3):                                      # one that is made of another's
            for path, tree in self.trees.items():
                for node in tree.body:
                    for target in node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) and node.value else ():
                        if isinstance(target, ast.Name) and target.id.isupper():
                            self.constants[path][target.id] = self.said(node.value, path)
        self.found = collections.defaultdict(set)
        for path, tree in self.trees.items():
            self._walk(tree, path, frozenset())

    @staticmethod
    def _imports(tree) -> dict:
        """{the name here: (its module, its name there or '')}"""
        out = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                out.update({a.asname or a.name: ((node.module or "").split(".")[-1], a.name) for a in node.names})
            elif isinstance(node, ast.Import):
                out.update({a.asname or a.name: (a.name.split(".")[-1], "") for a in node.names})
        return out

    def _constant(self, path: str, name: str) -> set:
        if name in self.constants[path]:
            return self.constants[path][name]
        module, there = self.imported[path].get(name, ("", ""))
        return self.constants.get(self.modules.get(module), {}).get(there, set())

    def said(self, node, path: str) -> set:
        """The strings a piece of code stands for: written out, a constant's, how an f-string starts."""
        if isinstance(node, ast.Constant):
            return {node.value} if isinstance(node.value, str) else set()
        if isinstance(node, ast.JoinedStr):
            return self.said(node.values[0], path) if node.values else set()
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return set().union(*(self.said(each, path) for each in node.elts))
        if isinstance(node, ast.Starred):
            return self.said(node.value, path)
        if isinstance(node, ast.BinOp):
            return self.said(node.left, path) | (set() if isinstance(node.op, ast.Add) and not isinstance(node.right, (ast.Tuple, ast.List)) else self.said(node.right, path))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("frozenset", "set", "tuple"):
            return set().union(*(self.said(each, path) for each in node.args))
        if isinstance(node, ast.Name) and node.id.isupper():
            return self._constant(path, node.id)
        if isinstance(node, ast.Attribute) and node.attr.isupper() and isinstance(node.value, ast.Name):
            module, there = self.imported[path].get(node.value.id, ("", ""))
            return self.constants.get(self.modules.get(there or module), {}).get(node.attr, set())
        return set()

    @staticmethod
    def labels(node, each=()) -> bool:
        """Is this some ticket's labels, or one of them, by what the code calls it?"""
        if isinstance(node, (ast.Tuple, ast.List, ast.Set, ast.Constant, ast.JoinedStr)):
            return False
        names = (n.id if isinstance(n, ast.Name) else n.attr if isinstance(n, ast.Attribute) else n.value if isinstance(n, ast.Constant) else "" for n in ast.walk(node))
        return any(isinstance(name, str) and not name.isupper() and (name in each or _LABELS.fullmatch(name)) for name in names)

    def _walk(self, node, path: str, each: frozenset) -> None:
        """`each`: what a loop around it calls one label."""
        loops = [node] if isinstance(node, ast.For) else getattr(node, "generators", [])
        each |= {loop.target.id for loop in loops if isinstance(loop.target, ast.Name) and self.labels(loop.iter)}
        self._look(node, path, each)
        for inner in ast.iter_child_nodes(node):
            if not isinstance(inner, (ast.Name, ast.Constant, ast.expr_context)):
                self._walk(inner, path, each)

    def _look(self, node, path: str, each: frozenset) -> None:
        pairs = []
        if isinstance(node, ast.Compare):
            sides = [node.left, *node.comparators]
            pairs = list(zip(sides, sides[1:]))
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.BitAnd, ast.Sub)):
            pairs = [(node.left, node.right)]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _ASKS and node.args:
            pairs = [(node.func.value, node.args[0])]
        for one, other in (*pairs, *(pair[::-1] for pair in pairs)):
            names = self.said(other, path)
            if names and self.labels(one, each):
                for name in names:
                    self.found[name].add(f"{path}:{node.lineno}")


def code() -> dict:
    out = {}
    for top in FOLDERS:
        for folder, _folders, names in os.walk(os.path.join(ROOT, top)):
            for name in names:
                path = os.path.relpath(os.path.join(folder, name), ROOT)
                if name.endswith(".py") and "tests" not in path.split(os.sep) and path not in OTHERS:
                    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
                        text = handle.read()
                    if "label" in text.lower():
                        out[path] = text
    return out


def settings(value, where: str = "cfg") -> list:
    """(which, name) of every setting with "label" in its name."""
    if isinstance(value, (tuple, list)):
        return [found for each in value for found in settings(each, where)]
    if isinstance(value, dict):
        return [found for each in value.values() for found in settings(each, where)]
    if not dataclasses.is_dataclass(value):
        return []
    out = []
    for field in dataclasses.fields(value):
        held, at = getattr(value, field.name), f"{where}.{field.name}"
        if "label" in field.name:
            out += [(at, name) for name in (held.values() if isinstance(held, dict) else held if isinstance(held, (tuple, list, frozenset, set)) else [held]) if isinstance(name, str) and name]
        out += settings(held, at)
    return out


class LabelNames(unittest.TestCase):
    def test_every_one_the_code_looks_for_is_listed(self):
        self.maxDiff, more = None, decidinglabels.of(fake_github.own_business())
        found = Code(code()).found
        self.assertGreater(len(found), 40)
        new = {name: sorted(where)[:3] for name, where in found.items() if re.search(r"\w", name) and name not in INSTEAD and not decidinglabels.decides(name, more)}
        self.assertEqual(new, {}, "a new name: on agentlib/decidinglabels.py's list, or in INSTEAD here with what it is")
        self.assertEqual([name for name in INSTEAD if name not in found or decidinglabels.decides(name)], [], "no longer needed here")

    def test_every_one_business_yml_names_is_listed(self):
        cfg = fake_github.own_business()
        more, found = decidinglabels.of(cfg), settings(cfg)
        self.assertGreater(len(found), 5)
        self.assertEqual([(at, name) for at, name in found if at not in SETTINGS and not decidinglabels.decides(name, more)], [])

    def test_a_new_name_is_seen(self):
        for text in ('if "brand-new" in labels: pass', 'x = [l for l in item["labels"] if l["name"] == "brand-new"]', 'x = {"brand-new"} & _labels(item)', 'x = label.startswith("brand-new")',
                     'NEW = ("brand-new",)\nx = labels & set(NEW)\ny = labels.isdisjoint(NEW)', 'NEW = "brand-new"\ndef f(labels):\n    return NEW not in labels',
                     'x = f"brand-new{one}" in row.get("labels")'):
            self.assertIn("brand-new", Code({"scripts/new.py": text}).found, text)
        there = Code({"scripts/agentlib/one.py": 'LABEL = "brand-new"', "scripts/two.py": "from agentlib import one as one_mod\nx = one_mod.LABEL in labels"}).found
        self.assertEqual(there, {"brand-new": {"scripts/two.py:2"}})


if __name__ == "__main__":
    unittest.main()
