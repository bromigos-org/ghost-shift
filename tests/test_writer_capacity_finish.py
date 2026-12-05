from __future__ import annotations

import dataclasses
import json
import os
import shutil
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import fake_github as fx
import test_act_and_work as W
import test_writer_fallback as fallback
from test_writer_fallback import FIXTURE, MODELS
from agentlib import writerfallback
import work


@contextmanager
def stage():
    harness = W.Stages()
    harness.setUp()
    try:
        yield harness
    finally:
        harness.doCleanups()


def configuration(models=MODELS):
    return dataclasses.replace(fx.cfg(), work_gpt_model=models[0], work_gpt_fallback_models=models[1:], copilot_on=True)


def receipt(models=MODELS):
    return {"family": "gpt", "harness": "codex", "model": models[-1], "outcome": "failure", "turns": "0",
            "subtype": "capacity", "limited": False, "killed": False, "writer_unavailable": True,
            "error_code": "server_overloaded", "activity": False,
            "model_attempts": [{"model": model, "error_code": "server_overloaded", "subtype": "capacity"} for model in models]}


def produced(models=MODELS, mode="all_capacity"):
    harness = W.WorkBase()
    harness.setUp()
    try:
        harness.remote()
        _, base, _ = harness.clone(checkout=False)
        Path(harness.tmp.name, "agent-area", "prompt.md").write_text("Repair the file.")
        binary = Path(harness.tmp.name, "codex")
        shutil.copyfile(FIXTURE, binary)
        binary.chmod(0o700)
        harness.env(IN_FAMILY="gpt", WORK_GATEWAY_KEY="fixture-key", BASE_SHA=base)
        original = work.codex_cli.run_exec

        def cli(*args, **kwargs):
            kwargs["extra_env"] = {**kwargs["extra_env"], "CAPACITY_CASE": mode}
            return original(*args, **kwargs)

        with mock.patch.object(work.config, "load", return_value=configuration(models)), \
                mock.patch.object(work.codex_cli, "ensure_cli", return_value=str(binary)), \
                mock.patch.object(work.codex_cli, "run_exec", side_effect=cli):
            assert work.run() == work.collect() == 0
        return Path(harness.tmp.name, "agent-out.tar").read_bytes()
    finally:
        harness.doCleanups()


