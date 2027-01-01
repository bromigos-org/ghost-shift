"""A scheduled job's home steps on the lab's forge (scripts/home_schedule.py),
the clients its filing writes with (agentlib/jobclients.py) and the doctor's
own issue between two runs.

Run: python3 -m unittest discover -s tests -p test_home_schedule.py -v
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import fake_github  # noqa: E402
import home_files  # noqa: E402
import home_schedule  # noqa: E402
import room_work  # noqa: E402
import run_chain  # noqa: E402
import schedule  # noqa: E402
import yaml  # noqa: E402
from agentlib import brokerclient, homes, jobclients, projects  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

START = "st-" + "a" * 32
GRANT = "g" * 43
WORDS = {"schedule": "shift-doctor", "account": "1"}
JOB = {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "812", "GITHUB_RUN_NUMBER": "40", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REPOSITORY": "example-org/control", "GITHUB_REPOSITORY_OWNER": "bromigos-org",
       "GITHUB_SERVER_URL": "https://forge.example", "GITHUB_API_URL": "https://forge.example/api/v1", "GITHUB_TOKEN": "the-forge-s", "ACTIONS_RUNTIME_TOKEN": "the-job-s",
       "GITHUB_ACTOR": "forge-engine", "RUN_START": START, "RUN_STEP": "prepare", "RUN_TRY": "1", "AGENTS_ENABLED": "true", "DOCTOR_MODE": "act",
       "AGENT_BROKER_URL": "http://broker.example:8080", "PATH": os.environ["PATH"]}


class Steps(unittest.TestCase):
    """The driver with stand-ins for the programs and the broker."""

    def setUp(self):
        self.addCleanup(ctypes.CDLL(None).prctl, 36, 0, 0, 0, 0)     # undoes room_work.adopt(): else this process keeps every orphan of the tests after it, dead ones too
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp, self.ran, self.asked, self.leaves = folder.name, [], [], {}
        patch = mock.patch.dict(os.environ, {**JOB, "RUNNER_TEMP": self.temp}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        os.makedirs(self.path("chain"))
        self.took()
        for target, name, new in ((home_schedule.program.__kwdefaults__, "call", self.call),):
            before = target[name]
            target[name] = new
            self.addCleanup(target.__setitem__, name, before)
        for patch in (mock.patch.object(run_chain, "main", self.chain), mock.patch("sys.stdout", io.StringIO())):
            patch.start()
            self.addCleanup(patch.stop)
        self.kept = {}

    def path(self, *parts):
        return os.path.join(self.temp, *parts)

    def took(self, **more):
        with open(self.path("chain", "take.json"), "w") as handle:
            json.dump({"words": WORDS, "grant": GRANT, "failed": None, "steps": {}, **more}, handle)

    def call(self, argv, env, stdin):
        self.assertEqual((argv[0], stdin), (sys.executable, subprocess.DEVNULL))
        script, rest = os.path.basename(argv[1]), argv[2:]
        self.ran.append((script, rest, env))
        leaves = self.leaves.get((script, *rest[:1]), {})
        leaves = leaves(rest, env) if callable(leaves) else leaves
        for name, text in (leaves.get("files") or {}).items():
            os.makedirs(os.path.dirname(self.path(name)), exist_ok=True)
            with open(self.path(name), "w") as handle:
                handle.write(text)
        with open(env["GITHUB_OUTPUT"], "a") as handle:
            for name, value in (leaves.get("outputs") or {}).items():
                handle.write(f"{name}<<OUT_{'0' * 32}\n{value}\nOUT_{'0' * 32}\n" if "\n" in value else f"{name}={value}\n")
        return types.SimpleNamespace(returncode=leaves.get("code", 0))

    def chain(self, argv):
        self.asked.append(argv)
        if argv[0] == "ask":
            for given in argv[argv.index("--file") + 1::2]:
                name, _, path = given.partition("=")
                with open(path, "rb") as handle:
                    self.kept[name] = handle.read()
        if argv[0] == "get":
            with open(argv[2], "wb") as handle:
                handle.write(self.kept[argv[1].partition("/")[2]])
        return 0

    def programs(self):
        return [" ".join((script, *rest[:1])) for script, rest, _env in self.ran]

    def env_of(self, script, first):
        return next(env for name, rest, env in self.ran if name == script and rest[:1] == [first])

    def doctor(self):
        self.leaves = {("schedule_github.py", "ticket"): {"files": {"sealed-out/sealed.json": '{"github_ticket": "t"}'}},
                       ("schedule_github.py", "token"): lambda rest, env: {"outputs": {"token": "gh-" + rest[2].split("=")[0]}},
                       ("schedule.py", "prepare"): {"outputs": {"kind": "doctor", "observe": "true", "lab_read": "true", "in_sha256": "f" * 64, "today": "2026-12-26", "targets": "",
                                                                "trace_scores": "a\nb"}, "files": {"schedule-in.tar": "the snapshot"}},
                       ("doctor.py", "observe"): {"outputs": {"admin_why": "", "meeting_sha256": "m"}, "files": {"sealed-out/sealed.json": '{"LAB_NUMBERS": "n"}'}},
                       ("github_spend.py", "output"): {"outputs": {"spend": "12"}},
                       ("schedule.py", "tickets"): {"outputs": {"repos": "site", "rerun_repos": ""}},
                       ("schedule.py", "file"): {"files": {"schedule-file/receipt.txt": "run 812 asked 1 in forge issues 100007\n"}}}

    # ---- the straight way

    def test_a_doctor_s_findings_go_from_prepare_to_report_without_a_model(self):
        self.doctor()
        self.assertEqual(home_schedule.main(["prepare"]), 0, sys.stdout.getvalue())
        self.assertEqual(self.programs(), ["ledgers_fetch.py fetch", "schedule_github.py ticket", "schedule_github.py token", "schedule.py prepare", "github_spend.py output", "doctor.py observe"])
        self.assertEqual(self.asked, [["ask", "report", "report", "--file", f"state={self.path('state.tar')}"]])
        seen = self.env_of("schedule.py", "prepare")
        self.assertEqual((seen["IN_SCHEDULE"], seen["IN_ACCOUNT"], seen["GH_TOKEN"], seen["DOCTOR_MODE"], seen["AGENTS_STATUS_PAGE"]), ("shift-doctor", "1", "gh-metadata", "act", "on"))
        fetch = self.env_of("ledgers_fetch.py", "fetch")
        self.assertEqual((fetch["IMPROVING_READ"], fetch["LEDGERS_WAIT_SECONDS"], fetch["LEDGERS_MOST_SECONDS"]), ("1", "240", "480"))
        self.assertEqual(self.env_of("doctor.py", "observe")["LAB_READ"], "true")
        # The filing step, on another machine.
        self.fresh(steps={"report": {"files": {"in": {"state": {"kept": True}}}}})
        self.assertEqual(home_schedule.main(["file"]), 0, sys.stdout.getvalue())
        self.assertEqual(self.programs(), ["schedule_github.py ticket", "schedule_github.py token", "schedule.py tickets", "schedule_github.py token", "schedule.py file", "github_spend.py write", "ledger_lost.py out"])
        plan = self.env_of("schedule.py", "tickets")
        self.assertEqual((plan["IN_SHA256"], plan["MEETING_RECORD_SHA256"], plan["MODEL_RESULT"]), ("f" * 64, "m", "skipped"))
        with open(self.path("doctor-tar", "schedule-in.tar")) as handle:
            self.assertEqual(handle.read(), "the snapshot")
        with open(self.path("sealed-observe", "sealed.json")) as handle:
            self.assertEqual(json.load(handle), {"LAB_NUMBERS": "n"})
        filed = self.env_of("schedule.py", "file")
        self.assertEqual((filed["WRITE_TOKEN"], filed["RERUN_TOKEN"], filed["TODAY"], filed["RUN_URL"]), ("gh-issues", "", "2026-12-26", "https://forge.example/example-org/control/actions/runs/40"))
        self.assertEqual(self.env_of("github_spend.py", "write")["SPEND_PREPARE"], "12")
        self.assertEqual(self.asked[-1], ["end", "over", "--why", "run 812 asked 1 in forge issues 100007"])

    def fresh(self, **took):
        shutil.rmtree(self.temp)
        os.makedirs(self.path("chain"))
        self.took(**took)
        self.ran, self.asked = [], []

    def test_no_program_sees_the_forge_s_token_or_its_address_as_github_s(self):
        self.doctor()
        home_schedule.main(["prepare"])
        self.fresh(steps={"report": {"files": {"in": {"state": {"kept": True}}}}})
        before = len(self.ran)
        home_schedule.main(["file"])
        self.assertGreater(len(self.ran), before)
        for script, _rest, env in self.ran:
            self.assertFalse({name for name in env if name.startswith("ACTIONS_") or name in ("GITHUB_TOKEN", "GITHUB_API_URL", "CONTROL_TOKEN")}, script)
            self.assertNotIn("the-forge-s", env.values())
            self.assertEqual((env["AGENT_RUN_PLACE"], env["AGENT_STEP_GRANT_FILE"], env["GITHUB_ACTOR"]), ("forge", self.path("chain", "take.json"), "github-actions[bot]"))
            self.assertEqual(env.get("GITHUB_ACTIONS"), "true", "without it a run's GitHub calls are counted nowhere (agentlib/ghspend.py)")

    # ---- with a model

    def keeper(self, **outputs):
        """A job whose model runs in the room: prepare's archive holds this engine's own code, as schedule.py packs it."""
        def prepare(_rest, _env):
            area = self.path("area")
            os.makedirs(os.path.join(area, "data"))
            for name, text in (("prompt.md", "Say what moved."), (os.path.join("data", "agents.json"), "{}")):
                with open(os.path.join(area, name), "w") as handle:
                    handle.write(text)
            schedule._copy_control(area)
            home_schedule.handoff.pack(area, self.path("schedule-in.tar"))
            shutil.rmtree(area)
            return {"outputs": {"kind": "keeper", "purpose": "schedule-local", "model": "local", "observe": "true", "in_sha256": "f" * 64, "today": "2026-12-27", "wrapped": "", "targets": "",
                                "quiet_previous": "0" * 16, "session_anchor": "github:example-org/control#100009", "google_accounts": '["team"]', **outputs}}
        self.doctor()
        self.leaves["schedule.py", "prepare"] = prepare
        self.leaves["schedule.py", "tickets"] = {"outputs": {"repos": ""}}

    def test_what_a_model_answers_goes_from_the_room_to_file(self):
        self.keeper()
        self.assertEqual(home_schedule.main(["prepare"]), 0, sys.stdout.getvalue())
        asked = self.asked[-1]
        self.assertEqual((asked[:5], asked[5]), (["ask", "model", "schedule-local", "--account", "1"], "--words"))
        with open(asked[6]) as handle:
            self.assertEqual(json.load(handle), {"session_anchor": "github:example-org/control#100009", "google": ["team"]})
        self.assertEqual(sorted(self.kept), ["observed", "state", "work"])
        with tarfile.open(fileobj=io.BytesIO(self.kept["state"])) as state:
            self.assertEqual(sorted(m.name for m in state if m.isreg()), ["./sealed-observe.json", "./state.json"], "a snapshot nobody reads again isn't sent twice")
        # The room, on what was sent, with a stand-in for the engine's own two programs there.
        left, said = self.room()
        self.assertEqual(said["env"]["SCHEDULE_GATEWAY_KEY"], "sk-lab-key-0123456789")
        self.assertEqual({name: said["env"].get(name) for name in ("IN_SCHEDULE", "IN_ACCOUNT", "SCHEDULE_MODEL", "QUIET_PREVIOUS", "MEETING_RECORD_SHA256", "SCAN_RESULT", "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB", "RUN_URL")},
                         {"IN_SCHEDULE": "shift-doctor", "IN_ACCOUNT": "1", "SCHEDULE_MODEL": "local", "QUIET_PREVIOUS": "0" * 16, "MEETING_RECORD_SHA256": "m", "SCAN_RESULT": "skipped",
                          "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1", "RUN_URL": "https://forge.example/example-org/control/actions/runs/40"})
        self.assertEqual((said["prompt"], said["data"], json.loads(said["observed"])), ("Say what moved.", ["agents.json"], {"LAB_NUMBERS": "n"}))
        self.assertEqual(json.loads(said["feeds"]), {"client_id": "reddit-id-0123", "client_secret": "reddit-secret-0123"})
        # And the filing step.
        steps = self.back(left)
        self.assertEqual(home_schedule.main(["file"]), 0, sys.stdout.getvalue())
        plan = self.env_of("schedule.py", "tickets")
        self.assertEqual(plan["MODEL_RESULT"], "success")
        self.assertEqual(self.read(plan["HANDOFF_TAR"]), "the answer")
        self.assertFalse(os.path.exists(self.path("doctor-tar")))
        self.assertEqual(self.asked[-1][:2], ["end", "over"])
        # The same answer to other work, and a step that ended badly: no answer.
        for change in ({"work_sha256": "0" * 64}, {"code": 70}, {"command": "agent"}, {"schema": 2}):
            self.back(left, **change)
            self.assertEqual(home_schedule.main(["file"]), 0, change)
            self.assertEqual(self.env_of("schedule.py", "tickets")["MODEL_RESULT"], "failure", change)
            self.assertFalse(os.path.exists(self.env_of("schedule.py", "tickets")["HANDOFF_TAR"]))
        # No model ran: three tries of its step died.
        self.fresh(steps={"model": {**steps["model"], "files": {"in": steps["model"]["files"]["in"], "out": {}}}}, failed={"step": "model", "why": "failure"})
        self.assertEqual(home_schedule.main(["file"]), 0)
        self.assertEqual(self.env_of("schedule.py", "tickets")["MODEL_RESULT"], "failure")

    # ---- a security job

    FOUND = json.dumps({"schema": 1, "findings": [{"id": "f1"}]})

    def security(self):
        """`prepare` leaves what schedule.py `prepare_security` does: the repositories in one archive, what the model reads in the other."""
        self.keeper(scan="true", scan_set="nightly", kind="security", purpose="schedule", observe="false")
        first = self.leaves["schedule.py", "prepare"]

        def prepare(rest, env):
            area = self.path("scan-area-made")
            os.makedirs(os.path.join(area, "repos"))
            os.makedirs(os.path.join(area, "control", "scripts"))
            for name, text in (("targets.json", '{"repos": []}'), (os.path.join("repos", "site.bundle"), "history"), (os.path.join("control", "scripts", "security_scan.py"), "x")):
                with open(os.path.join(area, name), "w") as handle:
                    handle.write(text)
            home_schedule.handoff.pack(area, self.path("schedule-scan-in.tar"))
            shutil.rmtree(area)
            return first(rest, env)
        self.leaves["schedule.py", "prepare"] = prepare
        self.assertEqual(home_schedule.main(["prepare"]), 0, sys.stdout.getvalue())

    def scanner(self, code=0, found=FOUND):
        """The scanners' room, with a stand-in for the scan itself: what it leaves."""
        room = self.path("scan-room")
        os.makedirs(os.path.join(room, "in"))
        os.makedirs(os.path.join(room, "work"))
        with open(os.path.join(room, "in", "work"), "wb") as handle:
            handle.write(self.kept["work"])
        subprocess.run(["tar", "--no-same-owner", "-xf", os.path.join(room, "in", "work"), "-C", os.path.join(room, "work")], check=True)
        with open(os.path.join(room, "claim.json"), "w") as handle:
            json.dump({"chain": {"grant": GRANT}}, handle)
        said = {}

        def call(argv, env, _cwd, seconds, alone=False):
            said.update(argv=argv, env=env, seconds=seconds, there=sorted(os.listdir(argv[3])))
            with open(os.path.join(argv[3], "repos", "site.bundle")) as handle:
                self.assertEqual(handle.read(), "history")
            os.makedirs(argv[4])
            with open(os.path.join(argv[4], "findings.json"), "w") as handle:
                handle.write(found)
            return code
        with mock.patch.object(room_work, "call", call):
            room_work.run("scan", {"RUNNER_TEMP": room, "PATH": os.environ["PATH"], "GITHUB_RUN_ID": "9"})
        self.assertEqual((os.path.basename(said["argv"][1]), said["argv"][2], said["argv"][5:], said["seconds"]), ("security_scan.py", "scan", ["--set", "nightly"], 170 * 60))
        self.assertLessEqual({"repos", "targets.json"}, set(said["there"]))
        with open(os.path.join(room, "out.tar"), "rb") as handle:
            return handle.read(), said

    def scan_steps(self, left, **more):
        self.kept["out"] = left
        work = {"kept": True, "sha256": hashlib.sha256(self.kept["work"]).hexdigest()}
        return {"scan": {"files": {"in": {"work": work, "state": {"kept": True}}, "out": {"out": {"kept": bool(left)}}}}, **more}

    def test_a_security_job_goes_through_the_scanners_and_then_to_the_model(self):
        self.security()
        self.assertEqual(self.asked[-1], ["ask", "scan", "scan", "--file", f"work={self.path('scan-work.tar')}", "--file", f"state={self.path('state.tar')}"])
        self.assertNotIn("FORGE_GIT_TOKEN", self.env_of("schedule.py", "prepare"), "it reads what moved from GitHub's copy, as the scan at GitHub does")
        left, said = self.scanner()
        self.assertFalse({name for name in said["env"] if re.search("TOKEN|KEY|GRANT|SECRET|BROKER", name)}, "the scanners get the repositories and nothing else")
        # Between the two rooms, at home.
        self.fresh(steps=self.scan_steps(left))
        self.assertEqual(home_schedule.main(["scanned"]), 0, sys.stdout.getvalue())
        self.assertEqual((self.programs(), self.asked[-1][:5]), ([], ["ask", "model", "schedule", "--account", "1"]))
        self.assertEqual(self.kept["scan"].decode(), self.FOUND)
        self.assertEqual(sorted(self.kept), ["out", "scan", "state", "work"])
        with tarfile.open(fileobj=io.BytesIO(self.kept["work"])) as work:
            step = json.load(work.extractfile("./step.json"))
            self.assertFalse([m.name for m in work if "bundle" in m.name], "the model never gets the repositories")
        self.assertEqual((step["command"], step["env"]["SCAN_RESULT"], step["env"]["SCAN_SHA256"]), ("schedule", "success", hashlib.sha256(self.FOUND.encode()).hexdigest()))
        # The filing.
        self.back(self.room()[0])
        self.assertEqual(home_schedule.main(["file"]), 0, sys.stdout.getvalue())
        plan = self.env_of("schedule.py", "tickets")
        self.assertEqual((plan["SCAN_RESULT"], plan["SCAN_SHA256"], self.read(self.path("scan-fetched"), "findings.json")), ("success", hashlib.sha256(self.FOUND.encode()).hexdigest(), self.FOUND))

    def test_a_scan_that_broke_goes_on_as_one_that_failed(self):
        self.security()
        for left in (self.scanner(code=1)[0], b""):
            with self.subTest(left=len(left)):
                kept = dict(self.kept)
                self.fresh(steps=self.scan_steps(left))
                self.assertEqual(home_schedule.main(["scanned"]), 0, sys.stdout.getvalue())
                self.assertNotIn("scan", self.kept)
                with tarfile.open(fileobj=io.BytesIO(self.kept["work"])) as work:
                    self.assertEqual(json.load(work.extractfile("./step.json"))["env"]["SCAN_RESULT"], "failure")
                self.kept = kept
        # Three tries of the scan died: `file` is next, with what `prepare` handed the scan.
        self.fresh(steps=self.scan_steps(b""), failed={"step": "scan", "why": "failure"})
        self.assertEqual(home_schedule.main(["file"]), 0, sys.stdout.getvalue())
        plan = self.env_of("schedule.py", "tickets")
        self.assertEqual((plan["SCAN_RESULT"], plan["SCAN_SHA256"], plan["MODEL_RESULT"]), ("failure", "", "skipped"))

    def room(self):
        room = self.path("room")
        os.makedirs(os.path.join(room, "in"))
        for name in ("work", "observed", "scan"):
            if name not in self.kept:
                continue
            with open(os.path.join(room, "in", name), "wb") as handle:
                handle.write(self.kept[name])
        os.makedirs(os.path.join(room, "work"))
        subprocess.run(["tar", "--no-same-owner", "-xf", os.path.join(room, "in", "work"), "-C", os.path.join(room, "work")], check=True)
        with open(os.path.join(room, "claim.json"), "w") as handle:
            json.dump({"chain": {"grant": GRANT}, "gateway_key": "sk-lab-key-0123456789", "feeds": {"reddit": {"client_id": "reddit-id-0123", "client_secret": "reddit-secret-0123"}}}, handle)
        said = {}

        def call(argv, env, _cwd, _seconds, alone=False):
            own = env["RUNNER_TEMP"]
            if argv[0] == "bash":
                said["looked"] = argv[1:]
                self.assertNotIn("SCHEDULE_GATEWAY_KEY", env)
                return 0
            self.assertEqual((argv[1:], alone), ([os.path.join(own, "schedule-area", "control", "scripts", "schedule.py"), "run"], True))
            said.update(env=env, prompt=self.read(own, "schedule-area", "prompt.md"), data=os.listdir(os.path.join(own, "schedule-area", "data")),
                        observed=self.read(own, "sealed-observe", "sealed.json") if os.path.exists(os.path.join(own, "sealed-observe")) else "", feeds=self.read(own, "feed-credentials", "reddit.json"))
            with open(os.path.join(own, "schedule-out.tar"), "w") as handle:
                handle.write("the answer")
            return 0
        with mock.patch.object(room_work, "call", call):
            self.assertEqual(room_work.run("schedule", {"RUNNER_TEMP": room, "PATH": os.environ["PATH"], "GITHUB_RUN_ID": "9"}), 0, sys.stdout.getvalue())
        self.assertEqual(said["looked"][1:], ["--bubblewrap"])
        self.assertEqual(json.loads(self.read(room, "claim.json")), {"chain": {"grant": GRANT}})
        with open(os.path.join(room, "out.tar"), "rb") as handle:
            return handle.read(), said

    def back(self, left, **change):
        """The filing step's machine, with what the room left; `change`: in its done.json."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        with tarfile.open(fileobj=io.BytesIO(left)) as archive:
            archive.extractall(folder, filter="data")
        done = json.loads(self.read(folder, "done.json"))
        with open(os.path.join(folder, "done.json"), "w") as handle:
            json.dump({**done, **change}, handle)
        home_schedule.handoff.pack(folder, os.path.join(tempfile.gettempdir(), os.path.basename(folder) + ".tar"))
        path = os.path.join(tempfile.gettempdir(), os.path.basename(folder) + ".tar")
        self.addCleanup(os.remove, path)
        with open(path, "rb") as handle:
            self.kept["out"] = handle.read()
        steps = {"model": {"files": {"in": {"state": {"kept": True}, "work": {"kept": True, "sha256": hashlib.sha256(self.kept["work"]).hexdigest()}}, "out": {"out": {"kept": True}}}}}
        self.fresh(steps=steps)
        return steps

    def read(self, *path):
        with open(os.path.join(*path)) as handle:
            return handle.read()

    def test_a_snapshot_that_filing_reads_again_goes_on(self):
        for name, value in (("citations", "true"), ("window", "true"), ("carry", "true"), ("kind", "retro")):
            self.keeper(**{name: value})
            self.assertEqual(home_schedule.main(["prepare"]), 0, sys.stdout.getvalue())
            with tarfile.open(fileobj=io.BytesIO(self.kept["state"])) as state:
                self.assertIn("./schedule-in.tar", [m.name for m in state], name)
            self.fresh()

    def test_a_run_filed_as_failed_is_filed_once(self):
        self.keeper()
        home_schedule.main(["prepare"])
        steps = self.back(self.room()[0], code=1)
        self.leaves["schedule.py", "file"] = {**self.leaves["schedule.py", "file"], "code": 1, "outputs": {"sealed_sha256": "e" * 64}}
        self.assertEqual(home_schedule.main(["file"]), 0)
        self.assertEqual(self.asked[-1][:2], ["end", "over"])
        # Ended before it filed anything: the next try does.
        self.fresh(steps=steps)
        self.leaves["schedule.py", "file"] = {"code": 1}
        self.assertEqual(home_schedule.main(["file"]), 1)
        self.assertNotIn("end", [a[0] for a in self.asked])

    def test_a_plan_that_cannot_be_made_is_said_by_the_last_try(self):
        self.keeper()
        home_schedule.main(["prepare"])
        left, _said = self.room()
        self.leaves["schedule.py", "tickets"] = {"code": 1}
        for number, code in (("1", 1), ("2", 1), ("3", 0)):
            self.back(left)
            with mock.patch.dict(os.environ, {"RUN_TRY": number}):
                self.assertEqual((home_schedule.main(["file"]), "schedule.py file" in self.programs()), (code, number == "3"))

    # ---- what ends it otherwise

    def test_an_allowance_that_is_spent_ends_the_chain_with_a_receipt_of_nothing(self):
        self.doctor()
        self.leaves["schedule.py", "prepare"] = {"outputs": {"skipped": "allowance"}}
        self.assertEqual(home_schedule.main(["prepare"]), 0)
        self.assertEqual(self.asked, [["end", "over", "--why", "run 812 asked 0"]])

    def test_a_program_that_fails_fails_the_step_and_asks_for_nothing(self):
        for broken in (("schedule.py", "prepare"), ("schedule_github.py", "token")):
            self.doctor()
            self.leaves[broken] = {"code": 1}
            self.ran, self.asked = [], []
            self.assertEqual(home_schedule.main(["prepare"]), 1, broken)
            self.assertEqual(self.asked, [], broken)

    def test_a_job_that_names_no_model_is_refused(self):
        for outputs in ({"kind": "keeper"}, {"kind": "keeper", "purpose": "author"}):
            self.doctor()
            self.leaves["schedule.py", "prepare"] = {"outputs": outputs}
            self.asked = []
            self.assertEqual(home_schedule.main(["prepare"]), 1)
            self.assertEqual(self.asked, [])

    def test_the_lab_s_numbers_failing_is_no_reason_to_say_nothing(self):
        self.doctor()
        self.leaves["doctor.py", "observe"] = {"code": 1}
        self.assertEqual(home_schedule.main(["prepare"]), 0)
        self.assertEqual(self.asked[0][:3], ["ask", "report", "report"])

    def test_without_a_receipt_the_step_fails(self):
        self.doctor()
        home_schedule.main(["prepare"])
        for text in ("", "run 812 asked 1 in the dark\n"):
            self.fresh(steps={"report": {"files": {"in": {"state": {"kept": True}}}}})
            self.leaves["schedule.py", "file"] = {"files": {"schedule-file/receipt.txt": text}}
            self.assertEqual(home_schedule.main(["file"]), 1)
            self.assertNotIn("end", [a[0] for a in self.asked], "a chain that ends without one would say nothing was asked")

    def test_a_lost_ledger_line_fails_the_run_after_the_chain_is_over(self):
        self.doctor()
        home_schedule.main(["prepare"])
        self.fresh(steps={"report": {"files": {"in": {"state": {"kept": True}}}}})
        self.leaves["ledger_lost.py", "out"] = {"outputs": {"lost": "accounts"}}
        self.leaves["ledger_lost.py", "fail"] = {"code": 1}
        self.assertEqual(home_schedule.main(["file"]), 1)
        self.assertEqual(self.asked[-1][:2], ["end", "over"], "what was filed stands, and no second try files it again")
        self.assertEqual(self.programs()[-2:], ["ledger_lost.py out", "ledger_lost.py fail"])
        self.assertEqual(self.env_of("ledger_lost.py", "fail")["LOST"], "accounts")

    def test_what_could_not_be_filed_is_tried_again_after_the_owners_text_is_kept(self):
        self.doctor()
        home_schedule.main(["prepare"])
        self.fresh(steps={"report": {"files": {"in": {"state": {"kept": True}}}}})
        self.leaves["schedule.py", "file"] = {**self.leaves.get(("schedule.py", "file"), {}), "outputs": {"unfiled": "2"}}
        self.assertEqual(home_schedule.main(["file"]), 1)
        self.assertNotIn("end", [a[0] for a in self.asked], "the step is begun again: what is there is found by its key")

    def without_github(self, **outputs):
        self.doctor()
        self.leaves[("schedule_github.py", "token")] = {"outputs": outputs}
        patch = mock.patch.object(home_schedule.time, "sleep", lambda seconds: self.asked.append(["slept", seconds]))
        patch.start()
        self.addCleanup(patch.stop)

    def test_with_github_away_the_step_goes_on_without_a_token(self):
        self.without_github(github="away")
        self.assertEqual(home_schedule.prepare(), 0)
        self.assertEqual(self.env_of("schedule.py", "prepare")["GH_TOKEN"], "")
        self.assertEqual(self.programs().count("schedule_github.py token"), 2, "asked once more, then never again in this step")
        self.assertIn(["slept", home_schedule.AGAIN_SECONDS], self.asked)
        self.assertEqual(home_schedule.github_token({}, "issues=write"), "")
        self.assertEqual(self.programs().count("schedule_github.py token"), 2)

    def test_no_token_for_any_other_reason_still_ends_the_step(self):
        self.without_github()
        with self.assertRaises(home_schedule.Stop):
            home_schedule.prepare()
        self.assertNotIn("schedule.py prepare", self.programs())

    def test_a_second_ask_that_is_answered_is_a_token(self):
        self.without_github()
        answers = iter(({"github": "away"}, {"token": "gh-second"}))
        self.leaves[("schedule_github.py", "token")] = lambda rest, env: {"outputs": next(answers)}
        self.assertEqual(home_schedule.github_token(dict(os.environ), "metadata=read"), "gh-second")
        self.assertFalse(home_schedule.github_away())

    def test_report_dead_the_last_step_files_what_prepare_found(self):
        self.doctor()
        home_schedule.main(["prepare"])
        self.fresh(failed={"step": "report", "why": "failure"}, steps={"report": {"files": {"in": {"state": {"kept": True}}}}})
        self.assertEqual(home_schedule.main(["file"]), 0)
        self.assertEqual(self.asked[0], ["get", "report/state", self.path("state.tar")])

    def test_the_outputs_are_read_as_they_were_written(self):
        path = self.path("o")
        from agentlib import runtime
        with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": path}):
            for name, value in (("one", "a=b"), ("two", "x\ny=z\n\nlast"), ("three", "")):
                runtime.set_output(name, value)
        self.assertEqual(home_schedule.outputs_of(path), {"one": "a=b", "two": "x\ny=z\n\nlast", "three": ""})
        with open(path, "a") as handle:
            handle.write(f"cut<<OUT_{'0' * 32}\nmore\n")
        with self.assertRaises(home_schedule.Stop):
            home_schedule.outputs_of(path)


class SameNames(unittest.TestCase):
    """The programs get what .github/workflows/schedule.yml gives them: a name added there and forgotten here fails this."""

    # A token, another job's result, a file's place: given where it is used, or (LEDGERS_FILE, RUN_URL, the ledger's pass...) by `base`.
    # LEDGERS_* of FILE: that step has no pass to read the ledgers with, so it gets no file. Nothing there reads one yet: a run
    # on the forge is never started by hand (starts.py `record_hand`), and `scope.ghost_trials` is off (schedule.py `file_trials`).
    BY_HAND = {"PREPARE": {"LEDGERS_FILE", "GH_TOKEN", "AGENTS_STATUS_PAGE", "ON_FLEET_APP"}, "OBSERVE": {"AGENT_BROKER_URL"},
               "TICKETS": {"GH_TOKEN", "HANDOFF_TAR", "MODEL_RESULT", "SCAN_RESULT", "SCAN_SHA256"}, "FILE": {"WRITE_TOKEN", "RERUN_TOKEN", "VARIABLE_TOKEN", "CONTROL_TOKEN", "RUN_URL", "AGENT_BROKER_URL", "LEDGER_PASS_FILE",
                                                                                                          "LEDGERS_FILE", "LEDGERS_SHA256"},
               "MODEL": {"CLAUDE_CODE_SUBPROCESS_ENV_SCRUB", "CLAUDE_CODE_OAUTH_TOKEN", "SCHEDULE_GATEWAY_KEY", "SCAN_RESULT", "SCAN_SHA256", "IN_TIMEOUT_MINUTES"}}
    STEPS = {"PREPARE": ("prepare", "schedule.py prepare"), "OBSERVE": ("observe", "doctor.py observe"), "TICKETS": ("file", "schedule.py tickets"), "FILE": ("file", "schedule.py file"),
             "MODEL": ("model", '"$RUNNER_TEMP/schedule-area/control/scripts/schedule.py" run')}

    def test_every_name_of_a_step_is_given_here_from_the_same_place(self):
        with open(os.path.join(ROOT, ".github", "workflows", "schedule.yml")) as handle:
            jobs = yaml.safe_load(handle)["jobs"]
        for table, (job, command) in self.STEPS.items():
            env = next(s["env"] for s in jobs[job]["steps"] if str(s.get("run", "")).strip() == "python3 " + (command if command[0] == '"' else f"scripts/{command}"))
            ours = getattr(home_schedule, table)
            self.assertEqual(set(env) - self.BY_HAND[table], set(ours), table)
            for name, source in ours.items():
                there = re.fullmatch(r"\$\{\{ (?:needs\.(\w+)\.outputs|(vars))\.(\w+) \}\}", env[name])
                self.assertIsNotNone(there, (table, name, env[name]))
                self.assertEqual(source, f"{there[1] or there[2]}.{there[3]}", (table, name))

    def test_the_ledgers_have_the_time_they_have_there(self):
        """Without it the fetch ends after 195 s, and a doctor that lacks a ledger can't go on. Six of fourteen took longer on 2026-12-27."""
        with open(os.path.join(ROOT, ".github", "workflows", "schedule.yml")) as handle:
            jobs = yaml.safe_load(handle)["jobs"]
        there = next(s for s in jobs["ledgers"]["steps"] if s.get("name") == "Fetch the ledgers")["env"]
        self.assertEqual({name: value for name, value in there.items() if name.startswith("LEDGERS_")}, home_schedule.LEDGERS)
        # That fetch, and the step that reads after it, inside the one job that does both here.
        home = home_files.FILES["schedule.yml"].minutes
        self.assertLess(int(home_schedule.LEDGERS["LEDGERS_MOST_SECONDS"]) / 60 + jobs["prepare"]["timeout-minutes"], home)

    def test_the_room_takes_every_name_it_is_sent_and_filing_reads_what_it_reads_there(self):
        with open(os.path.join(ROOT, ".github", "workflows", "schedule.yml")) as handle:
            jobs = yaml.safe_load(handle)["jobs"]
        self.assertLessEqual(set(home_schedule.MODEL), set(room_work.COMMANDS["schedule"].names))
        fetch = next(s for s in jobs["file"]["steps"] if s.get("name") == "Fetch what the prepare job collected")
        there = {}
        for name, value in re.findall(r"needs\.prepare\.outputs\.(\w+) == '(\w+)'", fetch["if"]):
            there[name] = (*there.get(name, ()), value)
        self.assertEqual(there, home_schedule.AGAIN)

    def test_the_tokens_ask_for_what_they_ask_for_there(self):
        with open(os.path.join(ROOT, ".github", "workflows", "schedule.yml")) as handle:
            there = re.findall(r"schedule_github\.py token --scopes (\S+)", handle.read())
        with open(os.path.join(ROOT, "scripts", "home_schedule.py")) as handle:
            text = handle.read()
        self.assertEqual(there[0], home_schedule.READ_SCOPES)
        self.assertEqual(re.findall(r'github_token\(env, "([^"]+)"', text), there[1:])

    def test_the_home_files_name_the_steps_of_the_chain(self):
        sys.path.insert(0, os.path.join(ROOT, "broker"))
        import runchain
        for file, step in (("schedule.yml", "prepare"), ("schedule-file.yml", "file"), ("schedule-report.yml", "report"), ("schedule-scanned.yml", "scanned")):
            row = home_files.FILES[file]
            self.assertEqual((row.chain, row.step, runchain.CHAINS["schedule"].steps[step].workflow), ("schedule", step, file))
            kinds = {kind for one in row.passes for kind in one.kinds}
            self.assertEqual("forge_issue" in kinds, step in ("file", "report"), "only a step that files may write")
            for one in row.passes:
                if one.kinds == ("forge_issue",):
                    self.assertEqual(one.scope, "control")


    def test_the_room_s_minutes_are_the_job_s_own_and_never_more_than_a_room_has(self):
        with tempfile.TemporaryDirectory() as control, mock.patch.object(home_schedule.config, "load", return_value=mock.Mock(limit=lambda _key: 30)):
            os.makedirs(os.path.join(control, "schedules"))
            for name, own in (("long", "minutes: 180\n"), ("hour", "minutes: 60\n"), ("plain", "")):
                with open(os.path.join(control, "schedules", f"{name}.md"), "w") as handle:
                    handle.write(f"---\nname: One\nwhen: daily 09:20\ntools: [github-read]\n{own}---\nLook at what is open and say what waits for whom.\n")
            self.assertEqual([home_schedule.minutes_there(control, name) for name in ("long", "hour", "plain")], [str(room_work.MAX_MINUTES), "60", "30"])


