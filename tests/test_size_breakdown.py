"""A "too large" change's lines per file, largest first: what a
person or the size check needs to see where to split."""

import dataclasses
import json
import os
import time
import unittest
from unittest import mock

import fake_github as fx
from fake_github import NOW

import test_rounds
import work
from agentlib import markers


class Breakdown(unittest.TestCase):
    def test_largest_first_and_the_rest_summed(self):
        per_file = [(f"src/f{n}.go", n) for n in range(1, 31)] + [("api/server.gen.go", 3120), ("pnpm-lock.yaml", 900)]
        data = json.loads(work.size_files_output(per_file))
        self.assertEqual(data["files"][:3], [["api/server.gen.go", 3120, ""], ["pnpm-lock.yaml", 900, ""], ["src/f30.go", 30, ""]])
        self.assertEqual(len(data["files"]), work.MAX_SIZE_FILES)
        self.assertEqual((data["more"], data["more_lines"]), (7, sum(range(1, 8))))
        text = work.size_breakdown(fx.cfg(), json.dumps(data), 1000, public=False)
        self.assertIn("| 3,120 | `api/server.gen.go` |", text)
        self.assertIn("| 28 | and 7 more file(s) |", text)
        self.assertLess(text.index("server.gen.go"), text.index("pnpm-lock.yaml"))

    def test_held_to_its_shape_and_the_names_kept_harmless(self):
        cfg = fx.cfg()
        self.assertEqual(work.size_breakdown(cfg, "not json", 1000, False), "")
        self.assertEqual(work.size_breakdown(cfg, json.dumps({"files": [["a", "many"], ["b", True], [5, 5]]}), 1000, False), "")
        text = work.size_breakdown(cfg, json.dumps({"files": [["a`b|c\nd.go", 12]], "more": 0, "more_lines": 0}), 1000, False)
        self.assertIn("`a'b/c d.go`", text)
        private = dataclasses.replace(cfg, public_terms=("lantern",))
        hidden = work.size_breakdown(private, json.dumps({"files": [["lantern/notes.md", 12]], "more": 0, "more_lines": 0}), 1000, True)
        self.assertNotIn("lantern", hidden)
        self.assertIn("1 files", hidden)


class InTheRecord(test_rounds.Replay):
    """A run whose change is over `max_changed_lines`: its record on the
    issue lists the lines per file."""

    CASE = "acme-admin-475"

    def test_the_record_lists_lines_per_file(self):
        inputs = self.first_inputs()
        run = 801
        self.round_no = 1
        fx.register(run, "work.yml", "work app#7 new a1", created=markers.iso(NOW), status="in_progress")
        with mock.patch.object(work.config, "load", lambda path=None, need_timezone=True: fx.cfg(max_changed_lines=10)):
            self.job(run, "prepare", inputs, "preflight")
            _m, prep = self.job(run, "prepare", inputs, "prepare")
            agent_dir = os.path.join(self.tmp.name, str(run), "agent")
            work.handoff.unpack(os.path.join(self.tmp.name, str(run), "prepare", "agent-in.tar"), os.path.join(agent_dir, "agent-area"))
            self.job(run, "agent", inputs, "run", CLAUDE_CODE_OAUTH_TOKEN="claude-token")
            self.job(run, "agent", inputs, "collect", BASE_SHA=prep["base_sha"])
            archive = os.path.join(agent_dir, "agent-out.tar")
            common = {"PREPARE_STATUS": "ready", "BASE_SHA": prep["base_sha"], "LEAD_SCOPE": prep["lead_scope"], "ROUND_CONTRACT": ""}
            _v, ver = self.job(run, "verify", inputs, "verify", HANDOFF_TAR=archive, **common)
            self.assertEqual(ver["state"], "too_large")
            files = json.loads(ver["size_files"])["files"]
            self.assertEqual(files[0][0], "test/comments-order.test.ts", "the largest first")
            self.assertEqual([n for _p, n, _how in files], sorted((n for _p, n, _how in files), reverse=True))
            self.job(run, "finish", inputs, "finish", HANDOFF_TAR=archive, HANDOFF_SHA256=ver["handoff_sha256"], PREPARE_MEGABYTES="1", STARTED=str(int(time.time())),
                     STARTED_ISO=markers.iso(NOW), AGENT_RESULT="success", AGENT_OUT_ID=str(run * 10 + 1), VERIFY_RESULT="success", VERIFY_STATE="too_large",
                     VERIFY_REASON=ver["reason"], SIZE_FILES=ver["size_files"], VERIFICATION=ver.get("verification", ""), REVIEW_RESULT="skipped",
                     REVIEW_STATE="", CLAUDE_RESULT="skipped", **common)
        record = [e[3] for e in self.gh.did("comment") if e[2] == 7 and "Agent run" in e[3]][-1]
        self.assertIn("too large: split the task", record)
        self.assertIn("**Lines per file**, largest first (the limit is 10 changed lines):", record)
        self.assertIn("`src/comments/page.tsx`", record)


