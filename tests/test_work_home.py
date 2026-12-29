"""A work run's steps at home (scripts/work_home.py). The commands are stand-ins that say what they were given; the archives
between the steps are real ones, and what a room run left is made as scripts/room_work.py makes it."""

import contextlib
import importlib.util
import inspect
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "broker"))
import home_files  # noqa: E402
import room_files  # noqa: E402
import runchain  # noqa: E402
import work  # noqa: E402
import work_home  # noqa: E402
from agentlib import brokerclient, controlpaths, forgestarts, forgeverdict, handoff, ledgerwrite, starts  # noqa: E402

HEAD, BASE, GRANT, CLONE = "a" * 40, "b" * 40, "G" * 43, "clone-token-value"
WORDS = {"repo": "sandbox-work", "issue": "7", "mode": "new", "attempt": "1", "runner": "ubuntu-latest", "account": "2", "tries": "1", "timeout_minutes": "90",
         "review_runner": "ubuntu-latest", "epoch": "1", "task_hash": "c" * 64, "subject": "", "nonce": "d" * 32, "family": "", "pr": "", "reason": ""}
# Names work.yml gives a command and the home step doesn't, each with why.
NOT_AT_HOME = {
    "LEDGERS_FIRST_SHA256": "one step has both fetches there, and the second's file is whole (`LEDGERS_BASE`)",
    **dict.fromkeys(("GH_TOKEN", "CONTROL_TOKEN", "CONTROL_READ_TOKEN", "CONTROL_READS_FIRST"), "no GitHub token here: this run's passes and the step's grant"),
    "READS_TOKEN": "a pass reads the ticket's own repository alone; the brief says which sources of other repositories were not copied",
    **dict.fromkeys(("AGENT_SHELL", "AGENT_SHELL_ANY", "AGENT_SHELL_SIZES"), "which runner GitHub gives the writer; the room has its own"),
    "GIT_MIRROR": "the lab's copy of what is at GitHub; here the forge is asked itself",
}


