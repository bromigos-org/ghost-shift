"""The writer's session across fix rounds (docs/how-it-works.md, "The
writer's session"): kept by the author's run on Claude, scrubbed and size
capped, bound to its ticket; restored and resumed in the next round of a
ticket in the trial's resumed arm (even numbers), cold in the other arm and
whenever it cannot be (no file, another ticket's, another directory, a CLI
that will not take it), always saying why; the writer line the measurement
reads.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
sys.path.insert(0, HERE)

import work  # noqa: E402
from agentlib import claude_cli, markers  # noqa: E402

SESSION = "0b6c1f7e-2d3a-4e5f-8a9b-1c2d3e4f5a6b"
FORK = "9f8e7d6c-5b4a-4321-8fed-cba987654321"
ARCHIVE, HEAD, BASE = "a" * 64, "1" * 40, "2" * 40


def inputs(issue=8, round_=2, family="claude", session=True, **over):
    kept = {"artifact": 7001, "sha256": "e" * 64} if session else None
    prior = work.prior_text([501], 5011, ARCHIVE, HEAD, BASE, "none", kept) if round_ > 1 else ""
    data = {"repo": "app", "issue": issue, "round": round_, "family": family, "prior": prior, "epoch": "20261201T090000Z", "task_hash": "c" * 32}
    data.update(over)
    return data


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.checkout = os.path.join(self.tmp.name, "agent-area", "repo")
        os.makedirs(self.checkout)
        self.home = os.path.join(self.tmp.name, "agent-home")

    def conversation(self, home=None, session=SESSION, text='{"type":"user","message":"read src/parse.py"}\n'):
        folder = os.path.join(home or self.home, ".claude", "projects", "-tmp-agent-area-repo")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, f"{session}.jsonl"), "w", encoding="utf-8") as handle:
            handle.write(text)
        return folder

    def keep(self, data=None, **kw):
        """Round one keeps its session; it is handed to round two as the prepare job would."""
        self.conversation(**kw)
        saved = work.save_session(data or inputs(round_=1), self.home, self.checkout, SESSION, "claude-token")
        if saved == "yes":
            shutil.copy(work.temp(work.SESSION_TAR), work.temp(work.SESSION_IN))
            shutil.rmtree(self.home)
        return saved


class TheArm(Case):
    def test_the_coin_the_family_and_what_was_kept(self):
        def arm(data, harness="claude"):
            return work.writer_arm(data, work.prior_of(data), harness)

        self.assertEqual(arm(inputs()), ("resumed", "ok"))
        self.assertEqual(arm(inputs(issue=9)), ("resumed", "ok"), "the trial ended 2026-12-14: odd numbers resume too")
        with mock.patch.object(work, "COLD_ARM", True):
            self.assertEqual(arm(inputs(issue=9)), ("cold", "coin"), "switched back on, odd numbers are the cold arm")
        self.assertEqual(arm(inputs(family="gpt"), "codex"), ("resumed", "ok"))
        self.assertEqual(arm(inputs(family="gpt"), "opencode"), ("resumed", "ok"), "GPT through OpenCode too")
        self.assertEqual(arm(inputs(family="lab"), "opencode"), ("resumed", "ok"))
        self.assertEqual(arm(inputs(family="lab"), "something-else"), ("cold", "family"))
        cfg = mock.Mock(work_gpt_harness="codex")
        self.assertEqual([work.writer_harness(cfg, {"family": f}) for f in ("claude", "gpt", "lab")], ["claude", "codex", "opencode"])
        self.assertEqual(arm(inputs(session=False)), ("cold", "none"))
        self.assertEqual(arm(inputs(round_=1)), ("cold", "none"))


class KeptAndRestored(Case):
    def test_a_session_kept_by_one_round_is_resumed_by_the_next_as_a_fork(self):
        self.assertEqual(self.keep(), "yes")
        calls = []

        def call(text, resume=""):
            calls.append((text, resume))
            return {"ok": True, "turns": 9, "subtype": "success", "session_id": FORK}

        def forked(text, resume=""):
            # The CLI writes the fork under its new id beside the restored one.
            self.conversation(session=FORK, text='{"type":"user","message":"the findings"}\n')
            return call(text, resume)

        result, writer = work.session_writer(inputs(), "claude", forked, "Output directory (OUT): /o\n\nthe findings", self.checkout, "claude-token")
        self.assertEqual(writer, {"state": "resumed", "why": "ok", "saved": "yes"})
        ((text, resume),) = calls
        self.assertEqual(resume, SESSION)
        self.assertTrue(text.startswith("Output directory (OUT): /o\n\n" + work.RESUMED_WORDS), "OUT stays the first line")
        self.assertIn("continues your own conversation", text)
        self.assertNotIn("new attempt", text)
        self.assertTrue(text.endswith("the findings"))
        restored = os.path.join(self.home, ".claude", "projects", "-tmp-agent-area-repo", f"{SESSION}.jsonl")
        with open(restored, encoding="utf-8") as handle:
            self.assertIn("read src/parse.py", handle.read(), "the conversation as the last round left it")
        # The next round's session is this round's fork, bound to the same ticket.
        meta = self.unpacked()
        self.assertEqual((meta["session_id"], meta["repo"], meta["issue"], meta["round"]), (FORK, "app", 8, 2))

    def unpacked(self):
        dest = os.path.join(self.tmp.name, "look")
        taken = work.handoff.take(work.temp(work.SESSION_TAR), dest, {work.SESSION_FILE: work.MAX_SESSION_BYTES, work.SESSION_META: 4096},
                                  work.MAX_SESSION_BYTES + 8192)
        with open(taken[work.SESSION_META], encoding="utf-8") as handle:
            return json.load(handle)

    def test_a_cli_that_will_not_take_it_starts_cold_at_once(self):
        self.keep()
        calls = []

        def call(text, resume=""):
            calls.append(resume)
            if resume:
                return {"ok": False, "turns": None, "subtype": "", "limited": False, "error": "the CLI exited 1: no conversation found", "session_id": ""}
            return {"ok": True, "turns": 30, "subtype": "success", "session_id": ""}

        result, writer = work.session_writer(inputs(), "claude", call, "Output directory (OUT): /o\n\nthe round's prompt", self.checkout, "t")
        self.assertEqual(calls, [SESSION, ""])
        self.assertEqual((writer["state"], writer["why"], result["turns"]), ("cold", "refused", 30))

    def test_a_round_that_ran_and_failed_is_not_run_twice(self):
        self.keep()
        calls = []

        def call(text, resume=""):
            calls.append(resume)
            return {"ok": False, "turns": 150, "subtype": "error_max_turns", "limited": False, "session_id": ""}

        _result, writer = work.session_writer(inputs(), "claude", call, "Output directory (OUT): /o\n\np", self.checkout, "t")
        self.assertEqual((calls, writer["state"]), ([SESSION], "resumed"), "a resumed run that worked and failed is that round's result")
        for over in ({"limited": True}, {"killed": True}, {"subtype": "timeout"}):
            self.assertFalse(work.resume_refused({"ok": False, "turns": None, **over}), over)

    @mock.patch.object(work, "COLD_ARM", True)
    def test_the_cold_arm_and_other_reasons_say_why(self):
        self.keep()
        for data, harness, why in ((inputs(issue=9), "claude", "coin"), (inputs(family="lab"), "opencode", "family"), (inputs(session=False), "claude", "none")):
            if harness == "opencode":
                # A Claude session handed to OpenCode: never.
                self.assertEqual(work.restore_session(data, self.home, self.checkout, harness, lambda path, sid: True), ("", "family"))
                continue
            self.assertEqual(work.restore_session(data, self.home, self.checkout, harness), ("", why))
        self.assertEqual(work.restore_session(inputs(family="gpt"), self.home, self.checkout, "codex"), ("", "family"), "Claude's session is never Codex's")
        with mock.patch.dict(os.environ, {"SESSION_WHY": "hash"}):
            self.assertEqual(work.restore_session(inputs(), self.home, self.checkout), ("", "hash"), "the prepare job's word")

    def test_only_its_own_ticket_and_directory(self):
        self.keep()
        for over in ({"repo": "other"}, {"issue": 10}, {"epoch": "20261202T090000Z"}, {"task_hash": "d" * 32}):
            self.assertEqual(work.restore_session(inputs(**over), self.home, self.checkout), ("", "ticket"), over)
        self.assertEqual(work.restore_session(inputs(), self.home, "/elsewhere/repo"), ("", "cwd"))
        os.remove(work.temp(work.SESSION_IN))
        self.assertEqual(work.restore_session(inputs(), self.home, self.checkout), ("", "none"))
        with open(work.temp(work.SESSION_IN), "wb") as handle:
            handle.write(b"not an archive")
        self.assertEqual(work.restore_session(inputs(), self.home, self.checkout), ("", "error"))


class TheFinishJob(Case):
    def test_it_names_the_session_by_its_id_and_the_hash_it_took(self):
        folder = os.path.join(self.tmp.name, "kept-session")
        os.makedirs(folder)
        with open(os.path.join(folder, work.SESSION_TAR), "wb") as handle:
            handle.write(b"the session's bytes")
        env = {"AGENT_SESSION_ID": "7001"}.get
        kept = work.kept_session(lambda name: env(name, ""))
        self.assertEqual(kept, {"artifact": 7001, "sha256": work.handoff.sha256(os.path.join(folder, work.SESSION_TAR))})
        self.assertIsNone(work.kept_session(lambda name: ""), "no id: none")
        os.remove(os.path.join(folder, work.SESSION_TAR))
        self.assertIsNone(work.kept_session(lambda name: env(name, "")), "nothing fetched: none")


class WhatIsKept(Case):
    def test_a_credential_means_no_session_is_kept(self):
        self.assertEqual(self.keep(text='{"tool_result":"GH_TOKEN=ghp_' + "A" * 36 + '"}\n'), "scrubbed")
        self.assertFalse(os.path.exists(work.temp(work.SESSION_TAR)))
        self.assertEqual(self.keep(text='{"tool_result":"the token is claude-token"}\n'), "scrubbed", "the run's own token, whatever its shape")

    def test_too_large_or_nothing(self):
        with mock.patch.object(work, "MAX_SESSION_BYTES", 64):
            self.assertEqual(self.keep(text="x" * 100), "large")
        self.assertEqual(work.save_session(inputs(round_=1), self.home, self.checkout, "", "t"), "no")
        self.assertEqual(work.save_session(inputs(round_=1), self.home, self.checkout, "../../etc/passwd", "t"), "no")
        self.assertEqual(work.save_session(inputs(round_=1), self.home, self.checkout, FORK, "t"), "no", "no file under that id")


class Codex(Case):
    THREAD = "01a232c2-fa13-7b02-b7ce-5edd4723fe3e"

    def rollout(self, home, thread, text='{"type":"session_meta"}\n'):
        folder = os.path.join(home, ".codex", "sessions", "2026", "12", "01")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, f"rollout-2026-12-01T09-59-28-{thread}.jsonl"), "w", encoding="utf-8") as handle:
            handle.write(text)

    def test_codex_keeps_its_rollout_and_the_next_round_forks_it(self):
        def arm(data, harness):
            return work.writer_arm(data, work.prior_of(data), harness)

        self.assertEqual(arm(inputs(family="gpt"), "codex"), ("resumed", "ok"))
        self.rollout(self.home, self.THREAD)
        self.assertEqual(work.save_session(inputs(round_=1, family="gpt"), self.home, self.checkout, self.THREAD, "gateway-key", "codex"), "yes")
        shutil.copy(work.temp(work.SESSION_TAR), work.temp(work.SESSION_IN))
        shutil.rmtree(self.home)
        self.assertEqual(work.restore_session(inputs(family="gpt"), self.home, self.checkout, "claude"), ("", "family"),
                         "Codex's session is never handed to Claude")
        calls = []

        def call(text, resume=""):
            calls.append(resume)
            return {"ok": True, "turns": 4, "session_id": ""}

        _result, writer = work.session_writer(inputs(family="gpt"), "codex", call, "Output directory (OUT): /o\n\np", self.checkout, "gateway-key")
        self.assertEqual((calls, writer["state"]), ([self.THREAD], "resumed"))
        self.assertTrue(os.path.isfile(os.path.join(self.home, ".codex", "sessions", "2026", "12", "01", f"rollout-2026-12-01T09-59-28-{self.THREAD}.jsonl")))

    FORKED, AGAIN = "01a232c2-fa13-7b02-b7ce-5edd4723fe3f", "01a232c2-fa13-7b02-b7ce-5edd4723fe40"

    def fork(self, thread, parent, more=""):
        self.rollout(self.home, thread, json.dumps({"ordinal": 14, "type": "session_meta", "payload": {
            "id": thread, "forked_from_id": parent, "forked_from_ordinal_exclusive": 14}}) + "\n" + more)

    def files(self):
        return {name: pathlib.Path(at, name).read_text() for at, _dirs, names in os.walk(os.path.join(self.home, ".codex")) for name in names}

    def test_a_fork_is_kept_with_the_sessions_it_goes_on_from(self):
        # Measured with Codex 0.180.0: a fork's file holds its own lines alone, and names the session and the line it left.
        self.rollout(self.home, self.THREAD)
        self.fork(self.FORKED, self.THREAD)
        self.fork(self.AGAIN, self.FORKED)
        before = self.files()
        self.assertEqual(len(before), 3)
        self.assertEqual(work.save_session(inputs(round_=1, family="gpt"), self.home, self.checkout, self.AGAIN, "gateway-key", "codex"), "yes")
        shutil.copy(work.temp(work.SESSION_TAR), work.temp(work.SESSION_IN))
        shutil.rmtree(self.home)
        self.assertEqual(work.restore_session(inputs(family="gpt"), self.home, self.checkout, "codex"), (self.AGAIN, ""))
        self.assertEqual(self.files(), before, "each back in its own place")

    def test_a_fork_whose_parent_is_gone_or_goes_in_a_ring_is_not_kept(self):
        def keep():
            return work.save_session(inputs(round_=1, family="gpt"), self.home, self.checkout, self.FORKED, "gateway-key", "codex")

        self.fork(self.FORKED, self.THREAD)
        self.assertEqual(keep(), "no")
        self.fork(self.THREAD, self.FORKED)
        self.assertEqual(keep(), "no")
        self.rollout(self.home, self.THREAD, text='{"env":"LAB_GATEWAY_KEY=gateway-key"}\n')
        self.assertEqual(keep(), "scrubbed", "a credential in an earlier part counts too")
        self.rollout(self.home, self.THREAD, text="x" * 300)
        with mock.patch.object(work, "MAX_SESSION_BYTES", 350):
            self.assertEqual(keep(), "large", "the parts count together")

    def test_a_fork_that_holds_its_whole_history_needs_no_other_file(self):
        # Codex before it numbered its lines.
        self.rollout(self.home, self.FORKED, json.dumps({"type": "session_meta", "payload": {"id": self.FORKED, "forked_from_id": self.THREAD}}) + "\n")
        self.assertEqual(work.save_session(inputs(round_=1, family="gpt"), self.home, self.checkout, self.FORKED, "gateway-key", "codex"), "yes")

    def test_a_kept_part_goes_nowhere_but_where_codex_keeps_sessions(self):
        self.rollout(self.home, self.THREAD)
        self.fork(self.FORKED, self.THREAD)
        self.assertEqual(work.save_session(inputs(round_=1, family="gpt"), self.home, self.checkout, self.FORKED, "gateway-key", "codex"), "yes")
        for place in ("../../escape.jsonl", ".bashrc", ".codex/config.toml", 7):
            folder = os.path.join(self.tmp.name, "changed")
            shutil.rmtree(folder, ignore_errors=True)
            work.handoff.unpack(work.temp(work.SESSION_TAR), folder)
            with open(os.path.join(folder, work.SESSION_META)) as handle:
                meta = json.load(handle)
            with open(os.path.join(folder, work.SESSION_META), "w") as handle:
                json.dump({**meta, "parents": [place]}, handle)
            work.handoff.pack(folder, work.temp(work.SESSION_IN))
            self.assertEqual(work.restore_session(inputs(family="gpt"), self.home, self.checkout, "codex"), ("", "error"), place)

    def test_the_gateway_key_in_a_rollout_keeps_nothing(self):
        self.rollout(self.home, self.THREAD, text='{"env":"LAB_GATEWAY_KEY=gateway-key"}\n')
        self.assertEqual(work.save_session(inputs(round_=1, family="gpt"), self.home, self.checkout, self.THREAD, "gateway-key", "codex"), "scrubbed")

    def test_only_the_places_each_program_keeps_its_sessions(self):
        self.assertTrue(work.session_place("codex", self.THREAD, f".codex/sessions/2026/12/01/rollout-2026-12-01T09-59-28-{self.THREAD}.jsonl"))
        for path in (f".codex/sessions/../../.ssh/rollout-2026-12-01T09-59-28-{self.THREAD}.jsonl", f".codex/{self.THREAD}.jsonl",
                     f".claude/projects/-tmp-x/{self.THREAD}.jsonl"):
            self.assertFalse(work.session_place("codex", self.THREAD, path), path)
        self.assertTrue(work.session_place("claude", SESSION, f".claude/projects/-tmp-agent-area-repo/{SESSION}.jsonl"))
        self.assertFalse(work.session_place("claude", SESSION, f".claude/projects/../x/{SESSION}.jsonl"))
        self.assertFalse(work.session_place("opencode", SESSION, "anything"))
        self.assertTrue(work.session_place("opencode", "ses_" + "a" * 26, work.OPENCODE_EXPORT))

    def test_the_cli_forks_by_id_and_says_its_thread(self):
        from agentlib import codex_cli
        seen = {}
        out = (json.dumps({"type": "thread.started", "thread_id": self.THREAD}) + "\n" + json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "done"}})
               + "\n" + json.dumps({"type": "turn.completed", "usage": {}}) + "\n")

        def fake_execute(args, stdin, cwd, env, timeout, **kw):
            seen.setdefault("args", []).append(args)
            return 0, out.encode()

        with mock.patch.object(codex_cli.claude_cli, "_execute", fake_execute):
            first = codex_cli.run_exec("/cli/codex", "p", key="k", gateway_url="http://gw", model="m", workdir=self.checkout, home=self.home, timeout=60)
            codex_cli.run_exec("/cli/codex", "p", key="k", gateway_url="http://gw", model="m", workdir=self.checkout, home=self.home, timeout=60,
                               persist_session=True)
            codex_cli.run_exec("/cli/codex", "p", key="k", gateway_url="http://gw", model="m", workdir=self.checkout, home=self.home, timeout=60,
                               persist_session=True, resume=self.THREAD)
        plain, kept, forked = seen["args"]
        self.assertIn("--ephemeral", plain, "nothing kept unless asked")
        self.assertNotIn("--ephemeral", kept)
        self.assertEqual(forked[1:5], ["exec", "fork", self.THREAD, "--json"])
        self.assertEqual(first["session_id"], self.THREAD)


class OpenCode(Case):
    SESSION = "ses_dcd322ac6ffeNOnfSU83JzwF7l"
    FORK = "ses_dcd31c409ffeRezRPW0oe5cZ40"

    def export(self, session_id, words="say hi"):
        return json.dumps({"info": {"id": session_id}, "messages": [{"type": "user", "text": words}]}).encode()

    def test_kept_as_its_export_and_put_back_by_its_import_before_the_fork(self):
        exported, imported, calls = [], [], []

        def exporter(session_id):
            exported.append(session_id)
            return self.export(session_id)

        def importer(path, session_id):
            with open(path, "rb") as handle:
                imported.append((json.loads(handle.read())["info"]["id"], session_id))
            return True

        data = inputs(round_=1, family="lab")
        self.assertEqual(work.save_session(data, self.home, self.checkout, self.SESSION, "gateway-key", "opencode", exporter), "yes")
        shutil.copy(work.temp(work.SESSION_TAR), work.temp(work.SESSION_IN))

        def call(text, resume=""):
            calls.append(resume)
            return {"ok": True, "turns": 3, "session_id": self.FORK}

        _result, writer = work.session_writer(inputs(family="lab"), "opencode", call, "Output directory (OUT): /o\n\np", self.checkout, "gateway-key",
                                              exporter=exporter, importer=importer)
        self.assertEqual((imported, calls, writer["state"], writer["saved"]), ([(self.SESSION, self.SESSION)], [self.SESSION], "resumed", "yes"))
        self.assertEqual(exported, [self.SESSION, self.FORK], "the round's own fork is what the next round gets")

    def test_an_import_that_fails_starts_cold_and_a_bad_export_keeps_nothing(self):
        self.assertEqual(work.save_session(inputs(round_=1, family="lab"), self.home, self.checkout, self.SESSION, "k", "opencode",
                                           lambda sid: self.export(sid)), "yes")
        shutil.copy(work.temp(work.SESSION_TAR), work.temp(work.SESSION_IN))
        self.assertEqual(work.restore_session(inputs(family="lab"), self.home, self.checkout, "opencode", lambda path, sid: False), ("", "error"))
        self.assertEqual(work.save_session(inputs(round_=1, family="lab"), self.home, self.checkout, self.SESSION, "k", "opencode", lambda sid: None), "no")
        self.assertEqual(work.save_session(inputs(round_=1, family="lab"), self.home, self.checkout, self.SESSION, "gateway-key", "opencode",
                                           lambda sid: self.export(sid, "the key is gateway-key")), "scrubbed")
        self.assertEqual(work.save_session(inputs(round_=1, family="lab"), self.home, self.checkout, SESSION, "k", "opencode", lambda sid: b"{}"), "no",
                         "an id of another program's shape")

    def test_the_cli_forks_never_makes_a_session_anew_and_exports_only_that_one(self):
        from agentlib import opencode_cli
        seen = []

        def fake_execute(args, stdin, cwd, env, timeout, stall_seconds, on_message=None, on_start=None):
            seen.append(args)
            line = json.dumps({"type": "step_start", "sessionID": self.FORK}) + "\n"
            return 0, line.encode(), ""

        with mock.patch.object(opencode_cli, "_execute", fake_execute):
            result = opencode_cli.run_exec("/cli/opencode", "p", key="k", gateway_url="http://gw", model="hive", api="chat", workdir=self.checkout,
                                           home=self.home, timeout=60, context_tokens=1000, resume=self.SESSION)
        self.assertEqual(seen[0][-3:], ["--session", self.SESSION, "--fork"], "always a fork: --session alone would make a missing one anew")
        self.assertEqual(result["session_id"], self.FORK)

        class Done:
            def __init__(self, code, out):
                self.returncode, self.stdout = code, out

        env = {"PATH": "/usr/bin"}
        with mock.patch.object(opencode_cli.subprocess, "run", lambda args, **kw: Done(0, self.export(self.SESSION))):
            self.assertIsNotNone(opencode_cli.export_session("/cli/opencode", env, self.checkout, self.SESSION))
        with mock.patch.object(opencode_cli.subprocess, "run", lambda args, **kw: Done(0, self.export(self.FORK))):
            self.assertIsNone(opencode_cli.export_session("/cli/opencode", env, self.checkout, self.SESSION), "another session's export")
        with mock.patch.object(opencode_cli.subprocess, "run", lambda args, **kw: Done(0, f"Imported session: {self.SESSION}\n".encode())):
            self.assertTrue(opencode_cli.import_session("/cli/opencode", env, self.checkout, "/x.json", self.SESSION))
            self.assertFalse(opencode_cli.import_session("/cli/opencode", env, self.checkout, "/x.json", self.FORK), "it must name that session")


class TheTicketText(Case):
    """The ticket the run's prompt gives the ghost, sent once by the run step
    before any model process exists (docs/sessions.md, "The ticket a ghost
    was given")."""

    def test_sent_once_through_the_runs_own_grant(self):
        area = os.path.join(self.tmp.name, "agent-area")
        os.makedirs(os.path.join(area, "control", "scripts"), exist_ok=True)
        open(os.path.join(area, "control", "scripts", "ghosts_mcp.py"), "w").close()
        self.assertIn("no session grant", work.send_ticket(area, request=lambda *a: (200, {})))
        os.makedirs(os.path.join(self.tmp.name, "agent-session"), exist_ok=True)
        with open(os.path.join(self.tmp.name, "agent-session", "grant.json"), "w") as handle:
            json.dump({"grant": "S" * 43, "url": "http://broker"}, handle)
        with open(os.path.join(area, work.TICKET_FILE), "w") as handle:
            json.dump({"title": "Soundtrack", "text": "Use the house track.", "contract": None}, handle)
        sent = []

        def request(grant, method, path, body):
            sent.append((method, path, body))
            return 200, {"status": "appended"}

        self.assertIn("sent to the session store (20 characters)", work.send_ticket(area, request=request))
        self.assertEqual(sent, [("POST", "/v1/session/ticket_text", {"key": "ticket", "text": "Use the house track.", "title": "Soundtrack"})])
        self.assertIn("status 429", work.send_ticket(area, request=lambda *a: (429, {"reason": "ticket_text_once"})))


class TheCli(unittest.TestCase):
    OK = json.dumps([{"type": "system", "subtype": "init", "session_id": SESSION},
                     {"type": "result", "subtype": "success", "is_error": False, "num_turns": 3, "result": "done", "session_id": SESSION}])

    def args(self, **kw):
        seen = {}

        def fake_execute(args, stdin, cwd, env, timeout):
            seen["args"] = args
            return 0, self.OK.encode()

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(claude_cli, "_execute", fake_execute):
            result = claude_cli.run_print("/cli/claude", "p", token="t", workdir=os.path.join(tmp, "w"), home=os.path.join(tmp, "h"), max_turns=1, **kw)
        return seen["args"], result

    def test_kept_only_when_asked_and_resumed_as_a_fork(self):
        args, result = self.args()
        self.assertIn("--no-session-persistence", args)
        self.assertNotIn("--resume", args)
        self.assertEqual(result["session_id"], SESSION)
        args, _ = self.args(persist_session=True)
        self.assertNotIn("--no-session-persistence", args)
        args, _ = self.args(persist_session=True, resume=SESSION)
        self.assertEqual(args[args.index("--resume") + 1], SESSION)
        self.assertIn("--fork-session", args)

    def test_a_session_id_of_another_shape_is_not_taken(self):
        self.assertEqual(claude_cli.session_of([{"type": "result", "session_id": "../x"}]), "")
        self.assertEqual(claude_cli.session_of([{"type": "system", "session_id": SESSION}, {"type": "result"}]), SESSION)


class TheRecord(unittest.TestCase):
    def test_the_writer_line_reads_back(self):
        line = markers.writer_line("app", 8, 901, 2, "resumed", "cold", "refused", "yes", 1)
        self.assertIn("app#8: fix round 2 started cold (the CLI could not resume it)", line)
        (entry,) = markers.writer_entries([{"user": {"login": "bot"}, "body": line, "created_at": "2026-12-01T10:00:00Z"}], "bot")
        self.assertEqual({k: entry[k] for k in ("arm", "state", "why", "saved", "testedits", "round")},
                         {"arm": "resumed", "state": "cold", "why": "refused", "saved": "yes", "testedits": 1, "round": 2})
        for bad in (("x", "cold", "ok", "yes"), ("cold", "cold", "because", "yes"), ("cold", "cold", "coin", "maybe")):
            with self.assertRaises(ValueError):
                markers.writer_line("app", 8, 901, 2, *bad, 0)

    def test_a_kept_line_carries_the_session_and_an_old_one_still_reads(self):
        session = {"artifact": 9002, "sha256": "e" * 64}
        for given in (session, None):
            line = markers.kept_marker("app", 8, 1, 901, 9001, "a" * 64, "1" * 40, "2" * 40, "none", [901], True, given)
            (entry,) = markers.kept_entries([{"user": {"login": "bot"}, "body": line, "created_at": "2026-12-01T10:00:00Z"}], "bot")
            self.assertEqual(entry["session"], given)

    def test_what_the_agent_job_says_is_held_to_its_words(self):
        self.assertEqual(work.checked_writer({"state": "resumed", "why": "ok", "saved": "yes"}), {"state": "resumed", "why": "ok", "saved": "yes"})
        for bad in ({"state": "resumed", "why": "coin", "saved": "yes"}, {"state": "cold", "why": "ok", "saved": "no"}, {"state": "warm"}, "resumed", None):
            self.assertEqual(work.checked_writer(bad)["why"], "error", bad)


if __name__ == "__main__":
    unittest.main()
