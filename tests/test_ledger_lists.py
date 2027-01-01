"""Every ledger a job reads is on the list of the job that fetches them for it.

A run's `ledgers` job brings the ledgers its workflow names (`ledgers_fetch.py fetch FILE --only ...`). A reader of one
that is not on that list gets GitHub's comments while the ledger is GitHub's, and an error once it is not
(agentlib/ledgerread.py `only_github`). On December 23, 2026 the Plane ledger moved to `dual`, review.yml's list did not
name it, and every review of a ticket the bot had opened failed for 19 hours.

So the lists are held to the code: from each command a workflow runs with that file, every function it can reach is
followed, and the ledger of every read on the way (READS) must be on the list. A step of any workflow that reads a ledger
and has no such file fails here too, and so does a read whose ledger can't be told from the code.

Run: python3 -m unittest tests.test_ledger_lists -v
"""

from __future__ import annotations

import ast
import glob
import importlib
import os
import re
import sys
import unittest

import yaml

import test_ledger_classes as classes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import review_chain  # noqa: E402
import work  # noqa: E402
from agentlib import ledgerstore, trackers  # noqa: E402

# What reads a ledger, its title the third argument. The walk ends there: these are given their title.
READS = ("agentlib.runtime.ledger_comments", "agentlib.ledgerread.comments", "agentlib.ledgerread.matching", "agentlib.ledgerread.of_repo")
# {(workflow, the job that fetches): the commands that read its file}.
COMMANDS = {
    ("review.yml", "ledgers"): ("start_check.main", "review.fetch", "review.report"),
    ("work.yml", "ledgers"): ("start_check.main", "work.reads", "work.prepare", "work.verify", "work.review"),
    ("schedule.yml", "ledgers"): ("start_check.main", "schedule.prepare", "schedule.file"),
    ("work.yml", "ledgers_publish"): ("work.finish", "work.kept", "repo_cache_rebuild.main", "sandbox_lookup.rebuild"),
}
# Steps that read a ledger and take no such file: what each reads it from.
WITHOUT = {
    ("tick.yml", "asks_first.main"): "the round's own file, from the folder it is given",
    ("tick.yml", "plan.main"): "the same file, by --ledgers (its `--preflight`, a step before the file is there, reads none)",
    ("tick.yml", "status.main"): "the same file, by --ledgers",
    ("work.yml", "sandbox_lookup.main"): "nothing: only its `rebuild`, a step of its own, reads one",
}
# On the lab's forge (work_home.py): the same commands, and one that writes down a refusal.
FORGE_LAST = ("work.review", "work.refusal", "work.finish")


def _functions() -> dict:
    out = {}
    for path in sorted(glob.glob(os.path.join(SCRIPTS, "agentlib", "*.py")) + glob.glob(os.path.join(SCRIPTS, "*.py"))):
        module = os.path.relpath(path, SCRIPTS)[:-3].replace(os.sep, ".")
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        for fn, aliases in classes._scoped(tree, module):
            out.setdefault(f"{module}.{fn.name}", []).append((module, fn, aliases))
    return out


FUNCTIONS: dict = {}


def setUpModule():
    """The code's trees take 500 MiB, and every worker of tests/run_suite.py loads every module: so not at import.
    On December 24, 2026 four workers held them four times over, and four runners died at their 4 GiB."""
    FUNCTIONS.update(_functions())


def tearDownModule():
    FUNCTIONS.clear()


def titles(module: str, aliases: dict, node) -> set:
    """The ledgers the title in a read stands for; empty when the code doesn't say."""
    if isinstance(node, ast.Constant):
        return {node.value}
    if isinstance(node, ast.Name):
        found = getattr(importlib.import_module(module), node.id, None)
        return {found} if isinstance(found, str) else set()
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        if node.value.id == "source" and node.attr == "title":
            return {source.title for source in trackers.SOURCES}        # each tracker's, in turn
        found = getattr(importlib.import_module(aliases.get(node.value.id, f"agentlib.{node.value.id}")), node.attr, None)
        return {found} if isinstance(found, str) else set()
    return set()


def reached(*starts: str) -> dict:
    """{a function: the one it was reached from} of all that can run from these: what is called, and what is only named
    (a function handed on is called by another)."""
    seen, queue = {start: "" for start in starts}, list(starts)
    while queue:
        name = queue.pop(0)
        if name in READS:
            continue
        for module, fn, aliases in FUNCTIONS.get(name, []):
            found = [called for called, _node in classes._calls(fn, module, aliases)]
            own = {node.id for node in ast.walk(fn) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)} | {arg.arg for arg in ast.walk(fn) if isinstance(arg, ast.arg)}
            for node in ast.walk(fn):
                if isinstance(node, ast.Name) and node.id not in own:      # a variable of its own is no function of that name
                    found.append(aliases.get(node.id, f"{module}.{node.id}"))
                elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    found.append(f"{aliases.get(node.value.id, f'agentlib.{node.value.id}')}.{node.attr}")
            for one in found:
                if one in FUNCTIONS and one not in seen:
                    seen[one] = name
                    queue.append(one)
    return seen


