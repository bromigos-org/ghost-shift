"""Where a model's job gets its Claude token: `accounts.source` in
business.yml, the trusted job's step that gets a one-time ticket from the
account broker (scripts/account_ticket.py), the model job's step that
exchanges it (scripts/account_token.py), and the tick's check of the
broker's address.

GitHub's identity-token endpoint is a stand-in function; the broker is a
stand-in HTTP server on 127.0.0.1."""

import contextlib
import io
import json
import os
import re
import stat
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import fake_github as fx
from fake_github import own_business, own_policy  # noqa: F401  (this repository's files, for what any business's hold)

import account_ticket
import account_token
import plan
from agentlib import brokerclient, config

IDENTITY = "aGVhZGVy.Y2xhaW1z.c2lnbmF0dXJl"
ACCOUNT = "claude-token-" + "t" * 40
TICKET = "T1cket_-" + "k" * 35
REQUEST_TOKEN = "runner-request-token"
REQUEST_URL = "https://runner.example.invalid/idtoken?api-version=2.0"


class AccountsSource(unittest.TestCase):
    def test_the_broker_is_the_default(self):
        self.assertEqual(config.parse(fx.BUSINESS).accounts_source, "broker")

    def test_both_sources_load(self):
        for source in ("broker", "github-secrets"):
            self.assertEqual(config.parse(fx.BUSINESS + f"\naccounts:\n  source: {source}\n").accounts_source, source)

    def test_anything_else_is_refused(self):
        for block in ("accounts:\n  source: vault\n", "accounts:\n  source: \"\"\n", "accounts:\n  source: broker\n  url: http://x\n", "accounts: broker\n",
                      "accounts:\n  source: Broker\n"):
            with self.assertRaises(config.ConfigError, msg=block):
                config.parse(fx.BUSINESS + "\n" + block)

    def test_this_repository_names_a_source(self):
        self.assertIn(own_business().accounts_source, config.ACCOUNT_SOURCES)


class TicketJobNeedsNothingInstalled(unittest.TestCase):
    """A ticket job's machine can ask GitHub for identity tokens, so nothing
    is installed on it: the runner check only looks, and the ticket step
    needs no time zone data (the one thing the other jobs may install). The
    tick's job can ask for identity tokens too, and it does need time zone
    data: its check looks for it, and fails instead of installing it."""

    SCRIPT = os.path.join(config.repo_root(), "scripts", "ensure-runner.sh")

    def run_check(self, *args, with_python=True, time_zones=False):
        with tempfile.TemporaryDirectory() as directory:
            marker = os.path.join(directory, "installed")
            for tool in ("sudo", "apt-get", "apt", "pip", "pip3"):
                path = os.path.join(directory, tool)
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(f"#!/bin/sh\necho \"$0 $*\" >> {marker}\nexit 0\n")
                os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
            if with_python:
                # A python3 that has no time zone data: what a bare runner image looks like.
                path = os.path.join(directory, "python3")
                with open(path, "w", encoding="utf-8") as handle:
                    missing = "" if time_zones else 'case "$*" in *zoneinfo*) exit 1 ;; esac\n'
                    handle.write(f'#!/bin/sh\n{missing}exec /usr/bin/env -i PATH=/usr/bin:/bin python3 "$@"\n')
                os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
            done = subprocess.run(["/bin/bash", self.SCRIPT, *args], env={"PATH": directory}, capture_output=True, text=True)
            return done.returncode, done.stdout + done.stderr, os.path.exists(marker)

    def test_check_only_installs_nothing_even_without_time_zone_data(self):
        code, said, installed = self.run_check("--check-only")
        self.assertEqual((code, installed), (0, False), said)

    def test_the_ordinary_mode_would_have_installed(self):
        code, said, installed = self.run_check()
        self.assertTrue(installed, "this is why ticket jobs use --check-only")

    def test_check_only_fails_clearly_when_python_is_missing(self):
        code, said, installed = self.run_check("--check-only", with_python=False)
        self.assertEqual((code, installed), (1, False))
        self.assertIn("python3 is missing", said)

    def test_an_unknown_argument_is_refused(self):
        code, said, installed = self.run_check("--install-everything")
        self.assertEqual((code, installed), (2, False))
        # One mode at a time: a second argument cannot switch the installing back on.
        for arguments in (("--no-install", ""), ("--check-only", "--no-install"), ("--no-install", "--check-only"), ("", "--no-install")):
            code, said, installed = self.run_check(*arguments)
            self.assertEqual((code, installed), (2, False), arguments)

    def test_no_install_fails_clearly_instead_of_installing_time_zone_data(self):
        """The tick's job: it needs time zone data, and nothing is installed
        on a machine that can ask for identity tokens. So a runner image
        without it stops the job at this step, with what to do."""
        code, said, installed = self.run_check("--no-install")
        self.assertEqual((code, installed), (1, False), said)
        self.assertIn("::error::this runner has no time zone data, and nothing is installed in this job", said)
        self.assertIn("add the tzdata package to the runner image", said)
        self.assertNotIn("installing tzdata", said)

    def test_no_install_passes_on_an_image_that_has_time_zone_data(self):
        code, said, installed = self.run_check("--no-install", time_zones=True)
        self.assertEqual((code, installed, said), (0, False, ""))
        # The ordinary mode has nothing to install there either.
        self.assertEqual(self.run_check(time_zones=True), (0, "", False))

    def test_no_install_fails_clearly_when_python_is_missing(self):
        code, said, installed = self.run_check("--no-install", with_python=False)
        self.assertEqual((code, installed), (1, False))
        self.assertIn("python3 is missing", said)

    def test_nothing_is_installed_unless_no_mode_was_asked_for(self):
        """Every line of the script that could install or become root comes
        after the two modes have ended, and only the plain mode reaches it."""
        with open(self.SCRIPT, encoding="utf-8") as handle:
            lines = [line for line in handle.read().splitlines() if not line.lstrip().startswith("#")]
        risky = [index for index, line in enumerate(lines) if re.search(r"\b(sudo|apt-get|apt|pip3?|curl|wget|dpkg)\b", line.split("echo ", 1)[0])]
        self.assertEqual(len(risky), 4, [lines[index] for index in risky])
        ended = {mode: next(index for index, line in enumerate(lines) if f'"${mode}" = 1' in line) for mode in ("check_only", "no_install")}
        self.assertLess(max(ended.values()), min(risky))
        for mode, at in ended.items():
            self.assertIn("exit", " ".join(lines[at:at + 4]), mode)
        # The last two install bubblewrap, only in the mode that asks for it.
        guard = next(index for index, line in enumerate(lines) if '"$bubblewrap" = 1' in line)
        self.assertLess(guard, min(risky[2:]))
        self.assertIn("bubblewrap", lines[risky[3]])

    def test_bubblewrap_is_installed_only_when_asked_for_and_missing(self):
        code, said, installed = self.run_check("--bubblewrap", time_zones=True)
        self.assertEqual((code, installed), (0, True), said)
        self.assertIn("installing it", said)
        for mode in ("--check-only", "--no-install"):
            code, said, installed = self.run_check(mode, time_zones=True)
            self.assertEqual((code, installed), (0, False), (mode, said))
        self.assertEqual(self.run_check(time_zones=True), (0, "", False), "the ordinary mode does not install it")

    def test_the_ticket_step_loads_business_yml_without_time_zone_data(self):
        text = fx.BUSINESS.replace("timezone: America/Los_Angeles", "timezone: Nowhere/At_All")
        self.assertIn("Nowhere/At_All", text)
        with self.assertRaises(config.ConfigError):
            config.parse(text)
        cfg = config.parse(text, need_timezone=False)
        self.assertEqual(cfg.accounts_source, "broker")
        # And the ticket script asks for exactly that.
        calls = []
        real = config.load

        def load(path=None, need_timezone=True):
            calls.append(need_timezone)
            return real(path, need_timezone=need_timezone)

        with mock.patch.object(account_ticket.config, "load", load), mock.patch.dict(os.environ, {"AGENTS_ENABLED": "false"}), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            account_ticket.main()
        self.assertEqual(calls, [False])


