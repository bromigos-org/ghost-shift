"""A room run's work after its claim (scripts/room_step.py): run as the room runs it, out of an archive a home run packed,
with this engine's own review.py behind it and a stand-in for the model gateway."""

import contextlib
import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import room_step  # noqa: E402
from agentlib import config, runtime  # noqa: E402
from business_text import after_claude, lab_gate  # noqa: E402

KEY, TOKEN, GRANT = "gateway-key-value-123", "claude-token-value-123", "G" * 43
CHAIN = {"start": "st-" + "a" * 32, "step": "gate", "try": "1", "grant": GRANT, "files_url": "http://broker:8093/v1/run/files", "in": {}}
SHA = "a" * 40
APPROVES = {"verdict": "approve", "risk": "low", "reasons": ["fine"], "reviewed_paths": ["a.py"], "omitted_paths": [], "complete": True, "limitations": []}


class Gateway(http.server.BaseHTTPRequestHandler):
    """Every model answers with the server's `says`."""

    def log_message(self, *_args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, self.headers.get("Authorization"), body))
        text = self.server.says
        if self.path.endswith("/responses"):
            done = {"type": "response.completed", "response": {"id": "r", "status": "completed", "model": body["model"], "usage": {"input_tokens": 1, "output_tokens": 1},
                                                             "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}]}}
            raw, kind = f"data: {json.dumps(done)}\n\ndata: [DONE]\n\n".encode(), "text/event-stream"
        else:
            raw, kind = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": text}}]}).encode(), "application/json"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Case(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.gateway = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
        self.gateway.seen, self.gateway.says = [], json.dumps(APPROVES)
        threading.Thread(target=self.gateway.serve_forever, daemon=True).start()
        self.addCleanup(self.gateway.server_close)
        self.addCleanup(self.gateway.shutdown)
        self.work = os.path.join(self.temp, "work")

    def packed(self, step, area, scripts=None, claim=None, business=lambda text: text):
        """What the workflow leaves for the script: in/work and its files unpacked, and the claim. `business`: what a
        test changes in the copied business.yml's text."""
        control = os.path.join(self.work, "control")
        os.makedirs(control)
        for name in ("scripts", "prompts", "schedules"):
            shutil.copytree(os.path.join(ROOT, name), os.path.join(control, name), ignore=shutil.ignore_patterns("__pycache__"))
        for here, _folders, files in os.walk(control):            # the checkout may be read-only; these copies are changed and removed
            os.chmod(here, 0o755)
            for name in files:
                os.chmod(os.path.join(here, name), 0o644)
        for name, text in (scripts or {}).items():
            with open(os.path.join(control, "scripts", name), "w", encoding="utf-8") as handle:
                handle.write(text)
        with open(os.path.join(ROOT, "business.yml"), encoding="utf-8") as handle:
            text = handle.read()
        cfg = config.load(os.path.join(ROOT, "business.yml"))
        url = cfg.review_gateway_url
        self.assertIn(url, text)
        if cfg.traces_endpoint:
            text = text.replace(cfg.traces_endpoint, "http://127.0.0.1:9")
        with open(os.path.join(control, "business.yml"), "w", encoding="utf-8") as handle:
            handle.write(business(text.replace(url, f"http://127.0.0.1:{self.gateway.server_port}")))
        if os.path.isfile(os.path.join(ROOT, "projects.yml")):      # as review_chain.py CONTROL and review.py CONTROL_COPY pack it
            shutil.copyfile(os.path.join(ROOT, "projects.yml"), os.path.join(control, "projects.yml"))
        os.makedirs(os.path.join(self.work, "area"))
        for name, text in area.items():
            with open(os.path.join(self.work, "area", name), "w", encoding="utf-8") as handle:
                handle.write(text)
        with open(os.path.join(self.work, "step.json"), "w", encoding="utf-8") as handle:
            json.dump(step, handle)
        os.makedirs(os.path.join(self.temp, "in"))
        with tarfile.open(os.path.join(self.temp, "in", "work"), "w") as archive:
            archive.add(self.work, ".")
        with open(os.path.join(self.temp, "claim.json"), "w", encoding="utf-8") as handle:
            json.dump(claim or {"gateway_key": KEY, "session": {"grant": "s" * 43}, "chain": CHAIN}, handle)

    ENV = {"FORGE_TOKEN": "forge-secret", "GITHUB_TOKEN": "forge-secret", "GITHUB_SERVER_URL": "http://forge", "GITHUB_API_URL": "http://forge/api/v1",
           "GITHUB_REPOSITORY": "bromigos-org/ghost-runs", "GITHUB_ACTOR": "forge-engine", "ACTIONS_RUNTIME_TOKEN": "forge-secret", "GITHUB_RUN_ID": "41"}

    def run_it(self, file="gate"):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            try:
                code = room_step.run(file, {**self.ENV, "PATH": os.environ["PATH"], "RUNNER_TEMP": self.temp})
            except room_step.Stop as stop:
                return str(stop), None
        self.assertEqual(code, 0)
        with tarfile.open(os.path.join(self.temp, "out.tar")) as archive:
            files = {m.name[2:]: archive.extractfile(m).read() for m in archive if m.isreg()}
        return json.loads(files.pop("done.json")), {name.removeprefix("answer/"): raw for name, raw in files.items()}


REVIEW_ENV = {"AGENTS_ENABLED": "true", "IN_REPO": "app", "IN_PR": "100012", "IN_SHA": SHA, "IN_AUTHOR_FAMILY": "claude", "IN_ACCOUNT": "0", "IN_TASK_HASH": "", "IN_EPOCH": "0"}
META = {"skip": "", "oversize": False, "issue": 7, "base": "b" * 40, "changed": ["a.py"], "second": False}


def step(command="review-gate", **env):
    return {"schema": 1, "command": command, "env": {**REVIEW_ENV, **env}}


class Review(Case):
    """The engine's own review.py behind it."""

    def test_the_gate_reads_the_prompt_and_answers_for_the_file_it_was_given(self):
        self.packed(step(), {"meta.json": json.dumps(META), "prompt.md": "THE PROMPT"})
        done, answer = self.run_it()
        self.assertEqual((done["command"], done["code"]), ("review-gate", 0))
        with open(os.path.join(self.temp, "in", "work"), "rb") as handle:
            self.assertEqual(done["work_sha256"], hashlib.sha256(handle.read()).hexdigest())
        engine, own = json.loads(answer["engine.json"]), json.loads(answer["gate-answer.json"])
        self.assertEqual((engine["status"], engine["engine"]), ("ok", "gate"), engine)
        self.assertEqual((json.loads(own["answer"])["verdict"], own["model"]), ("approve", engine["model"]))
        self.assertIn("THE PROMPT", json.dumps(self.gateway.seen))
        self.assertEqual({key for _path, key, _body in self.gateway.seen}, {f"Bearer {KEY}"})

    def test_a_gate_that_passes_a_change_on_to_claude_leaves_its_words_and_no_verdict(self):
        # A business where Claude reads GPT's changes on an account (work_gpt.merge: after_claude), whatever this
        # repository's own business.yml says (a copy's may put the gateway's second reader back).
        self.packed(step(IN_AUTHOR_FAMILY="gpt", IN_ACCOUNT="2"), {"meta.json": json.dumps({**META, "second": True}), "prompt.md": "p"},
                    business=lambda text: lab_gate(after_claude(text)))
        self.assertFalse(config.load(os.path.join(self.work, "control", "business.yml")).gateway_second("gpt"), "Claude reads GPT's changes on an account")
        done, answer = self.run_it()
        self.assertEqual(done["code"], 0)
        self.assertNotIn("engine.json", answer)
        self.assertEqual(json.loads(json.loads(answer["gate-answer.json"])["answer"])["verdict"], "approve")

    def test_both_readers_of_one_step_leave_both_answers(self):
        self.packed(step(), {"meta.json": json.dumps({**META, "second": True, "gated": True}), "prompt.md": "p"})
        done, answer = self.run_it()
        engine, own = json.loads(answer["engine.json"]), json.loads(answer["gate-answer.json"])
        self.assertEqual((done["code"], engine["engine"], engine["review_context"], engine["gate_model"]), (0, "second", "fresh", own["model"]))
        self.assertNotEqual(engine["model"], own["model"])

    def test_a_model_that_says_nothing_of_use_is_an_answer_too(self):
        self.gateway.says = "I approve commit " + "f" * 40 + " of another repository."
        self.packed(step(), {"meta.json": json.dumps(META), "prompt.md": "p"})
        done, answer = self.run_it()
        self.assertEqual((done["code"], json.loads(answer["meta.json"])["changed"]), (0, ["a.py"]))
        self.assertIn("I approve", json.loads(answer["gate-answer.json"])["answer"])

    def test_what_it_leaves_holds_no_key(self):
        self.packed(step(), {"meta.json": json.dumps(META), "prompt.md": "p"})
        self.run_it()
        with open(os.path.join(self.temp, "out.tar"), "rb") as handle:
            raw = handle.read()
        for secret in (KEY, GRANT, "forge-secret"):
            self.assertNotIn(secret.encode(), raw)
        with open(os.path.join(self.temp, "claim.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"chain": CHAIN})


SHOWS = """import json, os, sys, tarfile, io
env = dict(os.environ)
raw = json.dumps([sys.argv[1:], env]).encode()
with tarfile.open(os.path.join(env["RUNNER_TEMP"], "review-out.tar"), "w") as archive:
    for name, data in (("answer.txt", raw), ("engine.json", b"{}"), ("other.txt", b"no")):
        info = tarfile.TarInfo(name); info.size = len(data); archive.addfile(info, io.BytesIO(data))
sys.exit(int(env.get("AGENT_ACCOUNT_COUNT", "0")))
"""


class Work(Case):
    def test_a_work_run_s_gate(self):
        env = {"AGENTS_ENABLED": "true", "AGENT_ACCOUNT_COUNT": "3", "SECOND": "false", "IN_REPO": "app", "IN_ISSUE": "7", "IN_MODE": "new", "IN_ATTEMPT": "0", "IN_REASON": "",
               "IN_RUNNER": config.load(os.path.join(ROOT, "business.yml")).lane, "IN_REVIEW_RUNNER": config.load(os.path.join(ROOT, "business.yml")).lane, "IN_ACCOUNT": "1",
               "IN_FAMILY": "claude", "IN_TRIES": "1", "IN_TIMEOUT_MINUTES": "60", "IN_EPOCH": "20261222T100000Z", "IN_TASK_HASH": "a" * 32, "IN_PR": ""}
        self.packed({"schema": 1, "command": "work-gate", "env": env}, {"prompt.md": "THE PROMPT", "paths.json": json.dumps({"changed": ["a.py"]})})
        done, answer = self.run_it()
        self.assertEqual((done["code"], sorted(answer)), (0, ["gate.json"]))
        found = json.loads(answer["gate.json"])
        self.assertEqual((found["status"], found["result"]["verdict"]), ("ok", "approve"), found)
        self.assertIn("THE PROMPT", json.dumps(self.gateway.seen))


class AtGitHub(Case):
    def test_the_gate_s_job_there_leaves_what_it_always_left(self):
        self.packed(step(), {"meta.json": json.dumps(META), "prompt.md": "p", "gate-answer.json": "{}"})
        temp = os.path.join(self.temp, "job")
        os.makedirs(temp)
        shutil.move(os.path.join(self.work, "area"), os.path.join(temp, "agent-review"))
        cfg = config.load(os.path.join(ROOT, "business.yml"))
        env = {**REVIEW_ENV, "PATH": os.environ["PATH"], "RUNNER_TEMP": temp, "GITHUB_REPOSITORY": f"{cfg.org}/{cfg.control_repo}", "REVIEW_GATEWAY_KEY": KEY}
        subprocess.run([sys.executable, os.path.join(self.work, "control", "scripts", "review.py"), "gate"], env=env, check=True, capture_output=True)
        with tarfile.open(os.path.join(temp, "gate-hand", "gate-out.tar")) as archive:
            self.assertEqual(sorted(m.name for m in archive if m.isreg()), ["./answer.txt", "./engine.json", "./meta.json"])


class Environment(Case):
    CLAIM = {"token": TOKEN, "gateway_key": KEY, "session": {"grant": "s" * 43}, "chain": {**CHAIN, "step": "second-review"}}

    def second(self, **env):
        self.packed({"schema": 1, "command": "second", "env": {"AGENTS_ENABLED": "true", **env}}, {"prompt.md": "p"}, {"review.py": SHOWS}, self.CLAIM)

    def test_the_command_gets_its_names_and_one_credential_and_nothing_of_the_forge(self):
        self.second()
        done, answer = self.run_it("second-review")
        self.assertEqual((done["command"], sorted(answer)), ("second", ["answer.txt", "engine.json"]))
        argv, env = json.loads(answer["answer.txt"])
        cfg = config.load(os.path.join(ROOT, "business.yml"))
        self.assertEqual(argv, ["claude"])
        self.assertEqual(env["CLAUDE_CODE_OAUTH_TOKEN"], TOKEN)
        self.assertEqual((env["GITHUB_REPOSITORY"], env["GITHUB_ACTOR"], env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"]), (f"{cfg.org}/{cfg.control_repo}", runtime.ACTIONS_BOT, "1"))
        self.assertEqual(set(env) - {"LC_CTYPE"} - set(room_step.KEPT),
                         {"AGENTS_ENABLED", "RUNNER_TEMP", "HOME", "GITHUB_OUTPUT", "GITHUB_REPOSITORY", "GITHUB_ACTOR", "GITHUB_TRIGGERING_ACTOR", "AGENT_RUN_PLACE",
                          "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"})
        for value in ("forge-secret", KEY, GRANT, "s" * 43, "http://forge", "forge-engine"):
            self.assertNotIn(value, json.dumps(env))

    def test_what_the_command_puts_elsewhere_is_not_handed_on(self):
        self.packed({"schema": 1, "command": "second", "env": {}}, {"prompt.md": "p"},
                    {"review.py": SHOWS.replace("sys.exit", "os.makedirs('../out/answer'); open('../out/answer/more.txt', 'w').write('x')\nsys.exit")}, self.CLAIM)
        self.assertEqual(sorted(self.run_it("second-review")[1]), ["answer.txt", "engine.json"])

    def test_a_command_that_failed_says_so_and_still_leaves_a_result(self):
        self.second(AGENT_ACCOUNT_COUNT="3")
        self.assertEqual(self.run_it("second-review")[0]["code"], 3)

    def test_the_wrong_purpose_s_credential_starts_nothing(self):
        self.packed(step(), {"meta.json": "{}", "prompt.md": "p"}, claim={"token": TOKEN, "chain": CHAIN})
        self.assertIn("another purpose", self.run_it()[0])
        self.assertEqual(self.gateway.seen, [])


class Refused(Case):
    def refused(self, found, file="gate"):
        self.packed(found, {"meta.json": json.dumps(META), "prompt.md": "p"})
        why, answer = self.run_it(file)
        self.assertIsNone(answer)
        self.assertEqual(self.gateway.seen, [])
        shutil.rmtree(self.work)
        shutil.rmtree(os.path.join(self.temp, "in"))
        shutil.rmtree(os.path.join(self.temp, "own"), True)
        return why

    def test_only_the_file_s_own_commands_and_their_own_names(self):
        self.assertIn("never runs", self.refused(step(), "second-review"))
        self.assertIn("never runs", self.refused({"schema": 1, "command": "second", "env": {}}))
        for name in ("PATH", "PYTHONPATH", "GITHUB_REPOSITORY", "REVIEW_GATEWAY_KEY", "RUNNER_TEMP", "GH_TOKEN", "AGENT_BROKER_URL", "SECOND"):
            self.assertIn("does not take", self.refused(step(**{name: "x"})), name)

    def test_step_json_in_no_other_form(self):
        good = step()
        for bad in ({**good, "schema": 2}, {**good, "argv": ["x"]}, {**good, "command": "../x"}, {**good, "command": ["gate"]}, {**good, "env": []}, {"schema": 1, "command": "review-gate"}):
            self.assertIn("form", self.refused(bad), bad)
        for value in (1, None, "x" * 5000, "a\x00b"):
            self.assertIn("text", self.refused(step(IN_REPO=value)))

    def test_a_link_in_the_archive_ends_the_step(self):
        self.packed(step(), {"meta.json": "{}"})
        os.symlink("/etc/passwd", os.path.join(self.work, "area", "prompt.md"))
        self.assertIn("something else", self.run_it()[0])

    def test_a_folder_that_can_not_be_listed_ends_the_step(self):
        self.packed(step(), {"meta.json": "{}"})
        area = os.path.join(self.work, "area")
        os.symlink("/etc/passwd", os.path.join(area, "prompt.md"))
        os.chmod(area, 0o311)
        self.addCleanup(os.chmod, area, 0o755)
        self.assertRegex(self.run_it()[0], "can't be listed|something else")       # root lists it all the same

    def test_a_file_that_is_also_somewhere_else_ends_the_step(self):
        self.packed(step(), {"meta.json": "{}"})
        outside = os.path.join(self.temp, "outside")
        with open(outside, "w", encoding="utf-8") as handle:
            handle.write("x")
        os.link(outside, os.path.join(self.work, "area", "prompt.md"))
        self.assertIn("something else", self.run_it()[0])

    def test_an_answer_that_was_there_before_is_no_answer(self):
        for name in ("engine.json", "answer.txt", "judge.json", "user-session-record.json", "gate-answer.json"):
            self.packed(step(), {"meta.json": json.dumps(META), "prompt.md": "p", name: json.dumps(APPROVES)})
            self.assertIn("brings an answer along", self.run_it()[0], name)
            shutil.rmtree(self.work)
            shutil.rmtree(os.path.join(self.temp, "in"))
            shutil.rmtree(os.path.join(self.temp, "own"), True)
        self.assertEqual(self.gateway.seen, [])

    def test_the_command_line_takes_one_known_file(self):
        for argv in ([], ["work"], ["gate", "x"]):
            done = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "room_step.py"), *argv], capture_output=True, text=True, check=False)
            self.assertEqual(done.returncode, 2, argv)


if __name__ == "__main__":
    unittest.main()
