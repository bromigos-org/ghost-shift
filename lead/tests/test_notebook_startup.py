"""The compiled notebook at the lead's startup (docs/lead.md, "The notebook at
startup"): a representative ECHOMANCER fixture (the memory service's
consolidation records, normalized as the compiler's input contract says, and
the owner's corrections) compiles to a versioned notebook the lead loads at
startup through `lead.build`, as `main` does; a notebook that is missing or
not as compiled stops the start; the lead's prompts stay as they are.

    python3 -m unittest discover -s lead/tests -p test_notebook_startup.py -v
"""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import compile_notebook  # noqa: E402
import lead  # noqa: E402
from test_lead import Base, brief  # noqa: E402

LEAD = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).with_name("fixtures") / "notebook" / "echomancer"
HEADINGS = ("Owner profile", "Standing orders", "Policy summary", "Open commitments index")


def compile_fixture(output: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(LEAD / "compile_notebook.py"), "--consolidation", str(FIXTURE / "consolidation.jsonl"),
         "--corrections", str(FIXTURE / "corrections.jsonl"), "--output", str(output)],
        capture_output=True, text=True,
    )


def prompt_digests() -> dict:
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted((LEAD / "prompts").iterdir())}


class NotebookStartup(Base):
    def setUp(self):
        super().setUp()
        self.notebook_path = Path(self.dir.name) / "notebook.md"

    def compiled(self) -> str:
        result = compile_fixture(self.notebook_path)
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.notebook_path.read_text(encoding="utf-8")

    def start(self, **changes):
        """The lead as `main` starts it: `build` on a settings file."""
        settings_file = Path(self.dir.name) / "config.json"
        settings_file.write_text(json.dumps(self.settings_dict(**changes)), encoding="utf-8")
        self.lines.clear()
        return lead.build(str(settings_file), self.lines.append)[1]

    def said(self, event: str) -> list:
        return [entry for entry in map(json.loads, self.lines) if entry.get("event") == event]

    def test_fixture_compiles_to_a_versioned_notebook_of_four_sections(self):
        notebook = self.compiled()
        lines = notebook.splitlines()
        self.assertTrue(190 <= len(lines) <= 200, len(lines))
        self.assertEqual(lines[0], "# Lead notebook")
        self.assertRegex(lines[2], r"^Version: v1-[0-9a-f]{64}$")
        self.assertEqual(tuple(line[3:] for line in lines if line.startswith("## ")), HEADINGS)
        sections = re.split(r"^## ", notebook, flags=re.MULTILINE)[1:]
        for section in sections:
            self.assertIn("\n- ", section)
        # The owner's corrections: two replaced, one kept as replaced, two removed.
        self.assertIn("- Prefers one written Board update a day, before nine\n", sections[0])
        self.assertNotIn("Prefers one short written update on the Board each morning", notebook)
        self.assertIn("- Never send mail in a founder's name, not even a draft reply\n", sections[1])
        self.assertIn("- Confirm the memory service export date with the builder\n", sections[3])
        self.assertNotIn("- Confirm the memory service export date\n", notebook)
        self.assertNotIn("Close the open questions on the Board before Friday", notebook)
        self.assertNotIn("Lab models do non\\-code work first", notebook)

    def test_startup_loads_the_compiled_notebook(self):
        notebook = self.compiled()
        started = self.start(notebook_path=str(self.notebook_path))
        self.assertEqual(started.notebook, notebook)
        self.assertEqual(started.notebook_version, notebook.splitlines()[2].removeprefix("Version: "))
        loaded = self.said("notebook")
        self.assertEqual(len(loaded), 1, self.lines)
        self.assertEqual((loaded[0]["result"], loaded[0]["version"], loaded[0]["lines"]),
                         ("loaded", started.notebook_version, len(notebook.splitlines())))

    def test_startup_without_a_notebook_loads_none(self):
        started = self.start()
        self.assertEqual((started.notebook, started.notebook_version), ("", ""))
        self.assertEqual(self.said("notebook"), [])

    def test_startup_refuses_a_notebook_that_is_missing_or_not_as_compiled(self):
        notebook = self.compiled()
        header, body = notebook.split("\n\n## ", 1)
        body = "## " + body
        fifth = body + "\n## Extra\n\n- One more\n"
        loose = body.replace("\n- ", "\nloose ", 1)
        stray = "- An entry outside every section\n\n" + body
        cases = {
            "missing": None,
            "edited": notebook.replace("before nine", "before ten"),
            "untitled": notebook.replace("# Lead notebook", "# Notebook", 1),
            "fifth section": "# Lead notebook\n\nVersion: v1-" + hashlib.sha256(fifth.encode()).hexdigest() + "\n\n" + fifth,
            "loose line": "# Lead notebook\n\nVersion: v1-" + hashlib.sha256(loose.encode()).hexdigest() + "\n\n" + loose,
            "entry outside a section": "# Lead notebook\n\nVersion: v1-" + hashlib.sha256(stray.encode()).hexdigest() + "\n\n" + stray,
            "short": "# Lead notebook\n\nVersion: v1-" + hashlib.sha256(b"## Owner profile\n").hexdigest() + "\n\n## Owner profile\n",
        }
        for name, text in cases.items():
            with self.subTest(name):
                if text is None:
                    self.notebook_path.unlink()
                else:
                    self.notebook_path.write_text(text, encoding="utf-8")
                with self.assertRaises(lead.SettingsError):
                    self.start(notebook_path=str(self.notebook_path))
                self.assertEqual([entry["result"] for entry in self.said("notebook")], ["failed"])
        with self.assertRaises(lead.SettingsError):
            self.start(notebook_path="notebook.md")

    def test_compiling_and_loading_leave_the_prompts_unchanged(self):
        before = prompt_digests()
        self.compiled()
        started = self.start(notebook_path=str(self.notebook_path))
        self.assertEqual(prompt_digests(), before)
        for attribute, name in (("reading_prompt", "reading.md"), ("brief_prompt", "brief.md"), ("triage_prompt", "triage.md")):
            self.assertEqual(getattr(started, attribute), (LEAD / "prompts" / name).read_text(encoding="utf-8"))
            self.assertNotIn(started.notebook_version, getattr(started, attribute))

    def frontier_requests(self, started):
        """The instructions of each frontier request a judgement call sends."""
        sent = []
        self.frontier = lambda model, body: (sent.append(body["instructions"]), (200, json.dumps(brief())))[1]
        started.gateway.respond("Decide this.", "the case", purpose="decide")
        started.gateway.respond("Write the triage.", "the case", purpose="triage")
        return sent

    def test_frontier_requests_carry_the_notebook_and_its_version(self):
        notebook = self.compiled()
        started = self.start(notebook_path=str(self.notebook_path))
        sent = self.frontier_requests(started)
        self.assertEqual(len(sent), 2)
        for instructions in sent:
            self.assertTrue(instructions.startswith(f"Lead notebook {started.notebook_version}\n"), instructions[:120])
            self.assertIn(notebook.rstrip("\n"), instructions)
        # The same block first on both, the call's own instructions after it.
        self.assertTrue(sent[0].endswith("Decide this.") and sent[1].endswith("Write the triage."))
        self.assertEqual(sent[0].removesuffix("Decide this."), sent[1].removesuffix("Write the triage."))
        # The version is said once, at the first request.
        used = self.said("notebook_used")
        self.assertEqual([(entry["version"], entry["purpose"]) for entry in used], [(started.notebook_version, "decide")])

    def test_local_turns_and_a_lead_without_a_notebook_carry_none(self):
        self.compiled()
        started = self.start(notebook_path=str(self.notebook_path))
        local = []
        self.local = lambda body: (local.append(body["messages"][0]["content"]), (200, "ok"))[1]
        started.gateway.chat("hive", "Size this.", "the case")
        self.assertEqual(local, ["Size this."])
        bare = self.start()
        self.assertEqual(self.frontier_requests(bare), ["Decide this.", "Write the triage."])
        self.assertEqual(self.said("notebook_used"), [])

    def test_the_reader_keeps_the_compiler_shape(self):
        self.assertEqual(lead.NOTEBOOK_SECTIONS, tuple(compile_notebook.SECTIONS.values()))
        self.assertEqual(lead.NOTEBOOK_LINES, (compile_notebook.MIN_LINES, compile_notebook.MAX_LINES))


if __name__ == "__main__":
    unittest.main()
