"""A scheduled job's run can read the snapshot it was given (2026-12-02:
The other company's guide drafter, an `admin-read` job, had `_admin.json` written
beside it and no tool to open it, on Claude and on the gateway alike).

On the frontier path (Claude Code) the file tools come from one list,
schedules.SNAPSHOT_TOOLS (every tool but `web`), plus any file that
anything else left in the working directory. On the local and gateway path
the files go into the prompt, and the rest is read with `read_file`."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from types import SimpleNamespace

import fake_github  # noqa: F401  (sets up the import path)

from agentlib import localmodel, schedules

import schedule  # scripts/schedule.py

FILE_TOOLS = ["Read", "Glob", "Grep"]


class FrontierFileTools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_every_snapshot_source_gets_the_file_tools(self):
        self.assertEqual(set(schedules.SNAPSHOT_TOOLS), set(schedules.TOOLS) - {"web"}, "derived from the one list")
        for tool in schedules.SNAPSHOT_TOOLS:
            with self.subTest(tool=tool):
                self.assertEqual(schedule.file_tools(SimpleNamespace(tools=(tool,)), self.tmp.name), FILE_TOOLS)

    def test_a_web_only_job_with_nothing_beside_it_gets_none(self):
        self.assertEqual(schedule.file_tools(SimpleNamespace(tools=("web",)), self.tmp.name), [])
        self.assertEqual(schedule.file_tools(SimpleNamespace(tools=()), self.tmp.name), [])

    def test_any_file_in_the_working_directory_gets_them(self):
        """Its read_files, feeds, events or carried call: whatever wrote it."""
        os.makedirs(os.path.join(self.tmp.name, "docs"))
        with open(os.path.join(self.tmp.name, "docs", "x.md"), "w", encoding="utf-8") as handle:
            handle.write("a file")
        self.assertEqual(schedule.file_tools(SimpleNamespace(tools=("web",)), self.tmp.name), FILE_TOOLS)

    def test_the_run_passes_them_to_claude_code(self):
        import inspect
        source = inspect.getsource(schedule.run_model)
        self.assertIn("tools += file_tools(schedule, data_dir)", source)
        self.assertNotIn('{"github-read", "tracker-read", "meeting-read", "calendar-read", "drive-read"}', source, "no hand-kept list of sources")


class GatewayPathReadsTheSnapshot(unittest.TestCase):
    def test_an_admin_snapshot_goes_into_the_first_message(self):
        with tempfile.TemporaryDirectory() as data_dir:
            with open(os.path.join(data_dir, "_admin.json"), "w", encoding="utf-8") as handle:
                json.dump({"schema": 1, "queries": {"signups": 12}}, handle)
            block, paged = localmodel.pack(data_dir, 200_000)
        self.assertIn("_admin.json", block)
        self.assertIn('"signups": 12', block)
        self.assertEqual(paged, {})


if __name__ == "__main__":
    unittest.main()
