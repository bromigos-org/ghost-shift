"""The always-on desk's two runs on the lab's forge (scripts/desk_home.py and
its two workflow files; docs/desk-always-on.md, "On the lab's forge"): the
scripts are GitHub's own, run whole against a stand-in forge; GitHub is never
asked, the broker is asked with the job's identity before anything the desk
wrote is read, and no command gets a way to that identity."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import pathlib
import re
import sys
import types
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest import mock

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # scratch.py, from any folder
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import desk_finish  # noqa: E402
import desk_home  # noqa: E402
import desk_prepare  # noqa: E402
import desk_seat  # noqa: E402
import fake_github  # noqa: E402
import home_files  # noqa: E402
import ledger_lost  # noqa: E402
from agentlib import brokerclient, desk, deskplace, github, homes, ledgerwrite, runtime, starts  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402
from test_homes import registry  # noqa: E402
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)

JOIN, DONE, PASS = "dsj_" + "a" * 24, "dsf_" + "b" * 24, "p" * 43
MEET = "https://meet.google.com/abc-defg-hij"
MAINS = {"desk_prepare.py": lambda _argv: desk_prepare.main(), "desk_finish.py": lambda _argv: desk_finish.main(), "desk_seat.py": lambda _argv: desk_seat.main(),
         "ledger_lost.py": ledger_lost.main}


class TheForge:
    """The forge's tickets, and what was written there."""

    def __init__(self):
        self.made, self.said = [], []

    def ensure_label(self, *_args, **_kwargs):
        pass

    def issues(self, *_args, **_kwargs):
        return list(self.made)

    def labelled_issues_graphql(self, *_args, **_kwargs):
        return []

    def comments(self, _org, _repo, number, *_args, **_kwargs):
        return [{"body": body.replace("\n", "\r\n"), "user": {"login": "github-actions[bot]"}} for n, body in self.said if n == number]

    def create_issue(self, _org, _repo, title, _body, labels):
        self.made.append({"number": 100_001 + len(self.made), "title": title, "user": {"login": "github-actions[bot]"}, "labels": [{"name": n} for n in labels],
                          "html_url": "https://forge.example.invalid/x", "comments": 0, "state": "open"})
        return self.made[-1]

    def comment(self, _org, _repo, number, body):
        self.said.append((number, body))
        return {"id": len(self.said)}


