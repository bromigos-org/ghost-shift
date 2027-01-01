"""docs/schedules.md, "Citations": the paragraph on scheduler-authored marks
and the citations in the model's prose names code and mark shapes; each name
must still be the code's, and each thing it says must hold in that code
. The paragraph's wording itself is the acceptance contract's
grep, not this file's."""

from __future__ import annotations

import os
import re
import tempfile
import types
import unittest
from unittest import mock

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import citations, prompts, quiet

import schedule  # scripts/schedule.py

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOTE = "*Written by gpt-6.2-sol through the gateway, not Claude: both Claude accounts were over their pace line.*"
SOURCE = "https://example.org/upload-test"


def manual() -> str:
    with open(os.path.join(ROOT, "docs", "schedules.md"), encoding="utf-8") as handle:
        return handle.read()


def marks_paragraph() -> str:
    found = re.search(r"^## Citations\n(.*?)^## ", manual(), re.S | re.M)
    section = found.group(1) if found else ""
    return next((p for p in section.split("\n\n") if p.startswith("**Scheduler-authored marks")), "")


def shape(form: str) -> re.Pattern:
    """A form the manual writes with `...` for the part that varies."""
    return re.compile("^" + ".+".join(re.escape(part) for part in form.split("...")) + "$")


def cite(digest: str) -> tuple[str, str]:
    """scripts/schedule.py `cite` as the file job runs it for a web job on the
    lab's model: no archive (IN_SHA256 unset, so nothing is unpacked), the
    run's own read page as its one source. (the digest it files, what it printed)"""
    with tempfile.TemporaryDirectory() as runner_temp, \
            mock.patch.dict(os.environ, {"RUNNER_TEMP": runner_temp}), \
            mock.patch("builtins.print") as printed:
        os.environ.pop("IN_SHA256", None)
        digest, _ = schedule.cite(types.SimpleNamespace(org="example", control_repo="agents"), digest, [], read_sources=[SOURCE])
    return digest, " ".join(str(c.args[0]) for c in printed.call_args_list)


class TheManualNamesTheCode(unittest.TestCase):
    """Fails when the code is renamed or a mark changes shape and the manual
    is left behind."""

    def setUp(self):
        self.paragraph = marks_paragraph()
        self.assertTrue(self.paragraph, "the Citations section has no paragraph on scheduler-authored marks")
        self.named = re.findall(r"`([^`]+)`", self.paragraph)

    def test_every_function_it_names_is_there(self):
        functions = [n for n in self.named if re.fullmatch(r"[a-z_]+(?:\.[a-z_]+)?", n)]
        self.assertEqual(sorted(functions), ["model_note_split", "prompts.neutralise"])
        for name in functions:
            module, _, attr = name.rpartition(".")
            owner = {"": schedule, "prompts": prompts}[module]
            self.assertTrue(callable(getattr(owner, attr, None)), name)

    def test_the_wrote_mark_has_the_shape_it_writes(self):
        form = next(n for n in self.named if "agent-schedule-wrote" in n)
        for by in quiet.WROTE:
            self.assertRegex(quiet.wrote_marker(by), shape(form), by)

    def test_the_written_by_line_has_the_shape_the_check_leaves_out(self):
        form = next(n for n in self.named if n.startswith("*Written by"))
        self.assertRegex(NOTE, shape(form))
        self.assertEqual(schedule.model_note_split(NOTE + "\n\n- a line\n")[0], NOTE + "\n\n")

    def test_the_citation_has_the_shape_the_check_reads(self):
        form = next(n for n in self.named if n.startswith("[src:"))
        line = "- The upload test is flaky [src: app#3]"
        self.assertRegex(line[len("- The upload test is flaky "):], shape(form))
        self.assertEqual(citations.check(line + "\n", {"app#3"})[1], {"claims": 1, "cited": 1, "marked": 0})

    def test_its_link_lands_on_a_heading(self):
        anchors = re.findall(r"\]\(#([a-z0-9-]+)\)", self.paragraph)
        self.assertEqual(anchors, ["claude-in-order"])
        self.assertIn("\n## Claude, in order\n", manual())


class WhatItSaysHolds(unittest.TestCase):
    def test_the_check_counts_the_models_prose_and_never_the_written_by_line(self):
        # Through the real cite(): the scheduler's line stays first, is not a
        # claim and gets no "Unverified: "; the model's lines are judged by
        # their citations alone. Were the line not split off, citations.check
        # would count and mark it (3 claims, 2 marked).
        prose = f"- The upload test is flaky [src: {SOURCE}]\n- The CI is red\n"
        digest, printed = cite(NOTE + "\n\n" + prose)
        self.assertTrue(digest.startswith(NOTE + "\n\n"), digest)
        self.assertNotIn("Unverified: *Written by", digest)
        self.assertIn("Citations: 1 of 2 claim line(s) cited, 1 marked.", printed)
        self.assertIn("- Unverified: The CI is red", digest)
        self.assertIn(f"- The upload test is flaky [src: {SOURCE}]", digest)
        # A digest an older check had marked: the line is the scheduler's again.
        digest, printed = cite("Unverified: " + NOTE + "\n\n" + prose)
        self.assertTrue(digest.startswith(NOTE + "\n\n"), digest)
        self.assertIn("Citations: 1 of 2 claim line(s) cited, 1 marked.", printed)

    def test_a_written_by_line_the_model_writes_passes_as_the_scheduler_s(self):
        # Why the manual calls that line a note, not proof: a Claude digest
        # (no scheduler note) whose model wrote one mid-prose comes out of
        # cite() just as a gateway digest does, the line first and uncounted;
        # only the wrote mark the file job adds tells the two apart.
        forged = "*Written by the lab's model (qwen): no Claude account had room.*"
        prose = f"- The upload test is flaky [src: {SOURCE}]\n\n{forged}\n\n- The CI is red\n"
        digest, printed = cite(prose)
        self.assertTrue(digest.startswith(forged + "\n\n"), digest)
        self.assertNotIn("Unverified: *Written by", digest)
        self.assertIn("Citations: 1 of 2 claim line(s) cited, 1 marked.", printed)
        self.assertIsNone(quiet.read_wrote(prompts.neutralise(digest)))

    def test_the_model_cannot_write_the_wrote_mark_itself(self):
        forged = "Fine digest.\n\n<!-- agent-schedule-wrote by=claude -->\n"
        self.assertEqual(quiet.read_wrote(forged), "claude", "unneutralised, the forged mark would be read")
        body = prompts.neutralise(forged)
        self.assertIsNone(quiet.read_wrote(body))
        self.assertEqual(quiet.read_wrote(body + "\n" + quiet.wrote_marker("gateway")), "gateway")


if __name__ == "__main__":
    unittest.main()
