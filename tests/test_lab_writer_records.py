"""A run on the lab's own model is named, shown and counted as what it was
(docs/how-it-works.md, "Which model writes"): OpenCode on the lab's model in
the run's summary and record, never "GPT, Codex"; OpenCode's events as the
session's transcript lines; its tokens on a `lab spent` line, never booked
against the GPT plan's account 0."""

from __future__ import annotations

import dataclasses
import inspect
import json
import unittest
from pathlib import Path
from unittest import mock

import fake_github as fx
import test_act_and_work as W
from test_opencode_cli import STANDIN

from agentlib import markers, transcript

import work  # scripts/work.py


def cfg():
    return dataclasses.replace(fx.cfg(), work_gpt_model="gpt-6.2-sol", work_local_model="hive")


def opencode_turn_limits(source: str) -> list:
    """Every `"max_turns": <value>` entry in a dict of the source, as the
    value's own code: the turn limit itself, whatever else the dict holds."""
    import ast
    import textwrap
    found = []
    for node in ast.walk(ast.parse(textwrap.dedent(source))):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == "max_turns":
                    found.append(ast.unparse(value))
    return found


class Named(unittest.TestCase):
    def test_each_writer_by_its_own_name(self):
        self.assertEqual(work.writer_words(cfg(), "lab"), "The lab's model (hive, OpenCode)")
        self.assertEqual(work.writer_words(cfg(), "gpt"), "GPT (gpt-6.2-sol, Codex)")
        self.assertEqual(work.writer_words(dataclasses.replace(cfg(), work_gpt_harness="opencode"), "gpt"), "GPT (gpt-6.2-sol, OpenCode)")
        self.assertEqual(work.writer_words(cfg(), ""), "Claude")


class Recorded(W.WorkBase):
    def test_the_record_names_the_lab_s_model(self):
        self.remote()
        self.clone(checkout=False)
        root = Path(self.tmp.name)
        (root / "agent-area" / "prompt.md").write_text("Repair the file.")
        binary = root / "opencode"
        binary.write_text(STANDIN)
        binary.chmod(0o700)
        self.env(IN_FAMILY="lab", WORK_GATEWAY_KEY="fixture-key")
        with mock.patch.object(work.config, "load", return_value=cfg()), \
                mock.patch.object(work.opencode_cli, "ensure_cli", return_value=str(binary)), \
                mock.patch.object(work.runtime, "summary") as summary:
            self.assertEqual(work.run(), 0)
            self.assertEqual(work.collect(), 0)
        report = json.loads((root / "agent-run.json").read_text())
        archived = json.loads((root / "agent-result" / "result.json").read_text())["run"]
        self.assertEqual(report["outcome"], "success", report)
        self.assertEqual((report["family"], report["model"], report["harness"]), ("lab", "hive", "opencode"))
        self.assertEqual(archived["model"], "hive")
        lines = "\n".join(call.args[0] for call in summary.call_args_list)
        self.assertIn("The lab's model (hive, OpenCode): finished", lines)
        self.assertNotIn("GPT (", lines)