class Runs(unittest.TestCase):
    def setUp(self):
        self.temp, self.forge, self.asked, self.commands, self.spent = mkdtemp(), TheForge(), [], [], 0
        self.cfg = cfg = replace(fake_github.own_business(), events_app="example-events[bot]")
        self.home = registry(**{cfg.control_repo: "forge"})
        env = {"PATH": os.environ["PATH"], "RUNNER_TEMP": self.temp, "AGENTS_ENABLED": "true", "AGENT_BROKER_URL": home_files.BROKER, "GITHUB_RUN_ID": "77",
               "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REPOSITORY": f"{cfg.org}/{cfg.control_repo}", "GITHUB_REPOSITORY_ID": "9", "GITHUB_ACTOR": "forge-engine",
               "GITHUB_TRIGGERING_ACTOR": "forge-engine", "GITHUB_STEP_SUMMARY": os.path.join(self.temp, "summary"), "GITHUB_OUTPUT": os.path.join(self.temp, "own"),
               "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "job-token", "ACTIONS_ID_TOKEN_REQUEST_URL": "http://forge/token", "ACTIONS_RUNTIME_TOKEN": "job-token",
               "FORGEJO_TOKEN": "job-token", "GITHUB_TOKEN": "job-token", "DESK_OFFER": JOIN, "DESK_FINISHED": DONE}
        for patch in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(desk_home.config, "load", lambda *_a, **_k: self.cfg),
                      mock.patch.object(brokerclient, "identity_token", self.identity), mock.patch.object(homes, "by_pass", self.by_pass),
                      mock.patch.object(desk_prepare.desk, "parse", return_value=desk.Settings(enabled=True))):
            patch.start()
            self.addCleanup(patch.stop)
        self.files = {"desk.json": base64.b64encode(json.dumps({"decisions": ["Ship it"]}).encode()).decode(),
                      "call-notes.md": base64.b64encode(b"The founders' notes.").decode()}

    def identity(self, _audience):
        self.assertIn("ACTIONS_ID_TOKEN_REQUEST_TOKEN", os.environ, "only the job's own process says who it is")
        self.spent += 1
        return f"token-{self.spent}"

    def by_pass(self, gh, cfg, variable, writes=False):
        self.assertIsInstance(gh, runtime.github_from_env("GH_TOKEN").__class__)
        with open(os.environ[variable], encoding="ascii") as handle:
            self.assertEqual(handle.read(), PASS)
        self.assertTrue(writes)
        return homes.ByHome(gh, self.forge, self.home, cfg.org, write=self.forge)

    def post(self, broker, route, bearer, body, **_more):
        bearer = bearer("x") if route.startswith("/v1/desk/prepared") or (route == "/v1/desk/finished" and "done" not in body) else bearer()
        self.asked.append((route, bearer, body))
        return {"/v1/sessions/ledger/pass": (200, {"schema": 1, "pass": PASS}),
                "/v1/desk/offered": (200, {"schema": 1, "offer": JOIN, "inputs": {"date": "2026-12-09", "meet": MEET, "join": JOIN}}),
                "/v1/desk/finished": (200, {"schema": 1, "date": "2026-12-09", "issue": 100_001, "stored": "", "files": self.files})}[route]

    def call(self, argv, env=None, stdin=None):
        name = os.path.basename(argv[1])
        self.commands.append((name, argv[2:], env))
        with mock.patch.dict(os.environ, env, clear=True):
            try:
                code = MAINS[name](argv[2:])
            except SystemExit as stop:
                code = stop.code if isinstance(stop.code, int) else 1
            except GitHubError:
                code = 1            # a command that ends in a traceback
        return types.SimpleNamespace(returncode=code)

    def quiet(self, act, *args, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()) as said, contextlib.redirect_stderr(said):
            try:
                code = act(*args, post=self.post, call=self.call, **kwargs)
            except SystemExit as stop:
                code = stop.code
        return code, said.getvalue()


class Prepare(Runs):
    def test_the_call_gets_its_page_on_the_forge_and_is_handed_over(self):
        handed = []

        def hand():
            with open(os.path.join(os.environ["DESK_IN"], "calls", "call.json"), encoding="utf-8") as handle:
                handed.append(json.load(handle))
            return 0
        code, said = self.quiet(desk_home.prepare, hand=hand)
        self.assertEqual(code, 0, said)
        (page,) = self.forge.made
        self.assertEqual((page["title"], handed[0]["issue"], handed[0]["date"]), (desk.call_title("2026-12-09"), 100_001, "2026-12-09"))
        self.assertEqual(handed[0]["anchor"], "", "the broker knows the repository's id on GitHub: this job has the forge's")
        self.assertEqual([route for route, _bearer, _body in self.asked], ["/v1/desk/offered", "/v1/sessions/ledger/pass"])
        self.assertEqual(self.asked[1][2], {"schema": 1, "kinds": ["forge_tickets", "forge_issue"],
                                            "scope": {"repos": [self.cfg.control_repo], "issue": None, "pull": None, "subject": None}})
        self.assertNotIn(MEET, said, "the call's address is no word of the log")
        self.assertIn(f"::add-mask::{PASS}", said)

    def test_the_page_goes_to_the_broker_from_the_jobs_own_file(self):
        self.quiet(desk_home.prepare, hand=lambda: 0)
        sent = []

        def post(_broker, route, _bearer, body):
            sent.append((route, body))
            return 200, {"schema": 1, "offered": JOIN}
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(desk_home.desk_service.prepared(post=post, fetch=lambda *_a: (None, [])), 0)
        self.assertEqual((sent[0][0], sent[0][1]["offer"], sent[0][1]["call"]["issue"], sent[0][1]["call"]["anchor"]), ("/v1/desk/prepared", JOIN, 100_001, ""))

    def test_an_offer_that_is_not_one_makes_no_page(self):
        for told in ({"date": "2026-12-09", "meet": "https://elsewhere.example/x", "join": JOIN}, {"date": "2026-12-09", "meet": MEET, "join": "dsj_" + "c" * 24},
                     {"date": "2026-12-09"}, {"date": "2026-12-09", "path": "x"}, {"date": 7}, None):
            with self.subTest(told):
                answer = dict(self.post("", "/v1/desk/offered", lambda: "t", {})[1], inputs=told)
                with mock.patch.object(self, "post", lambda broker, route, bearer, body, _was=self.post, **more:
                                       (200, answer) if route == "/v1/desk/offered" else _was(broker, route, bearer, body, **more)):
                    code, _said = self.quiet(desk_home.prepare, hand=lambda: self.fail("handed over"))
                self.assertNotEqual(code, 0)

    def test_the_broker_s_refusal_ends_it(self):
        with mock.patch.object(self, "post", lambda *_a, **_k: (409, {"error": "conflict", "reason": "no offer of this business waits for its page"})):
            code, said = self.quiet(desk_home.prepare, hand=lambda: self.fail("handed over"))
        self.assertNotEqual(code, 0)
        self.assertIn("no offer of this business waits", said)
        self.assertEqual((self.commands, self.forge.made), ([], []))


