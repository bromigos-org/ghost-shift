"""The home steps' workflow files (scripts/home_files.py): what is the same in each, what `Open` leaves, and how `Work` takes it."""

import http.server
import dataclasses
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "broker")]
import home_files  # noqa: E402
import runchain  # noqa: E402
from home_files import Home, Pass  # noqa: E402

SAMPLE = Home("work", "prepare", "Prepare", 30, (("Do it", "python3 scripts/x.py prepare\necho done"), ("Then", "true")),
              passes=(Pass("reads", ("forge_read",), env=("FORGE_READ_PASS_FILE", "OTHER_FILE")), Pass("ledger", ("ledger",), "", ("LEDGER_PASS_FILE",))), clone=True)
ALL = {"sample.yml": SAMPLE, **home_files.FILES}
NEEDS = "reads clone"           # the sample's: its ledger's pass may have nothing to be for


class Files(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(home_files.FILES, ALL))
        self.docs = {name: yaml.safe_load(home_files.text_of(name)) for name in ALL}

    def test_every_file_is_what_its_row_makes(self):
        if not os.path.isdir(os.path.join(ROOT, ".forgejo")):
            self.skipTest("another business's copy is given none of our forge's workflow files")
        texts = {path.name: path.read_text(encoding="utf-8") for path in pathlib.Path(home_files.FOLDER).glob("*.yml")}
        made = {name for name, text in texts.items() if "Made by scripts/home_files.py" in text}
        if not made:
            self.skipTest("a copy that starts nothing on a forge")          # that agents has them is held in test_this_business.py
        self.assertEqual(made, set(ALL) - {"sample.yml"}, "run `python3 scripts/home_files.py make`")
        for name in made:
            self.assertEqual(texts[name], home_files.text_of(name), name)

    def test_a_row_is_a_home_step_of_its_chain(self):
        for name, row in home_files.FILES.items():
            if name == "sample.yml":
                continue
            step = runchain.CHAINS[row.chain].steps[row.step]
            self.assertEqual((step.place, step.workflow), ("home", name))
            self.assertLessEqual(len(row.passes) + row.clone, runchain.MAX_HELD, name)
        self.assertEqual(home_files.MOST, runchain.MAX_HELD)

    def test_only_the_job_that_sees_nothing_of_a_model_s_may_say_who_it_is(self):
        for name, doc in self.docs.items():
            jobs = doc["jobs"]
            self.assertEqual([jobs[k]["name"] for k in jobs], ["Open", runchain.HOME_JOB], name)
            self.assertIs(jobs["open"]["enable-openid-connect"], True)
            self.assertEqual({k for k in jobs["work"]}, {"name", "needs", "runs-on", "timeout-minutes", "steps"}, name)
            self.assertEqual({k for k in jobs["open"]}, {"name", "if", "runs-on", "enable-openid-connect", "timeout-minutes", "steps"}, "no outputs: any run could read them")
            self.assertIn("github.actor == 'forge-engine'", jobs["open"]["if"])
            self.assertIn("vars.AGENTS_ENABLED == 'true'", jobs["open"]["if"], "off until it is switched on")
            self.assertFalse([s for j in jobs.values() for s in j["steps"] if "uses" in s], "no action: the pods don't reach where they come from")

    def test_on_the_runners_that_reach_the_broker(self):
        for name, doc in self.docs.items():
            self.assertEqual([doc["jobs"][job]["runs-on"] for job in ("open", "work")], ["engine-open", "engine-home"], name)

    def test_the_chain_is_taken_before_anything_else_is_there(self):
        for name, doc in self.docs.items():
            steps = doc["jobs"]["work"]["steps"]
            self.assertIn("/v1/chain/take", steps[0]["run"], name)
            self.assertNotIn("scripts/", steps[0]["run"])
            self.assertEqual([i for i, s in enumerate(steps) if "/v1/chain/take" in s["run"]], [0])
            self.assertEqual(sum("${{ github.token }}" in json.dumps(s) for s in steps), 1, "the job's token goes to the checkout alone")

    def test_a_run_s_inputs_are_never_text_of_a_command(self):
        for name, doc in self.docs.items():
            for job in doc["jobs"].values():
                for step in job["steps"]:
                    self.assertNotIn("${{", step["run"], name)

    def test_each_pass_has_a_name_of_its_own(self):
        row, one = ALL["sample.yml"], home_files.Pass
        for passes, clone in (((one("a", ("forge_read",)), one("a", ("forge_issue",))), False), ((one("clone", ("forge_read",)),), False), ((one("clone", ("forge_read",)),), True),
                              (tuple(one(f"p{n}", ("forge_read",)) for n in range(home_files.MOST)), True)):
            with mock.patch.dict(home_files.FILES, {"sample.yml": dataclasses.replace(row, passes=passes, clone=clone)}), self.assertRaises(ValueError):
                home_files.text_of("sample.yml")

    def test_the_commands_find_their_passes(self):
        run = self.docs["sample.yml"]["jobs"]["work"]["steps"][2]["run"]
        for line in ('FORGE_READ_PASS_FILE="$RUNNER_TEMP/ledger-pass-reads/pass"', 'OTHER_FILE="$RUNNER_TEMP/ledger-pass-reads/pass"', 'LEDGER_PASS_FILE="$RUNNER_TEMP/ledger-pass/pass"'):
            self.assertIn(f"export {line}\n", run)
        self.assertTrue(run.rstrip().endswith("python3 scripts/x.py prepare\necho done"))


