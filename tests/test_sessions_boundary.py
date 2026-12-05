"""No decision reads the session store (docs/sessions.md, "No decision reads
it"). The planner, policy.py and start_check.py decide what starts; the
store is a projection of the ledgers they read and must never become a
second truth. So none of them imports anything of the store: not
sessions/, not agentlib/sessionids.py or agentlib/sessions.py, not the
tick's session step, and not the lead's poll of the store's answers
(lead/resolutions.py) or the lead that runs it (lead/lead.py): an answer
reaches the planner only as a start request through the broker, checked
like any other. Checked on the source, through every module of this
repository they import, however indirectly."""

from __future__ import annotations

import ast
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
DECIDERS = ("scripts/agentlib/planner.py", "scripts/agentlib/policy.py", "scripts/start_check.py")
# The lead's poll of the store's answers, and the lead itself.
POLLER = "lead/resolutions.py"
LEAD = "lead/lead.py"
# `shipments` and `storesources`: what the store is told of releases and the accounts' usage, never a decision's input.
STORE_MODULES = ("sessions", "sessionids", "session_tick", "resolutions", "lead", "shipments", "storesources")


def is_store(module: str) -> bool:
    """Is this module name anything of the session store?"""
    parts = module.split(".")
    return any(part in STORE_MODULES for part in parts)


def imports(path: str) -> set:
    """The module names a file imports, as written ("agentlib.x", "x")."""
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), path)
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = ("." * node.level) + (node.module or "")
            found.add(base)
            found.update(f"{base}.{alias.name}" if base else alias.name for alias in node.names)
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in ("import_module", "__import__"):
            for arg in node.args[:1]:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    found.add(arg.value)
    return found


def local_file(module: str, here: str) -> str | None:
    """The file of this repository a module name stands for, if any."""
    name = module.lstrip(".")
    if module.startswith("."):
        name = "agentlib." + name if os.path.basename(os.path.dirname(here)) == "agentlib" else name
    for candidate in (os.path.join(SCRIPTS, *name.split(".")) + ".py", os.path.join(SCRIPTS, *name.split("."), "__init__.py")):
        if os.path.isfile(candidate):
            return candidate
    return None


class NoDecisionReadsTheStore(unittest.TestCase):
    def test_the_deciders_import_nothing_of_the_store(self):
        for decider in DECIDERS:
            seen, todo = set(), [os.path.join(ROOT, decider)]
            while todo:
                path = todo.pop()
                if path in seen:
                    continue
                seen.add(path)
                for module in imports(path):
                    self.assertFalse(is_store(module), f"{decider} reaches the session store: {os.path.relpath(path, ROOT)} imports {module}")
                    found = local_file(module, path)
                    if found:
                        todo.append(found)
            # The walk did look at something.
            self.assertGreater(len(seen), 1 if decider != "scripts/agentlib/policy.py" else 0, decider)

    def test_the_check_catches_an_import(self):
        for module in ("agentlib.sessionids", "agentlib.sessions", "sessions", "session_tick", "agentlib.sessions.anchor"):
            self.assertTrue(is_store(module), module)
        for module in ("agentlib.starts", "agentlib.planner", "json", "agentlib.session_feed_other", "agentlib.leadtickets", "lead_tick"):
            self.assertFalse(is_store(module), module)

    def test_the_check_catches_the_lead_and_its_poll_of_answers(self):
        """Whatever the poller's file is called, the check knows its name:
        it is the module the lead imports to read the store."""
        for path in (POLLER, LEAD):
            self.assertTrue(os.path.isfile(os.path.join(ROOT, path)), path)
            name = os.path.splitext(os.path.basename(path))[0]
            for module in (name, f"lead.{name}", f"from_lead.{name}"):
                self.assertTrue(is_store(module), module)
        self.assertIn(os.path.splitext(os.path.basename(POLLER))[0], imports(os.path.join(ROOT, LEAD)), "the lead imports the poller by that name")
        # The poller reads the store (its writers' port), so it is the store's side.
        with open(os.path.join(ROOT, POLLER), encoding="utf-8") as handle:
            self.assertIn("/v1/resolutions", handle.read())


if __name__ == "__main__":
    unittest.main()
