"""A work run's writer and tests in the room (scripts/room_work.py), run as the room runs them: out of an archive a home run
packed. The writer's work.py is a stand-in that says what it was given; the tests run the real one on a real clone."""

import contextlib
import ctypes
import hashlib
import io
import http.client
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import room_step  # noqa: E402
import room_work  # noqa: E402
from agentlib import config, handoff  # noqa: E402
from fake_github import own_business  # noqa: E402

START = "st-" + "a" * 32
TOKEN, KEY, SCOUT = "claude-token-value-123", "gateway-key-value-123", "scout-key-value-123"
MEDIA, SESSION, EGRESS, GRANT = "m" * 43, "s" * 43, "e" * 43, "G" * 43
CLAIM = {"token": TOKEN, "scout_key": SCOUT, "media": {"grant": MEDIA, "url": "http://broker:8080", "expires_at": 1900000000},
         "session": {"grant": SESSION, "url": "http://broker:8080", "expires_at": 1900000000, "anchor": "lead:" + "a" * 32},
         "egress": {"grant": EGRESS, "proxy": "http://egress-proxy:3128", "expires_at": 1900000000},
         "chain": {"start": START, "step": "agent", "try": "1", "grant": GRANT, "files_url": "http://broker:8093/v1/run/files", "in": {}}}
INPUTS = {"AGENTS_ENABLED": "true", "AGENT_ACCOUNT_COUNT": "3", "AGENT_BOT_USER_ID": "1", "IN_REPO": "app", "IN_ISSUE": "7", "IN_MODE": "new", "IN_PR": "", "IN_ATTEMPT": "1",
          "IN_REASON": "", "IN_RUNNER": own_business().lane, "IN_ACCOUNT": "1", "IN_FAMILY": "", "IN_TRIES": "1", "IN_TIMEOUT_MINUTES": "90", "IN_REVIEW_RUNNER": own_business().lane, "IN_EPOCH": "20261222T070000Z",
          "IN_TASK_HASH": "ab" * 16, "IN_CREATE_ACTS": "0"}
# What a job of the forge has around it, and what the pod gives it.
FORGE = {"FORGE_TOKEN": "forge-secret", "GITHUB_TOKEN": "forge-secret", "GITHUB_SERVER_URL": "http://forge", "GITHUB_API_URL": "http://forge/api/v1", "ACTIONS_RUNTIME_TOKEN": "forge-secret",
         "FORGEJO_TOKEN": "forge-secret", "GITEA_TOKEN": "forge-secret", "FORGE_INTERNAL_URL": "http://forge", "GITHUB_REPOSITORY": "acme/ghost-runs", "GITHUB_ACTOR": "forge-engine",
         "RUN_START": START, "INPUT_START": START, "AGENT_BROKER_URL": "http://broker:8080", "GITHUB_ACTIONS": "true"}
POD = {"HTTPS_PROXY": "http://egress-proxy:3128", "EGRESS_RUN_PORT": "3129", "SSL_CERT_FILE": "/etc/ca", "GIT_CONFIG_COUNT": "0", "RUNNER_TOOL_CACHE": "/opt/tools"}
WORK = """import json, os, sys, tarfile, time
temp, what = os.environ["RUNNER_TEMP"], sys.argv[1]
with open(os.path.join(temp, "..", "said.jsonl"), "a") as out:
    found = {name: open(os.path.join(temp, name)).read() for name in ("agent-media/grant.json", "agent-session/grant.json", "agent-egress/grant.json", "agent-scout/key", "agent-session-in.tar") if os.path.isfile(os.path.join(temp, name))}
    out.write(json.dumps({"what": what, "env": dict(os.environ), "files": found, "claim": open(os.path.join(temp, "..", "claim.json")).read(), "clone": os.listdir(os.path.join(temp, "agent-area"))}) + "\\n")
if what == "run":
    exec(open(os.path.join(temp, "agent-area", "does.py")).read())
if what == "collect":
    open(os.path.join(temp, "agent-out.tar"), "w").write("the commits")
if what == "keep-workspace":
    open(os.path.join(temp, "agent-session-kept.tar"), "w").write("the session")
"""


