"""The company's GitHub Actions runs, their jobs and a job's log, for a ghost's
run (broker/runreads.py, POST /v1/session/runs): which runs, what the token may
do, and that no credential in a log comes through.

Run: python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import checkswatch  # noqa: E402
import relay  # noqa: E402
import runreads  # noqa: E402
import test_broker  # noqa: E402
from test_session_grant import ANCHOR, SESSIONS, SessionCase  # noqa: E402
from test_broker import NOW, claims, sign  # noqa: E402

ORG = test_broker.CONFIG["businesses"][0]["repository"].split("/")[0] if isinstance(test_broker.CONFIG.get("businesses"), list) else "example-org"
APP = f"{ORG}/app"
TOKEN = "ghs_" + "t" * 40
SIGNED = "https://productionresultssa1.blob.core.windows.net/logs/7?sig=" + "s" * 40
FAKE_KEY = "ghp_" + "Ab1" * 12
STAMP = "2026-12-22T19:21:58.1234567Z "


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def run(number, branch="main", full=APP, status="completed", result="failure"):
    return {"id": number, "name": "CI", "display_title": "Fix it", "event": "push", "head_branch": branch, "head_sha": "a" * 40, "run_attempt": 1,
            "status": status, "conclusion": result, "run_started_at": "2026-12-22T19:00:00Z", "updated_at": "2026-12-22T19:09:00Z",
            "head_repository": {"full_name": full}}


class FakeGitHub:
    def __init__(self):
        self.calls, self.fail, self.location, self.left = [], {}, SIGNED, {}
        self.private = {"app": True, "open": False, "closed": True}
        self.runs = {1: run(1), 2: run(2, "agent/issue-12"), 3: run(3, "main", "somebody/app"), 4: run(4, "agent/issue-99"), 5: run(5, status="in_progress", result=None)}

    def __call__(self, method, url, headers, body, timeout):
        path = url.replace(checkswatch.GITHUB_API, "")
        self.calls.append((method, path, headers.get("Authorization", ""), json.loads(body) if body else None))
        for part, answer in self.fail.items():
            if part in path:
                return answer
        ok = lambda data, status=200: (status, dict(self.left), json.dumps(data).encode())  # noqa: E731
        if path.endswith("/access_tokens"):
            return ok({"token": TOKEN, "expires_at": checkswatch._iso(NOW + 3600)}, 201)
        parts = path.split("?")[0].split("/")
        name = parts[3] if len(parts) > 3 else ""
        if parts[2] != ORG or name not in self.private:
            return 404, {}, b"{}"
        rest = "/".join(parts[4:])
        if rest == "installation":
            return ok({"id": 4242})
        if rest == "":
            return ok({"full_name": f"{ORG}/{name}", "private": self.private[name], "default_branch": "main"})
        if rest == "actions/runs":
            wanted = "agent/issue-12" if "agent" in path else "main"
            return ok({"workflow_runs": [r for r in self.runs.values() if r["head_branch"] == wanted]})
        if rest.endswith("/jobs"):
            return ok({"jobs": [{"id": 70 + int(parts[6]), "name": "Tests", "status": "completed", "conclusion": "failure",
                                 "steps": [{"name": "Set up", "conclusion": "success"}, {"name": "Run the tests", "conclusion": "failure"}]}]})
        if rest.startswith("actions/runs/"):
            found = self.runs.get(int(parts[6]))
            return ok(found) if found else (404, {}, b"{}")
        if rest.endswith("/logs"):
            return 302, {"location": self.location}, b""
        if rest.startswith("actions/jobs/"):
            number = int(parts[6])
            return ok({"id": number, "run_id": number - 70, "name": "Tests", "status": self.runs[number - 70]["status"], "conclusion": "failure", "steps": []})
        return 404, {}, b"{}"


class Homes:
    def __init__(self, home="github"):
        self.home = home

    def home_of(self, business, repository, now):
        return self.home

    def public(self, business, repository, now):
        return False


class RunReadsTest(SessionCase):
    def setUp(self):
        super().setUp()
        self.gh, self.log, self.opened = FakeGitHub(), b"", []

        def open_log(url):
            self.opened.append(url)
            return self.log[-runreads.MAX_LOG_KEPT:], len(self.log)
        watch = checkswatch.ChecksWatch((), self.dir.name, None, log=lambda **f: None, send=self.gh, jwt=lambda *a: "app-word")
        os.makedirs(os.path.join(self.dir.name, "example"), exist_ok=True)
        for name, value in zip(checkswatch.APP_FILES, ("12", "key")):
            with open(os.path.join(self.dir.name, "example", name), "w", encoding="ascii") as handle:
                handle.write(value)
        self.reads = runreads.RunReads(("example",), watch, Homes(), open_log=open_log, clock=lambda: self.now)
        self.broker.run_reads = self.port.runs = self.reads

    def redeemed(self, reads="", repository=APP, issue=12):
        self.run_number = getattr(self, "run_number", 70000) + 1
        body = {"purpose": "author", "session_anchor": ANCHOR, **({"repository": repository, "issue": issue} if repository else {}),
                **({"reads": reads} if reads else {})}
        status, answer = self.ask(sign(claims(run_id=str(self.run_number))), "author", json.dumps(body).encode())
        self.assertEqual(status, 200, self.last())
        status, answer = self.redeem(answer["ticket"])
        self.assertEqual(status, 200)
        return answer["session"]

    def read(self, grant, **ask):
        return self.call("POST", "/v1/session/runs", grant, {"schema": 1, **ask})

    def test_a_run_reads_its_own_repositorys_default_branch_and_its_own_change(self):
        session = self.redeemed()
        self.assertIs(session["runs"], True)
        grant = session["grant"]
        status, found = self.read(grant)
        self.assertEqual((status, [r["run"] for r in found["runs"]]), (200, [1, 5]), "a fork's `main` is not ours")
        self.assertEqual(found["runs"][0]["result"], "failure")
        self.assertEqual([r["run"] for r in self.read(grant, of="mine")[1]["runs"]], [2])
        status, jobs = self.read(grant, run=2)
        self.assertEqual((status, jobs["jobs"][0]["failed_steps"]), (200, ["Run the tests"]))
        for other in (3, 4, 9):
            self.assertEqual(self.read(grant, run=other)[0], 404, "a fork's, another ghost's change, none")
            if other != 9:
                self.assertEqual(self.read(grant, job=70 + other)[0], 404, "nor their logs")
        self.assertEqual(self.opened, [])

    def test_the_token_is_for_that_repository_with_reads_alone_and_stays_here(self):
        grant = self.redeemed()["grant"]
        self.log = b"boom\n"
        answers = [self.read(grant), self.read(grant, run=1), self.read(grant, job=71)]
        minted = [c for c in self.gh.calls if c[1].endswith("/access_tokens")]
        self.assertEqual([c[3] for c in minted], [{"repositories": ["app"], "permissions": {"actions": "read", "metadata": "read"}}], "once, and held")
        self.assertEqual({c[0] for c in self.gh.calls if c not in minted}, {"GET"})
        said = json.dumps(answers) + json.dumps(self.lines, default=str)
        self.assertNotIn(TOKEN, said)
        self.assertNotIn("sig=", said, "nor the log's signed address")
        self.assertNotIn("boom", json.dumps(self.lines, default=str), "the log is not logged")

    def test_other_repositories_as_far_as_the_runs_word_goes(self):
        for reads, name, status in (("", "open", 403), ("", "closed", 403), ("public", "open", 200), ("public", "closed", 404),
                                    ("company", "closed", 200), ("company", "nowhere", 404)):
            with self.subTest(reads=reads, name=name):
                grant = self.redeemed(reads)["grant"]
                self.assertEqual(self.read(grant, repository=name)[0], status)
                if status == 404:
                    self.assertEqual(self.read(grant, repository=name)[1], self.read(grant, repository="nothing-like-it")[1], "it learns no private name")
        self.assertEqual(self.read(self.redeemed("company")["grant"], repository="closed", of="mine")[0], 404, "its change is in its own repository alone")

    def test_a_log_comes_from_its_end_without_colours_or_credentials(self):
        grant = self.redeemed()["grant"]
        jwt = "eyJ" + "a" * 20 + "." + "b" * 20 + "." + "c" * 20
        lines = ["\x1b[31mFAILED\x1b[0m tests/test_x.py", f"pushing with {FAKE_KEY}", f"half {FAKE_KEY[:9]}\x1b[1m{FAKE_KEY[9:]}", "Authorization: Bearer abcdefghijklmnop1234",
                 "git clone https://someone:hunter2hunter2@example.org/x", f"jwt {jwt}", "-----BEGIN RSA PRIVATE" + " KEY-----", "MIIabcdef", "-----END RSA PRIVATE KEY-----", "the end"]
        self.log = "\r\n".join(STAMP + line for line in lines).encode()
        status, answer = self.read(grant, job=71)
        self.assertEqual(status, 200, answer)
        log = answer["log"]
        self.assertTrue(log.startswith("19:21:58 FAILED tests/test_x.py\n") and log.endswith("the end"), log)
        for secret in (FAKE_KEY, FAKE_KEY[9:], "abcdefghijklmnop1234", "hunter2", jwt, "MIIabcdef"):
            self.assertNotIn(secret, log)
        self.assertEqual((answer["cut"], answer["next_skip"]), (False, None))
        self.assertEqual(self.opened, [SIGNED])

    def test_no_page_boundary_splits_a_credential(self):
        grant = self.redeemed()["grant"]
        self.log = ("x" * 50 + f"\nkey {FAKE_KEY} here\n" + "y" * 50 + "\n").encode()
        shown = ""
        for skip in range(0, 160):
            status, answer = self.read(grant, job=71, bytes=7, skip=skip) if skip < 60 else (200, self.reads.answer("example", APP, 12, "", {
                "repository": "", "of": "default", "failed": False, "run": None, "job": 71, "bytes": 7, "skip": skip})[1])
            self.assertEqual(status, 200)
            shown += answer["log"] + "|"
        self.assertNotIn("Ab1", shown)
        self.assertNotIn("ghp_", shown)

    def test_a_key_whose_start_was_cut_away_is_masked_too(self):
        self.assertEqual(runreads.clean_log(b"rest of a line\nMIIabc\nMIIdef\n-----END PRIVATE KEY-----\nafter\n", cut=True), "[masked]\nafter\n")
        self.assertEqual(runreads.clean_log(b"before\n-----BEGIN PRIVATE" + b" KEY-----\nMIIabc\n"), "before\n[masked]")

    def test_pages_of_a_long_log(self):
        grant = self.redeemed()["grant"]
        self.log = b"".join(b"%06d\n" % n for n in range(1000))
        first = self.read(grant, job=71, bytes=700)[1]
        self.assertEqual((first["log"][:7], first["cut"], first["next_skip"], first["size"]), ("000900\n", True, 700, 7000))
        self.assertIn("700 bytes of about 7000: the start is cut off", first["note"])
        self.assertEqual(self.read(grant, job=71, bytes=700, skip=first["next_skip"])[1]["log"][:7], "000800\n")

    def test_the_logs_address_is_githubs_storage_or_nothing(self):
        grant = self.redeemed()["grant"]
        for bad in ("http://x.blob.core.windows.net/a", "https://169.254.169.254/latest", "https://blob.core.windows.net.example.org/a", "https://u" + "@x.blob.core.windows.net/a",
                    "https://x.blob.core.windows.net:8443/a", ""):
            self.gh.location = bad
            self.assertEqual(self.read(grant, job=71)[1].get("reason"), "log_address", bad)
        self.assertEqual(self.opened, [])

    def test_a_job_that_still_runs_and_a_log_that_is_gone(self):
        grant = self.redeemed()["grant"]
        self.assertEqual(self.read(grant, job=75)[1]["error"], "not_finished")
        self.gh.fail = {"/logs": (410, {}, b"")}
        self.assertEqual(self.read(grant, job=71)[1]["error"], "no_log")

    def test_githubs_limit_backs_off(self):
        grant = self.redeemed()["grant"]
        self.gh.fail = {f"/repos/{APP}": (403, {"x-ratelimit-remaining": "0"}, b"{}")}
        self.assertEqual(self.read(grant)[1]["reason"], "rate_limited")
        self.gh.fail = {}
        before = len(self.gh.calls)
        self.assertEqual(self.read(grant)[1]["reason"], "github_low")
        self.assertEqual(len(self.gh.calls), before, "not asked again before the reset")

    def test_the_last_of_the_hours_allowance_is_not_for_ghosts(self):
        grant = self.redeemed()["grant"]
        self.gh.left = {"x-ratelimit-remaining": str(runreads.FLOOR - 1), "x-ratelimit-reset": str(int(NOW + 1500))}
        first = self.read(grant)
        self.assertEqual((first[0], first[1]["reason"]), (503, "github_low"))
        self.assertIn("low: try again in 26 minutes", first[1]["say"])
        self.gh.left = {}
        self.now += 1501
        self.assertEqual(self.read(grant)[0], 200, "again after the reset")

    def test_the_same_read_twice_costs_one(self):
        grant = self.redeemed()["grant"]
        self.read(grant)
        before = len(self.gh.calls)
        self.read(grant)
        self.assertEqual(len(self.gh.calls), before)
        self.now += runreads.FRESH_SECONDS + 1
        self.read(grant)
        self.assertGreater(len(self.gh.calls), before)

    def test_a_run_has_a_limit_and_it_outlives_a_restart(self):
        grant = self.redeemed()["grant"]
        for _ in range(runreads.MAX_A_RUN - 1):
            self.assertEqual(self.read(grant)[0], 200)
        kept = self.broker.ghost_sessions.grants.snapshot(self.now)
        self.broker.ghost_sessions.grants = self.port.desk.grants = broker.SessionGrants()
        self.assertEqual(self.port.desk.grants.restore(json.loads(json.dumps(kept)), self.now), 1)
        self.assertEqual([self.read(grant)[0] for _ in range(2)], [200, 429])

    def test_off_and_moved_and_no_repository(self):
        grant = self.redeemed()["grant"]
        for home, status in (("forge", 409), (None, 503)):
            self.reads.homes = Homes(home)
            self.assertEqual(self.read(grant)[0], status)
        self.port.runs = self.broker.run_reads = None
        self.assertEqual(self.read(grant)[0], 404)
        self.assertNotIn("runs", self.redeemed())

    def test_main_makes_the_reads_before_the_port_that_answers_them(self):
        """The port takes each part once, when it is made: one that main() sets later would stay None there, and its route answer 404 for good."""
        import ast
        with open(broker.__file__, encoding="utf-8") as handle:
            main = next(n for n in ast.parse(handle.read()).body if isinstance(n, ast.FunctionDef) and n.name == "main")
        (port,) = [n for n in ast.walk(main) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "SessionPort"]
        given = {k.value.attr for k in port.keywords if isinstance(k.value, ast.Attribute) and isinstance(k.value.value, ast.Name) and k.value.value.id == "broker"}
        self.assertLessEqual({"run_reads", "record_reads"}, given)
        later = {t.attr for n in ast.walk(main) if isinstance(n, ast.Assign) and n.lineno > port.lineno for t in n.targets
                 if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "broker"}
        self.assertEqual(given & later, set())

    def test_the_ask_is_held_to_its_shape(self):
        for bad in ({}, {"schema": 2}, {"schema": 1, "run": 1, "job": 2}, {"schema": 1, "bytes": 5}, {"schema": 1, "job": 1, "bytes": 10 ** 7}, {"schema": 1, "job": True},
                    {"schema": 1, "repository": "a/b"}, {"schema": 1, "repository": ".."}, {"schema": 1, "repository": "x.git"}, {"schema": 1, "of": "agent/issue-3"},
                    {"schema": 1, "job": 1, "skip": -1}, {"schema": 1, "more": 1}, {"schema": 1, "failed": "yes"}):
            self.assertIsNone(runreads.read_ask(json.dumps(bad).encode()), bad)
        self.assertIsNone(runreads.read_ask(b"nope"))


class Switch(unittest.TestCase):
    def test_off_unless_the_business_says_so(self):
        entry = {"sources": []}
        read = lambda e: relay.parse_events_config(json.dumps({"businesses": {"example": e}}), {"example"}).run_readers  # noqa: E731
        self.assertEqual(read(entry), ())
        self.assertEqual(read({**entry, "run_reads": True}), ("example",))
        self.assertEqual(read({**entry, "run_reads": False}), ())
        with self.assertRaises(relay.EventsConfigError):
            read({**entry, "run_reads": "yes"})


if __name__ == "__main__":
    unittest.main()