class Broker(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.asked.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        status, answer = self.server.answers.pop(0)
        raw = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_args):
        pass


class Take(unittest.TestCase):
    """The first step of `Work`, run as it is in the file."""
    def take(self, *answers):
        server = http.server.HTTPServer(("127.0.0.1", 0), Broker)
        server.asked, server.answers = [], list(answers)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        temp = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, temp, True)
        with mock.patch.dict(home_files.FILES, ALL):
            doc = yaml.safe_load(home_files.text_of("sample.yml"))
        step = doc["jobs"]["work"]["steps"][0]
        self.assertEqual((doc["env"]["AGENT_BROKER_URL"], doc["env"]["AGENT_RUN_PLACE"], step["env"]), (home_files.BROKER, "forge", {"RUN_NEEDS": NEEDS}))
        env = {"PATH": os.environ["PATH"], "RUNNER_TEMP": temp, "RUN_START": "st-" + "a" * 32, "RUN_STEP": "prepare", "RUN_TRY": "1", **step["env"], "GITHUB_RUN_ID": "7", "GITHUB_RUN_ATTEMPT": "1",
               "ACTIONS_RUNTIME_TOKEN": "job-token", "AGENT_BROKER_URL": f"http://127.0.0.1:{server.server_address[1]}", "http_proxy": "http://127.0.0.1:1"}
        done = subprocess.run(["bash", "-e", "-c", step["run"].replace("(2, 5,", "(0, 0,")], env=env, capture_output=True, text=True, timeout=60)
        return done, temp, server.asked

    GOOD = {"grant": "g" * 43, "files_url": "http://b:8093/v1/run/files", "words": {}, "steps": {}, "held": {"clone": "c1", "ledger": "l1", "reads": "r1"}}

    def test_what_was_left_goes_into_files_of_this_user_alone(self):
        done, temp, asked = self.take((503, {}), (200, self.GOOD))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(asked[1], ("/v1/chain/take", {"schema": 1, "start": "st-" + "a" * 32, "step": "prepare", "try": "1", "run_id": "7", "run_attempt": "1", "job_token": "job-token"}))
        for path, value in (("clone/token", "c1"), ("ledger-pass/pass", "l1"), ("ledger-pass-reads/pass", "r1")):
            with open(os.path.join(temp, path), encoding="utf-8") as handle:
                self.assertEqual(handle.read(), value)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(temp, path)).st_mode), 0o600)
        with open(os.path.join(temp, "chain", "take.json"), encoding="utf-8") as handle:
            self.assertEqual(set(json.load(handle)), set(self.GOOD) - {"held"})
        seen = re.sub(r"::add-mask::.*", "", done.stdout + done.stderr)
        self.assertFalse([v for v in ("c1", "l1", "r1", "g" * 43) if v in seen])

    def test_a_run_left_too_little_ends_before_its_checkout(self):
        for held in ({}, {"clone": "c1"}, {"clone": "c1", "reads": ""}):
            done, temp, _asked = self.take((200, {**self.GOOD, "held": held}))
            self.assertEqual((done.returncode, os.listdir(temp)), (1, []), held)
            self.assertIn("was left no reads" if held else "was left no reads, clone", done.stderr)
        done, _temp, _asked = self.take((200, {**self.GOOD, "held": {"clone": "c1", "reads": "r1"}}))
        self.assertEqual(done.returncode, 0, "a ledger's pass may have nothing to be for")

    def test_a_no_ends_the_run_at_once(self):
        done, temp, asked = self.take((403, {"error": "not_held"}))
        self.assertEqual((done.returncode, len(asked), os.listdir(temp)), (1, 1, []))
        self.assertIn("::error::", done.stderr)


class Checkout(unittest.TestCase):
    def test_the_run_s_own_commit_without_an_action(self):
        temp = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, temp, True)
        repo, there = os.path.join(temp, "o", "r.git"), os.path.join(temp, "there")
        os.makedirs(there)
        env = {"PATH": os.environ["PATH"], "HOME": temp, "GIT_CONFIG_NOSYSTEM": "1"}
        git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a], env=env, check=True, capture_output=True, text=True, cwd=repo).stdout.strip()  # noqa: E731
        os.makedirs(repo)
        git("init", "-q", "-b", "main", ".")
        git("commit", "-q", "--allow-empty", "-m", "one")
        first = git("rev-parse", "HEAD")
        for n in range(60):                 # the branch moved on while the run waited for its machine
            git("commit", "-q", "--allow-empty", "-m", f"more {n}")
        git("config", "uploadpack.allowAnySHA1InWant", "true")          # as Forgejo keeps every repository
        for sha, code in ((first, 0), ("f" * 40, 128)):
            done = subprocess.run(["bash", "-c", home_files.CHECKOUT], cwd=tempfile.mkdtemp(dir=there), capture_output=True, text=True,
                                  env={**env, "TOKEN": "t", "FORGE_INTERNAL_URL": "file://" + temp, "GITHUB_REPOSITORY": "o/r", "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": sha})
            self.assertEqual(done.returncode, code, done.stderr)