class Clients(unittest.TestCase):
    def control(self):
        writes, reads = mock.Mock(), mock.Mock()
        writes.create_issue.return_value = {"number": 100001}
        return jobclients.ForgeControl(reads, writes, "bromigos-org", "agents", START), reads, writes

    def test_a_second_try_makes_the_same_record_under_the_same_key(self):
        client, _reads, writes = self.control()
        titles = ("Shift doctor: 2026-12-26 14:05", "Shift doctor: 2026-12-26 14:20", "Shift doctor: 2026-12-26 14:05 (part 1 of 2)", "Shift doctor")
        for title in titles:
            client.create_issue("bromigos-org", "agents", title, "text", ["agent-digest"], ["someone"])
        keys = [call.kwargs["key"] for call in writes.create_issue.call_args_list]
        self.assertEqual((keys[0] == keys[1], len(set(keys))), (True, 3))
        self.assertTrue(all(len(call.args) == 5 for call in writes.create_issue.call_args_list), "nobody is assigned: the broker takes no assignee with a key")
        other = jobclients.ForgeControl(mock.Mock(), writes, "bromigos-org", "agents", "st-" + "b" * 32)
        other.create_issue("bromigos-org", "agents", titles[0], "text", [])
        self.assertNotIn(writes.create_issue.call_args.kwargs["key"], keys, "another start's record is another")

    def test_a_second_try_with_another_text_says_the_first_ones_stays(self):
        client, _reads, writes = self.control()
        for there, words in (("The first text.\n", 1), ("Another text.", 0), (None, 0)):
            writes.create_issue.return_value = {"number": 100001, "body": there}
            with mock.patch("sys.stdout", io.StringIO()) as said:
                self.assertEqual(client.create_issue("bromigos-org", "agents", "Shift doctor: 2026-12-26 14:05", "Another text.", [])["body"], there)
            self.assertEqual(said.getvalue().count("#100001 is what an earlier try of this run filed"), words)

    def test_two_tickets_with_one_title_stay_two(self):
        """What a run files for its findings goes through `filer`, never through this client: its key has the repository and the text."""
        asked, one = [], {"title": "A backup is missing", "labels": ["agent-filed"]}

        def answer(request, max_bytes=None, timeout=None):
            asked.append(json.loads(request.data))
            return 200, {"answer": {"number": 100000 + len(asked), "body": asked[-1]["text"]}}
        with tempfile.NamedTemporaryFile("w") as given, mock.patch.dict(os.environ, {**JOB, "GITHUB_REPOSITORY_OWNER": fake_github.ORG, "AGENT_RUN_PLACE": "forge", schedule.FILE_PASS: given.name, "WRITE_TOKEN": ""}), \
                \
                mock.patch.object(homes.projects, "load_homes", return_value=types.SimpleNamespace(projects=[types.SimpleNamespace(name=n, home="forge") for n in ("agents", "site")])), \
                mock.patch.object(homes.projects, "home", return_value="forge"):
            given.write("a" * 43)
            given.flush()
            files = schedule.filer(fake_github.cfg())
            files._write.answer = answer
            for repo, text in (("agents", "Of the store."), ("agents", "Of the gateway."), ("site", "Of the store."), ("agents", "Of the store.")):
                files.create_issue(fake_github.ORG, repo, one["title"], text, one["labels"])
        keys = [ask["key"] for ask in asked]
        self.assertEqual((len(set(keys[:3])), keys[3] == keys[0]), (3, True), "the very same ask again is the first one's")
        self.assertFalse([ask for ask in asked if ask.get("one")])

    def test_it_reads_and_writes_the_control_repository_alone(self):
        client, reads, writes = self.control()
        for act in (lambda: client.create_issue("bromigos-org", "site", "t", "b", []), lambda: client.comment("bromigos-org", "site", 1, "b"), lambda: client.update_issue("other", "agents", 1, "b", was=""),
                    lambda: client.close_issue("bromigos-org", "site", 1), lambda: client.issue("bromigos-org", "site", 1)):
            with self.assertRaises(GitHubError):
                act()
        self.assertEqual((reads.mock_calls, writes.mock_calls), ([], []))
        client.issue("bromigos-org", "agents", 7)
        reads.issue.assert_called_once_with("bromigos-org", "agents", 7)

    def test_what_a_caller_keeps_on_its_client_is_not_there_until_it_was_kept(self):
        """runtime.py `state_issues` asks the client for what this run made before (`_state_issues`)."""
        class Reads:
            def issues(self, *_args, **_kwargs):
                return []

            def __getattr__(self, name):                              # as homes.py ByHome and GitHub's client: no such name
                raise AttributeError(name)
        writes = mock.Mock()
        writes.create_issue.return_value = {"number": 100007, "title": "Shift doctor", "state": "open"}
        client = jobclients.ForgeControl(Reads(), writes, "bromigos-org", "agents", START)
        cfg = mock.Mock(org="bromigos-org", control_repo="agents")
        cfg.label.return_value = "agent-state"
        for _ in range(2):
            self.assertEqual(jobclients.runtime.titled_issue(client, cfg, "Shift doctor", "text")["number"], 100007)
        writes.create_issue.assert_called_once()                      # the second time it is remembered
        with self.assertRaises(AttributeError):
            jobclients._NoGitHub()._kept

    def test_a_state_issue_is_only_made_when_none_lost_its_label(self):
        """The client of a filing step, with the reader it really has: runtime.py asks it which side the repository lives on."""
        cfg = mock.Mock(org="bromigos-org", control_repo="agents")
        cfg.label.return_value = "agent-state"
        entry = "  {}:\n    status: paused\n    about: \"An app for testing.\"\n    visibility: private\n    home: {}\n"
        for lost, made in ((None, 1), (100001, 0)):
            forge, writes = mock.Mock(), mock.Mock()
            forge.lost_record.return_value, forge.issues.return_value, forge.state_list.return_value = lost, [], []
            writes.create_issue.return_value = {"number": 100007, "title": "Shift doctor", "state": "open"}
            client = jobclients.ForgeControl(homes.ByHome(jobclients._NoGitHub(), forge, projects.parse("projects:\n" + entry.format("agents", "forge")), "bromigos-org"), writes, "bromigos-org", "agents", START)
            with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge"}), (contextlib.nullcontext() if made else self.assertRaisesRegex(GitHubError, "#100001")):
                jobclients.runtime.titled_issue(client, cfg, "Shift doctor", "text")
            self.assertEqual(writes.create_issue.call_count, made)
            self.assertEqual((client.lives_on_forge("Agents"), client.lives_on_forge("site")), (True, False))

    def test_on_github_it_is_the_job_s_own_token_as_ever(self):
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": ""}), mock.patch.object(jobclients.runtime, "github_from_env", side_effect=lambda name: name):
            self.assertEqual(jobclients.control(None), "CONTROL_TOKEN")

    def test_on_the_forge_github_is_asked_for_nothing(self):
        with self.assertRaises(GitHubError):
            jobclients._NoGitHub().issue("o", "r", 1)

    def test_the_grant_stands_for_the_identity_only_where_its_file_is_named(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as said:
            path = os.path.join(folder, "take.json")
            with open(path, "w") as handle:
                json.dump({"grant": GRANT}, handle)
            with mock.patch.dict(os.environ, {"AGENT_STEP_GRANT_FILE": path}, clear=True):
                self.assertEqual(brokerclient.identity_token("http://b"), GRANT)
            with mock.patch.dict(os.environ, {}, clear=True), self.assertRaises(brokerclient.NoToken):
                brokerclient.identity_token("http://b")
            for text in ("{}", "[]", '{"grant": "short"}', "not json"):
                with open(path, "w") as handle:
                    handle.write(text)
                with mock.patch.dict(os.environ, {"AGENT_STEP_GRANT_FILE": path, "ACTIONS_ID_TOKEN_REQUEST_URL": "https://x", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "y"}, clear=True), \
                        self.assertRaises(brokerclient.NoToken, msg=text):
                    brokerclient.identity_token("http://b")
        self.assertIn(f"::add-mask::{GRANT}", said.getvalue())


class TheDoctorsIssue(unittest.TestCase):
    """Two doctors never write over each other's state on the forge."""
    OWN = f"<!-- {START} -->"

    def keep(self, there: str, read: str, body="new\n"):
        control = mock.Mock()
        cfg = types.SimpleNamespace(org="bromigos-org", control_repo="agents")
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge", "RUN_START": START}), \
                mock.patch.object(schedule.runtime, "titled_issue", return_value={"number": 100001, "body": there}), contextlib.redirect_stdout(io.StringIO()) as said:
            schedule.keep_findings(control, cfg, types.SimpleNamespace(name="Shift doctor"), body, jobclients.digest(read) if read is not None else None)
        return control.update_issue, said.getvalue()

    def test_over_what_it_read_and_nothing_else(self):
        wrote, _said = self.keep("old\n", "old\n")
        wrote.assert_called_once_with("bromigos-org", "agents", 100001, f"new\n{self.OWN}\n", was=jobclients.digest("old\n"))
        for read in ("older\n", None):
            wrote, said = self.keep("another doctor's\n", read)
            wrote.assert_not_called()
            self.assertIn("written by another run since", said)

    def test_a_second_try_writes_over_the_first_one_s(self):
        first = f"new, a minute ago\n{self.OWN}\n"
        wrote, _said = self.keep(first, "old\n")
        self.assertEqual(wrote.call_args.kwargs["was"], jobclients.digest(first))
        wrote, _said = self.keep(f"new\n{self.OWN}\n", "old\n")
        wrote.assert_not_called()
        # Another start's mark is no leave.
        wrote, _said = self.keep(f"theirs\n<!-- st-{'b' * 32} -->\n", "old\n")
        wrote.assert_not_called()


if __name__ == "__main__":
    unittest.main()