if __name__ == "__main__":
    unittest.main()


from agentlib import projects  # noqa: E402

ENTRY = {"name": "orders", "paths": ("test/**",), "kind": "generated", "check": "true"}


class UncountedFiles(unittest.TestCase):
    """projects.yml `uncounted` (docs/how-it-works.md, "Uncounted files")."""

    def test_the_four_kinds_split_from_the_count(self):
        result = {"lines": 1100, "per_file": [("api/server.gen.go", 700), ("pnpm-lock.yaml", 200), ("x.golden", 50), ("src/app.go", 150)]}
        entries = ({"name": "apigen", "paths": ("api/*.gen.go",), "kind": "generated", "check": "make gen-check"},
                   {"name": "lock", "paths": ("pnpm-lock.yaml",), "kind": "lock", "check": ""},
                   {"name": "golden", "paths": ("**/*.golden",), "kind": "golden", "check": ""})
        work.split_uncounted(result, entries)
        self.assertEqual(result["lines"], 150, "only the hand-written file counts")
        self.assertEqual(work.uncounted_totals(result), (950, 250), "all uncounted, and those no check verifies")
        text = work.size_breakdown(fx.cfg(), work.size_files_output(result["per_file"], result["uncounted"]), 1000, False)
        self.assertIn("| 700 | `api/server.gen.go` | generated |", text)
        self.assertIn("| 200 | `pnpm-lock.yaml` | lock, not verified |", text)
        self.assertIn("| 50 | `x.golden` | golden |", text)
        self.assertLess(text.index("src/app.go"), text.index("**Not counted**"))

    def test_patterns_that_could_hide_code_are_refused(self):
        for bad in ("**", "*", "**/*", "**/*.go", "src/**/*.py", "src/*", "../x/**"):
            self.assertFalse(projects.uncounted_pattern(bad), bad)
        for good in ("internal/apigen/*.gen.go", "**/*.golden", "test/__snapshots__/**", "pnpm-lock.yaml", "**/*.generated.ts", "sdk/python/acme/**"):
            self.assertTrue(projects.uncounted_pattern(good), good)
        head = 'projects:\n  app:\n    status: paused\n    about: "The app, for its tests."\n    visibility: private\n    note: "Paused for the test."\n    uncounted:\n'
        ok = projects.parse(head + '      apigen:\n        paths: ["internal/apigen/*.gen.go"]\n        kind: generated\n        check: "make gen-check"\n')
        self.assertEqual(ok.uncounted("app")[0]["check"], "make gen-check")
        for bad in ('      g:\n        paths: ["**/*.golden"]\n        kind: golden\n        check: "x"\n',
                    '      g:\n        paths: ["**/*.go"]\n        kind: generated\n',
                    '      g:\n        paths: ["a/**"]\n        kind: handwritten\n',
                    '      G:\n        paths: ["a/**"]\n        kind: lock\n'):
            with self.assertRaises(projects.ProjectsError, msg=bad):
                projects.parse(head + bad)