class Finish(Runs):
    def test_the_page_says_what_the_call_left(self):
        code, said = self.quiet(desk_home.finish)
        self.assertEqual(code, 0, said)
        about = [body for number, body in self.forge.said if number == 100_001]
        self.assertTrue(any("Ship it" in body for body in about), about)
        self.assertTrue(any("The founders' notes." in body for body in about))
        self.assertNotIn("The founders' notes.", said, "their words are no word of the log")
        self.assertEqual([name for name, _argv, _env in self.commands], ["desk_seat.py", "desk_finish.py", "ledger_lost.py"])
        self.assertNotIn("tick", json.dumps([argv for _name, argv, _env in self.commands]))

    def test_what_the_desk_left_is_taken_only_by_a_run_that_can_write_it_down(self):
        self.quiet(desk_home.finish)
        self.assertEqual([body for route, _bearer, body in self.asked if route == "/v1/desk/finished"],
                         [{"schema": 1, "id": DONE}, {"schema": 1, "id": DONE, "done": True}])
        self.asked.clear()
        with mock.patch.object(self, "post", lambda broker, route, bearer, body, _was=self.post, **more:
                               (403, {"error": "forbidden"}) if route.endswith("/pass") else _was(broker, route, bearer, body, **more)):
            self.assertNotEqual(self.quiet(desk_home.finish)[0], 0)
        self.assertEqual(self.asked, [], "never fetched without a pass")

    def told_done(self):
        return any(body.get("done") for _route, _bearer, body in self.asked)

    def test_a_run_that_failed_half_way_is_not_done_and_the_next_writes_only_what_is_missing(self):
        """The desk's notes are the founders' words: neither lost nor on the page twice."""
        self.files["live.json"] = base64.b64encode(json.dumps({"items": [{"id": "live/9.1/1", "text": "Ship the page", "state": "heard"}]}).encode()).decode()
        self.files["tickets.json"] = base64.b64encode(b"x").decode()
        self.files["media.json"] = base64.b64encode(b"x").decode()
        items = [{"name": "a.png", "key": f"acme/{77}-1/a.png", "kind": "picture", "bytes": 9, "sha256": "0" * 64}]
        kept = {}

        def append(_gh, _cfg, base, line, _body="", once=""):
            self.assertEqual(base, "Reviews")
            self.assertTrue(once.startswith(DONE))
            if once in kept and kept[once] != line:
                raise ledgerwrite.NotWritten("the store did not take it: differs")
            kept[once] = line
        real, broken = self.forge.comment, []

        def comment(org, repo, number, body):
            if "desk-call-notes" in body and not broken:
                broken.append(1)
                raise GitHubError(502, "POST", "x", "away")
            return real(org, repo, number, body)
        with mock.patch.object(desk_finish.ledgerwrite, "append", append), mock.patch.object(desk_finish.receipt, "parse_media", lambda *_a: ("made", items)), \
                mock.patch.object(desk_finish.ghosttickets, "parse_file", lambda *_a: (["one"], [])), \
                mock.patch.object(desk_finish.ghosttickets, "request_comment", lambda _r, _i, _p, run, *_a: f"tickets of run {run}"), \
                mock.patch.object(desk_finish.desk, "live_items", lambda _d: [{"ticket": "", "state": "heard", "text": "Ship the page"}]), \
                mock.patch.object(self.forge, "comment", comment):
            self.assertNotEqual(self.quiet(desk_home.finish)[0], 0)
            self.assertFalse(self.told_done())
            os.environ["GITHUB_RUN_ID"] = "78"
            code, said = self.quiet(desk_home.finish)
            self.assertEqual((code, self.told_done()), (0, True), said)
            written, lines = list(self.forge.said), dict(kept)
            os.environ["GITHUB_RUN_ID"] = "79"
            self.assertEqual(self.quiet(desk_home.finish)[0], 0)
        self.assertEqual((self.forge.said, kept), (written, lines), "a third writes nothing")
        for mark in ("desk-artifacts", "desk-call-notes", "desk-call-live"):
            self.assertEqual(sum(f"<!-- {mark} " in body for _n, body in written), 1, mark)
        self.assertEqual(sorted(once.split()[1] for once in kept), ["media", "tickets"])

    def test_another_refusal_of_the_ledger_fails_the_run(self):
        def append(*_args, **_kwargs):
            raise ledgerwrite.NotWritten("the store did not take it: refused (not_a_writer)")
        with mock.patch.object(desk_finish.ledgerwrite, "append", append), mock.patch.object(desk_finish.ghosttickets, "parse_file", lambda *_a: (["one"], [])), \
                mock.patch.object(desk_finish.ghosttickets, "request_comment", lambda *_a: "x"):
            self.assertNotEqual(self.quiet(desk_home.finish)[0], 0)
        self.assertFalse(self.told_done())

    def test_a_broker_that_does_not_hear_it_fails_no_run(self):
        with mock.patch.object(self, "post", lambda broker, route, bearer, body, _was=self.post, **more:
                               (404, {}) if body.get("done") else _was(broker, route, bearer, body, **more)):
            code, said = self.quiet(desk_home.finish)
        self.assertEqual(code, 0)
        self.assertIn("did not hear that this call is written down (404)", said)

    def test_a_ledger_line_written_nowhere_fails_the_run_at_its_end(self):
        with mock.patch.object(ledger_lost.ledgerwrite, "lost", return_value=["runs"]):
            code, said = self.quiet(desk_home.finish)
        self.assertEqual((code, [name for name, _argv, _env in self.commands][-2:]), (1, ["ledger_lost.py", "ledger_lost.py"]), said)
        self.assertTrue(self.forge.said, "after everything else")