class Open(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.temp, True)
        self.asked, self.held, self.no = [], [], {}
        import run_chain
        import ledger_pass
        self.enterContext(mock.patch.dict(os.environ, {"RUNNER_TEMP": self.temp, "RUN_STEP": "prepare", "AGENT_BROKER_URL": home_files.BROKER}))
        self.enterContext(mock.patch.dict(home_files.FILES, ALL))
        # Tokens as the forge signs them: one run's of one second are the same text.
        self.clock, self.tokens = 1000.0, []
        self.enterContext(mock.patch.object(home_files, "time", mock.Mock(sleep=lambda seconds: setattr(self, "clock", self.clock + seconds))))
        from agentlib import brokerclient
        self.enterContext(mock.patch.object(brokerclient, "identity_token", lambda _broker: f"signed at {int(self.clock)}"))
        self.enterContext(mock.patch.object(brokerclient, "post", self.ask))
        self.enterContext(mock.patch.object(run_chain, "main", self.chain))
        self.moved = self.enterContext(mock.patch.object(ledger_pass, "moved", return_value=[]))
        from agentlib import config
        self.sources = {"runs": "store"}
        self.enterContext(mock.patch.object(config, "load", lambda: mock.Mock(ledger_sources=self.sources, control_repo="agents")))
        self.enterContext(mock.patch("builtins.print"))

    def ask(self, broker, route, token, body, wait_for):
        self.tokens.append(token())
        self.assertEqual((broker, wait_for), (home_files.BROKER, home_files.PATIENCE))
        self.asked.append((route, body))
        if route in self.no:
            return self.no[route], {}
        return 200, {"token": "clone-token"} if route == home_files.CLONE_ROUTE else {"pass": f"{len(self.asked)}" * 43}

    def chain(self, argv):
        self.assertEqual(argv[0], "open")
        self.tokens.append(f"signed at {int(self.clock)}")
        self.assertEqual(stat.S_IMODE(os.stat(argv[1]).st_mode), 0o600)
        with open(argv[1], encoding="utf-8") as handle:
            self.held.append(json.load(handle))
        return 0

    def test_the_passes_of_the_row_and_the_ticket_is_the_chain_s_to_say(self):
        self.assertEqual(home_files.main(["open", "sample.yml"]), 0)
        self.assertEqual(self.held, [{"reads": "1" * 43, "ledger": "2" * 43, "clone": "clone-token"}])
        self.assertEqual(self.asked, [(home_files.PASS_ROUTE, {"schema": 1, "kinds": ["forge_read"], "scope": "chain"}),
                                      (home_files.PASS_ROUTE, {"schema": 1, "kinds": ["ledger"], "scope": None}), (home_files.CLONE_ROUTE, {"schema": 1})])
        self.assertEqual(os.listdir(self.temp), [], "the file with them is gone")
        self.assertEqual((len(self.tokens), len(set(self.tokens))), (4, 4), "the broker takes a token once, and two of one second are one")

    def test_what_nothing_needs_is_not_asked_for(self):
        self.sources.clear()
        rows = {"moved.yml": Home("work", "prepare", "x", 5, (), passes=(Pass("reads", ("forge_read",), "moved"), Pass("tickets", ("forge_issue",), "control"), Pass("ledger", ("ledger",), "")))}
        with mock.patch.dict(home_files.FILES, rows):
            home_files.main(["open", "moved.yml"])
            self.assertEqual((self.held, self.asked), ([{}], []))
            self.moved.side_effect = lambda names: ["app", "agents"] if names is None else [names]
            home_files.main(["open", "moved.yml"])
        self.assertEqual([body["scope"]["repos"] for _route, body in self.asked], [["app", "agents"], ["agents"]])

    def test_without_one_the_run_fails_and_leaves_nothing(self):
        for route, status in ((home_files.PASS_ROUTE, 403), (home_files.CLONE_ROUTE, 409), (home_files.CLONE_ROUTE, 503)):
            self.no = {route: status}
            with self.assertRaises(SystemExit) as ended:
                home_files.main(["open", "sample.yml"])
            self.assertIn("::error::", str(ended.exception))
            self.assertEqual((self.held, os.listdir(self.temp)), ([], []))

    def test_a_run_of_another_step_is_not_this_file_s(self):
        with mock.patch.dict(os.environ, {"RUN_STEP": "finish"}), self.assertRaises(SystemExit):
            home_files.main(["open", "sample.yml"])
        self.assertEqual(self.asked, [])


if __name__ == "__main__":
    unittest.main()