def ledgers_of(*starts: str) -> tuple:
    """({a ledger's name: how the first read of it is reached}, the reads whose ledger can't be told)."""
    seen, found, unknown = reached(*starts), {}, []
    for name in seen:
        if name in READS:
            continue
        for module, fn, aliases in FUNCTIONS.get(name, []):
            for called, node in classes._calls(fn, module, aliases):
                if called not in READS:
                    continue
                way = [name]
                while seen[way[-1]]:
                    way.append(seen[way[-1]])
                told = titles(module, aliases, node.args[2]) if len(node.args) > 2 else set()
                if not told:
                    unknown.append(f"{name}, line {node.lineno}")
                for title in told:
                    found.setdefault(ledgerstore.name_of(title), " < ".join(way))
    return found, unknown


def workflow(name: str) -> dict:
    with open(os.path.join(ROOT, ".github", "workflows", name), encoding="utf-8") as handle:
        return yaml.safe_load(handle)["jobs"]


def fetched(name: str, job: str) -> set:
    said = [step.get("run") or "" for step in workflow(name)[job]["steps"] if "ledgers_fetch.py fetch" in (step.get("run") or "")]
    only = re.search(r"--only (\S+)", said[0])
    return set(only.group(1).split(",")) if only else set(ledgerstore.REGISTRY)      # no list: every one


def steps():
    """(workflow, the command as FUNCTIONS names it, whether the step has the ledgers' file) of every script a step runs."""
    for path in sorted(glob.glob(os.path.join(ROOT, ".github", "workflows", "*.yml"))):
        name = os.path.basename(path)
        for job in (workflow(name) or {}).values():
            for step in job.get("steps") or []:
                for script, command in re.findall(r"python3 (?:-\S+ )*\"?(?:\$\S*/)?scripts/(\w+)\.py\"?(?: ([a-z_]+))?", step.get("run") or ""):
                    start = f"{script}.{command}" if f"{script}.{command}" in FUNCTIONS else f"{script}.main"
                    if start in FUNCTIONS:
                        yield name, start, "LEDGERS_FILE" in (step.get("env") or {})


class Lists(unittest.TestCase):
    def holds(self, have: set, starts: tuple, where: str):
        needs, unknown = ledgers_of(*starts)
        self.assertEqual(unknown, [], "a read whose ledger this test can't tell: give it the ledger's TITLE")
        self.assertIn("runs", needs, "the walk found not even the run ledger: it is broken")
        missing = {name: way for name, way in needs.items() if name in ledgerstore.REGISTRY and name not in have}      # (another is GitHub's for good)
        self.assertEqual(missing, {}, f"{where} doesn't fetch a ledger its commands read: name it there")
        self.assertEqual(have - set(ledgerstore.REGISTRY), set(), f"{where} names what is no ledger")

    def test_every_job_that_fetches_names_what_is_read(self):
        for (name, job), starts in COMMANDS.items():
            with self.subTest(workflow=name, job=job):
                self.holds(fetched(name, job), starts, f"{name}, job {job}")

    def test_the_walk_finds_the_read_that_failed(self):
        """review.py asks who vouched for the ticket: Plane's lines and Linear's."""
        for start in ("review.fetch", "review.report"):
            needs, _unknown = ledgers_of(start)
            self.assertLessEqual({"reviews", "unstick", "plane", "linear"}, set(needs), start)

    def test_the_chains_on_the_forge(self):
        self.holds(set(review_chain.LEDGERS.split(",")), COMMANDS["review.yml", "ledgers"], "review_chain.py LEDGERS")
        with open(os.path.join(SCRIPTS, "work_home.py"), encoding="utf-8") as handle:
            lists = [set(one.split(",")) for one in re.findall(r'"(runs,reviews,[a-z_,]+)"', handle.read())]
        self.assertEqual(len(lists), 3, "prepare's, verify's and finish's")
        for have in lists[:2]:
            self.holds(have, COMMANDS["work.yml", "ledgers"], "work_home.py")
        self.holds(lists[2], FORGE_LAST, "work_home.py finish")

    def test_every_step_that_reads_a_ledger_has_the_file(self):
        """In every workflow: a new step that reads one, or a new workflow, fails here until it takes the file and COMMANDS
        names it, or WITHOUT says what it reads instead."""
        listed = {(name, start) for (name, _job), starts in COMMANDS.items() for start in starts}
        found, reads = set(), {}
        for name, start, given in steps():
            if start not in reads:
                needs, unknown = ledgers_of(start)
                reads[start] = bool(unknown or set(needs) & set(ledgerstore.REGISTRY))
            if given:
                found.add((name, start))
                self.assertIn((name, start), listed, "a step takes the ledgers' file, and COMMANDS doesn't name it")
            elif reads[start] and not given:
                self.assertIn((name, start), WITHOUT, "a step reads a ledger with no copy of it from the store")
        self.assertLessEqual({("review.yml", "review.report"), ("work.yml", "work.prepare"), ("schedule.yml", "schedule.file")}, found)

    def test_the_file_of_each_command_is_the_one_its_list_is_for(self):
        for command, job in work.LEDGERS_JOBS.items():
            self.assertIn(f"work.{command}", COMMANDS["work.yml", job])


if __name__ == "__main__":
    unittest.main()