class CapacityFinish(unittest.TestCase):
    def test_real_empty_and_exhausted_archives_refund_twice_then_hold(self):
        for models in ((MODELS[0],), MODELS):
            archive = produced(models)
            with self.subTest(models=models), stage() as h, mock.patch.object(work.config, "load", return_value=configuration(models)):
                Path(h.tar).parent.mkdir(parents=True)
                Path(h.tar).write_bytes(archive)
                with mock.patch.dict(os.environ, {"HANDOFF_TAR": h.tar}):
                    _, parsed, _ = work.take_handoff(configuration(models), str(Path(h.tmp.name, "parsed")))
                self.assertTrue(parsed.get("writer_unavailable"), parsed)
                fed = 0
                for attempt in range(3):
                    h.gh.log.clear()
                    h.finish(IN_FAMILY="gpt", VERIFY_STATE="none", REVIEW_STATE="", AGENT_RESULT="success", GITHUB_RUN_ID=str(77 + attempt))
                    said = "\n".join(h.comments_on(7))
                    self.assertIn(f"writer model unavailable ({models[-1]})", said)
                    self.assertNotIn("Claude step", said)
                    refunds = [entry for entry in h.control.did("comment") if "kind=refund" in entry[3]]
                    for _, repo, number, body in refunds[fed:]:
                        h.control.comment_map.setdefault((repo, number), []).append(fx.comment(body, user=fx.ACTIONS_BOT))
                    fed = len(refunds)
                    self.assertEqual(len(refunds), min(attempt + 1, 2))
                    self.assertEqual(("add_labels", "app", 7, ("agent-stuck",)) in h.gh.log, attempt == 2)
                    self.assertIn("happened 3 times" if attempt == 2 else f"retry {attempt + 1} of 2", said)
                    self.assertEqual(h.control.did("dispatch"), [])

    def test_real_tool_output_edit_and_other_errors_do_not_refund(self):
        for mode in ("tool", "output", "edit", "ignored_edit", "untracked", "handoff", "last_message", "unknown_event", "plain_output",
                     "auth", "quota", "unknown", "auth_then_capacity", "contradictory_auth", "malformed_code"):
            archive = produced(mode=mode)
            with self.subTest(mode=mode), stage() as h, mock.patch.object(work.config, "load", return_value=configuration()):
                Path(h.tar).parent.mkdir(parents=True)
                Path(h.tar).write_bytes(archive)
                h.finish(IN_FAMILY="gpt", VERIFY_STATE="none", REVIEW_STATE="")
                self.assertFalse(any("kind=refund" in entry[3] for entry in h.control.did("comment")))
                self.assertFalse(any("writer model unavailable" in text for text in h.comments_on(7)))

    def test_forged_incomplete_and_config_mismatched_receipts_hold(self):
        wrong = [{"writer_unavailable": value} for value in (None, "true", 1)] + [
            {"model_attempts": []}, {"model_attempts": receipt()["model_attempts"][:-1]},
            {"model_attempts": receipt()["model_attempts"][::-1]}, {"model_attempts": "forged"},
            {"model_attempts": [{"model": model, "subtype": "capacity", "error_code": "unauthorized"} for model in MODELS]},
            {"model": MODELS[0]}, {"harness": "opencode"}, {"family": "claude"}, {"turns": "1"}, {"turns": 0},
            {"limited": True}, {"limited": "false"}, {"outcome": "success"},
            {"subtype": "timeout"}, {"error_code": "unauthorized"}, {"activity": True}, {"activity": None}]
        for over in wrong:
            with self.subTest(over=over), stage() as h, mock.patch.object(work.config, "load", return_value=configuration()):
                h.handoff(bundle=False, run={**receipt(), **over})
                h.finish(IN_FAMILY="gpt", VERIFY_STATE="none", REVIEW_STATE="")
                self.assertFalse(any("kind=refund" in entry[3] for entry in h.control.did("comment")))
        for cfg in (configuration((MODELS[0],)), dataclasses.replace(configuration(), work_gpt_harness="opencode")):
            with self.subTest(cfg=cfg.work_gpt_fallback_models), stage() as h, mock.patch.object(work.config, "load", return_value=cfg):
                h.handoff(bundle=False, run=receipt())
                h.finish(IN_FAMILY="gpt", VERIFY_STATE="none", REVIEW_STATE="")
                self.assertFalse(any("kind=refund" in entry[3] for entry in h.control.did("comment")))

    def test_killed_receipt_keeps_existing_memory_policy_not_capacity_classification(self):
        value = {**receipt(), "killed": True}
        self.assertFalse(writerfallback.checked_unavailable(value, MODELS, "codex"))
        with stage() as h, mock.patch.object(work.config, "load", return_value=configuration()):
            h.handoff(bundle=False, run=value)
            h.finish(IN_FAMILY="gpt", VERIFY_STATE="none", REVIEW_STATE="")
            said = "\n".join(h.comments_on(7))
            self.assertIn("killed for memory", said)
            self.assertNotIn("writer model unavailable", said)

    def test_a_receipt_cannot_refund_kept_or_uncommitted_work_or_author_output(self):
        for bundle, uncommitted, files in ((True, False, {}), (False, True, {}), (False, False, {"receipt.json": "{}"}),
                                            (False, False, {"note.md": "kept answer"}), (False, False, {"pr-title.txt": ""})):
            with self.subTest(bundle=bundle, uncommitted=uncommitted, files=files), stage() as h, \
                    mock.patch.object(work.config, "load", return_value=configuration()):
                h.handoff(bundle=bundle, **files, **{"result.json": json.dumps({"bundle": bundle, "uncommitted": uncommitted, "run": receipt()})})
                h.finish(IN_FAMILY="gpt", VERIFY_STATE="none", REVIEW_STATE="")
                self.assertFalse(any("kind=refund" in entry[3] for entry in h.control.did("comment")))
                self.assertEqual(h.pushes, [])

    def test_missing_or_forged_collection_fields_never_prove_no_work(self):
        for fields in ({}, {"bundle": False}, {"uncommitted": False}, {"bundle": "false", "uncommitted": False},
                       {"bundle": False, "uncommitted": "false"}):
            with self.subTest(fields=fields), stage() as h, mock.patch.object(work.config, "load", return_value=configuration()):
                h.handoff(bundle=False, **{"result.json": json.dumps({"run": receipt(), **fields})})
                h.finish(IN_FAMILY="gpt", VERIFY_STATE="none", REVIEW_STATE="")
                self.assertFalse(any("kind=refund" in entry[3] for entry in h.control.did("comment")))

    def test_single_candidate_requires_complete_no_work_proof_and_live_budget(self):
        for cause in ("stop", "deadline", "unreadable"):
            h = fallback.Selection()
            h.setUp()
            try:
                now, stopped = [100.0], [False]
                if cause == "unreadable":
                    (h.repo / ".git").rename(h.repo / "held.git")
                writer = h.writer(models=(MODELS[0],), clock=lambda: now[0], stopped=lambda: stopped[0])

                def call(model, seconds):
                    result = h.cli(model, seconds)
                    stopped[0] = cause == "stop"
                    now[0] += 61 if cause == "deadline" else 0
                    return result

                self.assertFalse(writer.run(call).get("writer_unavailable"), cause)
            finally:
                h.doCleanups()
