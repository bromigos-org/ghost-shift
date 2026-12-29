"""A ticket names the model and effort its writer runs on.

ticket 421: work.yml takes `model` and `effort` as inputs, from the family's
allowed list (agentlib/writerpick.py), refuses anything else in every job
(work.py `read_inputs`), and the start line's digest binds them.
ticket 422: the planner reads them from the ticket's `model:<name>` and
`effort:<level>` labels for the family it chose (unknown: the default), and
the run hands them to Claude Code or Codex; the reviewers' models never come
from them. Made-up names throughout.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import dataclasses
import inspect
import os
import re
import tempfile
import unittest
from unittest import mock

import fake_github as fx  # sets up the import path

import test_act_and_work as taw
import test_work_inputs
import work
import review as reviewing
from agentlib import codex_cli, claude_cli, planner, starts, writerpick

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def cfg(**over):
    return dataclasses.replace(fx.cfg(), agent_model="opus", work_gpt_model="gpt-6.2-sol", work_gpt_fallback_models=("gpt-6.1-sol",),
                               work_gpt_harness="codex", **over)


class AllowedList(unittest.TestCase):
    def test_each_family_has_its_own_list(self):
        c = cfg()
        self.assertEqual(writerpick.models(c, "claude"), ("opus", "sonnet", "haiku"))
        self.assertEqual(writerpick.models(c, ""), writerpick.models(c, "claude"), "empty is Claude")
        self.assertEqual(writerpick.models(c, "gpt"), ("gpt-6.2-sol", "gpt-6.1-sol"))
        self.assertEqual(writerpick.models(c, "lab"), ())
        self.assertEqual(writerpick.efforts(c, "claude"), ("low", "medium", "high", "xhigh", "max"))
        self.assertEqual(writerpick.efforts(c, "gpt"), ("low", "medium", "high", "xhigh"))
        self.assertEqual(writerpick.efforts(dataclasses.replace(c, work_gpt_harness="opencode"), "gpt"), (),
                         "OpenCode is given no effort")
        self.assertEqual(writerpick.efforts(c, "lab"), ())

    def test_refusal_takes_the_list_and_empty_and_nothing_else(self):
        c = cfg()
        for family, model, effort in (("claude", "", ""), ("claude", "sonnet", "max"), ("claude", "opus", ""), ("gpt", "gpt-6.1-sol", "xhigh"),
                                      ("lab", "", "")):
            with self.subTest(family=family, model=model, effort=effort):
                self.assertEqual(writerpick.refusal(c, family, model, effort), "")
        for family, model, effort in (("claude", "gpt-6.2-sol", ""), ("claude", "opus-9", ""), ("claude", "", "ultra"), ("claude", "OPUS", ""),
                                      ("gpt", "opus", ""), ("gpt", "", "max"), ("lab", "hive", ""), ("lab", "", "high"),
                                      ("claude", "opus --dangerously-skip-permissions", ""), ("claude", "", "high; id")):
            with self.subTest(family=family, model=model, effort=effort):
                self.assertNotEqual(writerpick.refusal(c, family, model, effort), "")

    def test_the_list_is_closed_to_ghosts(self):
        from agentlib import controlpaths
        self.assertTrue(controlpaths.control_closed("scripts/agentlib/writerpick.py"))


class Workflow(unittest.TestCase):
    """ticket 421: the inputs, and their place in every dispatch."""

    def test_work_yml_has_both_inputs_empty_by_default_and_hands_them_to_the_scripts(self):
        self.assertIn("model", test_work_inputs.workflow_inputs())
        self.assertIn("effort", test_work_inputs.workflow_inputs())
        with open(os.path.join(ROOT, ".github", "workflows", "work.yml"), encoding="utf-8") as handle:
            text = handle.read()
        for name in ("model", "effort"):
            block = re.search(rf"(?m)^      {name}:\n((?:        .*\n)+)", text)
            self.assertIsNotNone(block, name)
            self.assertIn('default: ""', block.group(1), name)
            self.assertIn("type: string", block.group(1), name)
            self.assertIn(f"  IN_{name.upper()}: ${{{{ inputs.{name} }}}}\n", text)
        self.assertLessEqual(len(test_work_inputs.workflow_inputs()), 25, "GitHub's limit on a dispatch's inputs")

    def test_every_job_refuses_a_model_or_effort_off_the_list(self):
        c = cfg()
        for over in ({"IN_MODEL": "opus-9"}, {"IN_MODEL": "gpt-6.2-sol"}, {"IN_EFFORT": "ultra"}, {"IN_MODEL": "sonnet", "IN_EFFORT": "max; id"},
                     {"IN_FAMILY": "lab", "IN_MODEL": "hive"}, {"IN_FAMILY": "gpt", "IN_EFFORT": "max"}):
            with self.subTest(over=over), mock.patch.dict(os.environ, dict(taw.ENV, **over), clear=True), \
                    mock.patch("sys.stdout"), self.assertRaises(SystemExit):
                work.read_inputs(c, 2)

    def test_an_allowed_choice_is_read_and_none_reads_as_before(self):
        c = cfg()
        with mock.patch.dict(os.environ, dict(taw.ENV, IN_MODEL="sonnet", IN_EFFORT="high"), clear=True):
            inputs = work.read_inputs(c, 2)
        self.assertEqual((inputs["model"], inputs["effort"]), ("sonnet", "high"))
        with mock.patch.dict(os.environ, dict(taw.ENV, IN_MODEL="", IN_EFFORT=""), clear=True):
            self.assertEqual(work.read_inputs(c, 2), taw.NEW, "no choice: the inputs are as they were")

    def test_the_start_digest_binds_the_choice(self):
        base = {"repo": "app", "issue": 7, "mode": "new", "account": 1, "family": ""}
        plain = starts.inputs_digest(base)
        self.assertEqual(starts.inputs_digest(dict(base, model="", effort="")), plain, "an empty choice is the default")
        chosen = starts.inputs_digest(dict(base, model="sonnet", effort="high"))
        self.assertNotEqual(chosen, plain)
        self.assertNotEqual(starts.inputs_digest(dict(base, model="sonnet", effort="max")), chosen)
        self.assertNotEqual(starts.inputs_digest(dict(base, model="opus", effort="high")), chosen)

    def test_a_hand_over_carries_the_choice(self):
        run = test_work_inputs.a_run(family="claude", model="sonnet", effort="high")
        handed = work.handover_inputs(run, 2)
        self.assertEqual((handed["model"], handed["effort"]), ("sonnet", "high"))
        handed = work.handover_inputs(test_work_inputs.a_run(family="claude", model="", effort=""), 2)
        self.assertNotIn("model", handed)
        self.assertNotIn("effort", handed)


class Planner(unittest.TestCase):
    """ticket 422: the planner's start carries the ticket's choice, when allowed."""

    def start(self, *labels, family_cfg=None):
        gh = fx.FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7, labels=("agent-ready", *labels))
        gh.events[("app", 7)] = [fx.labeled("agent-ready")] + [fx.labeled(label) for label in labels]
        (start,) = [a for a in planner.build_plan(family_cfg or cfg(), gh, fx.NOW, 2, [])["actions"] if a["type"] == "work"]
        return start

    def test_an_allowed_model_and_effort_go_to_the_run(self):
        start = self.start("model:sonnet", "effort:high")
        self.assertEqual(start["family"], "claude")
        self.assertEqual((start.get("writer_model"), start.get("effort")), ("sonnet", "high"))
        self.assertEqual(start["pick_rule"], "ticket_model", "the rule that fired, for the start line's pick=")

    def test_an_unknown_one_gets_the_default(self):
        for labels in (("model:opus-9",), ("effort:ultra",), ("model:gpt-6.2-sol",), ("model:sonnet", "model:haiku"), ("model:claude",), ()):
            with self.subTest(labels=labels):
                start = self.start(*labels)
                self.assertNotIn("writer_model", start)
                self.assertNotIn("effort", start)
        start = self.start("model:opus-9", "effort:low")
        self.assertEqual((start.get("writer_model"), start.get("effort")), (None, "low"), "each is checked on its own")
        self.assertEqual(start["pick_rule"], "ticket_effort")
        self.assertEqual(self.start()["pick_rule"], "default")

    def test_pick_reads_the_family_the_planner_chose(self):
        c = cfg()
        self.assertEqual(writerpick.pick(c, "gpt", {"model:gpt-6.1-sol", "effort:xhigh", "model:gpt"}), {"model": "gpt-6.1-sol", "effort": "xhigh"})
        self.assertEqual(writerpick.pick(c, "gpt", {"model:sonnet", "effort:max"}), {})
        self.assertEqual(writerpick.pick(c, "lab", {"model:hive", "effort:high"}), {})


class Run(taw.WorkBase):
    """The run hands the choice to the writer's program."""

    def setUp(self):
        super().setUp()
        self.remote()
        self.checkout, _base, _ = self.clone(checkout=False)
        with open(os.path.join(self.tmp.name, "agent-area", "prompt.md"), "w") as handle:
            handle.write("the prompt")
        self.calls = []

        def fake_run(binary, prompt_text, **kwargs):
            self.calls.append(kwargs)
            return {"ok": True, "text": "done", "turns": 4, "subtype": "success", "limited": False, "error": ""}

        for name, replacement in (("ensure_cli", lambda version, sha, dest: "/cli/claude"), ("run_print", fake_run)):
            patcher = mock.patch.object(work.claude_cli, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_step(self, c, **over):
        self.env(CLAUDE_CODE_OAUTH_TOKEN="claude-token", **over)
        with mock.patch.object(work.config, "load", lambda path=None: c):
            return work.run()

    def test_claude_code_runs_on_the_ticket_s_model_and_effort(self):
        self.assertEqual(self.run_step(cfg(), IN_MODEL="sonnet", IN_EFFORT="high"), 0)
        writer = self.calls[0]
        self.assertEqual((writer["model"], writer["effort"]), ("sonnet", "high"))

    def test_no_choice_is_the_default(self):
        self.assertEqual(self.run_step(cfg()), 0)
        writer = self.calls[0]
        self.assertEqual((writer["model"], writer["effort"]), ("opus", ""))


class Act(unittest.TestCase):
    """Act sends the planner's choice as work.yml's inputs, and nothing off the list."""

    def test_the_dispatch_carries_an_allowed_pair_and_empties_anything_else(self):
        import act
        c = cfg()
        self.assertEqual(act.writer_choice(c, {"family": "claude", "writer_model": "sonnet", "effort": "high"}), {"model": "sonnet", "effort": "high"})
        self.assertEqual(act.writer_choice(c, {"family": "gpt", "writer_model": "gpt-6.1-sol"}), {"model": "gpt-6.1-sol", "effort": ""})
        for a in ({"family": "claude"}, {"family": "claude", "writer_model": "opus-9", "effort": "high"}, {"family": "lab", "writer_model": "hive"},
                  {"family": "gpt", "writer_model": "sonnet"}, {"family": "claude", "effort": "high; id"}):
            with self.subTest(a=a):
                self.assertEqual(act.writer_choice(c, a), {"model": "", "effort": ""})


class Programs(unittest.TestCase):
    def test_claude_code_is_given_effort_only_when_chosen(self):
        seen = []

        class Done(Exception):
            pass

        def popen(args, **kwargs):
            seen.append(args)
            raise Done

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(claude_cli.subprocess, "Popen", popen):
            for effort in ("max", ""):
                try:
                    claude_cli.run_print("/cli/claude", "p", token="t", workdir=tmp, home=tmp, max_turns=1, model="sonnet", effort=effort)
                except Done:
                    pass
        self.assertEqual(len(seen), 2)
        self.assertIn("--effort", seen[0])
        self.assertEqual(seen[0][seen[0].index("--effort") + 1], "max")
        self.assertNotIn("--effort", seen[1])

    def test_codex_is_given_its_reasoning_effort_only_when_chosen(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(codex_cli.write_config(os.path.join(tmp, "a"), "https://gw.example", "gpt-6.2-sol", effort="xhigh"), encoding="utf-8") as handle:
                text = handle.read()
            self.assertIn('model_reasoning_effort = "xhigh"', text)
            self.assertLess(text.index("model_reasoning_effort"), text.index("[model_providers"), "a top-level key, before the tables")
            with open(codex_cli.write_config(os.path.join(tmp, "b"), "https://gw.example", "gpt-6.2-sol"), encoding="utf-8") as handle:
                text = handle.read()
            self.assertNotIn("model_reasoning_effort", text)


class Reviewers(unittest.TestCase):
    def test_the_reviewers_models_never_come_from_the_choice(self):
        """The gate and the second reviewer choose by the business's settings
        the writer's family and whether the change is on a high-risk path:
        neither takes a model from the run's inputs, and the review steps never read `model` or `effort`."""
        self.assertEqual(list(inspect.signature(reviewing.gate_models).parameters), ["cfg", "author_family", "high_risk", "wrote"],
                         "`wrote`: the families the runs' ledger lines name, never a model a ticket chose")
        for step in (work.gate, work.review):
            source = inspect.getsource(step)
            for key in ("model", "effort"):
                self.assertNotIn(f'inputs["{key}"]', source, step.__name__)
                self.assertNotIn(f'inputs.get("{key}")', source, step.__name__)


if __name__ == "__main__":
    unittest.main()