class Credentials(Runs):
    def test_no_command_gets_a_way_to_the_jobs_identity(self):
        self.quiet(desk_home.prepare, hand=lambda: 0)
        self.quiet(desk_home.finish)
        self.assertEqual({name for name, _argv, _env in self.commands}, set(MAINS))
        for name, _argv, env in self.commands:
            self.assertEqual([key for key, value in env.items() if value == "job-token" or key.startswith("ACTIONS_")], [], name)
            self.assertEqual(env["AGENT_RUN_PLACE"], "forge", name)

    def test_each_ask_has_its_own_token(self):
        self.quiet(desk_home.finish)
        self.assertEqual(len({bearer for _route, bearer, _body in self.asked}), len(self.asked))


class Files(unittest.TestCase):
    """Any job of the repository can read a run's inputs, and any job can be started by who may start one."""

    def setUp(self):
        if not os.path.isdir(os.path.join(ROOT, ".forgejo")):
            self.skipTest("a copy for another company has no home on a forge")
        self.docs = {verb: yaml.safe_load(pathlib.Path(home_files.FOLDER, f"desk-{verb}.yml").read_text(encoding="utf-8")) for verb in ("prepare", "finish")}

    def test_one_job_for_the_brokers_start_alone(self):
        for verb, doc in self.docs.items():
            (job,) = doc["jobs"].values()
            self.assertEqual(set(job), {"name", "if", "runs-on", "enable-openid-connect", "timeout-minutes", "steps"}, "no outputs: any run could read them")
            self.assertEqual(job["if"], f"vars.AGENTS_ENABLED == 'true' && github.actor == '{home_files.STARTER}'")
            self.assertEqual((job["runs-on"], job["enable-openid-connect"]), (home_files.WORK_ON, True))
            self.assertFalse([step for step in job["steps"] if "uses" in step], "no action: the pods don't reach where they come from, and no artifact of a call's")

    def test_a_run_is_told_the_brokers_id_alone(self):
        for verb, name in (("prepare", "offer"), ("finish", "finished")):
            self.assertEqual(list((self.docs[verb].get("on") or self.docs[verb].get(True))["workflow_dispatch"]["inputs"]), [name])

    def test_the_code_is_mains_by_the_same_words_as_every_home_run(self):
        for verb, doc in self.docs.items():
            first, second = doc["jobs"]["desk"]["steps"]
            self.assertEqual(first["run"].strip(), home_files.CHECKOUT.strip())
            self.assertEqual((second["run"], second["env"]["AGENT_BROKER_URL"]), (f"python3 scripts/desk_home.py {verb}", home_files.BROKER))
            self.assertFalse(re.search(r"\$\{\{", first["run"] + second["run"]), "an input is never text of a command")
            self.assertNotIn("github.token", json.dumps(second))


