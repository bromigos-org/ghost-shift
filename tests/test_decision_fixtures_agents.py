"""Fixture decision records for the control repository (control#5873, ticket 3167;
the narrowed part of control#3463).

The records below are what a test of the writer's first prompt reads as "the
ticket repository's own records" (docs/decisions/README.md, "Routing" and "Who
reads them"): a small docs/decisions/ folder of the control repository, as
{file name: text}. They are held here to the shape the real records keep, by
the real parser and linter (scripts/agentlib/decisions.py `parse`, `lint`,
`route`), never by a looser copy of them: a fixture the parser would refuse is
refused here too.

This file imports nothing from scripts/work.py, so it loads without the work
module: a later test of the prompt's assembly takes FILES, REPO, PATHS, the
expected routes and `verbatim` from here (`from test_decision_fixtures_agents
import ...`).
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import decisions  # noqa: E402

REPO = "agents"
# The paths an agents ticket about the work prompt may change.
PATHS = ["scripts/work.py"]

FILES = {
    # No `Applies to:`: applies to every run, in every repository.
    "20261201-090000-ghosts-read-the-records-before-the-task.md": """# 20261201-090000 — Ghosts read the records before the task

Status: accepted (the coordinator, 2026-12-01)

"Read the records first, then the ticket." A ghost reads the records that apply to its change before it reads its task.

Where it lives: prompts/work-new.md, step 1.
""",
    # Older and superseded (its status says so, and the newer record says `Supersedes:`): never in force.
    "20261202-110000-the-writer-reads-every-record-in-full.md": """# 20261202-110000 — The writer reads every record in full

Status: superseded by 20261206-090000 (the coordinator, 2026-12-06)
Applies to: repos agents

The writer is given every record of the repository in full, however many there are.

Where it lives: scripts/work.py, the prepare job.
""",
    # Another repository's record, pulled into an agents run only as a dependency of one that applies.
    "20261203-080000-records-are-read-from-the-default-branch-only.md": """# 20261203-080000 — Records are read from the default branch only

Status: accepted (the coordinator, 2026-12-03)
Applies to: repos brodec

"Never from the change." A repository's records are read from its default branch, never from the branch under work.

Where it lives: the verify job's fetch of the default branch.
""",
    # Another repository's record, for its own runs only.
    "20261204-120000-phone-screens-show-names-not-ids.md": """# 20261204-120000 — Phone screens show names, not ids