class UncountedInARun(test_rounds.TestsBeforeTheGate):
    """A replayed run whose test file is listed as generated with a check."""

    def run_listed(self, run, check, **limits):
        entry = dict(ENTRY, check=check)
        with mock.patch.object(work, "uncounted_entries", lambda repo: (entry,)), \
                mock.patch.object(work.config, "load", lambda path=None, need_timezone=True: fx.cfg(**limits)):
            return self.run_with_tests(run, self.first_inputs(), "")

    def test_a_checked_generated_file_does_not_count_and_the_reviewer_is_told(self):
        _nxt, _kept, code = self.run_listed(901, "true", max_changed_lines=10)
        self.assertEqual(code, 0)
        gate = self.prompts["gate"][-1]
        self.assertIn("checked against its generator before this review", gate)
        self.assertIn("test/comments-order.test.ts", gate.partition("FILE NAMES")[2], "the uncounted file is named to the reviewer")

    def test_a_file_that_does_not_match_its_generator_is_refused(self):
        nxt, _kept, code = self.run_listed(902, "echo 'server.gen.go differs'; exit 1", max_changed_lines=10)
        self.assertEqual(code, 1)
        (line,) = self.reviews()
        self.assertEqual(line.error, "tests")
        self.assertIn("do not match what their generator makes from this change", line.reasons[0])
        self.assertIsNotNone(nxt)

    def test_unverified_lines_have_their_own_ceiling(self):
        with mock.patch.object(work, "uncounted_entries", lambda repo: (dict(ENTRY, check="", kind="golden"),)), \
                mock.patch.object(work.config, "load", lambda path=None, need_timezone=True: fx.cfg(max_changed_lines=10, max_unverified_lines=5)), \
                mock.patch.object(work, "test_command", lambda repo: ("", 0)):
            inputs, run = self.first_inputs(), 903
            self.round_no = 1
            fx.register(run, "work.yml", "work app#7 new a1", created=markers.iso(NOW), status="in_progress")
            self.job(run, "prepare", inputs, "preflight")
            _m, prep = self.job(run, "prepare", inputs, "prepare")
            agent_dir = os.path.join(self.tmp.name, str(run), "agent")
            work.handoff.unpack(os.path.join(self.tmp.name, str(run), "prepare", "agent-in.tar"), os.path.join(agent_dir, "agent-area"))
            self.job(run, "agent", inputs, "run", CLAUDE_CODE_OAUTH_TOKEN="claude-token")
            self.job(run, "agent", inputs, "collect", BASE_SHA=prep["base_sha"])
            _v, ver = self.job(run, "verify", inputs, "verify", HANDOFF_TAR=os.path.join(agent_dir, "agent-out.tar"), PREPARE_STATUS="ready",
                               BASE_SHA=prep["base_sha"], LEAD_SCOPE=prep["lead_scope"], ROUND_CONTRACT="")
        self.assertEqual(ver["state"], "too_large")
        self.assertIn("no generator check verifies, over their ceiling of 5", ver["reason"])


class ReadOnlyForTheGate(test_rounds.Replay):
    """The gate is told what the writer may not change, and the gate's job
    gets the list (paths.json `read_only`) to hold its classes to."""

    CASE = "acme-admin-475"

    def test_the_gate_is_told_and_the_list_travels(self):
        seen = {}
        real = work.read_only_paths

        def spy(area):
            seen["paths"] = real(area)
            return seen["paths"]

        with mock.patch.object(work, "read_only_paths", spy):
            self.one_run(951, self.first_inputs())
        self.assertIn("Read-only for this run, so the author CANNOT change them", self.prompts["gate"][0])
        self.assertIn(".github/workflows/ci.yml", seen["paths"], "the default branch's workflow is read-only")
        self.assertNotIn("src/comments/query.ts", seen["paths"])