class Broker:
    """A stand-in for the account broker: answers what the test queued."""

    def __init__(self, case):
        self.answers = []
        self.seen = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                outer.seen.append({"path": self.path, "authorization": self.headers.get("Authorization"), "body": self.rfile.read(length)})
                status, body, extra = outer.answers.pop(0) if outer.answers else (500, b"", {})
                self.send_response(status)
                for key, value in extra.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def queue(self, status, body=None, **headers):
        self.answers.append((status, json.dumps(body).encode() if isinstance(body, (dict, list)) else (body or b""), headers))


class Redeem(unittest.TestCase):
    """The model's job: a ticket in, the account's token out."""

    def setUp(self):
        self.broker = Broker(self)
        self.slept = []

    def ask(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                return account_token.redeem(self.broker.url, TICKET, sleep=self.slept.append), out.getvalue()
            except brokerclient.NoToken as error:
                return error, out.getvalue()

    def test_the_token_is_masked_and_returned(self):
        self.broker.queue(200, {"token": ACCOUNT})
        token, printed = self.ask()
        self.assertEqual(token, ACCOUNT)
        self.assertEqual(printed, f"::add-mask::{ACCOUNT}\n")
        # The ticket is the whole request: no identity token, no body.
        self.assertEqual(self.broker.seen, [{"path": "/v1/redeem", "authorization": f"Bearer {TICKET}", "body": b""}])

    def test_a_refusal_ends_it_at_once(self):
        for status, words, body in ((403, "refused this job's ticket", {"error": "x"}), (404, "no longer has a token for this account", {"error": "x"}),
                                    # agents #408: the review's key missing, said as such.
                                    (404, "has no review key for this business", {"error": "no_review_key"})):
            self.broker.queue(status, body)
            error, printed = self.ask()
            self.assertIsInstance(error, brokerclient.NoToken)
            self.assertIn(words, str(error))
            self.assertEqual(printed, "")
        self.assertEqual(self.slept, [], "a refusal is never tried again: the ticket is spent")
        self.assertEqual(len(self.broker.seen), 3)

    def test_a_ticket_whose_account_was_held_since_is_refused_in_words(self):
        self.broker.queue(409, {"error": "account_held", "account": 1, "until": "2099-01-01T08:02:00Z"})
        error, printed = self.ask()
        self.assertIsInstance(error, brokerclient.NoToken)
        self.assertIn("account 1 is at its limit until 08:02 UTC", str(error))
        self.assertEqual((printed, self.slept), ("", []))

    def test_a_refused_ticket_says_how_to_run_again(self):
        """"Re-run failed jobs" runs the model job again but not its ticket
        job, so the model job is handed the old, spent ticket."""
        advice = "re-run ALL jobs (or let the planner restart the work); a ticket is single-use"
        for attempt, about_rerun in (("1", False), ("2", True), ("7", True), ("", False)):
            self.broker.queue(403, {"error": "forbidden"})
            with mock.patch.dict(os.environ, {"GITHUB_RUN_ATTEMPT": attempt}):
                error, _printed = self.ask()
            self.assertIsInstance(error, brokerclient.NoToken)
            self.assertIn(advice, str(error), attempt)
            self.assertEqual("Re-run failed jobs" in str(error), about_rerun, attempt)

    def test_a_broker_that_is_not_there(self):
        self.broker.server.shutdown()
        self.broker.server.server_close()
        error, _ = self.ask()
        self.assertIsInstance(error, brokerclient.NoToken)
        self.assertIn("did not answer", str(error))
        self.assertIn("No token, so no model run", str(error))
        self.assertEqual(self.slept, brokerclient.waits(brokerclient.PATIENCE_SECONDS))

    def test_an_answer_that_is_not_a_token_is_never_printed(self):
        for body in ({"token": "two words"}, {"token": "line\nbreak-" + "x" * 20}, {"token": ""}, {"token": 7}, {"value": ACCOUNT}, [ACCOUNT], b"not json",
                     {"token": "x" * 5000}, b"x" * 40000, {"ticket": TICKET}):
            self.broker.queue(200, body)
            error, printed = self.ask()
            self.assertIsInstance(error, brokerclient.NoToken, body if not isinstance(body, bytes) else body[:10])
            self.assertEqual(printed, "", "nothing of an unusable answer reaches the log")
        self.broker.queue(500, {"token": ACCOUNT})
        error, printed = self.ask()
        self.assertIsInstance(error, brokerclient.NoToken)
        self.assertEqual(printed, "")

    def test_a_redirect_is_not_followed(self):
        other = Broker(self)
        other.queue(200, {"token": ACCOUNT})
        self.broker.queue(307, b"", Location=other.url + "/v1/redeem")
        error, _ = self.ask()
        self.assertIsInstance(error, brokerclient.NoToken)
        self.assertEqual(other.seen, [], "the ticket went to the broker and nowhere else")


class WaitsOutARestart(unittest.TestCase):
    """EXAMPLE-650: a broker that restarts during a job's ticket exchange is
    waited out for the job's patience (8 minutes, not the old two), and a
    refusal still ends it at once."""

    def setUp(self):
        self.broker = Broker(self)
        self.slept = []

    def redeem(self, sleep=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                return account_token.redeem(self.broker.url, TICKET, sleep=sleep or self.slept.append), out.getvalue()
            except brokerclient.NoToken as error:
                return error, out.getvalue()

    def test_the_schedule(self):
        self.assertEqual(brokerclient.waits(brokerclient.SHORT_PATIENCE), list(brokerclient.RETRY_WAITS), "the doctor's calls wait as before")
        eight = brokerclient.waits(brokerclient.PATIENCE_SECONDS)
        self.assertEqual(sum(eight), 480)
        self.assertEqual(eight, [5, 10, 20, 30, 60, 60, 60, 60, 60, 60, 55])
        self.assertEqual(brokerclient.waits(0), [])
        for raw, seconds in (("", 480), ("900", 900), ("5", 60), ("999999", 3600), ("ten", 480), ("-1", 480), ("1" * 7, 480)):
            self.assertEqual(brokerclient.patience({"AGENT_BROKER_PATIENCE": raw}), seconds, raw)

    def test_a_restart_longer_than_two_minutes_is_waited_out(self):
        # The pod is gone (connections refused) for about four minutes, then back.
        port = self.broker.server.server_address[1]
        self.broker.server.shutdown()
        self.broker.server.server_close()
        came_back = []

        def sleep(seconds):
            self.slept.append(seconds)
            if sum(self.slept) >= 240 and not came_back:
                # The new pod: the same address, the same stand-in's answers.
                server = HTTPServer(("127.0.0.1", port), self.broker.server.RequestHandlerClass)
                self.broker.answers.append((200, json.dumps({"token": ACCOUNT}).encode(), {}))
                threading.Thread(target=server.serve_forever, daemon=True).start()
                self.addCleanup(server.server_close)
                self.addCleanup(server.shutdown)
                came_back.append(server)

        token, printed = self.redeem(sleep)
        self.assertEqual(token, ACCOUNT, printed)
        self.assertGreater(sum(self.slept), sum(brokerclient.RETRY_WAITS), "longer than the old two minutes")
        self.assertIn("The account broker answered after", printed)

    def test_the_labs_front_with_no_pod_is_waited_out_but_the_brokers_own_502_is_its_answer(self):
        for status in (502, 504, 502):
            self.broker.queue(status, b"<html>Bad Gateway</html>")
        self.broker.queue(200, {"token": ACCOUNT})
        token, printed = self.redeem()
        self.assertEqual((token, self.slept), (ACCOUNT, [5, 10, 20]))
        self.assertIn("the lab answered 502 for it", printed)
        # The broker's own 502 (JSON: a service behind it failed) is not waited on.
        self.slept.clear()
        self.broker.queue(502, {"error": "the session store did not answer as expected"})
        error, _printed = self.redeem()
        self.assertIsInstance(error, brokerclient.NoToken)
        self.assertEqual(self.slept, [])

    def test_a_job_sets_its_own_patience(self):
        self.broker.server.shutdown()
        self.broker.server.server_close()
        with mock.patch.dict(os.environ, {"AGENT_BROKER_PATIENCE": "120"}):
            error, _printed = self.redeem()
        self.assertIsInstance(error, brokerclient.NoToken)
        self.assertIn("still after 120 s", str(error))
        self.assertEqual(self.slept, [5, 10, 20, 30, 55])


class AskForATicket(unittest.TestCase):
    """The trusted job: an identity token in, a ticket out."""

    def setUp(self):
        self.broker = Broker(self)
        self.slept = []

    def ask(self, purpose="author"):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                return account_ticket.ask_ticket(self.broker.url, IDENTITY, purpose, sleep=self.slept.append), out.getvalue()
            except brokerclient.NoToken as error:
                return error, out.getvalue()

    def test_the_ticket_is_returned_and_never_printed(self):
        self.broker.queue(200, {"ticket": TICKET, "expires_at": 1800000000})
        answer, printed = self.ask("second-review")
        self.assertEqual(answer, (TICKET, 1800000000))
        # Not even as a masking command: a masked value is not handed on as a job output.
        self.assertEqual(printed, "")
        self.assertEqual(self.broker.seen, [{"path": "/v1/ticket", "authorization": f"Bearer {IDENTITY}", "body": b'{"purpose": "second-review"}'}])

    def test_a_refusal_ends_it_at_once(self):
        for status, words, body in ((403, "refused to make a ticket", {"error": "x"}), (404, "has no token for this account", {"error": "x"}),
                                    # agents #408: the review's key missing, said as such.
                                    (404, "has no review key for this business", {"error": "no_review_key"})):
            self.broker.queue(status, body)
            error, printed = self.ask()
            self.assertIsInstance(error, brokerclient.NoToken)
            self.assertIn(words, str(error))
        self.assertEqual(self.slept, [])

    def test_an_account_held_at_its_limit_is_said_plainly_and_not_tried_again(self):
        """A run of a business that shares the account reported its limit
        (broker/holds.py): no ticket until the reset, in words."""
        self.broker.queue(409, {"error": "account_held", "account": 2, "until": "2099-01-01T14:05:00Z", "message": "ignored <text>"})
        error, printed = self.ask()
        self.assertIsInstance(error, brokerclient.NoToken)
        self.assertTrue(str(error).startswith("account 2 is at its limit until 14:05 UTC on 2099-01-01"), str(error))
        self.assertNotIn("<text>", str(error), "the broker's own text is never shown")
        self.assertEqual((printed, self.slept), ("", []))
        self.broker.queue(409, {"error": "account_held", "account": "2; rm", "until": "soon"})
        self.assertIn("holds this account at its usage limit", str(self.ask()[0]))

    def test_a_broker_that_cannot_verify_is_tried_again_then_given_up(self):
        self.broker.queue(503, {"error": "unavailable"})
        self.broker.queue(200, {"ticket": TICKET, "expires_at": 1})
        answer, _ = self.ask()
        self.assertEqual((answer[0], self.slept), (TICKET, [5]))
        for _ in range(len(brokerclient.waits(brokerclient.PATIENCE_SECONDS)) + 1):
            self.broker.queue(503, {"error": "unavailable"})
        self.slept.clear()
        error, printed = self.ask()
        self.assertIsInstance(error, brokerclient.NoToken)
        self.assertIn("not usable", str(error))
        self.assertEqual(self.slept, brokerclient.waits(brokerclient.PATIENCE_SECONDS))

    def test_an_answer_that_is_not_a_ticket(self):
        for body in ({"ticket": "short"}, {"ticket": TICKET + "x"}, {"ticket": TICKET[:-1] + "="}, {"ticket": 5}, {"token": ACCOUNT}, b"not json", {"ticket": "a b" + TICKET[3:]}):
            self.broker.queue(200, body)
            error, printed = self.ask()
            self.assertIsInstance(error, brokerclient.NoToken)
            self.assertEqual(printed, "")


class IdentityToken(unittest.TestCase):
    def ask(self, answer, environment=None, audience="http://broker.example:8080"):
        seen = []

        def fake(request):
            seen.append(request)
            if isinstance(answer, Exception):
                raise answer
            return answer

        variables = {"ACTIONS_ID_TOKEN_REQUEST_URL": REQUEST_URL, "ACTIONS_ID_TOKEN_REQUEST_TOKEN": REQUEST_TOKEN} if environment is None else environment
        out = io.StringIO()
        with mock.patch.dict(os.environ, variables), mock.patch.object(brokerclient, "answer", fake), contextlib.redirect_stdout(out):
            for name in ("ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN"):
                if name not in variables:
                    os.environ.pop(name, None)
            try:
                return brokerclient.identity_token(audience), seen, out.getvalue()
            except brokerclient.NoToken as error:
                return error, seen, out.getvalue()

    def test_it_asks_github_for_a_token_made_out_to_the_broker(self):
        token, seen, printed = self.ask((200, {"value": IDENTITY}))
        self.assertEqual(token, IDENTITY)
        self.assertEqual(printed, f"::add-mask::{IDENTITY}\n")
        self.assertEqual(seen[0].full_url, REQUEST_URL + "&audience=http%3A%2F%2Fbroker.example%3A8080")
        self.assertEqual(seen[0].get_header("Authorization"), f"Bearer {REQUEST_TOKEN}")
        self.assertEqual(seen[0].get_method(), "GET")

    def test_a_job_without_the_permission_is_told_so(self):
        for variables in ({}, {"ACTIONS_ID_TOKEN_REQUEST_URL": REQUEST_URL}, {"ACTIONS_ID_TOKEN_REQUEST_TOKEN": REQUEST_TOKEN}):
            error, seen, _ = self.ask((200, {"value": IDENTITY}), environment=variables)
            self.assertIsInstance(error, brokerclient.NoToken)
            self.assertIn("id-token: write", str(error))
            self.assertEqual(seen, [])

    def test_the_request_token_only_goes_over_https(self):
        error, seen, _ = self.ask((200, {"value": IDENTITY}), environment={"ACTIONS_ID_TOKEN_REQUEST_URL": "http://runner.example.invalid/x", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": REQUEST_TOKEN})
        self.assertIsInstance(error, brokerclient.NoToken)
        self.assertEqual(seen, [])

    def test_an_answer_without_a_token(self):
        for answer in ((200, {}), (200, {"value": "not a jwt"}), (200, {"value": 5}), (401, {"value": IDENTITY}), (500, {}), OSError("down")):
            error, _, printed = self.ask(answer)
            self.assertIsInstance(error, brokerclient.NoToken)
            self.assertEqual(printed, "")


class Steps(unittest.TestCase):
    """The two steps, as the workflow runs them."""

    def setUp(self):
        self.broker = Broker(self)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.output = os.path.join(self.dir.name, "output")
        real = brokerclient.answer

        def answer(request):
            if request.full_url.startswith("https://runner.example.invalid/"):
                return 200, {"value": IDENTITY}
            return real(request)

        self.answer = answer

    def run_step(self, module, source="broker", **changes):
        cfg = config.parse(fx.BUSINESS + f"\naccounts:\n  source: {source}\n")
        variables = {"AGENT_BROKER_URL": self.broker.url, "GITHUB_OUTPUT": self.output, "AGENTS_ENABLED": "true",
                     "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR": fx.OWNER, "GITHUB_TRIGGERING_ACTOR": fx.OWNER}
        if module is account_ticket:
            variables.update({"ACTIONS_ID_TOKEN_REQUEST_URL": REQUEST_URL, "ACTIONS_ID_TOKEN_REQUEST_TOKEN": REQUEST_TOKEN, "TICKET_PURPOSE": "author"})
        else:
            variables["ACCOUNT_TICKET"] = TICKET
        variables.update(changes)
        if os.path.exists(self.output):
            os.remove(self.output)
        out = io.StringIO()
        with mock.patch.dict(os.environ, variables), mock.patch.object(brokerclient, "answer", self.answer), \
                mock.patch.object(module.config, "load", lambda need_timezone=True: cfg), mock.patch.object(brokerclient.time, "sleep", lambda _s: None), \
                contextlib.redirect_stdout(out):
            for name in ("ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN"):
                if name not in variables:
                    os.environ.pop(name, None)
            try:
                code = module.main()
            except SystemExit as stop:
                code = stop.code
        written = ""
        if os.path.exists(self.output):
            with open(self.output, encoding="utf-8") as handle:
                written = handle.read()
        return code, out.getvalue(), written

    def test_the_ticket_step_writes_the_ticket_and_prints_nothing_of_it(self):
        self.broker.queue(200, {"ticket": TICKET, "expires_at": 1800000000})
        code, printed, written = self.run_step(account_ticket)
        self.assertEqual(code, 0)
        self.assertEqual(written, f"ticket={TICKET}\n")
        self.assertNotIn(TICKET, printed)
        # The identity token is masked; the ticket cannot be (see the script).
        self.assertEqual([line for line in printed.splitlines() if line.startswith("::add-mask::")], [f"::add-mask::{IDENTITY}"])
        self.assertEqual(printed.count(IDENTITY), 1)
        self.assertIn("2027-01-15 08:00 UTC", printed)
        self.assertEqual(self.broker.seen, [{"path": "/v1/ticket", "authorization": f"Bearer {IDENTITY}", "body": b'{"purpose": "author"}'}])

    def test_the_ticket_step_fails_closed(self):
        cases = (
            ({"AGENT_BROKER_URL": ""}, None, "AGENT_BROKER_URL is missing"),
            ({"AGENT_BROKER_URL": "http://host/with/a/path"}, None, "AGENT_BROKER_URL is missing"),
            ({"GITHUB_OUTPUT": ""}, None, "GITHUB_OUTPUT is not set"),
            ({"TICKET_PURPOSE": ""}, None, "TICKET_PURPOSE is missing"),
            ({"TICKET_PURPOSE": "Not A Purpose"}, None, "TICKET_PURPOSE is missing"),
            ({"ACTIONS_ID_TOKEN_REQUEST_TOKEN": ""}, None, "id-token: write"),
            ({"AGENTS_ENABLED": "false"}, None, "switched off"),
            ({"GITHUB_ACTOR": "mallory"}, None, "may not start this workflow"),
            ({"GITHUB_REPOSITORY": "someone/else"}, None, "business.yml describes"),
            ({}, (403, {"error": "forbidden"}), "refused to make a ticket"),
            ({}, (404, {"error": "not found"}), "no token for this account"),
        )
        for changes, answer, words in cases:
            self.broker.answers.clear()
            self.broker.seen.clear()
            if answer:
                self.broker.queue(*answer)
            code, printed, written = self.run_step(account_ticket, **changes)
            self.assertEqual(code, 1, words)
            self.assertIn("::error::", printed)
            self.assertIn(words, printed)
            self.assertEqual(written, "", "no output at all without a ticket")
            if not answer:
                self.assertEqual(self.broker.seen, [], words)

    def test_the_token_step_masks_the_ticket_then_the_token(self):
        self.broker.queue(200, {"token": ACCOUNT})
        code, printed, written = self.run_step(account_token)
        self.assertEqual(code, 0)
        self.assertEqual(written, f"token={ACCOUNT}\n")
        lines = printed.splitlines()
        self.assertEqual(lines[:2], [f"::add-mask::{TICKET}", f"::add-mask::{ACCOUNT}"])
        # Outside the two masking commands, neither value is ever printed.
        rest = "\n".join(lines[2:])
        self.assertNotIn(ACCOUNT, rest)
        self.assertNotIn(TICKET, rest)
        self.assertEqual(self.broker.seen, [{"path": "/v1/redeem", "authorization": f"Bearer {TICKET}", "body": b""}])

    def test_a_local_job_s_gateway_key_is_masked_and_goes_to_its_own_output(self):
        key = "sk-gateway-" + "e" * 32
        self.broker.queue(200, {"gateway_key": key})
        code, printed, written = self.run_step(account_token)
        self.assertEqual((code, written), (0, f"gateway_key={key}\n"))
        lines = printed.splitlines()
        self.assertEqual(lines[:2], [f"::add-mask::{TICKET}", f"::add-mask::{key}"])
        self.assertNotIn(key, "\n".join(lines[2:]))
        self.assertIn("lab's own models", printed)
        # A value with a line break in it is never printed, as for a token.
        self.broker.queue(200, {"gateway_key": "two\nlines-of-key"})
        code, printed, written = self.run_step(account_token)
        self.assertNotEqual(code, 0)
        self.assertNotIn("lines-of-key", printed + written)

    def test_the_token_step_needs_no_identity_and_asks_for_none(self):
        self.broker.queue(200, {"token": ACCOUNT})
        asked = []
        real = self.answer
        self.answer = lambda request: (asked.append(request.full_url), real(request))[1]
        code, _printed, _written = self.run_step(account_token, ACTIONS_ID_TOKEN_REQUEST_URL=REQUEST_URL, ACTIONS_ID_TOKEN_REQUEST_TOKEN=REQUEST_TOKEN)
        self.assertEqual(code, 0)
        self.assertEqual(asked, [self.broker.url + "/v1/redeem"])

    def test_the_token_step_fails_closed(self):
        cases = (
            ({"AGENT_BROKER_URL": ""}, None, "AGENT_BROKER_URL is missing"),
            ({"AGENT_BROKER_URL": "broker:8080"}, None, "AGENT_BROKER_URL is missing"),
            ({"GITHUB_OUTPUT": ""}, None, "GITHUB_OUTPUT is not set"),
            ({"ACCOUNT_TICKET": ""}, None, "given no ticket"),
            ({"ACCOUNT_TICKET": "not-a-ticket"}, None, "given no ticket"),
            ({"ACCOUNT_TICKET": TICKET + "\nmore"}, None, "given no ticket"),
            ({}, (403, {"error": "forbidden"}), "refused this job's ticket"),
            ({}, (404, {"error": "not found"}), "no longer has a token"),
        )
        for changes, answer, words in cases:
            self.broker.answers.clear()
            self.broker.seen.clear()
            if answer:
                self.broker.queue(*answer)
            code, printed, written = self.run_step(account_token, **changes)
            self.assertEqual(code, 1, words)
            self.assertIn("::error::", printed)
            self.assertIn(words, printed)
            self.assertEqual(written, "", "no output at all without a token")
            self.assertNotIn(ACCOUNT, printed)
            if changes.get("ACCOUNT_TICKET") is not None:
                self.assertNotIn("add-mask", printed, "a value that is not a ticket is not echoed, not even to mask it")

    def test_a_retried_or_refused_redeem_says_so_in_one_line(self):
        """The run's side of the count of starts voided per restart: a
        redeem that was tried again, or did not succeed, prints its outcome,
        its retries and when the broker last started."""
        started = "2026-12-02T10:29:26Z"
        with mock.patch.object(account_token, "broker_started_at", lambda _broker: started):
            # The broker restarting: 503, then the token.
            self.broker.queue(503, {"error": "unavailable"})
            self.broker.queue(200, {"token": ACCOUNT})
            code, printed, _written = self.run_step(account_token)
            self.assertEqual(code, 0)
            self.assertIn(f"redeem outcome=ok retries=1 broker_started_at={started}", printed.splitlines())
            # A refusal: no retry, said as such.
            self.broker.queue(403, {"error": "forbidden"})
            code, printed, _written = self.run_step(account_token)
            self.assertEqual(code, 1)
            self.assertIn(f"redeem outcome=refused retries=0 broker_started_at={started}", printed.splitlines())
            # A broker that never came back within the window.
            for _ in range(len(brokerclient.waits(brokerclient.PATIENCE_SECONDS)) + 1):
                self.broker.queue(503, {"error": "unavailable"})
            code, printed, _written = self.run_step(account_token)
            self.assertEqual(code, 1)
            self.assertIn(f"redeem outcome=unreachable retries={len(brokerclient.waits(brokerclient.PATIENCE_SECONDS))} broker_started_at={started}", printed.splitlines())
            # A redeem that went through at once prints no such line.
            self.broker.queue(200, {"token": ACCOUNT})
            code, printed, _written = self.run_step(account_token)
            self.assertNotIn("redeem outcome=", printed)
        self.assertNotIn(ACCOUNT, printed.replace(f"::add-mask::{ACCOUNT}", ""))
        # The stand-in has no /healthz: the start is unknown, never an error.
        self.assertEqual(account_token.broker_started_at(self.broker.url), "unknown")

    def test_a_media_grant_is_masked_and_left_for_the_kit(self):
        grant = "G" * 43
        media = {"grant": grant, "url": "http://agent-broker.agent-broker.svc.cluster.local:8084", "expires_at": 1_900_000_000}
        self.broker.queue(200, {"token": ACCOUNT, "media": media})
        code, printed, written = self.run_step(account_token, RUNNER_TEMP=self.dir.name)
        self.assertEqual(code, 0)
        self.assertEqual(written, f"token={ACCOUNT}\n", "the grant is not a step output")
        lines = printed.splitlines()
        self.assertEqual(lines[:3], [f"::add-mask::{TICKET}", f"::add-mask::{ACCOUNT}", f"::add-mask::{grant}"])
        self.assertNotIn(grant, "\n".join(lines[3:]))
        path = os.path.join(self.dir.name, "agent-media", "grant.json")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), media)

    def test_no_grant_or_a_bad_one_leaves_nothing(self):
        path = os.path.join(self.dir.name, "agent-media", "grant.json")
        for media in (None, "x", {"grant": "short", "url": "http://b:8084", "expires_at": 1}, {"grant": "G" * 43, "url": "file:///x", "expires_at": 1},
                      {"grant": "G" * 43, "url": "http://b:8084", "expires_at": "soon"}):
            self.broker.answers.clear()
            self.broker.queue(200, {"token": ACCOUNT} if media is None else {"token": ACCOUNT, "media": media})
            code, _printed, written = self.run_step(account_token, RUNNER_TEMP=self.dir.name)
            self.assertEqual((code, written), (0, f"token={ACCOUNT}\n"), "a grant is never required")
            self.assertFalse(os.path.exists(path), media)

    def event_file(self, inputs) -> str:
        path = os.path.join(self.dir.name, "event.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"inputs": inputs, "ref": "refs/heads/main"}, handle)
        return path

    def test_the_ticket_step_names_the_runs_session_from_its_dispatch(self):
        """The trusted job sends the work's session anchor, from the run's own
        inputs, so the broker binds the session grant to that session."""
        anchor = "github:1475073738#7"
        self.broker.queue(200, {"ticket": TICKET, "expires_at": 1800000000})
        code, printed, written = self.run_step(account_ticket, GITHUB_EVENT_PATH=self.event_file({"repo": "app", "session_anchor": anchor}))
        self.assertEqual((code, written), (0, f"ticket={TICKET}\n"))
        self.assertEqual(json.loads(self.broker.seen[0]["body"]), {"purpose": "author", "session_anchor": anchor})
        self.assertIn(anchor, printed)

    def test_no_anchor_or_a_bad_one_sends_none_and_the_ticket_still_comes(self):
        for inputs, event_name in (({"repo": "app"}, "workflow_dispatch"), ({"session_anchor": ""}, "workflow_dispatch"),
                                   ({"session_anchor": "assistant:vector"}, "workflow_dispatch"), ({"session_anchor": "github:1#7\nx"}, "workflow_dispatch"),
                                   ({"session_anchor": 7}, "workflow_dispatch"), ({"session_anchor": "github:1#7"}, "schedule")):
            self.broker.answers.clear()
            self.broker.seen.clear()
            self.broker.queue(200, {"ticket": TICKET, "expires_at": 1800000000})
            code, printed, _written = self.run_step(account_ticket, GITHUB_EVENT_PATH=self.event_file(inputs), GITHUB_EVENT_NAME=event_name)
            self.assertEqual(code, 0, inputs)
            self.assertEqual(self.broker.seen[0]["body"], b'{"purpose": "author"}', inputs)
        self.assertEqual(account_ticket.session_anchor(os.path.join(self.dir.name, "missing.json"), "workflow_dispatch"), "")
        self.assertEqual(account_ticket.session_anchor(self.event_file({"session_anchor": "lead:" + "e" * 32}), "workflow_dispatch"), "lead:" + "e" * 32)
        self.assertEqual(account_ticket.session_anchor(self.event_file({"session_anchor": "lead:" + "e" * 32}), "push"), "")

    def test_a_hand_run_of_a_page_job_names_its_own_issue(self):
        """A hand dispatch of schedule.yml names no anchor (only the planner
        knows it): the job's own issue, as its prepare job found it, so the
        run gets a session grant and writes its page (EXAMPLECO's first hand
        run, 47025673808, wrote none)."""
        own = "github:1475073738#42"
        for inputs, sent in (({"schedule": "pipeline"}, own), ({"schedule": "pipeline", "session_anchor": ""}, own),
                             # The planner's anchor, when the dispatch names one, wins.
                             ({"schedule": "pipeline", "session_anchor": "github:1475073738#9"}, "github:1475073738#9")):
            self.broker.answers.clear()
            self.broker.seen.clear()
            self.broker.queue(200, {"ticket": TICKET, "expires_at": 1800000000})
            code, _printed, _written = self.run_step(account_ticket, GITHUB_EVENT_PATH=self.event_file(inputs), SCHEDULE_SESSION_ANCHOR=own)
            self.assertEqual(code, 0, inputs)
            self.assertEqual(json.loads(self.broker.seen[0]["body"]).get("session_anchor"), sent, inputs)
        # Only an issue's anchor; anything else is said and left out.
        for bad in ("lead:" + "e" * 32, "github:1#7\nx", "nonsense"):
            self.broker.answers.clear()
            self.broker.seen.clear()
            self.broker.queue(200, {"ticket": TICKET, "expires_at": 1800000000})
            code, printed, _written = self.run_step(account_ticket, GITHUB_EVENT_PATH=self.event_file({"schedule": "pipeline"}), SCHEDULE_SESSION_ANCHOR=bad)
            self.assertEqual((code, "session_anchor" in json.loads(self.broker.seen[0]["body"])), (0, False), bad)
            self.assertIn("is not one of its issue", printed)

    def test_a_session_grant_is_masked_and_left_for_the_ghosts_tool(self):
        grant = "S" * 43
        session = {"grant": grant, "url": "http://agent-broker.agent-broker.svc.cluster.local:8084", "expires_at": 1_900_000_000, "anchor": "github:1#7"}
        self.broker.queue(200, {"token": ACCOUNT, "session": session})
        code, printed, written = self.run_step(account_token, RUNNER_TEMP=self.dir.name)
        self.assertEqual((code, written), (0, f"token={ACCOUNT}\n"), "the grant is not a step output")
        lines = printed.splitlines()
        self.assertEqual(lines[:3], [f"::add-mask::{TICKET}", f"::add-mask::{ACCOUNT}", f"::add-mask::{grant}"])
        self.assertNotIn(grant, "\n".join(lines[3:]))
        path = os.path.join(self.dir.name, "agent-session", "grant.json")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), session)

    def test_a_session_grant_with_the_companys_cloud_identity_says_so(self):
        """docs/gcp.md: `gcp: true` in the grant file opens scripts/gcloud_wrap.py
        and the ghosts tool's `gcp`; nothing else of the cloud is in it."""
        session = {"grant": "S" * 43, "url": "http://b:8084", "expires_at": 1, "anchor": "github:1#7", "gcp": True}
        self.broker.queue(200, {"token": ACCOUNT, "session": session})
        self.run_step(account_token, RUNNER_TEMP=self.dir.name)
        with open(os.path.join(self.dir.name, "agent-session", "grant.json"), encoding="utf-8") as handle:
            self.assertIs(json.load(handle).get("gcp"), True)
        self.broker.answers.clear()
        self.broker.queue(200, {"token": ACCOUNT, "session": {**session, "gcp": "yes"}})
        self.run_step(account_token, RUNNER_TEMP=self.dir.name)
        with open(os.path.join(self.dir.name, "agent-session", "grant.json"), encoding="utf-8") as handle:
            self.assertNotIn("gcp", json.load(handle))

    def test_no_session_grant_or_a_bad_one_leaves_nothing(self):
        path = os.path.join(self.dir.name, "agent-session", "grant.json")
        good = {"grant": "S" * 43, "url": "http://b:8084", "expires_at": 1, "anchor": "github:1#7"}
        for session in (None, "x", {**good, "grant": "short"}, {**good, "url": "file:///x"}, {**good, "expires_at": "soon"}, {**good, "anchor": "assistant:vector"},
                        {k: v for k, v in good.items() if k != "anchor"}):
            self.broker.answers.clear()
            self.broker.queue(200, {"token": ACCOUNT} if session is None else {"token": ACCOUNT, "session": session})
            code, _printed, written = self.run_step(account_token, RUNNER_TEMP=self.dir.name)
            self.assertEqual((code, written), (0, f"token={ACCOUNT}\n"), "a session grant is never required")
            self.assertFalse(os.path.exists(path), session)

    def test_with_the_shell_pool_the_ticket_names_the_runs_repository_and_issue(self):
        """With AGENT_SHELL (EGRESS_TARGET) the trusted job sends the run's
        repository, in the control repository's organisation, and its issue,
        from the run's own inputs, for the egress grant. Without it nothing
        is sent: a broker image from before the grant would refuse it."""
        event = self.event_file({"repo": "app", "issue": "12"})
        self.broker.queue(200, {"ticket": TICKET, "expires_at": 1800000000})
        code, printed, _ = self.run_step(account_ticket, GITHUB_EVENT_PATH=event, EGRESS_TARGET="bromigos-agents-shell", GITHUB_REPOSITORY_OWNER=fx.ORG)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(self.broker.seen[0]["body"]), {"purpose": "author", "repository": f"{fx.ORG}/app", "issue": 12})
        self.assertIn(f"{fx.ORG}/app", printed)
        self.broker.answers.clear()
        self.broker.seen.clear()
        self.broker.queue(200, {"ticket": TICKET, "expires_at": 1800000000})
        code, _printed, _ = self.run_step(account_ticket, GITHUB_EVENT_PATH=event, EGRESS_TARGET="", GITHUB_REPOSITORY_OWNER=fx.ORG)
        self.assertEqual(json.loads(self.broker.seen[0]["body"]), {"purpose": "author"})

    def test_a_bad_repository_or_issue_is_left_out(self):
        for inputs in ({"repo": "a/b", "issue": "1"}, {"repo": "..", "issue": "1"}, {"repo": "app", "issue": "0"}, {"repo": "app", "issue": "x"},
                       {"repo": "app"}, {"issue": "3"}, {"repo": 5, "issue": "3"}):
            with self.subTest(inputs=inputs):
                self.assertEqual(account_ticket.work_target(self.event_file(inputs), "workflow_dispatch", fx.ORG), ("", 0))
        self.assertEqual(account_ticket.work_target(self.event_file({"repo": "app", "issue": "7"}), "schedule", fx.ORG), ("", 0))
        self.assertEqual(account_ticket.work_target(self.event_file({"repo": "app", "issue": "7"}), "workflow_dispatch", "bad owner"), ("", 0))
        self.assertEqual(account_ticket.work_target(self.event_file({"repo": "app", "issue": 7}), "workflow_dispatch", fx.ORG), (f"{fx.ORG}/app", 7))

    def test_an_egress_grant_is_masked_and_left_for_the_model_step(self):
        grant = "E" * 43
        egress = {"grant": grant, "proxy": "http://egress-proxy:3129", "expires_at": 1_900_000_000}
        self.broker.queue(200, {"token": ACCOUNT, "egress": egress})
        code, printed, written = self.run_step(account_token, RUNNER_TEMP=self.dir.name)
        self.assertEqual((code, written), (0, f"token={ACCOUNT}\n"), "the grant is not a step output")
        lines = printed.splitlines()
        self.assertEqual(lines[:3], [f"::add-mask::{TICKET}", f"::add-mask::{ACCOUNT}", f"::add-mask::{grant}"])
        self.assertNotIn(grant, "\n".join(lines[3:]))
        path = os.path.join(self.dir.name, "agent-egress", "grant.json")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), egress)

    def test_no_egress_grant_or_a_bad_one_leaves_nothing(self):
        path = os.path.join(self.dir.name, "agent-egress", "grant.json")
        good = {"grant": "E" * 43, "proxy": "http://egress-proxy:3129", "expires_at": 1}
        for egress in (None, "x", {**good, "grant": "short"}, {**good, "proxy": "https://x:1"}, {**good, "proxy": "http://user:pw@x:1"},
                       {**good, "expires_at": "soon"}):
            self.broker.answers.clear()
            self.broker.queue(200, {"token": ACCOUNT} if egress is None else {"token": ACCOUNT, "egress": egress})
            code, _printed, written = self.run_step(account_token, RUNNER_TEMP=self.dir.name)
            self.assertEqual((code, written), (0, f"token={ACCOUNT}\n"), "an egress grant is never required")
            self.assertFalse(os.path.exists(path), egress)

    def test_a_trailing_slash_on_the_address_changes_nothing(self):
        self.broker.queue(200, {"token": ACCOUNT})
        self.assertEqual(self.run_step(account_token, AGENT_BROKER_URL=self.broker.url + "/")[0], 0)
        self.assertEqual(self.broker.seen[0]["path"], "/v1/redeem")

    def test_neither_step_runs_when_business_yml_says_secrets(self):
        for module in (account_ticket, account_token):
            code, printed, written = self.run_step(module, source="github-secrets")
            self.assertEqual((code, written), (1, ""))
            self.assertIn("account_source.py --write", printed)
        self.assertEqual(self.broker.seen, [])