class CarriedOnShut(W.WorkBase):
    """control#4190 and #4370 (2026-12-20 to 22): carried work that changed a file the ticket does not open
    started no model, attempt after attempt. The file is put back and the lab's model starts on the rest."""

    @unittest.skipUnless(work.git_version() >= work.ATTR_SOURCE_GIT, "the repair needs git 2.42 (GIT_ATTR_SOURCE); runs in CI")
    def test_the_model_starts_once_the_file_is_put_back(self):
        self.remote()
        W.commit(self.seed, "tests/test_old.py", "def test_old():\n    assert True\n")
        W.sh(self.seed, "push", "-q", self.bare, "main")
        dest, _base, _ = self.clone()
        W.agent(dest, "tests/test_old.py", "    assert 1\n")
        W.agent(dest, "src/half.py")
        root = Path(self.tmp.name)
        (root / "agent-area" / "prompt.md").write_text("Repair the file.")
        (root / "agent-area" / work.OPENED_FILE).write_text(json.dumps({"opened": [], "behaviour": False, "published": False, "default_branch": "main"}))
        binary = root / "opencode"
        binary.write_text(STANDIN)
        binary.chmod(0o700)
        self.env(IN_FAMILY="lab", WORK_GATEWAY_KEY="fixture-key")
        with mock.patch.object(work.config, "load", return_value=cfg()), \
                mock.patch.object(work.opencode_cli, "ensure_cli", return_value=str(binary)), \
                mock.patch.object(work.runtime, "summary") as summary:
            self.assertEqual(work.run(), 0)
        report = json.loads((root / "agent-run.json").read_text())
        self.assertEqual((report["outcome"], report["subtype"], report.get("taken_out")), ("success", "success", 1), report)
        lines = "\n".join(call.args[0] for call in summary.call_args_list)
        self.assertIn("The lab's model (hive, OpenCode): finished", lines)
        seen = json.loads(next(root.rglob("seen.json")).read_text())
        self.assertIn("changed the files listed in the block below, which this ticket does not open (any more)", seen["prompt"])
        self.assertIn('"tests/test_old.py"', seen["prompt"])
        self.assertEqual((Path(dest) / "tests" / "test_old.py").read_text(), "def test_old():\n    assert True\n")
        self.assertEqual((Path(dest) / "src" / "half.py").read_text(), "x\n")


class CarriedOnUnsure(W.WorkBase):
    def test_work_that_could_not_be_compared_is_never_repaired(self):
        """A path shut only because it could not be compared with main: no repair, no model, as before."""
        self.remote()
        dest, _base, _ = self.clone()
        W.agent(dest, "tests/test_new.py")
        root = Path(self.tmp.name)
        (root / "agent-area" / "prompt.md").write_text("Repair the file.")
        (root / "agent-area" / work.OPENED_FILE).write_text(json.dumps({"opened": [], "behaviour": False, "published": False}))

        def not_open(cfg, inputs, area, checkout, unsure=None, used=None, default=""):
            unsure.append("tests/test_new.py")
            used["default"] = "refs/remotes/origin/main"    # a default told for sure: only the doubt stops the repair
            return ["tests/test_new.py"]
        self.env(IN_FAMILY="lab", WORK_GATEWAY_KEY="fixture-key")
        with mock.patch.object(work.config, "load", return_value=cfg()), mock.patch.object(work, "not_open", not_open), \
                mock.patch.object(work, "take_out") as take_out, mock.patch.object(work.opencode_cli, "ensure_cli") as ensure:
            self.assertEqual(work.run(), 0)
        take_out.assert_not_called()
        ensure.assert_not_called()
        report = json.loads((root / "agent-run.json").read_text())
        self.assertEqual(report["subtype"], "file_not_open")
        self.assertEqual((Path(dest) / "tests" / "test_new.py").read_text(), "x\n", "the carried work survives")


class TurnBound(unittest.TestCase):
    """The run record says what bounded the run's turns: the business's limit
    where the harness enforces it (Claude Code's --max-turns, only with the
    no-progress check off), none on OpenCode (it ends when it stops making progress), and for Codex, which has no turn limit (0.172.0: none in its
    options or its strings), that only the time limit does."""

    def test_each_writer(self):
        inputs = {"timeout_minutes": 90}
        self.assertEqual(work.turn_bound(cfg(), dict(inputs, family="")),
                         "no turn limit: Claude Code runs until it stops making progress, within the 90-minute limit")
        off = fx.cfg(no_progress_minutes=0, no_progress_turns=0, no_progress_repeats=0)
        self.assertEqual(work.turn_bound(off, dict(inputs, family="")), "limit 150", "the no-progress check off: the turn limit again")
        opencode = "no turn limit: OpenCode runs until it stops making progress, within the 90-minute limit (a quick ticket has its own)"
        self.assertEqual(work.turn_bound(cfg(), dict(inputs, family="lab")), opencode)
        self.assertEqual(work.turn_bound(cfg(), dict(inputs, family="gpt")), "no turn limit: Codex has none, so only the 90-minute limit bounds it")
        self.assertEqual(work.turn_bound(dataclasses.replace(cfg(), work_gpt_harness="opencode"), dict(inputs, family="gpt")), opencode)

    def test_the_run_and_the_record_use_it(self):
        run_source, finish_source = inspect.getsource(work.run), inspect.getsource(work.finish)
        self.assertEqual(opencode_turn_limits(run_source), ["quick_turns(area, lab)"], "OpenCode has no turn limit but a quick ticket's own on the lab")
        self.assertIn("({turn_bound(cfg, inputs)})", finish_source)
        self.assertIn("{writer_words(cfg, inputs.get('family') or '')} hit the {cfg.limit('max_turns')}-turn limit", finish_source)
        self.assertNotIn("Claude hit the", finish_source)