class Case(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.temp, self.told, self.asked, self.files = os.path.join(self.root.name, "t"), [], [], {}
        self.answers, self.refuses = {}, ()
        os.makedirs(os.path.join(self.temp, "clone"))
        with open(os.path.join(self.temp, "clone", "token"), "w", encoding="ascii") as handle:
            handle.write(CLONE)

    def tar(self, name: str, files: dict) -> str:
        folder, path = os.path.join(self.root.name, name), os.path.join(self.root.name, name + ".tar")
        for file, data in files.items():
            os.makedirs(os.path.dirname(os.path.join(folder, file)), exist_ok=True)
            with open(os.path.join(folder, file), "wb") as handle:
                handle.write(data)
        handoff.pack(folder, path)
        return path

    def left(self, step: str, command: str, code: int, answer: dict, sent: str = "e" * 64, **more) -> None:
        """What a room run of this step left, about the file `work` it was sent."""
        done = {"schema": 1, "command": command, "work_sha256": more.pop("about", sent), "code": code}
        self.files[f"{step}/out"] = self.tar(f"{step}-out", {"done.json": json.dumps(done).encode(), **{f"answer/{k}": v for k, v in answer.items()}})
        self.steps.setdefault(step, {"files": {"in": {}, "out": {}}, "run": 41})
        self.steps[step]["files"]["in"]["work"] = {"sha256": sent, "bytes": 1, "kept": True}
        self.steps[step]["files"]["out"]["out"] = {"sha256": "f" * 64, "bytes": 1, "kept": True}

    def beside(self, step: str, name: str, path: str) -> None:
        self.files[f"{step}/{name}"] = path
        self.steps.setdefault(step, {"files": {"in": {}, "out": {}}, "run": 41})["files"]["out" if name == "session" else "in"][name] = {"sha256": "0" * 64, "bytes": 1, "kept": True}

    def notes(self, step: str, notes: dict) -> None:
        path = os.path.join(self.root.name, f"{step}-notes.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(notes, handle)
        self.beside(step, "notes", path)

    steps: dict

    def in_the_lab(self) -> None:
        """This chain's writer was the one in the pod that may read the lab."""
        self.steps["agent-lab"] = self.steps.pop("agent")
        for name in [name for name in self.files if name.startswith("agent/")]:
            self.files[name.replace("agent/", "agent-lab/")] = self.files.pop(name)

    def home(self, step: str, words=None, **take):
        os.makedirs(os.path.join(self.temp, "chain"), exist_ok=True)
        with open(os.path.join(self.temp, "chain", "take.json"), "w", encoding="utf-8") as handle:
            json.dump({"kind": "work", "words": {**WORDS, **(words or {})}, "failed": None, "waited_seconds": 0, "steps": self.steps, "grant": GRANT, **take}, handle)
        env = {"PATH": os.environ["PATH"], "RUNNER_TEMP": self.temp, "GITHUB_REPOSITORY": "bromigos-org/sandbox-control", "GITHUB_SERVER_URL": "http://forge", "GITHUB_RUN_NUMBER": "9",
               "GITHUB_RUN_ID": "77", "GITHUB_TOKEN": "job-token", "ACTIONS_RUNTIME_TOKEN": "job-token", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "job-token", "FORGEJO_TOKEN": "job-token",
               "GITHUB_ACTOR": "forge-engine", "GITHUB_EVENT_PATH": self.event(), "AGENTS_ENABLED": "true", "AGENT_ACCOUNT_COUNT": "4", "AGENT_BROKER_URL": home_files.BROKER, "RUN_START": "st-" + "1" * 32, "RUN_STEP": step, "RUN_TRY": self.turn}
        return work_home.Home(step, env, self.call, self.chain)

    turn = "1"
    says: dict = {"repository": {"html_url": "https://git.example/bromigos-org/sandbox-control", "default_branch": "main"}}

    def event(self) -> str:
        path = os.path.join(self.root.name, "event.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(self.says, handle)
        return path

    def call(self, argv, env=None, stdin=None):
        name = " ".join([os.path.basename(argv[1]), *argv[2:3]])
        self.told.append((name, env))
        self.assertIs(stdin, subprocess.DEVNULL)
        code, said, does = (*self.answers.get(name, (0, {})), None)[:3]
        if does is not None:
            does(env)
        with open(env["GITHUB_OUTPUT"], "x", encoding="utf-8") as handle:
            handle.writelines(f"{k}={v}\n" for k, v in said.items())
        return types.SimpleNamespace(returncode=code)

    def chain(self, argv, env=None):
        if argv[0] == "get":
            if argv[1] not in self.files:
                return 1
            with open(self.files[argv[1]], "rb") as source, open(argv[2], "wb") as target:
                target.write(source.read())
            return 0
        files = {}
        for at, word in enumerate(argv):
            if word == "--file":
                name, _, path = argv[at + 1].partition("=")
                with open(path, "rb") as handle:
                    files[name] = handle.read()
            if word in ("--words", "--next"):
                with open(argv[at + 1], encoding="utf-8") as handle:
                    files[word] = json.load(handle)
        self.asked.append((argv, files))
        return 1 if any(word in argv for word in self.refuses) else self.wait if argv[0] == "wait" else self.ask if argv[0] == "ask" else 0

    wait = ask = 0

    def do(self, step: str, *args, **more):
        """The step to its end; what the chain was asked last."""
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                work_home.STEPS[step](self.home(step, *args, **more))
            except SystemExit as over:
                self.assertEqual(over.code, 0)
        fetched = None              # each command of work.py takes a ledgers file of one job's name, the last one fetched
        for name, env in self.told:
            if name == "ledgers_fetch.py fetch":
                fetched = env["GITHUB_JOB"]
            elif name.startswith("work.py ") and env.get("LEDGERS_FILE"):
                self.assertEqual(fetched, work.LEDGERS_JOBS.get(name.split(" ")[1], "ledgers"), name)
        return self.asked[-1]

    def inside(self, data: bytes) -> dict:
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            return {m.name.removeprefix("./"): tar.extractfile(m).read() for m in tar if m.isreg()}

    def given(self, name: str) -> dict:
        return next(env for told, env in self.told if told == name)


class Prepare(Case):
    steps: dict

    def setUp(self):
        super().setUp()
        self.steps = {}

        def packs(_env):
            os.replace(self.tar("agent-in", {"control/scripts/work.py": b"engine", "prompt.md": b"do it", "repo/a.txt": b"code"}), os.path.join(self.temp, "agent-in.tar"))
        self.answers = {"work.py prepare": (0, {"status": "ready", "base_sha": BASE, "review_only": "false"}, packs), "ledgers_fetch.py fetch": (0, {"out_sha256": "9" * 64})}

    def test_the_writer_is_asked_for_on_the_starts_account_with_the_clone_and_the_prompt(self):
        argv, files = self.do("prepare")
        self.assertEqual(argv[:5], ["ask", "agent", "author", "--account", "2"])
        self.assertEqual(files["--words"], {"repository": "bromigos-org/sandbox-work", "issue": 7}, "nothing a limited repository may not ask for, not even empty")
        found = self.inside(files["work"])
        self.assertEqual({name: found[name] for name in ("control/scripts/work.py", "area/prompt.md", "area/repo/a.txt")},
                         {"control/scripts/work.py": b"engine", "area/prompt.md": b"do it", "area/repo/a.txt": b"code"})
        step = json.loads(found["step.json"])
        self.assertEqual((step["schema"], step["command"], step["env"]["BASE_SHA"], step["env"]["IN_REPO"]), (1, "agent", BASE, "sandbox-work"))
        self.assertEqual(json.loads(files["notes"])["prepare"]["base_sha"], BASE)
        self.assertNotIn("before", files)

    def test_the_same_ask_is_the_same_bytes_on_a_new_try(self):
        first = self.do("prepare")[1]["work"]
        with tempfile.TemporaryDirectory() as again:
            self.temp = again
            os.makedirs(os.path.join(again, "clone"))
            with open(os.path.join(again, "clone", "token"), "w", encoding="ascii") as handle:
                handle.write(CLONE)
            self.assertEqual(self.do("prepare")[1]["work"], first)

    def test_a_writer_of_another_family_is_asked_for_by_its_purpose(self):
        self.assertEqual(self.do("prepare", {"family": "gpt"})[0][2], "author-gpt")

    def test_a_start_that_is_not_ready_goes_to_finish_with_what_is_known(self):
        self.answers["work.py prepare"] = (0, {"status": "edited"})
        argv, files = self.do("prepare")
        self.assertEqual(argv[:2], ["end", "stop"])
        self.assertEqual(files["--words"]["notes"]["prepare"]["status"], "edited")

    def test_a_broker_that_takes_no_words_yet_is_told_without(self):
        self.answers["work.py prepare"], self.refuses = (0, {"status": "edited"}), ("--words",)
        argv, _files = self.do("prepare")
        self.assertEqual((argv[:2], "--words" in argv, len(self.asked)), (["end", "stop"], False, 2))

    def test_a_ticket_for_the_lab_asks_for_the_pod_that_reads_it_and_no_other_does(self):
        code, said, does = (*self.answers["work.py prepare"], None)[:3]
        self.answers["work.py prepare"] = (code, {**said, "lab_read": "shell-lab-bromigos"}, does)
        argv, files = self.do("prepare", {"lab": "yes"})
        self.assertEqual(argv[:2], ["ask", "agent-lab"])
        step = json.loads(self.inside(files["work"])["step.json"])
        self.assertEqual((step["command"], step["env"]["LAB_READ_ROLE"]), ("agent-lab", "shell-lab-bromigos"))

    def test_the_machine_the_broker_names_reaches_the_commands_and_no_input_does(self):
        self.do("prepare")
        self.assertEqual(self.given("work.py prepare")["IN_MACHINE"], "")
        home = self.home("prepare")
        home.took["machine"] = "arm64"
        self.assertEqual(home.environment({})["IN_MACHINE"], "arm64")

    def test_a_label_that_changed_while_it_started_starts_no_writer(self):
        code, said, does = (*self.answers["work.py prepare"], None)[:3]
        for words, role in (({"lab": "yes"}, ""), ({}, "shell-lab-bromigos")):
            with self.subTest(words):
                self.answers["work.py prepare"], self.temp = (code, {**said, "lab_read": role}, does), tempfile.mkdtemp(dir=self.root.name)
                os.makedirs(os.path.join(self.temp, "clone"))
                with open(os.path.join(self.temp, "clone", "token"), "w", encoding="ascii") as handle:
                    handle.write(CLONE)
                argv, _files = self.do("prepare", words)
                self.assertEqual(argv[:2], ["end", "stop"])

    def test_a_label_the_broker_no_longer_finds_ends_the_chain_and_never_asks_for_the_plain_writer(self):
        code, said, does = (*self.answers["work.py prepare"], None)[:3]
        self.answers["work.py prepare"], self.ask = (code, {**said, "lab_read": "shell-lab-bromigos"}, does), work_home.run_chain.NOT_LAB
        argv, files = self.do("prepare", {"lab": "yes"})
        self.assertEqual([asked[0][:2] for asked in self.asked if asked[0][0] == "ask"], [["ask", "agent-lab"]])
        self.assertEqual((argv[:2], files["--words"]["notes"]["prepare"]["status"]), (["end", "stop"], "lab_changed"))
        self.assertIn("label for the lab changed", argv[3])

    def test_a_command_that_fails_is_tried_again_and_after_the_third_time_the_ticket_hears_of_it(self):
        self.answers["work.py prepare"] = (1, {})
        with self.assertRaises(work_home.Stop):
            self.do("prepare")
        self.assertEqual(self.asked, [])
        self.turn = "3"
        self.temp = os.path.join(self.root.name, "third")
        os.makedirs(os.path.join(self.temp, "clone"))
        with open(os.path.join(self.temp, "clone", "token"), "w", encoding="ascii") as handle:
            handle.write(CLONE)
        argv, files = self.do("prepare")
        self.assertEqual((argv[:2], files["--words"]["notes"]["prepare"]["result"]), (["end", "stop"], "failure"))

    def test_the_run_s_page_is_the_one_a_person_can_open(self):
        for says, at in ((self.says, "https://git.example/bromigos-org/sandbox-control"), ({}, "http://forge/bromigos-org/sandbox-control"), ({"repository": None}, "http://forge/bromigos-org/sandbox-control"),
                         ({"repository": {"html_url": "https://git.example/another/one"}}, "http://forge/bromigos-org/sandbox-control"),
                         ({"repository": {"html_url": "http://forge.lab/bromigos-org/sandbox-control"}}, "http://forge/bromigos-org/sandbox-control")):
            self.says = says
            self.assertEqual(self.home("prepare").page(), f"{at}/actions/runs/9", says)

    def test_no_command_is_told_what_the_forge_gave_this_job_and_only_two_get_the_clone_token(self):
        self.do("prepare")
        for name, env in self.told:
            self.assertNotIn("job-token", env.values(), name)
            self.assertEqual(env.get("FORGE_GIT_TOKEN"), CLONE if name == "work.py prepare" else None, name)
            self.assertEqual((env["GITHUB_ACTOR"], env["AGENT_RUN_PLACE"]), ("github-actions[bot]", "forge"))
            self.assertEqual(env["GITHUB_EVENT_PATH"], os.path.join(self.root.name, "event.json"), "which branch is the default one: the company's decision records are read by it")


class Verify(Case):
    def setUp(self):
        super().setUp()
        self.steps = {}
        self.notes("agent", {"prepare": {"status": "ready", "base_sha": BASE, "lead_scope": "L"}})
        self.left("agent", "agent", 0, {"agent-out.tar": b"commits"})
        self.beside("agent", "work", self.tar("agent-work", {"control/scripts/work.py": b"engine", "area/repo/a.txt": b"code", "step.json": b"{}"}))
        self.steps["agent"]["files"]["in"]["work"]["sha256"] = "e" * 64
        self.answers = {"work.py verify": (0, {"state": "review", "head_sha": HEAD, "base_tip": BASE, "tests": "yes", "second": "true", "qa": "q"},
                                           lambda _env: os.replace(self.tar("review-in", {"prompt.md": b"judge", "control/scripts/work.py": b"engine", "paths.json": b"[]"}), os.path.join(self.temp, "review-in.tar")))}

    def test_checked_commits_go_to_the_tests_on_the_clone_the_writer_had(self):
        argv, files = self.do("verify")
        self.assertEqual((argv[1], files["commits"]), ("tests", b"commits"))
        found = self.inside(files["work"])
        self.assertEqual((found["area/repo/a.txt"], json.loads(found["step.json"])["env"]["VERIFIED_HEAD"]), (b"code", HEAD))
        self.assertIn("review", files)
        told = self.given("work.py verify")
        self.assertEqual((told["BASE_SHA"], told["LEAD_SCOPE"]), (BASE, "L"))

    def test_a_writer_in_the_lab_is_read_as_any_other(self):
        self.in_the_lab()
        self.test_checked_commits_go_to_the_tests_on_the_clone_the_writer_had()

    def test_the_clone_that_comes_back_other_than_it_was_sent_is_never_unpacked(self):
        """`prepare` announced its hash with the ask, the store takes and gives no other bytes (sessions/tests/test_run_chain.py), and `run_chain.py get`
        hashes what came (tests/test_run_chain_cli.py): a file that isn't whole is an exit code here."""
        del self.files["agent/work"]
        with mock.patch.object(work_home.handoff, "unpack", side_effect=work_home.handoff.unpack) as unpack, self.assertRaises(work_home.Stop):
            self.do("verify")
        self.assertEqual(([call.args[0] for call in unpack.call_args_list if "agent" in call.args[0]], self.asked), ([], []))

    def test_without_tests_the_gate_is_asked(self):
        self.answers["work.py verify"][1]["tests"] = ""
        argv, files = self.do("verify")
        self.assertEqual(argv[1:3], ["gate", "review-gate"])
        found = self.inside(files["work"])
        self.assertEqual((json.loads(found["step.json"])["env"]["SECOND"], found["area/prompt.md"], "control/scripts/work.py" in found), ("true", b"judge", True))

    def stopped_by(self, copied: str) -> None:
        self.answers["work.py verify"][1].update(copied=copied, copies="[]")
        argv, files = self.do("verify")
        self.assertEqual((argv[:2], files["--words"]["notes"]["verify"]["copied"], len(self.asked)), (["end", "stop"], copied, 1))

    def test_what_is_the_same_as_private_code_goes_to_no_test_and_no_reviewer(self):
        self.stopped_by("found")

    def test_what_could_not_be_compared_goes_to_no_test_and_no_reviewer(self):
        self.stopped_by("down")

    def test_an_answer_about_something_else_than_was_sent_is_none(self):
        self.steps["agent"]["files"]["in"]["work"]["sha256"] = "1" * 64
        argv, files = self.do("verify")
        self.assertEqual((argv[:2], self.told, files["--words"]["notes"]["agent"]["result"]), (["end", "stop"], [], "failure"))

    def test_a_writer_that_failed_stops_the_chain_and_a_run_that_was_lost_too(self):
        self.left("agent", "agent", 1, {"agent-out.tar": b"commits"})
        self.assertEqual(self.do("verify")[0][:2], ["end", "stop"])
        del self.steps["agent"]["files"]["out"]["out"]
        self.temp = tempfile.mkdtemp(dir=self.root.name)
        self.assertEqual(self.do("verify")[0][:2], ["end", "stop"])

    def test_what_is_too_large_to_take_is_an_error_in_the_log_whoever_reads_it(self):
        out, tar = os.path.join(self.root.name, "large"), os.path.join(self.root.name, "large.tar")
        os.makedirs(out)
        for name, size in (("run.json", 21), ("answer.md", 5)):
            with open(os.path.join(out, name), "w") as handle:
                handle.write("x" * size)
        handoff.pack(out, tar)
        allowed, refused = {"run.json": 20, "answer.md": 20}, []
        for taken in (lambda: handoff.take(tar, os.path.join(self.root.name, "a"), allowed, 10 ** 6, refused),
                      lambda: work_home.take(tar, allowed, os.path.join(self.root.name, "b"))):
            log = io.StringIO()
            with contextlib.redirect_stdout(log):
                self.assertEqual(list(taken()), ["answer.md"])
            self.assertEqual(log.getvalue(), "::error::too large to take, so it was not read: run.json (21 bytes, at most 20)\n")
        self.assertEqual(refused, ["run.json (21 bytes, at most 20)"])
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            self.assertEqual(handoff.take(tar, os.path.join(self.root.name, "c"), allowed, 100), {})
        self.assertIn("too large to take, so it was not read: large.tar", log.getvalue(), "a whole archive too")

    def test_of_what_a_model_wrote_only_the_named_files_are_taken(self):
        folder = os.path.join(self.root.name, "odd.tar")
        with tarfile.open(folder, "w") as tar:
            for name, kind in (("answer/../../x", tarfile.REGTYPE), ("answer/agent-out.tar", tarfile.SYMTYPE), ("answer/other", tarfile.REGTYPE), ("./answer/agent-out.tar", tarfile.REGTYPE)):
                member = tarfile.TarInfo(name)
                member.type, member.linkname, member.size = kind, "/etc/passwd", 0 if kind == tarfile.SYMTYPE else 2
                tar.addfile(member, None if kind == tarfile.SYMTYPE else io.BytesIO(b"ok"))
        found = work_home.take(folder, work_home.AGENT, os.path.join(self.root.name, "taken"))
        self.assertEqual((list(found), os.listdir(os.path.join(self.root.name, "taken"))), (["answer/agent-out.tar"], ["agent-out.tar"]))
        with open(found["answer/agent-out.tar"], "rb") as handle:
            self.assertEqual(handle.read(), b"ok")


class Judge(Case):
    def setUp(self):
        super().setUp()
        self.steps = {}
        self.notes("tests", {"prepare": {"status": "ready"}, "verify": {"head_sha": HEAD, "second": "", "lab_checks": "yes"}})
        self.left("tests", "tests", 0, {"tests-out.tar": b"green"})
        self.beside("tests", "review", self.tar("review", {"prompt.md": b"judge", "control/scripts/work.py": b"engine"}))
        self.answers = {"lab_check.py look": (0, {"state": "green", "failed": "[]"})}

    def test_green_goes_to_the_gate_with_the_tests_result(self):
        argv, files = self.do("judge")
        self.assertEqual((argv[1], self.inside(files["work"])["area/tests-out.tar"]), ("gate", b"green"))
        self.assertEqual(json.loads(files["notes"])["lab"]["state"], "green")

    def test_red_tests_and_red_checks_end_it_before_a_reviewer_is_paid(self):
        self.answers["lab_check.py look"] = (0, {"state": "red", "failed": "[\"unit\"]"})
        self.assertEqual(self.do("judge")[0][:2], ["end", "stop"])
        self.left("tests", "tests", 1, {"tests-out.tar": b"red"})
        self.temp = tempfile.mkdtemp(dir=self.root.name)
        argv, files = self.do("judge")
        self.assertEqual((argv[:2], files["--words"]["notes"]["tests"]["result"]), (["end", "stop"], "failure"))

    def test_checks_that_run_hold_no_runner_and_are_not_waited_for_without_an_end(self):
        self.answers["lab_check.py look"] = (0, {"state": "late", "failed": "[]"})
        argv, _files = self.do("judge")
        self.assertEqual(argv, ["wait", "600", "--for", f"bromigos-org/sandbox-work@{HEAD}"])
        self.temp = tempfile.mkdtemp(dir=self.root.name)
        argv, files = self.do("judge", waited_seconds=work_home.LAB_MOST)
        self.assertEqual((argv[1], json.loads(files["notes"])["lab"]["state"]), ("gate", "late"))


class Decide(Case):
    def setUp(self):
        super().setUp()
        self.steps = {}
        self.notes("gate", {"verify": {"second": "true"}})
        self.left("gate", "work-gate", 0, {"gate.json": b"{}"})
        self.beside("gate", "work", self.tar("gate-work", {"control/scripts/work.py": b"engine", "area/prompt.md": b"judge", "area/tests-out.tar": b"green", "step.json": b"{}"}))
        self.steps["gate"]["files"]["in"]["work"]["sha256"] = "e" * 64

    def test_the_second_reviewer_gets_the_prompt_and_nothing_else_of_it(self):
        self.answers = {"work.py asks-second": (0, {"second": "yes"})}
        argv, files = self.do("decide")
        self.assertEqual(argv[1:5], ["second-review", "second-review", "--account", "2"])
        found = self.inside(files["work"])
        self.assertEqual(sorted(found), ["area/prompt.md", "control/scripts/work.py", "step.json"])
        self.assertEqual(json.loads(found["step.json"])["command"], "second")
        told = self.given("work.py asks-second")
        self.assertEqual((told["GATE_RESULT"], handoff.sha256(told["GATE_TAR"])), ("success", told["GATE_SHA256"]))

    def test_one_review_that_is_enough_goes_on_to_finish(self):
        self.answers = {"work.py asks-second": (0, {"second": "no"})}
        self.assertEqual(self.do("decide")[0][:2], ["end", "stop"])


class SecondRule(unittest.TestCase):
    """`asks-second` says yes exactly where `review` says `second`: the one asks for the run, the other waits for it."""

    def said(self, command, second: str, result: dict, family: str, account: int, gateway: bool, after: bool, status: str = "ok", model: str = "gate-model") -> dict:
        out: dict = {}
        cfg = types.SimpleNamespace(gateway_second=lambda _f: gateway, second_after_publish=lambda _f: after, review_model_families={}, work_gpt_merge="off")
        inputs = {"repo": "sandbox-work", "issue": 7, "round": 1, "family": family, "account": account, "subject": ""}
        env = {"SECOND": second, "VERIFIED_HEAD": HEAD, "VERIFIED_BASE": BASE, "SCOPE_DIGEST": "s"}
        with contextlib.ExitStack() as stack, contextlib.redirect_stdout(io.StringIO()):
            for thing, value in ((work, {"setup": lambda: (cfg, inputs), "gate_answer": lambda: {"result": result, "status": status, "model": model}, "tests_result": lambda: None,
                                         "writer_only_said": lambda: "", "lab_checks": lambda _r: ()}),
                                 (work.runtime, {"require_actor": lambda _c: None, "set_output": out.__setitem__, "summary": lambda _t: None}),
                                 (work.controlreads, {"from_env": lambda: None}),
                                 (work.controlpaths, {"gate_family_refusal": lambda *_a: "the same family" if model == "same" else ""}),
                                 (work.effectivescope, {"resolve": lambda *_a: types.SimpleNamespace(digest="s"), "check": lambda *_a: None}),
                                 (work.reviewing, {"record": lambda *_a, **_k: None, "record_addressed": lambda *_a, **_k: None})):
                for name, by in value.items():
                    stack.enter_context(mock.patch.object(thing, name, by))
            stack.enter_context(mock.patch.dict(os.environ, env))
            command()
        return out

    def test_the_two_agree(self):
        yes = 0
        ok = {"verdict": "approve", "risk": "low", "reasons": []}
        for second in ("", "true", controlpaths.SECOND_GATED):
            for result in (ok, {**ok, "risk": "high"}, {**ok, "verdict": "request_changes"}, {**ok, "verdict": "unavailable"}):
                for family in ("claude", "gpt", "lab"):
                    for account in (0, 2):
                        for gateway, after in ((False, False), (False, True), (True, False)):
                            for model in ("gate-model", "same"):
                                case = (second, result, family, account, gateway, after)
                                asked, state = self.said(work.asks_second, *case, model=model)["second"], self.said(work.review, *case, model=model)["state"]
                                self.assertEqual(asked == "yes", state == "second", (case, model, asked, state))
                                yes += asked == "yes"
        self.assertGreater(yes, 0)


class Finish(Case):
    def setUp(self):
        super().setUp()
        self.steps = {}
        known = {"prepare": {"status": "ready", "base_sha": BASE, "started": "1", "scope_digest": "s"}, "agent": {"result": "success", "out_id": "41", "session_id": ""},
                 "verify": {"result": "success", "state": "review", "head_sha": HEAD, "base_tip": BASE, "second": "true", "handoff_sha256": "8" * 64}, "tests": {"result": "success"}}
        self.notes("second-review", known)
        self.left("agent", "agent", 0, {"agent-out.tar": b"commits"})
        self.left("tests", "tests", 0, {"tests-out.tar": b"green"})
        self.left("gate", "work-gate", 0, {"gate.json": b"{}"})
        self.left("second-review", "second", 0, {"answer.txt": b"yes", "engine.json": b"{}"})
        self.answers = {"work.py review": (0, {"state": "second"})}

    def test_everything_the_run_learned_reaches_the_ticket_and_the_chain_is_over(self):
        argv, _files = self.do("finish")
        self.assertEqual(argv, ["end", "over"])
        said = [name for name, _env in self.told]
        self.assertLess(said.index("work.py review"), len(said) - 1 - said[::-1].index("ledgers_fetch.py fetch"), "read once more after the review, for what it wrote")
        first, second = [env for name, env in self.told if name == "ledgers_fetch.py fetch"]
        self.assertNotIn("LEDGERS_BASE", first)
        given = self.given("work.py review")
        self.assertEqual((second["LEDGERS_BASE"], second["LEDGERS_BASE_SHA256"]), (given["LEDGERS_FILE"], given["LEDGERS_SHA256"]), "and it goes on from the first")
        told = self.given("work.py finish")
        self.assertNotEqual(told["LEDGERS_FILE"], given["LEDGERS_FILE"])
        self.assertEqual({name: told[name] for name in ("AGENT_RESULT", "VERIFY_STATE", "REVIEW_STATE", "REVIEW_RESULT", "CLAUDE_RESULT", "VERIFIED_HEAD", "AGENT_OUT_ID", "AGENT_RUN_ID")},
                         {"AGENT_RESULT": "success", "VERIFY_STATE": "review", "REVIEW_STATE": "second", "REVIEW_RESULT": "success", "CLAUDE_RESULT": "success", "VERIFIED_HEAD": HEAD,
                          "AGENT_OUT_ID": "41", "AGENT_RUN_ID": "41"})
        with open(told["CLAUDE_TAR"], "rb") as handle:
            self.assertEqual(self.inside(handle.read()), {"answer.txt": b"yes", "engine.json": b"{}"})
        self.assertEqual({name: env.get("FORGE_GIT_TOKEN") for name, env in self.told if env.get("FORGE_GIT_TOKEN")}, {"work.py finish": CLONE})

    def test_the_next_round_begins_when_this_chain_is_over(self):
        def writes(env):
            with open(env["NEXT_START_FILE"], "w", encoding="utf-8") as handle:
                json.dump({"start": "st-2", "name": "work x", "words": {}}, handle)
        self.answers["work.py finish"] = (0, {}, writes)
        argv, files = self.do("finish")
        self.assertEqual((argv[:2], files["--next"]["start"]), (["end", "over"], "st-2"))

    def test_a_writer_in_the_lab_ends_as_any_other(self):
        self.in_the_lab()
        self.beside("agent-lab", "session", self.tar("kept", {"a": b"b"}))
        self.do("finish")
        told = self.given("work.py finish")
        self.assertEqual((told["AGENT_RESULT"], told["AGENT_OUT_ID"], told["AGENT_SESSION_ID"], told["AGENT_RUN_ID"]), ("success", "41", "41", "41"))
        self.assertTrue(os.path.isfile(os.path.join(self.temp, "kept-session", "agent-session-kept.tar")))

    def test_the_lab_pull_request_and_the_kept_work_are_asked_for_by_finishes_word(self):
        self.answers["work.py finish"] = (0, {"lab_pr_sha256": "7" * 64, "keep": "true"})
        self.do("finish")
        names = [name.split(" ")[0] + (" kept" if name.endswith("kept") else "") for name, _env in self.told]
        self.assertEqual(names[-2:], ["lab_pr.py", "work.py kept"])

    def test_the_broker_keeps_the_work_the_ticket_was_told_is_kept(self):
        """Only then: every other result goes after a day (`run_chain.py end over --keep`)."""
        self.answers["work.py finish"] = (0, {"keep": "true"})
        self.assertEqual(self.do("finish")[0], ["end", "over", "--keep"])
        self.assertEqual([argv[0] for argv, _files in self.asked], ["end"], "one end")

    def test_a_broker_that_keeps_nothing_still_ends_the_chain(self):
        self.answers["work.py finish"], self.refuses = (0, {"keep": "true"}), ("--keep",)
        self.do("finish")
        self.assertEqual([argv for argv, _files in self.asked], [["end", "over", "--keep"], ["end", "over"]])

    def test_every_command_gets_the_ledgers_of_the_job_it_asks_for(self):
        """work.py takes a file only with the hash its own job announced (`LEDGERS_JOBS`), and else asks GitHub."""
        said = {}
        self.answers.update({"ledgers_fetch.py fetch": (0, said, lambda env: said.update(out_sha256=env["GITHUB_JOB"])), "work.py finish": (0, {"keep": "true"})})
        self.do("finish")
        for command in ("finish", "kept"):
            self.assertEqual(self.given(f"work.py {command}")["LEDGERS_SHA256"], work.LEDGERS_JOBS[command], command)

    def test_a_finish_that_failed_is_never_begun_again_by_itself(self):
        """The ticket was told by then, and would be told twice."""
        self.answers["work.py finish"] = (1, {})
        with self.assertRaises(work_home.Stop):
            self.do("finish")
        self.assertEqual(self.asked[-1][0], ["end", "over"])

    def test_a_line_the_runs_or_accounts_ledger_lost_ends_it_red_after_the_chain_is_over(self):
        """As at GitHub (scripts/ledger_lost.py). Never before the chain's end: the step would be begun again and tell the ticket twice."""
        def loses(_env):
            with mock.patch("builtins.print"):
                work.ledgerwrite._lost("accounts", "not taken")
        self.answers["work.py finish"] = (0, {}, loses)
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.temp}), self.assertRaisesRegex(work_home.Stop, "Account"):
            self.do("finish")
        self.assertEqual(self.asked[-1][0], ["end", "over"])

    def test_the_writer_hears_which_part_is_the_same_as_private_code(self):
        verify = {"result": "success", "state": "review", "head_sha": HEAD, "base_tip": BASE, "lab_checks": "yes", "copied": "found", "copies": '[{"path": "a.py"}]'}
        self.steps = {"finish": {"words": {"notes": {"prepare": {"result": "success"}, "verify": verify}}, "files": {"in": {}, "out": {}}}}
        self.do("finish")
        told = self.given("work.py review")
        self.assertEqual((told["COPIED"], told["COPIES"], self.given("work.py finish")["COPIED"]), ("found", verify["copies"], "found"))
        self.assertNotIn("lab_check.py look", [name for name, _env in self.told], "nothing is published, so no check of it is waited for")

    def test_a_review_that_could_not_be_recorded_counts_as_none(self):
        self.answers = {"work.py review": (1, {})}
        self.do("finish")
        self.assertEqual(self.given("work.py finish")["REVIEW_RESULT"], "failure")

    def test_what_verify_refused_is_recorded_here_before_anything_else(self):
        self.steps = {"finish": {"words": {"notes": {"prepare": {"result": "success"}, "verify": {
            "result": "success", "state": "refused", "reason": "a symbolic link", "refused_head": HEAD, "refused_base": BASE}}}, "files": {"in": {}, "out": {}}}}
        self.do("finish")
        names, told = [name for name, _env in self.told if name.startswith("work.py")], self.given("work.py refusal")
        self.assertEqual(names[:2], ["work.py refusal", "work.py finish"])
        self.assertEqual((told["VERIFY_REASON"], told["REFUSED_HEAD"], told["REFUSED_BASE"]), ("a symbolic link", HEAD, BASE))

    def first_told(self, **verify) -> list:
        self.steps = {"finish": {"words": {"notes": {"prepare": {"result": "success"}, "verify": {"result": "success", **verify}}}, "files": {"in": {}, "out": {}}}}
        self.do("finish")
        return [name for name, _env in self.told if name.startswith("work.py")]

    def test_that_the_commits_hold_an_engine_file_is_recorded_before_the_rest(self):
        self.assertEqual(self.first_told(state="refused", refused_head=HEAD, engine_change="yes")[:2], ["work.py engine-change", "work.py refusal"])

    def test_commits_that_hold_none_are_not_recorded_as_such(self):
        self.assertNotIn("work.py engine-change", self.first_told(state="too_large"))

    def test_a_chain_that_stopped_early_says_where(self):
        self.steps = {"finish": {"words": {"notes": {"prepare": {"status": "edited", "result": "success"}}}, "files": {"in": {}, "out": {}}}}
        self.do("finish")
        told = self.given("work.py finish")
        self.assertEqual((told["PREPARE_STATUS"], told["AGENT_RESULT"], told["VERIFY_RESULT"], told["REVIEW_RESULT"]), ("edited", "skipped", "skipped", "skipped"))
        self.assertNotIn("work.py review", [name for name, _env in self.told])

    def test_checks_the_run_did_not_wait_out_are_looked_at_before_anything_is_written(self):
        path = self.files["second-review/notes"]
        with open(path, encoding="utf-8") as handle:
            known = json.load(handle)
        known["verify"]["lab_checks"], known["lab"] = "yes", {"state": "late", "failed": ""}
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(known, handle)
        self.answers["lab_check.py look"] = (0, {"state": "late", "failed": "[]"})
        argv, _files = self.do("finish")
        self.assertEqual((argv[0], [name for name, _env in self.told]), ("wait", ["lab_check.py look"]))


class AsAtGitHub(Case):
    """The same command is told the same things in both places."""

    def test_every_name_work_yml_gives_a_command_is_given_at_home(self):
        with open(os.path.join(ROOT, ".github", "workflows", "work.yml"), encoding="utf-8") as handle:
            text = "\n".join(line for line in handle.read().split("\n") if not line.lstrip().startswith("#"))
        named: dict = {}
        for job in re.split(r"(?m)^  (?=[a-z_]+:$)", text.split("\njobs:\n", 1)[1]):
            whole = set(re.findall(r"(?m)^      ([A-Z][A-Z0-9_]*):", job.split("\n    steps:", 1)[0]))
            for step in job.split("\n      - ")[1:]:
                for command in re.findall(r"scripts/work\.py\"? ([a-z-]+)", step):
                    named.setdefault(command, set()).update(whole | set(re.findall(r"(?m)^          ([A-Z][A-Z0-9_]*):", step)))
        told: dict = {}
        for case in (Prepare("test_the_writer_is_asked_for_on_the_starts_account_with_the_clone_and_the_prompt"), Verify("test_checked_commits_go_to_the_tests_on_the_clone_the_writer_had"),
                     Finish("test_the_lab_pull_request_and_the_kept_work_are_asked_for_by_finishes_word")):
            case.setUp()
            getattr(case, case._testMethodName)()
            row = next(row for row in home_files.FILES.values() if (row.chain, row.step) == ("work", type(case).__name__.lower()))
            for name, env in case.told:
                told.setdefault(name.split(" ")[-1], set()).update(env, *(one.env for one in row.passes))       # these its file sets
            case.doCleanups()
        missing = {command: sorted(named[command] - told[command] - set(NOT_AT_HOME)) for command in ("preflight", "prepare", "verify", "review", "finish", "kept")}
        self.assertEqual({command: names for command, names in missing.items() if names}, {})
        self.assertEqual(set(NOT_AT_HOME) - set().union(*named.values()), set(), "a name nobody has any more")


class Outputs(unittest.TestCase):
    def test_what_set_output_writes_is_read_back(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "said")
            values = {"state": "review", "json": '{"a": "x=y<<z"}', "empty": ""}
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": path}):
                for name, value in values.items():
                    work.runtime.set_output(name, value)
            self.assertEqual(work_home.outputs(path), values)


class NextStart(unittest.TestCase):
    """What the run ledger's line of a next round says, the broker is told word for word, and written twice it is one start."""

    def write(self, given=None, arch="amd64", **env):
        said = []
        def append(_control, _cfg, base, text, once=""):
            said.append((base, text, once))
            return {"id": 10 ** 15 + 5, "key": "st-" + "5" * 32}
        cfg = types.SimpleNamespace(org="bromigos-org", control_repo="sandbox-control")
        given = {**(given or {k: v for k, v in WORDS.items() if k != "nonce" and v}), "epoch": "20261222T180000Z"}
        marker = work.markers.run_marker("round", given["repo"], int(given["issue"]), given["epoch"], given["mode"], int(given["account"]), run=28, round_=2, family=given.get("family", ""))
        with mock.patch.dict(os.environ, env), mock.patch.object(work.ledgerwrite, "append", append), \
                mock.patch.object(work.lanes_mod, "load", return_value=types.SimpleNamespace(arch=lambda _name: arch)):
            work.NEXT_START.clear()
            inputs = work.write_start(None, cfg, marker, given, "a note", work.runtime.now())
            return said[0], inputs, dict(work.NEXT_START)

    def test_on_the_forge(self):
        env = {"NEXT_START_FILE": "/x", "RUN_START": "st-" + "1" * 32}
        (ledger, line, once), inputs, start = self.write(**env)
        self.assertEqual((ledger, once), (work.planner.RUNS_TITLE, "next-start " + env["RUN_START"]), "the store keeps it once")
        self.assertEqual((start["start"], start["words"]["nonce"], start["name"]), ("st-" + "5" * 32, inputs["nonce"], forgestarts.run_name("work", start["words"])))
        asked = forgestarts._asked(line)
        self.assertEqual(asked, {"kind": "work", "words": start["words"]})
        self.assertIn(starts.inputs_digest(start["words"]), line)
        self.assertNotEqual(self.write(**{**env, "RUN_START": "st-" + "2" * 32})[1]["nonce"], inputs["nonce"])

    def test_the_next_round_is_on_the_same_kind_of_machine_while_the_repository_builds_there(self):
        env = {"NEXT_START_FILE": "/x", "RUN_START": "st-" + "1" * 32, "IN_MACHINE": "arm64"}
        self.assertEqual(self.write(arch="any", **env)[2]["words"]["machine"], "arm64")
        self.assertNotIn("machine", self.write(arch="amd64", **env)[2]["words"], "projects.yml says otherwise now")
        self.assertNotIn("machine", self.write(arch="any", **{**env, "IN_MACHINE": ""})[2]["words"])
        self.assertNotIn("machine", self.write(arch="any", IN_MACHINE="arm64")[1], "GitHub's run goes by its shell set")

    def test_the_store_takes_a_next_round_for_the_ticket_the_chain_began_with(self):
        """A hand-over and a fix round leave out what is empty (`handover_inputs`), the tick does not: the round of every ticket with an
        issue was refused as another ticket's, three times, and its ticket kept `agent-working` (2026-12-25, a trial forge)."""
        spec = importlib.util.spec_from_file_location("chainrows_of_the_store", os.path.join(ROOT, "sessions", "chainrows.py"))
        store = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(store)
        unsaid = {k: v for k, v in WORDS.items() if k != "subject"}
        for began in (WORDS, unsaid, {**WORDS, "lab": "yes"}, {**WORDS, "issue": "0", "subject": "plane:ticket 7"}):
            home = work_home.Home.__new__(work_home.Home)
            home.env, home.words, home.inputs, home.took = {}, began, {}, {}
            with mock.patch.object(work_home.Home, "path", lambda _self, *parts: "/x"), mock.patch.object(work_home.Home, "page", lambda _self: ""):
                said = home.environment({})
            inputs = {**began, "issue": int(began["issue"]), "account": int(began["account"]), "tries": int(began["tries"])}
            _line, _inputs, start = self.write(given=work.handover_inputs(inputs, 1), NEXT_START_FILE="/x", RUN_START="st-" + "1" * 32, RUN_TICKET=said.get("RUN_TICKET", ""))
            self.assertEqual(store._about(start["words"]), store._about(began))
            self.assertEqual(start["words"]["account"], "1")
            self.assertNotIn("machine", start["words"])
        # One that began on arm64 is the same ticket's with and without the word: the machine isn't what a run is about.
        began = {**WORDS, "machine": "arm64"}
        inputs = {**WORDS, "issue": int(WORDS["issue"]), "account": int(WORDS["account"]), "tries": int(WORDS["tries"])}
        for arch, machine in (("any", "arm64"), ("amd64", None)):
            home.words, home.took = began, {"machine": "arm64"}
            with mock.patch.object(work_home.Home, "path", lambda _self, *parts: "/x"), mock.patch.object(work_home.Home, "page", lambda _self: ""):
                said = home.environment({})
            _line, _inputs, start = self.write(given=work.handover_inputs(inputs, 1), arch=arch, NEXT_START_FILE="/x", RUN_START="st-" + "1" * 32,
                                               **{k: said[k] for k in ("RUN_TICKET", "IN_MACHINE")})
            self.assertEqual((store._about(start["words"]), start["words"].get("machine")), (store._about(began), machine), arch)
            self.assertNotIn("machine", json.loads(said["RUN_TICKET"]))

    def test_a_step_begun_again_begins_the_start_it_wrote_and_decides_nothing_anew(self):
        """Its second try is another run at another minute: another line under the same key, which the store refuses (`differs`).
        The first one's own hand-over and review are counted by then, so what it decided is not asked again either."""
        env = {"NEXT_START_FILE": "/x", "RUN_START": "st-" + "1" * 32, "GITHUB_RUN_ID": "28"}
        (_ledger, line, _once), inputs, start = self.write(**env)
        kept = {"id": 10 ** 15 + 5, "key": start["start"], "created_at": "2026-12-22T19:00:00Z", "user": {"login": "github-actions[bot]"}, "body": line}
        other = self.write(**{**env, "RUN_START": "st-" + "2" * 32})[0][1]
        now, cfg = work.runtime.now(), types.SimpleNamespace(org="bromigos-org", control_repo="sandbox-control")
        with mock.patch.dict(os.environ, {**env, "GITHUB_RUN_ID": "30"}), mock.patch.object(work.ledgerwrite, "append", side_effect=AssertionError("written again")):
            for lines, found in (([{**kept, "id": 10 ** 15 + 4, "key": "st-" + "4" * 32, "body": other}, kept], True), ([{**kept, "body": other}], False), ([], False),
                                 ([{**kept, "user": {"login": "someone"}}], False), ([kept, {**kept, "id": 10 ** 15 + 6}], False), ([{**kept, "body": line.replace("issue=7", "issue=8", 1)}], False)):
                work.NEXT_START.clear()
                with mock.patch.object(work.runtime, "ledger_comments", return_value=lines), mock.patch("builtins.print"):
                    before = work.started_before(None, cfg, now)
                    self.assertEqual(before is not None, found)
                    if found:
                        self.assertEqual((dict(work.NEXT_START), before["nonce"]), (start, inputs["nonce"]))
                        self.assertEqual(work.next_account(cfg, None, {}, 3, now), (int(inputs["account"]), before))
                        self.assertEqual(work.start_round(cfg, None, {}, None, {}, now), (before, ""))
        with mock.patch.dict(os.environ, {"RUN_START": env["RUN_START"]}), mock.patch.object(work.runtime, "ledger_comments", side_effect=AssertionError("read")):
            os.environ.pop("NEXT_START_FILE", None)
            self.assertIsNone(work.started_before(None, cfg, now), "at GitHub nothing is looked for")

    def test_at_github_nothing_changes(self):
        (_ledger, line, once), inputs, start = self.write()
        self.assertEqual((start, once, starts.FORGE_ROW in line), ({}, "", False))
        self.assertNotEqual(self.write()[1]["nonce"], inputs["nonce"])


class Verdict(unittest.TestCase):
    """review.py `record` on the forge: the store has the verdict for these very commits, or the step fails; GitHub is never asked."""

    def record(self, status, **answer):
        asked = []

        def post(_broker, path, _bearer, body=None, **_kw):
            asked.append((path, body["sha"]))
            return status, answer
        cfg = types.SimpleNamespace(org="o", control_repo="c", ledger_sources={})
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge", "AGENT_BROKER_URL": "http://b.test:8080"}), \
                mock.patch.object(brokerclient, "post", post), mock.patch.object(brokerclient, "run_pass", lambda name: GRANT if name == "VERDICT_PASS_FILE" else ""):
            work.reviewing.record(None, cfg, {"verdict": "approve", "risk": "low", "reasons": [], "error": "", "note": ""}, "sandbox-work", 7, HEAD, BASE, "gate")
        return asked

    def test_a_verdict_counts_once_the_store_has_it_for_these_commits(self):
        for word in ("kept", "duplicate"):
            self.assertEqual(self.record(200, result=word, sha=HEAD), [("/v1/sessions/ledger/verdict/write", HEAD)])
        for status, answer in ((200, {}), (200, {"result": "kept", "sha": BASE}), (403, {}), (503, {})):
            with self.subTest(status=status, answer=answer), self.assertRaises(forgeverdict.NotKept):
                self.record(status, **answer)

    def test_a_step_that_may_not_write_leaves_its_refusal(self):
        said, written = {}, []
        inputs = {"repo": "sandbox-work", "issue": 7, "round": 1, "subject": ""}
        with mock.patch.object(work.runtime, "set_output", said.__setitem__), mock.patch.object(work.reviewing, "record", lambda *a, **_k: written.append(a)):
            with mock.patch.dict(os.environ, {"REFUSAL_LATER": "true"}):
                work.refused(None, None, inputs, "a symbolic link", HEAD, BASE)
            self.assertEqual((said, written), ({"refused_head": HEAD, "refused_base": BASE}, []))
            work.refused(None, None, inputs, "a symbolic link", HEAD, BASE)
        self.assertEqual((written[0][2], written[0][5:8]), (work.rejection("a symbolic link"), (HEAD, BASE, "checks")))


class Allowance(unittest.TestCase):
    """GitHub's allowance is asked before a plan is spent, and only by a run that spends it."""

    def prepared(self, place):
        class Asked(Exception):
            pass

        def asks():
            raise Asked
        gh = types.SimpleNamespace(rate_allowance=asks)
        cfg = types.SimpleNamespace()
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": place}), mock.patch.object(work, "setup", lambda: (cfg, {"mode": "fix"})), \
                mock.patch.object(work, "target_client", lambda *_a: gh), mock.patch.object(work.homes, "by_pass", lambda *_a, **_k: gh), \
                mock.patch.object(work.runtime, "github_from_env", lambda *_a: gh), mock.patch.object(work.runtime, "set_output"), \
                mock.patch.object(work, "check_target", lambda *_a: ("app", 7, None)):
            try:
                work.prepare()
            except Asked:
                return True
            except Exception:       # whatever it needs next: past the question
                return False

    def test_a_run_on_the_forge_does_not_ask_github(self):
        self.assertTrue(self.prepared(""))
        self.assertFalse(self.prepared("forge"))


class Bearer(unittest.TestCase):
    def test_a_home_steps_second_job_shows_the_grant_it_took_and_any_other_job_its_identity(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(brokerclient, "identity_token", lambda broker: f"identity for {broker}"), contextlib.redirect_stdout(io.StringIO()):
            path = os.path.join(folder, "take.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"grant": GRANT}, handle)
            self.assertEqual(brokerclient.bearer("b"), "identity for b")
            with mock.patch.dict(os.environ, {"RUN_CHAIN_FILE": path}):
                self.assertEqual(brokerclient.bearer("b"), GRANT)
            with mock.patch.dict(os.environ, {"RUN_CHAIN_FILE": path + "-none"}), self.assertRaises(brokerclient.NoToken):
                brokerclient.bearer("b")


class Files(unittest.TestCase):
    MINE = {file: row for file, row in home_files.FILES.items() if row.chain == "work"}

    def test_there_is_a_file_for_each_home_step_of_a_work_run(self):
        self.assertEqual({file: row.step for file, row in self.MINE.items()},
                         {step.workflow: name for name, step in runchain.CHAINS["work"].steps.items() if step.place == "home"})

    def test_what_each_step_holds(self):
        """The table of the pull request: a pass more, or the clone token in another step, is a decision of its own."""
        self.assertEqual({row.step: ({one.name: one.kinds for one in row.passes}, row.clone) for row in self.MINE.values()}, {
            "prepare": ({"read": ("forge_read", "forge_log"), "reads": ("ledger_read",)}, True),
            "verify": ({"verify": ("forge_tickets", "forge_pulls", "forge_code"), "reads": ("ledger_read",)}, True),
            "judge": ({}, False),
            "decide": ({}, False),
            "finish": ({"write": ("forge_tickets", "forge_pulls", "forge_issue"), "verdict": ("verdict",), "ledger": ("ledger",), "reads": ("ledger_read",)}, True)})

    def test_the_broker_gives_each_step_the_passes_its_row_asks_for(self):
        """A chain's run is held to CHAIN_PASS_ASKERS, a kind it doesn't know is refused, and one refused kind is no pass at all."""
        import broker
        import runpass
        refused = {(row.step, kind) for file, row in self.MINE.items() for one in row.passes for kind in one.kinds
                   if kind not in runpass.KINDS or file not in broker.CHAIN_PASS_ASKERS.get(kind, ())}
        self.assertEqual(refused, set() if "ledger_read" in runpass.KINDS else {(step, "ledger_read") for step in ("prepare", "verify", "finish")})

    def test_no_job_in_which_a_model_runs_has_the_clone_token(self):
        room = room_files.text()
        self.assertNotIn("forge/clone", room)
        self.assertNotIn("FORGE_GIT_TOKEN", room)
        models = ("work.py run", "work.py tests", "work.py gate", "review.py claude", "review.py gate", "account_token.py", "room_step.py", "room_work.py")
        for file, row in self.MINE.items():
            text = home_files.text_of(file)
            self.assertEqual([word for word in models if word in text], [], file)
        with open(os.path.join(ROOT, "scripts", "work_home.py"), encoding="utf-8") as handle:
            commands = set(re.findall(r'"work\.py", "([a-z-]+)"', handle.read()))
        self.assertEqual(commands & {"run", "tests", "tests-checkout", "gate", "collect"}, set(), "a home step runs no model and no command a change brought")

    def test_the_writers_kinds_are_the_brokers_purposes(self):
        self.assertEqual(set(runchain.CHAINS["work"].steps["agent"].purposes), {"author", *work_home.PURPOSE.values()})


if __name__ == "__main__":
    unittest.main()
