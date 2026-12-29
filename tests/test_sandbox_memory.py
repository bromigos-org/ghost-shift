"""A run killed for memory retries once on the next sandbox size up, its start
taken back, and the repository's size is flagged (lab #397)."""

import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, EPOCH, NOW, FakeGitHub

import test_rounds
import work
from agentlib import doctor, markers, planner

# Its tests that build a plan, the only ones tests/test_batched_reads.py runs again with batched reads
# (fake_github.py: one that builds a plan and is not named here fails).
BATCHED_READS_ONLY = (
    "Parts.test_the_next_start_asks_for_the_bigger_size_once",
)

MEMORY = {"total": 6144, "peak": {"t": 300, "used": 6000, "cache": 900, "anon": 4800, "by": {}}}


class Parts(unittest.TestCase):
    def test_the_next_size_up(self):
        self.assertEqual([work.next_sandbox(s) for s in ("small", "standard", "large", "")], ["standard", "large", "", ""])

    def test_the_lines(self):
        line = markers.run_marker("refund", "app", 7, EPOCH, run=601, sandbox="large")
        (entry,) = markers.run_entries([{"body": line, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=5)}], ACTIONS_BOT)
        self.assertEqual((entry["kind"], entry["sandbox"]), ("refund", "large"))
        with self.assertRaises(ValueError):
            markers.run_marker("start", "app", 7, EPOCH, run=601, sandbox="large")
        text = markers.sandbox_line("app", 7, 601, "standard", MEMORY, killed=True)
        (seen,) = markers.sandbox_entries([{"body": text, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=5)}], ACTIONS_BOT)
        self.assertEqual((seen["size"], seen["peak"], seen["total"], seen["killed"]), ("standard", 6000, 6144, True))

    def test_a_command_killed_while_the_run_went_on_is_counted(self):
        def entry(text):
            return markers.sandbox_entries([{"body": text, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=5)}], ACTIONS_BOT)[0]
        text = markers.sandbox_line("app", 7, 601, "standard", {**MEMORY, "oom_kills": 5}, killed=False)
        self.assertIn("5 process(es) the run started were killed for memory, and the run went on", text)
        self.assertEqual((entry(text)["killed"], entry(text)["children"]), (False, 5))
        # A line written before the count was there.
        old = markers.sandbox_line("app", 8, 602, "standard", MEMORY, killed=False)
        self.assertNotIn("children=", old)
        self.assertEqual(entry(old)["children"], 0)
        lines = [dict(entry(t), at=fx.ago(hours=1)) for t in (old, text)]
        (finding,) = doctor.check_sandbox({"sandbox": lines, "control_repo": "control", "taken_at": markers.iso(NOW)})
        self.assertIn("0 run(s) killed for memory, 1 whose commands were killed for memory while the run went on, 1 at 80% or more", finding.summary)
        self.assertIn("5 of its commands' processes killed, the run went on", finding.ticket_body)
        self.assertIn("first find what filled the machine", finding.ticket_body)

    def test_the_next_start_asks_for_the_bigger_size_once(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7)
        refund = fx.comment(markers.run_marker("refund", "app", 7, EPOCH, run=fx.work_run("app", 7), sandbox="large") + "\nkilled for memory",
                            user=ACTIONS_BOT, at=fx.ago(minutes=20))
        gh.run_ledger(fx.started("app", 7, at=fx.ago(minutes=50)), refund)
        (work_action,) = [a for a in planner.build_plan(fx.cfg(), gh, NOW, 2)["actions"] if a["type"] == "work"]
        self.assertEqual(work_action["sandbox"], "large")
        gh.run_ledger(fx.started("app", 7, at=fx.ago(minutes=50)), refund, fx.started("app", 7, at=fx.ago(minutes=10)))
        later = [a for a in planner.build_plan(fx.cfg(), gh, NOW, 2)["actions"] if a["type"] == "work"]
        self.assertTrue(all("sandbox" not in a for a in later), "only the start right after the kill")

    def test_the_doctor_flags_the_repository_once_a_week(self):
        lines = [dict(markers.sandbox_entries([{"body": markers.sandbox_line("app", n, 600 + n, "standard", MEMORY, killed=n == 7),
                                                "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(hours=n)}], ACTIONS_BOT)[0], at=fx.ago(hours=n))
                 for n in (7, 8)]
        (finding,) = doctor.check_sandbox({"sandbox": lines, "control_repo": "control", "taken_at": markers.iso(NOW)})
        self.assertEqual(finding.key, f"sandbox:app:{NOW.isocalendar()[0]}w{NOW.isocalendar()[1]:02d}")
        self.assertIn("1 run(s) killed for memory, 1 at 80% or more", finding.summary)
        self.assertEqual((finding.action, finding.repo), ("ticket", "control"))
        self.assertEqual(doctor.check_sandbox({"sandbox": [], "taken_at": markers.iso(NOW)}), [])


class KilledInARun(test_rounds.Replay):
    """A replayed run whose CLI was killed by SIGKILL (the VM's memory killer)."""

    CASE = "acme-admin-475"

    def author(self, binary, prompt_text, **kwargs):
        try:
            super().author(binary, prompt_text, **kwargs)
        except test_rounds.subprocess.CalledProcessError:
            # The second attempt carries on from the first one's pushed work (agentlib/stoppedwork.py):
            # the same files again change nothing, so there is nothing to commit.
            if test_rounds.sh(kwargs["workdir"], "status", "--porcelain"):
                raise
        return {"ok": False, "text": "", "turns": None, "subtype": "", "limited": False, "error": "the CLI exited -9 without JSON output", "killed": True}

    def lines(self):
        comments = [c for (name, _n), cs in self.control.comment_map.items() if name == test_rounds.CONTROL for c in cs]
        return markers.run_entries(comments, ACTIONS_BOT), markers.sandbox_entries(comments, ACTIONS_BOT)

    def test_killed_retries_once_on_the_next_size_and_flags_the_size(self):
        inputs = self.first_inputs()
        machine, _outputs = self.finish_only(701, inputs)
        entries, sandbox = self.lines()
        (refund,) = [e for e in entries if e["kind"] == "refund"]
        self.assertEqual(refund["sandbox"], "large", "the repository's size is standard: the next is large")
        (flag,) = sandbox
        self.assertEqual((flag["size"], flag["killed"]), ("standard", True))
        record = [e[3] for e in self.gh.did("comment") if e[2] == 7 and "Agent run" in e[3]][-1]
        self.assertIn("killed for memory in its `standard` sandbox", record)
        self.assertIn("the next start runs once on the `large` sandbox", record)
        # Killed again on the bigger size: no second bump; a failure around the model, as before.
        # It carries on from the work the killed attempt pushed, never from the default branch.
        self.finish_only(702, dict(inputs, sandbox="large"))
        started = test_rounds.os.path.join(self.tmp.name, "702", "agent", "agent-area", work.STARTED_FROM_FILE)
        self.assertEqual(work.read_text(started), "handed-on")
        entries, sandbox = self.lines()
        self.assertEqual([e["sandbox"] for e in entries if e["kind"] == "refund"][0], "large")
        self.assertEqual(len([e for e in entries if e["kind"] == "refund" and e["sandbox"]]), 1)
        self.assertEqual(len(sandbox), 2)

    def finish_only(self, run, inputs):
        """The agent's job reported a killed CLI (no commits); the finish job decides."""
        fx.register(run, "work.yml", "work app#7 new a1", created=markers.iso(NOW), status="in_progress")
        self.job(run, "prepare", inputs, "preflight")
        _m, prep = self.job(run, "prepare", inputs, "prepare")
        agent_dir = test_rounds.os.path.join(self.tmp.name, str(run), "agent")
        work.handoff.unpack(test_rounds.os.path.join(self.tmp.name, str(run), "prepare", "agent-in.tar"), test_rounds.os.path.join(agent_dir, "agent-area"))
        self.round_no = 1
        self.job(run, "agent", inputs, "run", CLAUDE_CODE_OAUTH_TOKEN="claude-token")
        self.job(run, "agent", inputs, "collect", BASE_SHA=prep["base_sha"])
        archive = test_rounds.os.path.join(agent_dir, "agent-out.tar")
        return self.job(run, "finish", inputs, "finish", HANDOFF_TAR=archive, HANDOFF_SHA256=work.handoff.sha256(archive), PREPARE_MEGABYTES="1",
                        STARTED=str(int(test_rounds.time.time())), STARTED_ISO=markers.iso(NOW), AGENT_RESULT="success", AGENT_OUT_ID=str(run * 10 + 1),
                        VERIFY_RESULT="success", VERIFY_STATE="none", VERIFY_REASON="no new commits", REVIEW_RESULT="skipped", REVIEW_STATE="",
                        CLAUDE_RESULT="skipped", PREPARE_STATUS="ready", BASE_SHA=prep["base_sha"], LEAD_SCOPE=prep["lead_scope"], ROUND_CONTRACT="")


if __name__ == "__main__":
    unittest.main()


class Watched(unittest.TestCase):
    """A run at 80% or more of its sandbox is named."""

    def test_the_share(self):
        self.assertEqual(work.memory_share(MEMORY), 6000 / 6144)
        self.assertEqual(work.memory_share({"total": 6144, "peak": {"used": 3072}}), 0.5)
        for unknown in (None, {}, {"total": 0, "peak": {"used": 5}}, {"total": 6144, "peak": None}):
            self.assertEqual(work.memory_share(unknown), 0.0, unknown)


class HighWaterInARun(test_rounds.Replay):
    """A replayed run whose memory peaked at 90% (or 50%) of its sandbox."""

    CASE = "acme-site-3136"
    SHARE = 0.9

    def author(self, binary, prompt_text, **kwargs):
        return super().author(binary, prompt_text, **kwargs)

    def run_with_peak(self, share, oom_kills=None):
        memory = {"interval": 5, "total": 6144, "oom_kills": oom_kills, "peak": {"t": 60, "used": int(6144 * share), "cache": 100, "anon": 200, "by": {}},
                  "families": {}, "samples": []}
        with mock.patch.object(work.memsampler, "checked", lambda value: memory), mock.patch.object(work.memsampler, "line", lambda m: "peak 5.4 GiB of 6.0 GiB"):
            self.replay()
        comments = [c for (name, _n), cs in self.control.comment_map.items() if name == test_rounds.CONTROL for c in cs]
        records = [e[3] for e in self.gh.did("comment") if e[2] == 7 and "Agent run" in e[3]]
        return markers.sandbox_entries(comments, ACTIONS_BOT), records

    def test_ninety_percent_is_named_and_recorded(self):
        lines, records = self.run_with_peak(0.9)
        self.assertTrue(lines)
        self.assertTrue(all(not line["killed"] and line["size"] == "standard" for line in lines))
        self.assertIn("That is over 80% of its `standard` sandbox", records[0])

    def test_a_child_killed_for_memory_is_named_under_the_line_too(self):
        lines, records = self.run_with_peak(0.5, oom_kills=1)
        self.assertTrue(lines and all(not line["killed"] for line in lines), "flagged for the doctor; the harness went on")
        self.assertIn("A process the model started was killed for memory in its `standard` sandbox", records[0])

    def test_fifty_percent_is_not(self):
        lines, records = self.run_with_peak(0.5)
        self.assertEqual(lines, [])
        self.assertNotIn("over 80%", records[0])


import os  # noqa: E402
import tempfile  # noqa: E402

from agentlib import codex_cli, memsampler, opencode_cli  # noqa: E402


class EveryHarnessReportsTheKill(unittest.TestCase):
    """Half of the writers are not Claude: Codex (GPT) and OpenCode (the lab's
    model) report a SIGKILL of their own process as `killed`, as Claude
    Code's does, and only that."""

    def codex(self, code):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(codex_cli.claude_cli, "_execute", lambda *a, **k: (code, b"")):
            return codex_cli.run_exec("/bin/codex", "p", key="k" * 20, gateway_url="http://gw.lab:4000", model="m", workdir=home, home=home, timeout=60)

    def opencode(self, code, why=""):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(opencode_cli, "_execute", lambda *a, **k: (code, b"", why)):
            return opencode_cli.run_exec("/bin/opencode", "p", key="k" * 20, gateway_url="http://gw.lab:4000", model="m", api="chat", workdir=home,
                                         home=home, timeout=60, context_tokens=32000)

    def test_codex(self):
        self.assertTrue(self.codex(-9).get("killed"))
        self.assertTrue(self.codex(137).get("killed"))
        self.assertNotIn("killed", self.codex(1))

    def test_opencode(self):
        self.assertTrue(self.opencode(-9).get("killed"))
        self.assertNotIn("killed", self.opencode(1))
        self.assertNotIn("killed", self.opencode(-9, why="timeout"), "its own stop for a timeout is not a memory kill")

    def test_a_child_killed_while_the_harness_went_on(self):
        with tempfile.TemporaryDirectory() as proc:
            def vmstat(n):
                with open(os.path.join(proc, "vmstat"), "w") as handle:
                    handle.write(f"nr_free_pages 1\noom_kill {n}\n")
            with open(os.path.join(proc, "meminfo"), "w") as handle:
                handle.write("MemTotal: 6291456 kB\nMemAvailable: 4194304 kB\n")
            vmstat(3)
            sampler = memsampler.Sampler(interval=60, proc=proc)
            sampler.start()
            vmstat(4)
            summary = sampler.stop()
        self.assertEqual(summary["oom_kills"], 1)
        checked = memsampler.checked(summary)
        self.assertEqual(checked["oom_kills"], 1)
        self.assertIn("out-of-memory killer ended 1 process(es)", memsampler.line(checked))
        self.assertIsNone(memsampler.checked(dict(summary, oom_kills=True))["oom_kills"], "held to its shape")
        self.assertIsNone(memsampler.read_oom_kills("/nonexistent"))
