"""Real subprocess selection and attempt-budget regressions; no model calls."""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import fake_github as fx
import test_act_and_work as W
import test_writer_session as S
from agentlib import codex_cli, config, writerfallback
import work

FIXTURE = Path(__file__).parent / "fixtures" / "codex_capacity_cli.py"
MODELS = ("gpt-6.2-sol", "copilot-gpt-6.2-sol")


class Selection(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.repo, self.out, self.home = (self.root / name for name in ("repo", "out", "agent-home"))
        for path in (self.repo, self.out, self.home):
            path.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        (self.repo / "tracked.txt").write_text("original\n")
        (self.repo / ".gitignore").write_text("ignored.txt\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "tracked.txt"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=Test", "-c", "user.email=test@example.test",
                        "commit", "-qm", "fixture"], check=True)
        self.binary = self.root / "codex"
        shutil.copyfile(FIXTURE, self.binary)
        self.binary.chmod(0o700)

    def cli(self, model: str, timeout: int, mode: str = "overload", resume: str = "", on_message=None) -> dict:
        return codex_cli.run_exec(str(self.binary), "Repair the file.", key="fixture-key", gateway_url="http://unused.invalid",
                                  model=model, workdir=str(self.repo), home=str(self.home), timeout=timeout, resume=resume,
                                  extra_env={"CAPACITY_CASE": mode, "AGENT_OUT": str(self.out)}, on_message=on_message)

    def writer(self, models=MODELS, stopped=lambda: False, clock=time.monotonic) -> writerfallback.Writer:
        return writerfallback.Writer(writerfallback.Budget(models, clock() + 60, self.repo, self.out), stopped, clock)

    def calls(self) -> list:
        path = self.home / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_captured_overload_uses_alternate_and_records_its_actual_work(self) -> None:
        result = self.writer().run(self.cli)
        self.assertTrue(result["ok"], result)
        self.assertEqual((self.repo / "alternate.txt").read_text(), "repaired by copilot-gpt-6.2-sol\n")
        self.assertEqual(result["model"], "copilot-gpt-6.2-sol")
        self.assertEqual(result["model_attempts"], [
            {"model": "gpt-6.2-sol", "subtype": "capacity", "error_code": "server_overloaded"},
            {"model": "copilot-gpt-6.2-sol", "subtype": "success", "error_code": ""}])
        self.assertFalse(result["limited"])

    def test_output_edits_and_other_failures_never_switch_models(self) -> None:
        for mode in ("tool", "output", "edit", "ignored_edit", "untracked", "handoff", "last_message", "unknown_event", "plain_output",
                     "quota", "auth", "unknown", "misleading_capacity", "contradictory_auth", "auth_then_capacity", "malformed_code", "killed"):
            with self.subTest(mode=mode):
                before = len(self.calls())
                result = self.writer().run(lambda model, seconds: self.cli(model, seconds, mode))
                self.assertFalse(result["ok"])
                self.assertEqual(len(self.calls()) - before, 1, result)
                self.assertFalse((self.repo / "alternate.txt").exists())

    def test_exact_message_without_code_and_no_stale_last_message(self) -> None:
        (self.home / "codex-last-message.txt").write_text("older answer")
        result = self.writer().run(lambda model, seconds: self.cli(model, seconds, "text_only"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["model"], MODELS[1])

    def test_exhaustion_cannot_repeat_the_chain_as_a_cold_resume(self) -> None:
        writer = self.writer()
        result = writer.run(lambda model, seconds: self.cli(model, seconds, "all_capacity", "saved-thread"))
        self.assertEqual([call["resume"] for call in self.calls()], ["saved-thread", "saved-thread"])
        self.assertFalse(work.resume_refused(result))
        writer.run(self.cli)
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(result["error_code"], "server_overloaded")

    def test_continuation_keeps_the_successful_model_without_resetting_budget(self) -> None:
        writer = self.writer()
        self.assertTrue(writer.run(self.cli)["ok"])
        self.assertTrue(writer.run(lambda model, seconds: self.cli(model, seconds, resume="kept"))["ok"])
        self.assertEqual([call["model"] for call in self.calls()], [MODELS[0], MODELS[1], MODELS[1]])

    def test_three_configured_candidates_are_each_tried_once(self) -> None:
        models = (MODELS[0], "gpt-5.6-sol", MODELS[1])
        writer = self.writer(models=models)
        result = writer.run(lambda model, seconds: self.cli(model, seconds, "all_capacity"))
        writer.run(self.cli)
        self.assertEqual([call["model"] for call in self.calls()], list(models))
        self.assertEqual((result["model"], result["limited"]), (MODELS[1], False))

    def test_stop_between_calls_and_expired_deadline_launch_nothing_more(self) -> None:
        for cause in ("stop", "deadline"):
            with self.subTest(cause=cause):
                now, stopped = [100.0], [False]
                writer = self.writer(stopped=lambda: stopped[0], clock=lambda: now[0])
                before = len(self.calls())

                def call(model, seconds):
                    result = self.cli(model, seconds)
                    stopped[0] = cause == "stop"
                    now[0] += 61 if cause == "deadline" else 0
                    return result

                result = writer.run(call)
                self.assertFalse(result["ok"])
                self.assertEqual(len(self.calls()) - before, 1)

    def test_all_candidates_share_remaining_seconds(self) -> None:
        now, limits = [100.0], []
        writer = self.writer(clock=lambda: now[0])

        def call(model, seconds):
            limits.append(seconds)
            result = self.cli(model, seconds)
            now[0] += 17
            return result

        self.assertTrue(writer.run(call)["ok"])
        self.assertEqual(limits, [60, 43])

    def test_real_process_timeout_and_unreadable_checkout_do_not_fallback(self) -> None:
        result = self.writer().run(lambda model, seconds: self.cli(model, seconds, "hang"), timeout=2)
        self.assertEqual((result["subtype"], len(self.calls())), ("timeout", 1))
        (self.repo / ".git").rename(self.repo / "held.git")
        result = self.writer().run(self.cli)
        self.assertFalse(result["ok"])
        self.assertEqual(len(self.calls()), 2)

    def test_nested_git_work_cannot_be_proved_unchanged_from_a_directory_or_gitlink(self) -> None:
        nested = self.repo / "nested"
        subprocess.run(["git", "init", "-q", str(nested)], check=True)
        (nested / "work.txt").write_text("kept work\n")
        for indexed in (False, True):
            if indexed:
                head = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
                subprocess.run(["git", "-C", str(self.repo), "update-index", "--add", "--cacheinfo", f"160000,{head},nested"], check=True)
            before = len(self.calls())
            result = self.writer().run(lambda model, seconds: self.cli(model, seconds, "all_capacity"))
            self.assertEqual(len(self.calls()) - before, 1, indexed)
            self.assertFalse(result.get("writer_unavailable"))

    def test_restored_session_exhaustion_keeps_original_and_never_runs_cold(self) -> None:
        thread = S.Codex.THREAD
        folder = self.home / ".codex" / "sessions" / "2026" / "12" / "01"
        folder.mkdir(parents=True)
        original = folder / f"rollout-2026-12-01T09-59-28-{thread}.jsonl"
        original.write_text('{"type":"session_meta"}\n')
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": str(self.root)}):
            self.assertEqual(work.save_session(S.inputs(round_=1, family="gpt"), str(self.home), str(self.repo), thread, "fixture-key", "codex"), "yes")
            shutil.copyfile(work.temp(work.SESSION_TAR), work.temp(work.SESSION_IN))
            shutil.rmtree(self.home)
            writer = self.writer()

            def call(text, resume="", timeout_s=None):
                return writer.run(lambda model, seconds: self.cli(model, seconds, "all_capacity", resume), timeout_s)

            result, receipt = work.session_writer(S.inputs(family="gpt"), "codex", call, "OUT\n\nRepair.", str(self.repo), "fixture-key")
        self.assertFalse(result["ok"])
        self.assertEqual([c["resume"] for c in self.calls()], [thread, thread])
        self.assertEqual(receipt["state"], "resumed")
        self.assertEqual(original.read_text(), '{"type":"session_meta"}\n')

    def test_a_session_codex_does_not_take_starts_the_round_cold_and_is_no_attempt(self) -> None:
        # control#6887 and 63 rounds more since 2026-12-04: over at once, and what they had been handed was judged as their answer.
        writer, keys = self.writer(), []

        def call(text, resume="", timeout_s=None):
            keys.append(text)
            return writer.run(lambda model, seconds: self.cli(model, seconds, "lost_session", resume), timeout_s, resumed=bool(resume))

        with mock.patch.object(work, "restore_session", lambda *_a: ("12345678-1234-1234-1234-00000000000a", "")), \
                mock.patch.dict(os.environ, {"RUNNER_TEMP": str(self.root)}):
            result, receipt = work.session_writer(S.inputs(family="gpt"), "codex", call, "OUT\n\nRepair.", str(self.repo), "fixture-key")
        self.assertTrue(result["ok"], result)
        self.assertEqual((receipt["state"], receipt["why"]), ("cold", "refused"))
        self.assertEqual([bool(c["resume"]) for c in self.calls()], [True, False, False], "refused, then the first model at capacity, then the second")
        self.assertEqual([a["model"] for a in result["model_attempts"]], list(MODELS), "the refusal tried no model")
        self.assertEqual(keys[1], "OUT\n\nRepair.", "the cold start is not told of a conversation it does not have")

    def test_an_account_that_refuses_a_resumed_round_is_not_asked_again_cold(self) -> None:
        for mode in ("auth", "unknown", "contradictory_auth", "killed", "plain_output"):
            with self.subTest(mode=mode):
                result = self.writer().run(lambda model, seconds: self.cli(model, seconds, mode, "saved-thread"), resumed=True)
                self.assertFalse(work.resume_refused(result), result)


class Configuration(unittest.TestCase):
    def parse(self, fallbacks: str, extra: str = "", primary: str = "gpt-6.2-sol", harness: str = "codex") -> config.Config:
        return config.parse(fx.BUSINESS + f"\nwork_gpt:\n  model: {primary}\n  harness: {harness}\n  fallback_models: {fallbacks}\n" + extra)

    def test_copilot_switch_and_bounded_same_family_candidates(self) -> None:
        self.assertEqual(self.parse("[gpt-5.6-sol, copilot-gpt-6.2-sol]").work_gpt_fallback_models, ("gpt-5.6-sol",))
        self.assertEqual(self.parse("[COPILOT-gpt-6.2-sol]").work_gpt_fallback_models, ())
        cfg = self.parse("[copilot-gpt-6.2-sol]", "\ncopilot:\n  on: true\n")
        self.assertEqual(cfg.work_gpt_fallback_models, ("copilot-gpt-6.2-sol",))
        for value in ("[hive]", "[copilot-claude-sonnet-5.5]", "[copilot-gemini-4-neon]", "[unknown]", "[gpt-6.2-sol]",
                      "[gpt-5.6-sol, gpt-5.6-sol]", "[gpt-a, gpt-b, gpt-c]", "false", "[1]"):
            with self.subTest(value=value), self.assertRaises(config.ConfigError):
                self.parse(value)
        for primary, harness in (("hive", "codex"), ("gpt-6.2-sol", "opencode")):
            with self.assertRaises(config.ConfigError):
                self.parse("[gpt-5.6-sol]", primary=primary, harness=harness)


class WorkReceipt(W.WorkBase):
    def test_actual_work_run_attributes_alternate_success(self) -> None:
        self.remote()
        checkout, base, _ = self.clone(checkout=False)
        Path(self.tmp.name, "agent-area", "prompt.md").write_text("Repair the file.")
        binary = Path(self.tmp.name, "codex")
        shutil.copyfile(FIXTURE, binary)
        binary.chmod(0o700)
        cfg = dataclasses.replace(fx.cfg(), work_gpt_model=MODELS[0], work_gpt_fallback_models=(MODELS[1],),
                                  copilot_on=True, traces_endpoint="http://unused.invalid")
        self.env(IN_FAMILY="gpt", WORK_GATEWAY_KEY="fixture-key", BASE_SHA=base,
                 HANDOFF_TAR=str(Path(self.tmp.name, "agent-out.tar")))
        exported = []
        with mock.patch.object(work.config, "load", return_value=cfg), \
                mock.patch.object(work.codex_cli, "ensure_cli", return_value=str(binary)), \
                mock.patch.object(work.traces_mod, "export", side_effect=lambda endpoint, spans, service: exported.extend(spans) or "captured"):
            self.assertEqual(work.run(), 0)
            self.assertEqual(work.collect(), 0)
        report = json.loads(Path(self.tmp.name, "agent-run.json").read_text())
        self.assertEqual(report["outcome"], "success", report)
        self.assertEqual(Path(checkout, "alternate.txt").read_text(), "repaired by copilot-gpt-6.2-sol\n")
        self.assertEqual((report["family"], report["model"], report["plan"]), ("gpt", MODELS[1], "copilot"))
        attrs = {item["key"]: item["value"] for item in exported[0]["attributes"]}
        self.assertEqual(attrs["langfuse.trace.metadata.model"], {"stringValue": MODELS[1]})
        self.assertEqual(attrs["langfuse.trace.metadata.plan"], {"stringValue": "copilot"})
        self.assertEqual([entry["model"] for entry in report["model_attempts"]], list(MODELS))
        archived = json.loads(Path(self.tmp.name, "agent-result", "result.json").read_text())["run"]
        self.assertEqual(archived["model_attempts"], report["model_attempts"])
        _, trusted, _ = work.take_handoff(cfg, str(Path(self.tmp.name, "taken")))
        self.assertIn("Written by copilot-gpt-6.2-sol through Codex (GPT)", work.written_by(trusted))