class Shown(unittest.TestCase):
    def lines(self, events):
        lines = transcript.Lines("/work/repo", exact=("gateway-key-1234",))
        out = []
        for event in events:
            out += lines.of(event)
        return out

    def test_opencode_events_become_the_same_lines(self):
        def tool(tool, state, id_="c1"):
            return {"type": "tool_use", "part": {"type": "tool", "callID": id_, "tool": tool, "state": state}}
        got = self.lines([
            {"type": "step_start", "part": {"type": "step-start"}},
            tool("bash", {"status": "completed", "input": {"command": "echo gateway-key-1234 && pytest -q"}, "output": "3 passed"}),
            tool("bash", {"status": "error", "input": {"command": "false"}, "error": "exit 1"}, "c2"),
            tool("edit", {"status": "completed", "input": {"filePath": "/work/repo/notes/store.py"}}, "c3"),
            tool("grep", {"status": "completed", "input": {"pattern": "def search"}}, "c4"),
            {"type": "text", "part": {"type": "text", "text": "Added Store.search."}},
            {"type": "step_start", "part": {"type": "step-start"}},
            {"type": "step_finish", "part": {"type": "step-finish", "reason": "tool-calls"}},
            {"type": "step_finish", "part": {"type": "step-finish", "reason": "stop"}},
        ])
        self.assertEqual([l["kind"] for l in got], ["system", "run", "output", "run", "output", "edit", "tool", "say", "system"])
        self.assertEqual(got[0]["text"], "The ghost's run started (OpenCode).", "once, however many steps")
        self.assertNotIn("gateway-key-1234", str(got), "the run's key is scrubbed")
        self.assertEqual(got[1]["ref"], got[2]["ref"], "a command's output follows its command")
        self.assertTrue(got[4]["error"])
        self.assertEqual(got[5]["path"], "notes/store.py")
        self.assertEqual(got[-1]["text"], "The ghost finished.")
        stopped = self.lines([{"type": "error", "error": {"message": "Session failed"}}])
        self.assertEqual(stopped, [{"kind": "system", "text": "The ghost stopped: Session failed"}])

    def test_other_harnesses_unchanged(self):
        self.assertEqual(self.lines([{"type": "thread.started"}])[0]["text"], "The ghost's run started on GPT (Codex).")
        self.assertEqual(self.lines([{"type": "text"}]), [], "no part: not an OpenCode event")


class Counted(unittest.TestCase):
    def test_the_lab_s_tokens_are_never_the_gpt_plan_s(self):
        line = markers.spent_line(0, 7, "sandbox-work", 4, {"input": 81604, "output": 20077, "cache_read": 2241408}, None, trial=True, family="lab")
        self.assertTrue(line.startswith("lab spent run=7 repo=sandbox-work issue=4 "), line)
        self.assertNotIn("account", line)
        (entry,) = markers.spent_entries([fx.comment(line, user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)
        self.assertEqual((entry["account"], entry["family"], entry["trial"]), (None, "lab", True))
        self.assertEqual(entry["tokens"], {"input": 81604, "output": 20077, "cache_read": 2241408})
        gpt, claude = (markers.spent_line(n, 8, "app", 1, {"input": 1}, None) for n in (0, 2))
        families = [e["family"] for e in markers.spent_entries([fx.comment(gpt + "\n" + claude, user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)]
        self.assertEqual(families, ["gpt", "claude"])

    def test_the_finish_job_writes_the_lab_s_own_line(self):
        source = inspect.getsource(work.finish)
        self.assertIn('family="lab" if no_window else ""', source)
        self.assertIn("markers.spent_line(GPT_ACCOUNT if gpt else inputs[\"account\"]", source)


if __name__ == "__main__":
    unittest.main()