class Case(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.addCleanup(ctypes.CDLL(None).prctl, 36, 0, 0, 0, 0)     # undoes room_work.adopt(): else this process keeps every orphan of the tests after it, dead ones too
        self.work = os.path.join(self.temp, "work")

    def packed(self, step, area, scripts=None, claim=None, beside=None):
        control = os.path.join(self.work, "control")
        shutil.copytree(os.path.join(ROOT, "scripts"), os.path.join(control, "scripts"), ignore=shutil.ignore_patterns("__pycache__"))
        for here, _folders, files in os.walk(control):
            os.chmod(here, 0o755)
            for name in files:
                os.chmod(os.path.join(here, name), 0o644)
        for name in ("business.yml", "projects.yml"):          # a business may have no ghosts.yml
            shutil.copyfile(os.path.join(ROOT, name), os.path.join(control, name))
        for name, text in (scripts or {}).items():
            with open(os.path.join(control, "scripts", name), "w", encoding="utf-8") as handle:
                handle.write(text)
        area(os.path.join(self.work, "area"))
        with open(os.path.join(self.work, "step.json"), "w", encoding="utf-8") as handle:
            json.dump(step, handle)
        os.makedirs(os.path.join(self.temp, "in"))
        for name, raw in (beside or {}).items():
            with open(os.path.join(self.temp, "in", name), "wb") as handle:
                handle.write(raw)
        with tarfile.open(os.path.join(self.temp, "in", "work"), "w") as archive:
            archive.add(self.work, ".")
        with open(os.path.join(self.temp, "claim.json"), "w", encoding="utf-8") as handle:
            json.dump(claim or CLAIM, handle)

    def run_it(self, file="work", **env):
        said = io.StringIO()
        with open(os.path.join(self.temp, "in", "work"), "rb") as handle:
            packed = hashlib.sha256(handle.read()).hexdigest()
        with contextlib.redirect_stdout(said):
            code = room_work.run(file, {**FORGE, **POD, "GITHUB_RUN_ID": "41", "HOME": self.temp, "PATH": os.environ["PATH"], "RUNNER_TEMP": self.temp, **env})
        self.assertEqual(code, 0)
        self.log = said.getvalue()
        with tarfile.open(os.path.join(self.temp, "out.tar")) as archive:
            files = {m.name.removeprefix("./"): archive.extractfile(m).read() for m in archive if m.isreg()}
        done = json.loads(files.pop("done.json"))
        self.assertEqual(done["work_sha256"], packed)
        # The business's private words leave every copy the writer could read (agentlib/handincheck.py): the packed
        # archive is gone once its hash is taken, and the unpacked copy's lists are empty.
        self.assertFalse(os.path.exists(os.path.join(self.temp, "in", "work")))
        if os.path.isfile(os.path.join(self.work, "control", "business.yml")):
            kept = config.parse(open(os.path.join(self.work, "control", "business.yml"), encoding="utf-8").read())
            self.assertEqual((kept.public_terms, kept.public_patterns), ((), ()))
        return done, files

    def said(self):
        with open(os.path.join(self.temp, "said.jsonl"), encoding="utf-8") as handle:
            return {found["what"]: found for found in map(json.loads, handle)}


def step(command="agent", **env):
    return {"schema": 1, "command": command, "env": {**INPUTS, **env}}


class Writer(Case):
    def area(self, does="pass"):
        def make(folder):
            os.makedirs(folder)
            with open(os.path.join(folder, "does.py"), "w", encoding="utf-8") as handle:
                handle.write(does)
        return make

    def test_what_a_step_is_sent_beside_work_has_a_name_the_broker_sends(self):
        """`out` and `session` are results by their names (broker/runfiles.py): an ask that sends one in is refused."""
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker"))
        import runfiles
        sent = [name for command in room_work.COMMANDS.values() for name, _target in command.beside]
        self.assertEqual({name: runfiles.way_of(name) for name in sent}, {"before": "in", "commits": "in", "observed": "in", "scan": "in"})

    def test_the_writer_gets_its_key_and_its_grants_and_the_packing_none_of_it(self):
        self.packed(step(BASE_SHA="b" * 40), self.area(), {"work.py": WORK}, beside={"before": b"the last round"})
        done, files = self.run_it()
        self.assertEqual((done["command"], done["code"], files), ("agent", 0, {"answer/agent-out.tar": b"the commits"}))
        said = self.said()
        self.assertEqual(list(said), ["run", "collect", "keep-workspace"])
        run = said["run"]
        self.assertEqual((run["env"]["CLAUDE_CODE_OAUTH_TOKEN"], run["env"]["BASE_SHA"], run["files"]["agent-session-in.tar"]), (TOKEN, "b" * 40, "the last round"))
        self.assertIn("control", run["clone"])
        for name, value in (("agent-media/grant.json", MEDIA), ("agent-session/grant.json", SESSION), ("agent-egress/grant.json", EGRESS), ("agent-scout/key", SCOUT)):
            self.assertIn(value, run["files"][name])
        self.assertEqual(json.loads(run["claim"]), {"chain": CLAIM["chain"]}, "only the grant that writes this step's result")
        for what in ("collect", "keep-workspace"):
            self.assertNotIn(TOKEN, json.dumps(said[what]["env"]))
        for value in (TOKEN, MEDIA, SESSION, EGRESS, SCOUT):
            self.assertIn(f"::add-mask::{value}", self.log)
        with open(os.path.join(self.temp, "session.tar"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "the session")

    LAB = """import os, sys
if sys.argv[1:] != ["setup"] or os.environ["LAB_READ_ROLE"] != "shell-lab-acme": raise SystemExit(2)
if os.environ.get("NOT_A_LAB_POD"): raise SystemExit(1)
os.makedirs(os.path.join(os.environ["RUNNER_TEMP"], "lab-read")); open(os.path.join(os.environ["RUNNER_TEMP"], "lab-read", "kubeconfig"), "w").close()
"""

    def test_a_writer_for_the_lab_gets_what_reads_it_before_it_starts(self):
        self.packed(step("agent-lab", LAB_READ_ROLE="shell-lab-acme"), self.area(), {"work.py": WORK, "agentlib/labread.py": self.LAB})
        done, files = self.run_it("work-lab")
        self.assertEqual((done["command"], done["code"], files), ("agent-lab", 0, {"answer/agent-out.tar": b"the commits"}))
        folder = self.said()["run"]["env"]["AGENT_LAB_READ_DIR"]
        self.assertTrue(os.path.isfile(os.path.join(folder, "kubeconfig")))
        self.assertTrue(os.path.isfile(os.path.join(self.temp, "session.tar")), "kept for the next round as any writer's")

    def test_a_pod_that_is_no_lab_shell_starts_no_writer(self):
        self.packed(step("agent-lab", LAB_READ_ROLE="shell-lab-acme"), self.area(), {"work.py": WORK, "agentlib/labread.py": self.LAB})
        done, _files = self.run_it("work-lab", NOT_A_LAB_POD="1")
        self.assertEqual((done["code"], list(self.said())), (1, ["keep-workspace"]))

    def test_the_two_writers_do_not_take_each_others_step(self):
        for file, sent in (("work", step("agent-lab", LAB_READ_ROLE="shell-lab-acme")), ("work-lab", step()), ("work", step(LAB_READ_ROLE="shell-lab-acme"))):
            with self.subTest(file=file, command=sent["command"]), self.assertRaises(room_work.Stop):
                room_work.step_of(file, sent)

    def test_nothing_of_the_forge_reaches_it_and_the_pods_way_out_does(self):
        self.packed(step(), self.area(), {"work.py": WORK})
        self.run_it()
        for found in self.said().values():
            env = found["env"]
            self.assertFalse([name for name, value in env.items() if "forge-secret" in value or value == "http://forge"])
            self.assertFalse(set(env) & {"RUN_START", "INPUT_START", "AGENT_BROKER_URL", "GITHUB_API_URL", "GITHUB_SERVER_URL"})
            self.assertEqual({name: env.get(name) for name in POD}, POD)
            cfg = own_business()
            self.assertEqual((env["GITHUB_REPOSITORY"], env["GITHUB_ACTOR"], env["GITHUB_RUN_ID"], env["AGENT_RUN_PLACE"]), (f"{cfg.org}/{cfg.control_repo}", "github-actions[bot]", "41", "forge"))

    def test_a_writer_on_the_gateway_gets_that_key_and_no_accounts_token(self):
        self.packed(step(IN_FAMILY="gpt"), self.area(), {"work.py": WORK}, claim={"gateway_key": KEY, "chain": CLAIM["chain"]})
        self.run_it()
        env = self.said()["run"]["env"]
        self.assertEqual((env["WORK_GATEWAY_KEY"], env["WORK_FAMILY"], "CLAUDE_CODE_OAUTH_TOKEN" in env), (KEY, "gpt", False))

    def test_a_writer_for_the_lab_on_the_gateway_gets_the_same_key(self):
        self.packed(step("agent-lab", LAB_READ_ROLE="shell-lab-acme", IN_FAMILY="gpt"), self.area(), {"work.py": WORK, "agentlib/labread.py": self.LAB}, claim={"gateway_key": KEY, "chain": CLAIM["chain"]})
        self.run_it("work-lab")
        env = self.said()["run"]["env"]
        self.assertEqual((env["WORK_GATEWAY_KEY"], "CLAUDE_CODE_OAUTH_TOKEN" in env), (KEY, False))

    def test_a_writer_that_fails_or_never_ends_still_leaves_word_and_its_workspace(self):
        for does, code in (("sys.exit(3)", 3), ("import subprocess; subprocess.Popen(['sleep', '60']); time.sleep(60)", 124)):
            with self.subTest(code=code):
                shutil.rmtree(self.temp)
                os.makedirs(self.temp)
                self.packed(step(), self.area(does), {"work.py": WORK})
                began = time.monotonic()
                real, room_work.write = room_work.write, lambda env, keys, scripts, own, _seconds: real(env, keys, scripts, own, 3)
                try:
                    done, files = self.run_it()
                finally:
                    room_work.write = real
                self.assertEqual((done["code"], files, list(self.said())), (code, {}, ["run", "keep-workspace"]))
                self.assertLess(time.monotonic() - began, 40)

    def test_a_writer_with_a_session_of_its_own_is_stopped_with_the_rest(self):
        mark = os.path.join(self.temp, "mark")
        deep = f"import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN)\nwhile True: open({mark!r}, 'a').write('x'); time.sleep(0.05)"
        real, room_work.stop = room_work.stop, lambda before: real(before, 2)
        self.addCleanup(setattr, room_work, "stop", real)
        # The time was up; or it ended by itself and left that behind.
        for then, seconds, alone, ends in (("time.sleep(60)", 3, False, 124), ("time.sleep(1); sys.exit(5)", 30, True, 5)):
            code = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {deep!r}], start_new_session=True); {then}"
            self.assertEqual(room_work.call([sys.executable, "-c", code], dict(os.environ), self.temp, seconds, alone=alone), ends)
            size = os.path.getsize(mark)
            self.assertGreater(size, 0)
            time.sleep(0.5)
            self.assertEqual(os.path.getsize(mark), size, "nothing of it writes any more")
            os.unlink(mark)

    def test_what_may_not_be_signalled_stops_no_cleanup(self):
        asked, real = [], (os.kill, subprocess.run)
        children = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True) for _ in range(2)]
        self.addCleanup(lambda: [(child.kill(), child.wait()) for child in children])
        mine = {child.pid for child in children}

        def sudo(argv, **_):
            asked.append(argv)
            raise subprocess.TimeoutExpired(argv, 5)
        room_work.os.kill = lambda pid, number: (_ for _ in ()).throw(PermissionError())
        room_work.subprocess.run = sudo
        try:
            room_work.stop({found for found in room_work.below(os.getpid()) if found[0] not in mine}, 0.3)
        finally:
            room_work.os.kill, room_work.subprocess.run = real
        self.assertEqual({tuple(argv) for argv in asked}, {("sudo", "-n", "kill", number, str(pid)) for number in ("-15", "-9") for pid in mine})

    def test_what_is_started_while_it_stops_is_stopped_too(self):
        """In the last pass as well: each looks again."""
        sleeper = [sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(flush=True); time.sleep(60)"]
        started, real, before = [], room_work.tell, room_work.below(os.getpid())

        def begin():
            started.append(subprocess.Popen(sleeper, start_new_session=True, stdout=subprocess.PIPE))
            self.addCleanup(lambda child=started[-1]: (child.kill(), child.wait(), child.stdout.close()))
            started[-1].stdout.readline()

        def tell(pid, number):
            if number == signal.SIGKILL and len(started) == 1:
                begin()
            real(pid, number)
        begin()
        room_work.tell = tell
        try:
            room_work.stop(before, 3)
        finally:
            room_work.tell = real
        self.assertEqual([child.wait(timeout=5) for child in started], [-signal.SIGKILL, -signal.SIGKILL])

    def test_a_sudo_that_hangs_costs_no_more_than_the_time_there_is(self):
        real, told = room_work.tell, []
        room_work.tell = lambda pid, number: (told.append(pid), time.sleep(0.4))
        real_below, room_work.below = room_work.below, lambda _top: {(pid, "1") for pid in range(4000001, 4000101)}
        try:
            begun = time.monotonic()
            room_work.stop(set(), 1)
        finally:
            room_work.tell, room_work.below = real, real_below
        self.assertLess(time.monotonic() - begun, 6)
        self.assertLess(len(told), 12)

    def test_a_session_that_cannot_be_moved_costs_no_result(self):
        self.packed(step(), self.area(), {"work.py": WORK})
        real, room_work.may_leave = room_work.may_leave, lambda *_: (_ for _ in ()).throw(OSError("full"))
        try:
            done, files = self.run_it()
        finally:
            room_work.may_leave = real
        self.assertEqual((done["code"], files), (0, {"answer/agent-out.tar": b"the commits"}))

    def test_trouble_of_its_own_is_said_to_the_home_run_too(self):
        self.packed(step(), self.area(), {"work.py": WORK})
        real, room_work.call = room_work.call, lambda *_: (_ for _ in ()).throw(http.client.IncompleteRead(b""))
        try:
            done, files = self.run_it()
        finally:
            room_work.call = real
        self.assertEqual((done["code"], files), (room_work.BROKE, {}))

    def test_a_session_with_a_key_of_this_run_goes_no_further(self):
        kept = os.path.join(self.temp, "kept.tar")
        values = room_work.opens(CLAIM)
        self.assertTrue({TOKEN, MEDIA, SESSION, EGRESS, SCOUT, CLAIM["chain"]["grant"]} <= values)
        for held, goes in ((b"the session", True), (b"", False), *((b"x" + value.encode() + b"x", False) for value in sorted(values)), (b"x" * (room_work.MAX_SESSION_BYTES + 1), False)):
            with open(kept, "wb") as handle:
                handle.write(held)
            self.assertEqual(room_work.may_leave(kept, values), goes, held[:60])

    def test_what_a_home_run_may_not_say(self):
        for wrong in (step("tests"), step("work-gate"), step(GH_TOKEN="x"), step(PATH="/evil"), {**step(), "argv": []}, step(IN_PRIOR="x" * 40000), step(IN_PRIOR=3), {**step(), "schema": 2}):
            with self.subTest(str(wrong)[:80]), self.assertRaises(room_step.Stop):
                room_work.step_of("work", wrong)

    def test_a_claim_for_something_else_ends_it_before_a_writer_starts(self):
        for claim in ({"chain": CLAIM["chain"]}, {"token": TOKEN}, {"token": "two words", "chain": CLAIM["chain"]}):
            with self.subTest(str(claim)[:60]):
                shutil.rmtree(self.temp)
                os.makedirs(self.temp)
                self.packed(step(), self.area(), {"work.py": WORK}, claim=claim)
                with self.assertRaises(room_step.Stop):
                    self.run_it()
                self.assertFalse(os.path.exists(os.path.join(self.temp, "said.jsonl")))

    def test_an_area_with_code_of_its_own_is_refused(self):
        def make(folder):
            os.makedirs(os.path.join(folder, "control", "scripts"))
        self.packed(step(), make, {"work.py": WORK})
        with self.assertRaises(room_step.Stop):
            self.run_it()


class Scheduled(Case):
    """What the home run packs, and what filing makes of the answer: tests/test_home_schedule.py."""

    def job(self, does, claim=None, **env):
        def area(folder):
            os.makedirs(os.path.join(folder, "data"))
            with open(os.path.join(folder, "prompt.md"), "w", encoding="utf-8") as handle:
                handle.write("Say what moved.")
        self.packed({"schema": 1, "command": "schedule", "env": {"IN_SCHEDULE": "founders-brief", "IN_TIMEOUT_MINUTES": "30", **env}}, area,
                    {"schedule.py": does, "ensure-runner.sh": "#!/bin/bash\n[ \"$1\" = --bubblewrap ]\n"}, claim=claim or {**CLAIM, "feeds": {"reddit": {"client_id": "reddit-id-0123", "client_secret": "reddit-secret-0123"}}})

    ANSWERS = ("import json, os, sys\nassert sys.argv[1:] == ['run']\nt = os.environ['RUNNER_TEMP']\n"
               "json.dump({'env': dict(os.environ), 'claim': open(os.path.join(os.path.dirname(t), 'claim.json')).read(), 'files': sorted(os.path.relpath(os.path.join(a, f), t) for a, _d, fs in os.walk(t) for f in fs if 'control' not in a)}, "
               "open(os.path.join(os.path.dirname(t), 'seen.json'), 'w'))\nopen(os.path.join(t, 'schedule-out.tar'), 'w').write('the answer')\n")

    def test_claude_gets_its_token_and_neither_the_gateway_s_key_nor_the_forge(self):
        self.job(self.ANSWERS)
        done, files = self.run_it("schedule")
        self.assertEqual((done["command"], done["code"], files), ("schedule", 0, {"answer/schedule-out.tar": b"the answer"}))
        with open(os.path.join(self.temp, "seen.json"), encoding="utf-8") as handle:
            seen = json.load(handle)
        env = seen["env"]
        self.assertEqual((env["CLAUDE_CODE_OAUTH_TOKEN"], env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"], env["IN_SCHEDULE"], env["AGENT_RUN_PLACE"]), (TOKEN, "1", "founders-brief", "forge"))
        self.assertFalse(set(env) & {"SCHEDULE_GATEWAY_KEY", "WORK_GATEWAY_KEY", "RUN_START", "INPUT_START", "AGENT_BROKER_URL", "GITHUB_API_URL", "GITHUB_SERVER_URL"})
        self.assertFalse([name for name, value in env.items() if "forge-secret" in value])
        self.assertEqual(json.loads(seen["claim"]), {"chain": CLAIM["chain"]})
        self.assertLessEqual({"schedule-area/prompt.md", "agent-session/grant.json", "feed-credentials/reddit.json"}, set(seen["files"]))
        self.assertIn("::add-mask::reddit-secret-0123", self.log)

    def test_one_that_breaks_leaves_word(self):
        self.job("raise SystemExit(3)")
        done, files = self.run_it("schedule")
        self.assertEqual((done, files), ({"schema": 1, "command": "schedule", "code": 3, "work_sha256": done["work_sha256"]}, {}))

    def test_a_writer_s_names_and_another_s_file_are_refused(self):
        for file, more in (("schedule", {"IN_REPO": "site"}), ("work", {})):
            self.job("", **more)
            with self.assertRaises(room_work.Stop):
                self.run_it(file)
            shutil.rmtree(self.temp)
            os.makedirs(self.temp)


def git(folder, *argv):
    env = {"PATH": os.environ["PATH"], "HOME": folder, "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@x", "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@x", "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", *argv], cwd=folder, env=env, check=True, capture_output=True, text=True).stdout.strip()


class Tests(Case):
    """The real work.py: the verified commits come back onto the clone, and the repository's own command runs on them."""

    def setUp(self):
        super().setUp()
        self.repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.repo, True)
        git(self.repo, "init", "-q", "-b", "main")
        self.commit("check.py", "raise SystemExit(1)\n")

    def commit(self, name, text):
        with open(os.path.join(self.repo, name), "w", encoding="utf-8") as handle:
            handle.write(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", name)

    def ran(self, text):
        base = git(self.repo, "rev-parse", "HEAD")
        branch = "agent/issue-7"
        area = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, area, True)

        def make(folder):
            os.makedirs(folder)
            git(self.repo, "clone", "-q", "--no-checkout", "--no-local", self.repo, os.path.join(folder, "repo"))
            with open(os.path.join(folder, "test.json"), "w", encoding="utf-8") as handle:
                json.dump({"command": "python3 check.py && ! env | grep -i 'forge-secret\\|GRANT'", "minutes": 2, "checks": []}, handle)
        git(self.repo, "checkout", "-q", "-b", branch)
        self.commit("check.py", text)
        head = git(self.repo, "rev-parse", "HEAD")
        result = os.path.join(area, "result")
        os.makedirs(result)
        git(self.repo, "bundle", "create", os.path.join(result, "branch.bundle"), f"{base}..refs/heads/{branch}")
        git(self.repo, "checkout", "-q", "main")
        handoff.pack(result, os.path.join(area, "commits.tar"))
        with open(os.path.join(area, "commits.tar"), "rb") as handle:
            commits = handle.read()
        self.packed(step("tests", VERIFIED_HEAD=head, QA_ROWS=""), make, claim={"chain": CLAIM["chain"]}, beside={"commits": commits})
        done, files = self.run_it("tests")
        with open(os.path.join(self.temp, "answer.tar"), "wb") as handle:
            handle.write(files["answer/tests-out.tar"])
        with tarfile.open(os.path.join(self.temp, "answer.tar")) as archive:
            return done, json.loads(next(archive.extractfile(m).read() for m in archive if m.name.endswith("tests.json")))

    def test_green_and_red(self):
        done, found = self.ran("print('good')\n")
        self.assertEqual((done["code"], found["state"]), (0, "passed"), found)

    def test_red_is_a_result_too(self):
        done, found = self.ran("print('broken here'); raise SystemExit(4)\n")
        self.assertEqual((done["code"], found["state"], found["exit"]), (1, "failed", 4), found)
        self.assertIn("broken here", found["tail"])


class Place(unittest.TestCase):
    def test_its_own_process_knows_where_it_is_before_it_reads_the_configuration(self):
        import runpy
        for name in ("room_work.py", "room_step.py"):
            with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": ""}), mock.patch.object(sys, "argv", [name]), contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit):
                    runpy.run_path(os.path.join(ROOT, "scripts", name), run_name="__main__")
                self.assertEqual(os.environ["AGENT_RUN_PLACE"], "forge", name)


if __name__ == "__main__":
    unittest.main()