class Lines(unittest.TestCase):
    """A line of the desk's on a call's page counts by its run: while the engine lives on the forge, of the forge's folder too."""

    def info(self, folder):
        return {"id": 77, "path": f"{folder}/workflows/desk-finish.yml", "head_branch": "main", "event": "workflow_dispatch", "status": "completed", "conclusion": "success",
                "created_at": "2026-12-09T18:00:00Z", "run_started_at": "2026-12-09T18:00:00Z", "updated_at": "2026-12-09T18:05:00Z"}

    AT = datetime(2026, 12, 9, 18, 4, tzinfo=timezone.utc)

    def page(self, info, at=AT, page=True):
        return bool(starts.checked_run(None, "acme", "control", 77, info, ("desk-finish.yml",), "main", at=at, page=page))

    def test_by_where_the_engine_runs(self):
        for place, folder, counts in (("", ".github", True), ("", ".forgejo", False), ("forge", ".forgejo", True), ("forge", ".github", True), ("forge", ".gitea", False)):
            with self.subTest(place=place, folder=folder), mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": place}):
                self.assertIs(self.page(self.info(folder)), counts)

    def test_there_it_is_the_desks_own_run_while_it_ran_and_never_a_ledgers_line(self):
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge"}):
            there = self.info(".forgejo")
            self.assertFalse(self.page(there, page=False), "a ledger's line is proven by the store alone")
            self.assertFalse(self.page({**there, "path": ".forgejo/workflows/work.yml"}))
            self.assertFalse(self.page({**there, "head_branch": "another"}))
            self.assertFalse(self.page(there, at=self.AT + timedelta(hours=1)))
            self.assertFalse(self.page(None))

    def test_a_run_the_store_knows_by_its_ledger_lines_counts_near_one_of_them(self):
        known = github.ForgeRun(77, ".github/workflows/desk-finish.yml")
        known.wrote.add("2026-12-09T18:03:30Z")
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge"}):
            self.assertTrue(self.page(known))
            self.assertFalse(self.page(known, page=False), "that second is another line's")
            self.assertFalse(self.page(known, at=self.AT + timedelta(hours=1)))
            other = github.ForgeRun(77, ".github/workflows/work.yml")
            other.wrote.add("2026-12-09T18:03:30Z")
            self.assertFalse(self.page(other))


class Place(unittest.TestCase):
    def test_on_github_nothing_changes(self):
        gh = object()
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": ""}), mock.patch.object(runtime, "github_from_env", return_value=gh), \
                mock.patch.object(homes, "by_pass", side_effect=AssertionError("asked")):
            self.assertIs(deskplace.client(None), gh)


if __name__ == "__main__":
    unittest.main()