Status: accepted (the coordinator, 2026-12-04)
Applies to: repos brodec; paths lib/**

A label on a phone screen shows a name; an id is reachable only by copying it.

Where it lives: lib/ui/labels.dart.
""",
    # For agents runs that change the work prompt, building on the default-branch record above.
    "20261205-100000-the-first-prompt-ends-with-the-repository-records.md": """# 20261205-100000 — The first prompt ends with the repository's records

Status: accepted (the coordinator, 2026-12-05)
Applies to: repos agents; paths scripts/work.py, prompts/*.md
Depends on: 20261203-080000

"The records are the last thing they read before the ticket." The ticket repository's records that apply, word for word, come right before the task.

Where it lives: scripts/work.py, build_prompt.
""",
    # Supersedes the record of 2026-12-02.
    "20261206-090000-the-writer-reads-the-records-that-apply.md": """# 20261206-090000 — The writer reads the records that apply

Status: accepted (the coordinator, 2026-12-06)
Applies to: repos agents
Supersedes: 20261202-110000

The writer is given the records that apply to its repository and paths, whole, and every other record by id and title.

Where it lives: scripts/work.py, writer_decisions.
""",
    # For agents runs of kind docs only.
    "20261207-150000-a-docs-change-names-the-page-it-changes.md": """# 20261207-150000 — A docs change names the page it changes

Status: accepted (the coordinator, 2026-12-07)
Applies to: repos agents; kinds docs

A docs ticket's pull request names the page it changes in its title.

Where it lives: prompts/work-new.md.
""",
    # For agents runs that change the broker only.
    "20261208-170000-the-broker-logs-every-read.md": """# 20261208-170000 — The broker logs every read

Status: accepted (the coordinator, 2026-12-08)
Applies to: repos agents; paths broker/**

The broker writes one audit line for each read it serves.

Where it lives: broker/broker.py.
""",
}

# What `decisions.route` loads for an agents run changing PATHS, newest first.
ROUTED_FIX = ["20261206-090000", "20261205-100000", "20261203-080000", "20261201-090000"]
ROUTED_DOCS = ["20261207-150000"] + ROUTED_FIX


def records() -> list[dict]:
    """The fixtures as the engine reads a folder of records (`decisions.read_files`)."""
    return decisions.read_files(FILES)


def verbatim(record_id: str) -> str:
    """A fixture record as the engine quotes it to a run: its entry in the DECISION RECORDS block
    (`decisions.prompt_block`, the same `_entry` text `decisions.sources_block` gives scripts/work.py),
    which keeps every line of the record's text and adds only the clause marks `[cN]`."""
    record = next(r for r in records() if r["id"] == record_id)
    text, shown = decisions.prompt_block([record])
    assert shown == [record_id], f"{record_id} is not quoted in full"
    return text


class FixturesAreRecords(unittest.TestCase):
    """Each fixture is a record of the real shape, by the real parser; the set lints clean."""

    def test_each_fixture_parses_as_the_record_its_name_says(self):
        for name, text in FILES.items():
            with self.subTest(name=name):
                record = decisions.parse(name, text)
                self.assertIsNotNone(record, f"{name} is not a record of the shape docs/decisions/README.md gives")
                self.assertEqual(name[:15], record["id"])
                self.assertEqual(text.splitlines()[0].split(" — ", 1)[1], record["title"])
        self.assertEqual(len(FILES), len(records()))

    def test_the_set_lints_clean(self):
        self.assertEqual([], decisions.lint(records(), FILES))

    def test_the_parser_refuses_a_broken_fixture(self):
        """The fixtures are checked by the parser that refuses a broken record, not by a looser stand-in."""
        name = "20261205-100000-the-first-prompt-ends-with-the-repository-records.md"
        good = FILES[name]
        broken = {
            "routing line of another shape": good.replace("Applies to: repos agents;", "Applies to: repo agents;"),
            "heading id not the file's": good.replace("# 20261205-100000", "# 20261205-100001"),
            "no status line": good.replace("Status: accepted (the coordinator, 2026-12-05)\n", ""),
            "dependency of another shape": good.replace("Depends on: 20261203-080000", "Depends on: yesterday's"),
        }
        for why, text in broken.items():
            with self.subTest(why=why):
                self.assertNotEqual(good, text)
                self.assertIsNone(decisions.parse(name, text))

    def test_routing_and_dependency_lines_are_read(self):
        by_id = {r["id"]: r for r in records()}
        self.assertEqual({"repos": ["agents"], "paths": ["prompts/*.md", "scripts/work.py"]}, by_id["20261205-100000"]["applies"])
        self.assertEqual(["20261203-080000"], by_id["20261205-100000"]["depends_on"])
        self.assertEqual({}, by_id["20261201-090000"]["applies"])
        self.assertEqual("superseded", by_id["20261202-110000"]["status"])


class FixturesRouteForAnAgentsRun(unittest.TestCase):
    """What an agents run loads from the fixtures (docs/decisions/README.md, "Routing")."""

    def test_in_force_drops_the_superseded_record(self):
        live = [r["id"] for r in decisions.in_force(records())]
        self.assertNotIn("20261202-110000", live)
        self.assertEqual(sorted(live, reverse=True), live)
        self.assertEqual(len(FILES) - 1, len(live))

    def test_an_agents_fix_run_loads_only_what_applies_newest_first(self):
        self.assertEqual(ROUTED_FIX, [r["id"] for r in decisions.route(records(), REPO, PATHS, "fix")])

    def test_a_docs_run_also_loads_the_docs_record(self):
        self.assertEqual(ROUTED_DOCS, [r["id"] for r in decisions.route(records(), REPO, PATHS, "docs")])

    def test_another_repositorys_record_comes_in_only_as_a_dependency(self):
        routed = {r["id"] for r in decisions.route(records(), REPO, PATHS, "fix")}
        self.assertNotIn("20261204-120000", routed)
        self.assertIn("20261203-080000", routed)
        # Without the record that depends on it (a run changing other paths), it stays out.
        elsewhere = [r["id"] for r in decisions.route(records(), REPO, ["docs/how-it-works.md"], "fix")]
        self.assertEqual(["20261206-090000", "20261201-090000"], elsewhere)

    def test_a_broker_change_loads_the_broker_record(self):
        routed = [r["id"] for r in decisions.route(records(), REPO, ["broker/broker.py"], "fix")]
        self.assertEqual(["20261208-170000", "20261206-090000", "20261201-090000"], routed)

    def test_repository_names_match_without_case(self):
        self.assertEqual(ROUTED_FIX, [r["id"] for r in decisions.route(records(), "Agents", PATHS, "fix")])


class FixturesAreKeptVerbatim(unittest.TestCase):
    """What the engine quotes of each fixture is the file's own text, line for line, read from FILES
    here and not from `verbatim`: a fixture line the parser would drop or change fails it."""

    MARK = re.compile(r"^\[c([0-9]+)\] ")
    HEAD = ("Status:", "Applies to:", "Depends on:", "Cites:")

    def mismatches(self, text: str, quoted: str) -> list[str]:
        """Where `quoted` is not the record file `text` line for line: its heading as the block's
        `## ` heading, its Status line as it is, then each line of its text unchanged but for a clause
        mark `[cN]`, numbered from 1. [] when it is."""
        lines = text.split("\n")
        # The head is the block of lines from Status on (docs/decisions/README.md); what follows it is the text.
        first = next((n for n, line in enumerate(lines) if line.startswith("Status:")), 1)
        last = first
        while last + 1 < len(lines) and lines[last + 1].startswith(self.HEAD):
            last += 1
        status = lines[first]
        body = "\n".join(lines[1:first] + lines[last + 1:]).strip("\n").split("\n")
        got = quoted.rstrip("\n").split("\n")
        marks = [int(m.group(1)) for m in map(self.MARK.match, got[2:]) if m]
        wrong = []
        if got[:1] != ["#" + lines[0]]:
            wrong.append("heading")
        if got[1:2] != [status]:
            wrong.append("status line")
        if marks != list(range(1, len(marks) + 1)):
            wrong.append("clause marks")
        if body != [self.MARK.sub("", line) for line in got[2:]]:
            wrong.append("text")
        return wrong

    def test_each_line_of_the_file_reaches_the_quote_unchanged(self):
        for record_id in ROUTED_DOCS:
            with self.subTest(record_id=record_id):
                name = next(n for n in FILES if n.startswith(record_id + "-"))
                self.assertEqual([], self.mismatches(FILES[name], verbatim(record_id)))

    def test_a_line_the_parser_would_drop_is_caught(self):
        """The control: the same comparison, on a fixture with a text line the parser takes for a head
        line (so the engine does not quote it), reports the text as changed."""
        name = "20261205-100000-the-first-prompt-ends-with-the-repository-records.md"
        text = FILES[name].replace("Where it lives:", "Depends on: nothing else.\n\nWhere it lives:")
        self.assertNotEqual(FILES[name], text)
        quoted, shown = decisions.prompt_block([decisions.parse(name, text)])
        self.assertEqual(["20261205-100000"], shown)
        self.assertEqual(["text"], self.mismatches(text, quoted))

    def test_an_agents_run_is_shown_each_routed_record_whole_and_no_other(self):
        """The block scripts/work.py builds (`decisions.sources_block` over the routed records) quotes each
        routed fixture whole, newest first, and nothing of the records the route left out."""
        block, shown = decisions.sources_block([], decisions.route(records(), REPO, PATHS, "fix"))
        self.assertEqual(ROUTED_FIX, shown)
        at = [block.index(verbatim(record_id)) for record_id in ROUTED_FIX]
        self.assertEqual(sorted(at), at)
        for record_id in set(r["id"] for r in records()) - set(ROUTED_FIX):
            self.assertNotIn(record_id + " — ", block)

    def test_crlf_line_ends_read_as_the_same_record(self):
        name = "20261205-100000-the-first-prompt-ends-with-the-repository-records.md"
        crlf = FILES[name].replace("\n", "\r\n")
        self.assertEqual(decisions.parse(name, FILES[name]), decisions.parse(name, crlf))


class NoWorkImport(unittest.TestCase):
    """Loading the fixtures leaves scripts/work.py unloaded (control#5873's narrowed "Done when"), directly or
    through anything they import (agentlib/decisions.py among it), and under any module name: checked in a fresh
    interpreter that is watched for any read of scripts/work.py's source. Its bytecode cache points at an empty
    folder, so every import reads its source; an `import work` and the `spec_from_file_location` load this
    repository's tests use under other names both read it."""

    TESTS = os.path.dirname(os.path.abspath(__file__))
    WORK = os.path.join(os.path.dirname(TESTS), "scripts", "work.py")

    def read_work(self, statement: str) -> str:
        """Run `statement` after a hook that notes every opening of scripts/work.py; "True" when one happened."""
        probe = (
            "import os, sys\n"
            f"work = os.path.realpath({self.WORK!r})\n"
            "seen = []\n"
            "sys.addaudithook(lambda event, args: seen.append(1) if event == 'open' and isinstance(args[0], str)"
            " and os.path.realpath(args[0]) == work else None)\n"
            f"sys.path.insert(0, {self.TESTS!r})\n"
            f"{statement}\n"
            "print(bool(seen))\n"
        )
        with tempfile.TemporaryDirectory() as cache:
            done = subprocess.run(
                [sys.executable, "-X", f"pycache_prefix={cache}", "-c", probe],
                capture_output=True, text=True, timeout=120, cwd=self.TESTS,
            )
        self.assertEqual(0, done.returncode, done.stderr)
        return done.stdout.strip().splitlines()[-1]

    def test_loading_the_fixtures_does_not_load_work(self):
        self.assertEqual("False", self.read_work("import test_decision_fixtures_agents as f; f.records(); f.verbatim('20261201-090000')"))

    def test_the_probe_sees_an_import_of_work(self):
        """The control: the same probe reports work when something imports it by its name."""
        self.assertEqual("True", self.read_work("import test_decision_fixtures_agents; import work"))

    def test_the_probe_sees_work_loaded_under_another_name(self):
        """The control: a load by file under another name, kept out of sys.modules, is seen too."""
        load = (
            "import importlib.util, test_decision_fixtures_agents; "
            f"spec = importlib.util.spec_from_file_location('another_name', {self.WORK!r}); "
            "spec.loader.exec_module(importlib.util.module_from_spec(spec))"
        )
        self.assertEqual("True", self.read_work(load))


if __name__ == "__main__":
    unittest.main()