class Preflight(unittest.TestCase):
    """The tick stops before it starts anything if the broker's address is
    not set: every model job would fail at its token step."""

    def preflight(self, source, address):
        cfg = config.parse(fx.BUSINESS + f"\naccounts:\n  source: {source}\n")
        variables = {"AGENTS_ENABLED": "true", "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "GITHUB_EVENT_NAME": "schedule", "AGENT_LANE": cfg.lane,
                     "AGENT_BROKER_URL": address}
        out = io.StringIO()
        with mock.patch.dict(os.environ, variables), mock.patch.object(plan.config, "load", lambda path=None: cfg), contextlib.redirect_stdout(out):
            try:
                code = plan.main(["--preflight"])
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue()

    def test_the_broker_address_is_needed_only_with_the_broker(self):
        self.assertEqual(self.preflight("broker", "http://agent-broker.agent-broker.svc.cluster.local:8080")[0], 0)
        self.assertEqual(self.preflight("broker", "http://agent-broker.agent-broker.svc.cluster.local:8080/")[0], 0)
        for address in ("", "agent-broker:8080", "http://host/path", "ftp://host"):
            code, printed = self.preflight("broker", address)
            self.assertEqual(code, 1, address)
            self.assertIn("AGENT_BROKER_URL", printed)
        self.assertEqual(self.preflight("github-secrets", "")[0], 0)


