"""The scheduled jobs' own GitHub tokens (broker/schedtoken.py; docs/
schedules.md, "The scheduled jobs' own budget"): a scheduled run's ledgers
job, by its identity token (schedule.yml, the environment `agents`), gets a
ticket; its prepare and file jobs exchange it for tokens of the business's
scheduled jobs' App, for the permissions they ask (at most the App's) and
the repositories they name. No App: 404 `no_app`, and the run mints from the
fleet's App. Nothing here touches the network.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import schedtoken  # noqa: E402
import test_broker  # noqa: E402
from test_broker import NOW, REPO, Case, claims, sign  # noqa: E402

SCHEDULE = f"{REPO}/.github/workflows/schedule.yml@refs/heads/main"
TOKEN = "ghs_" + "s" * 36


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def job_claims(**changes) -> dict:
    """A job of schedule.yml in the environment `agents` (prepare, observe, file)."""
    base = {"sub": f"repo:{REPO}:environment:agents", "workflow": "Schedule", "workflow_ref": SCHEDULE, "job_workflow_ref": SCHEDULE,
            "environment": "agents", "run_id": "999501"}
    base.update(changes)
    return claims(**base)


def iso(t):
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class FakeGitHub:
    def __init__(self):
        self.calls = []
        self.answer = None
        self.pad = ""               # GitHub describes a repository in 5-7 KB

    def __call__(self, method, url, headers, body, timeout, limit=None):
        path = url.replace("https://api.github.com", "")
        self.calls.append((method, path, headers.get("Authorization", "")[:16], json.loads(body) if body else None))
        if self.answer is not None:
            return self.answer
        if method == "POST" and path == "/app/installations/333/access_tokens":
            asked = json.loads(body)
            names = asked.get("repositories") or ["agents", "app", "site"]
            return 201, json.dumps({"token": TOKEN, "expires_at": iso(NOW + 3600), "account": {"login": "example-org"},
                                    "permissions": dict(asked["permissions"], metadata="read"),
                                    "repositories": [dict({"name": n}, **({"description": self.pad} if self.pad else {})) for n in names]}).encode()
        return 404, b'{"message":"Not Found"}'


class ScheduleToken(Case):
    def setUp(self):
        super().setUp()
        self.app_dir = os.path.join(self.dir.name, "schedule-app")
        os.makedirs(os.path.join(self.app_dir, "example"))
        for name, value in (("github_app_id", "4021"), ("github_app_installation_id", "333"), ("github_app_private_key", "a stand-in")):
            with open(os.path.join(self.app_dir, "example", name), "w", encoding="ascii") as handle:
                handle.write(value)
        self.github = FakeGitHub()
        self.broker.schedule = schedtoken.ScheduleDesk(self.app_dir, send=self.github, jwt=lambda app_id, key, now: f"jwt-{app_id}")

    def ticket(self, token=None):
        headers = {"authorization": f"Bearer {token if token is not None else sign(job_claims())}"}
        return self.broker.handle("POST", "/v1/schedule/ticket", headers, "192.0.2.71", b"")

    def ask(self, body=None, ticket=None):
        if ticket is None:
            status, answer = self.ticket()
            self.assertEqual(status, 200, self.lines[-1])
            ticket = answer["ticket"]
        raw = json.dumps(body if body is not None else {"permissions": {"issues": "write"}, "repositories": ["app"]}).encode()
        return self.broker.handle("POST", "/v1/schedule/token", {"authorization": f"Bearer {ticket}"}, "192.0.2.71", raw)

    def mints(self):
        return [c for c in self.github.calls if c[1].endswith("/access_tokens")]

    def test_a_scheduled_run_gets_its_own_apps_token_for_its_ticket(self):
        status, issued = self.ticket()
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual((set(issued), issued["uses"], issued["expires_at"]), ({"ticket", "expires_at", "uses"}, 6, NOW + 6 * 3600))
        self.assertRegex(issued["ticket"], r"\A[A-Za-z0-9_-]{43}\Z")
        self.assertFalse(self.mints(), "a ticket costs GitHub nothing")
        status, body = self.ask(ticket=issued["ticket"])
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(body, {"token": TOKEN, "expires_at": NOW + 3600, "app": "schedule"})
        self.assertEqual(self.mints(), [("POST", "/app/installations/333/access_tokens", "Bearer jwt-4021",
                                         {"permissions": {"issues": "write"}, "repositories": ["app"]})])
        line = self.lines[-1]
        self.assertEqual((line["event"], line["decision"], line["business"], line["run_id"], line["permissions"], line["repositories"]),
                         ("schedule_token", "minted", "example", "999501", {"issues": "write"}, 1))
        for secret in (TOKEN, issued["ticket"]):
            self.assertNotIn(secret, json.dumps(self.lines), "never a token or a ticket in the log")

    def test_a_ticket_is_good_for_six_mints(self):
        ticket = self.ticket()[1]["ticket"]
        for _ in range(6):
            self.assertEqual(self.ask(ticket=ticket)[0], 200)
        self.assertEqual(self.ask(ticket=ticket)[0], 403)
        self.assertEqual(self.lines[-1]["reason"], "unknown_ticket")
        self.assertEqual(self.ask(ticket="x" * 43)[0], 403, "a ticket it never issued")
        self.assertEqual(self.ask(ticket="short")[0], 403)
        self.assertEqual(len(self.mints()), 6)

    def test_an_expired_ticket_is_refused(self):
        ticket = self.ticket()[1]["ticket"]
        self.broker.clock = lambda: NOW + 6 * 3600 + 1
        self.assertEqual(self.ask(ticket=ticket)[0], 403)

    def test_no_repositories_is_every_repository_the_installation_covers(self):
        status, body = self.ask({"permissions": {"metadata": "read", "contents": "read", "issues": "read", "pull_requests": "read",
                                                 "checks": "read", "statuses": "read", "actions": "read"}})
        self.assertEqual(status, 200, self.lines[-1])
        self.assertNotIn("repositories", self.mints()[0][3])

    def test_no_app_is_404_and_no_ticket_so_the_run_falls_back(self):
        os.remove(os.path.join(self.app_dir, "example", "github_app_private_key"))
        status, body = self.ticket()
        self.assertEqual((status, body), (404, {"error": "no_app"}))
        self.assertEqual((self.lines[-1]["event"], self.lines[-1]["decision"], self.lines[-1]["reason"]), ("schedule_ticket", "served", "no_app"))
        self.broker.schedule = schedtoken.ScheduleDesk("", send=self.github)
        self.assertEqual(self.ticket()[0], 404, "no directory at all: the same")
        self.assertFalse(self.mints())

    def test_more_than_the_app_gives_is_a_bad_request(self):
        for body in ({"permissions": {"contents": "write"}}, {"permissions": {"administration": "read"}}, {"permissions": {}},
                     {"permissions": {"issues": "admin"}}, {"permissions": {"issues": "write"}, "repositories": ["a/b"]},
                     {"permissions": {"issues": "write"}, "repositories": ["a", "a"]}, {"permissions": {"issues": "write"}, "other": 1},
                     {"repositories": ["app"]}, []):
            self.assertEqual(self.ask(body)[0], 400, body)
        self.assertFalse(self.mints())

    def test_only_schedule_yml_jobs_in_agents_get_a_ticket(self):
        work = f"{REPO}/.github/workflows/work.yml@refs/heads/main"
        for other in (claims(), job_claims(environment="agent-account-1"), job_claims(environment=None),
                      job_claims(runner_environment="github-hosted"), job_claims(event_name="push"),
                      job_claims(job_workflow_ref=work, workflow_ref=work), job_claims(workflow_ref=work),
                      job_claims(repository_id="9"), job_claims(aud="someone-else")):
            self.assertEqual(self.ticket(sign(other))[0], 403, other)
        self.assertEqual(self.broker.handle("POST", "/v1/schedule/ticket", {}, "192.0.2.71", b"")[0], 403)
        self.assertEqual(self.broker.handle("GET", "/v1/schedule/ticket", {}, "192.0.2.71", b"")[0], 405)
        self.assertEqual(self.broker.handle("GET", "/v1/schedule/token", {}, "192.0.2.71", b"")[0], 405)
        token = sign(job_claims())
        self.assertEqual(self.broker.handle("POST", "/v1/schedule/token", {"authorization": f"Bearer {token}"}, "192.0.2.71",
                                            b'{"permissions":{"issues":"write"}}')[0], 403, "an identity token is not a ticket")
        self.assertFalse(self.mints(), "a refused job costs no mint")

    def test_one_identity_token_once(self):
        token = sign(job_claims())
        self.assertEqual(self.ticket(token)[0], 200)
        self.assertEqual(self.ticket(token)[0], 403)
        self.assertEqual(self.lines[-1]["reason"], "replayed_token")

    def test_github_giving_more_or_elsewhere_is_refused(self):
        for answer in ({"permissions": {"issues": "write", "contents": "write"}, "repositories": [{"name": "app"}]},
                       {"permissions": {"issues": "write"}, "repositories": [{"name": "app"}, {"name": "x"}]},
                       {"permissions": {"issues": "write"}, "repositories": [{"name": "app"}], "account": {"login": "other"}}):
            self.github.answer = (201, json.dumps(dict({"token": TOKEN, "expires_at": iso(NOW + 3600)}, **answer)).encode())
            status, body = self.ask()
            self.assertEqual(status, 503)
            self.assertIn(body["reason"], ("other_permissions", "other_repositories", "other_account"))
            self.assertNotIn(TOKEN, json.dumps(body) + json.dumps(self.lines))
        self.github.answer = (403, b'{"message":"rate limited"}')
        self.assertEqual(self.ask()[1], {"error": "unavailable", "reason": "github_403"})

    def test_the_receiver_asks_whether_the_app_is_held(self):
        token = "t" * 40
        path = os.path.join(self.dir.name, "stop_token")
        with open(path, "w", encoding="ascii") as handle:
            handle.write(token)
        self.broker.egress.send = lambda m, u, h, b, t, limit=None: (200, json.dumps({"slug": "example-scheduled-jobs", "name": "example scheduled jobs"}).encode()) \
            if u.endswith("/app") else (200, json.dumps([{"id": 333, "account": {"login": "example-org"}, "repository_selection": "selected",
                                                          "permissions": {"issues": "write"}}]).encode())
        import egress
        real = egress.app_jwt
        egress.app_jwt = lambda app_id, key, now: f"jwt-{app_id}"
        try:
            status, body = self.broker.github_held(f"Bearer {token}", json.dumps({"business": "example", "org": "example-org", "kind": "schedule"}).encode(),
                                                   "192.0.2.80", path)
        finally:
            egress.app_jwt = real
        self.assertEqual(status, 200, body)
        self.assertEqual((body["held"], body["slug"], body["installation"]), (True, "example-scheduled-jobs", 333))

class AfterARestart(ScheduleToken):
    """The tickets outlive a restart in the broker's state file (state.py, `broker.state_file`): its hash, business, owner, run,
    expiry and uses left, never the ticket. 2026-12-23: a restart at 11:34 PT forgot every ticket, seven runs were refused
    `unknown_ticket` in eleven minutes, each minted from the fleet's App, and two planning rounds found no allowance left."""

    def restart(self, at=None):
        """The state file written by this broker, a new broker with a new desk reading it back, as a start does."""
        os.makedirs(os.path.join(self.dir.name, "state"), exist_ok=True)
        state = broker.state_file(self.broker, os.path.join(self.dir.name, "state"))
        state.clock = (lambda: at) if at is not None else self.broker.clock
        self.assertTrue(state.write_once())
        desk = schedtoken.ScheduleDesk(self.app_dir, send=self.github, jwt=lambda app_id, key, now: f"jwt-{app_id}")
        old, self.broker.schedule = self.broker.schedule, desk
        again = broker.state_file(self.broker, os.path.join(self.dir.name, "state"))
        again.clock = state.clock
        counts = again.load()
        return old, counts.get("schedule_tickets", 0)

    def test_a_restart_between_the_ticket_and_the_token(self):
        ticket = self.ticket()[1]["ticket"]
        self.assertEqual(self.ask(ticket=ticket)[0], 200, "the prepare job's token, before the restart")
        _old, restored = self.restart()
        self.assertEqual(restored, 1)
        self.assertEqual(self.ask(ticket=ticket)[0], 200, "the file job's, after it")
        for _ in range(4):
            self.assertEqual(self.ask(ticket=ticket)[0], 200)
        self.assertEqual(self.ask(ticket=ticket)[0], 403, "six in all: the uses left came back, not six more")
        self.assertEqual(self.lines[-1]["reason"], "unknown_ticket")

    def test_the_file_holds_no_ticket(self):
        ticket = self.ticket()[1]["ticket"]
        self.restart()
        with open(os.path.join(self.dir.name, "state", "state.json"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertNotIn(ticket, text)
        import hashlib
        self.assertIn(hashlib.sha256(ticket.encode()).hexdigest(), text)

    def test_a_used_up_ticket_stays_refused(self):
        ticket = self.ticket()[1]["ticket"]
        for _ in range(6):
            self.assertEqual(self.ask(ticket=ticket)[0], 200)
        _old, restored = self.restart()
        self.assertEqual(restored, 0)
        self.assertEqual(self.ask(ticket=ticket)[0], 403)

    def test_an_expired_ticket_stays_refused(self):
        ticket = self.ticket()[1]["ticket"]
        later = NOW + 6 * 3600 + 1
        self.broker.clock = lambda: later
        _old, restored = self.restart(at=later)
        self.assertEqual(restored, 0)
        self.assertEqual(self.ask(ticket=ticket)[0], 403)

    def test_a_ticket_written_before_its_expiry_and_read_after_it_is_refused(self):
        ticket = self.ticket()[1]["ticket"]
        os.makedirs(os.path.join(self.dir.name, "state"), exist_ok=True)
        state = broker.state_file(self.broker, os.path.join(self.dir.name, "state"))
        self.assertTrue(state.write_once())
        later = NOW + 6 * 3600 + 1
        self.broker.schedule = schedtoken.ScheduleDesk(self.app_dir, send=self.github, jwt=lambda app_id, key, now: f"jwt-{app_id}")
        self.broker.clock = lambda: later
        again = broker.state_file(self.broker, os.path.join(self.dir.name, "state"))
        again.clock = lambda: later
        self.assertEqual(again.load().get("schedule_tickets"), 0)
        self.assertEqual(self.ask(ticket=ticket)[0], 403)

    def test_a_foreign_ticket_stays_refused(self):
        self.ticket()
        self.restart()
        self.assertEqual(self.ask(ticket="x" * 43)[0], 403, "never issued")
        self.assertEqual(self.lines[-1]["reason"], "unknown_ticket")

    def test_an_entry_out_of_shape_is_left_out(self):
        desk = schedtoken.ScheduleDesk(self.app_dir)
        good = ["example", "example-org", "999501", NOW + 3600, 3]
        rows = {"a" * 64: good, "b" * 64: ["Example!", "example-org", "999501", NOW + 3600, 3], "c" * 64: ["example", "example-org", "999501", NOW + 99 * 3600, 3],
                "d" * 64: ["example", "example-org", "999501", NOW + 3600, 7], "e" * 64: ["example", "example-org", "run", NOW + 3600, 3],
                "f" * 64: ["example", "example-org", "999501", NOW + 3600, True], "not-a-hash": good, "0" * 64: good[:4]}
        self.assertEqual(desk.restore({"tickets": rows}, NOW), 1)
        self.assertEqual(desk.snapshot(NOW), {"tickets": {"a" * 64: ["example", "example-org", "999501", float(NOW + 3600), 3]}})


if __name__ == "__main__":
    unittest.main()