class FeedCredentials(unittest.TestCase):
    """The business's Reddit app (docs/schedules.md, "Feeds"): written for
    the feed reader only, masked, and gone before any model starts."""

    def test_written_masked_and_taken_once(self):
        import schedule
        app = {"reddit": {"client_id": "abcDEF12345", "client_secret": "secret-value-" + "y" * 12}}
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()) as out:
            path = account_token.keep_feed_credentials(app, temp)
            self.assertTrue(path and stat.S_IMODE(os.stat(path).st_mode) == 0o600)
            self.assertIn("::add-mask::" + app["reddit"]["client_secret"], out.getvalue())
            with mock.patch.dict(os.environ, {"RUNNER_TEMP": temp}):
                self.assertEqual(schedule.take_feed_credentials(), app["reddit"])
                self.assertFalse(os.path.exists(path), "removed when read")
                self.assertIsNone(schedule.take_feed_credentials())
            for bad in ({"reddit": {"client_id": "x"}}, {"reddit": {"client_id": "abcDEF12345", "client_secret": "has space in it"}}, None, "x"):
                self.assertEqual(account_token.keep_feed_credentials(bad, temp), "", bad)


class GoogleAccountsForTheTicket(unittest.TestCase):
    """docs/google.md, "Several accounts": a narrowing goes with the ticket
    request; an older broker refuses it and is asked once more without."""

    def setUp(self):
        self.broker = Broker(self)

    def test_the_narrowing_and_the_fallback(self):
        self.broker.queue(403, {"error": "forbidden"})
        self.broker.queue(200, {"ticket": TICKET, "expires_at": 1800000000})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            answer = account_ticket.ask_ticket(self.broker.url, IDENTITY, "author", sleep=lambda s: None, anchor="github:o/r#1",
                                               google=["nick"], identity=lambda: IDENTITY)
        self.assertEqual(answer, (TICKET, 1800000000))
        self.assertEqual([json.loads(s["body"]).get("google") for s in self.broker.seen], [["nick"], None])
        self.assertIn("asking once more without them", out.getvalue())

    def test_where_the_narrowing_comes_from(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "event.json")
            with open(path, "w") as handle:
                json.dump({"inputs": {"google_accounts": "default, nick"}}, handle)
            with mock.patch.dict(os.environ, {"GOOGLE_ACCOUNTS": ""}):
                self.assertEqual(account_ticket.google_accounts(path, "workflow_dispatch", "author"), ["default", "nick"])
                self.assertEqual(account_ticket.google_accounts(path, "workflow_dispatch", "second-review"), [])
            with mock.patch.dict(os.environ, {"GOOGLE_ACCOUNTS": '["nick"]'}):
                self.assertEqual(account_ticket.google_accounts("", "", "schedule"), ["nick"])
            with mock.patch.dict(os.environ, {"GOOGLE_ACCOUNTS": '["Nick"]'}), self.assertRaises(brokerclient.NoToken):
                account_ticket.google_accounts("", "", "schedule")


if __name__ == "__main__":
    unittest.main()
