"""A paid start lives through an account broker restart, end to end
(ticket 2615, control#4249; docs/shift-doctor.md, "Broker restarts").

The shift doctor counted 41 of 1164 starts in a week voided by 7 broker
restarts, each started again though its model had been paid for once. The
lead's narrowing: the broker's restart must keep a paid start's state and the
start must resume, never be voided, and a unit test shows it.

"Paid" here is the one ticket the run's trusted job asked for and its model
job redeemed: the redeem hands the account's token (behind the lane's egress
proxy, a stand-in for it and a grant that holds the real one), and the model
spends the account's week from then on. So this test plays the real pieces
in order:

  1. the old broker process: the ticket job asks, the model job redeems once,
     and the proxy resolves the grant to the account's real token;
  2. its restart, as the lab rolls a new image: the real state file
     (broker.py `state_file`, state.py) written at the stop, the stop mark
     (`mark_stopped`), and a new process with an empty memory that reads both
     back (`read_previous_stop`, `StateFile.load`);
  3. the same model job carrying on: its proxy resolves the same grant on the
     new process to the account's real token again, with no new ticket and
     no new redeem; the ticket stays spent and the run attempt cannot get a
     second one;
  4. the run's finish job asking whether the restart lost the run
     (scripts/work.py `broker_restart_during`), against the new process's own
     /healthz answer: every grant job finished, so nothing is refunded and no
     restart refund is counted (markers.restart_refunds).

And the contrast, so the test cannot pass on its own: a broker that forgets
the held credentials across the restart (as before 2026-12-14) hands the
proxy nothing for the grant, the model job fails, and the same finish-job
check counts the start as voided by that restart, cause `shutdown`.

GitHub's job list is the repository's FakeGitHub (tests/fake_github.py),
in the shape of GitHub's "List jobs for a workflow run" (REST API version
2022-11-28, docs.github.com/en/rest/actions/workflow-jobs, read 2026-12-19):
each job's `name`, `status`, `conclusion`, `started_at`, `completed_at`.
The broker is the real one (broker/broker.py) with its test fixtures
(broker/tests/test_broker.py, test_egress.py); nothing touches the network.

    python3 -m unittest discover -s tests -p test_broker_restart_resume.py -v
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github  # noqa: F401  (sets up the import path)
from fake_github import FakeGitHub

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for where in (os.path.join(ROOT, "broker"), os.path.join(ROOT, "broker", "tests")):
    if where not in sys.path:
        sys.path.insert(0, where)

import broker  # noqa: E402
import egress  # noqa: E402
import test_broker  # noqa: E402
import test_egress  # noqa: E402

from agentlib import markers  # noqa: E402

import work  # noqa: E402

BROKER_URL = "http://agent-broker.agent-broker.svc.cluster.local:8080"
RUN_ID = 777001          # the run test_broker's identity tokens name
T0 = datetime.fromtimestamp(test_broker.NOW, tz=timezone.utc)   # the ticket job starts
RESTART = T0 + timedelta(minutes=20)                             # the new process starts
FINISH = T0 + timedelta(minutes=55)                              # the finish job asks


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def job(name: str, start: datetime, end: datetime | None, conclusion: str | None) -> dict:
    """A job as GitHub lists it: completed with its conclusion, or still in
    progress with neither a conclusion nor an end."""
    return {"name": name, "status": "completed" if end else "in_progress", "conclusion": conclusion,
            "started_at": markers.iso(start), "completed_at": markers.iso(end) if end else None}


class PaidStartAcrossARestart(test_broker.Case):
    def setUp(self):
        super().setUp()
        self.github = test_egress.FakeGitHub()
        self.egress_dir = os.path.join(self.dir.name, "egress")
        self.app_dir = os.path.join(self.dir.name, "egress-app")
        os.makedirs(os.path.join(self.egress_dir, "example"))
        os.makedirs(os.path.join(self.app_dir, "example"))
        with open(os.path.join(self.egress_dir, "example", "proxy_token"), "w", encoding="ascii") as handle:
            handle.write(test_egress.PROXY_TOKEN + "\n")
        with open(os.path.join(self.dir.name, "example", "scout_key"), "w", encoding="ascii") as handle:
            handle.write(test_egress.SCOUT + "\n")
        self.state_dir = os.path.join(self.dir.name, "state")
        os.makedirs(self.state_dir)
        self.wire(self.broker)
        # The old process: its state directory is new.
        self.assertEqual(broker.read_previous_stop(self.state_dir), "first")
        self.state = broker.state_file(self.broker, self.state_dir)
        self.assertEqual(self.state.load(), {})
        self.cfg = fake_github.cfg()
        self.assertEqual(self.cfg.accounts_source, "broker")

    def wire(self, process: "broker.Broker") -> None:
        """The lane's egress desk with held credentials (test_egress.HELD), as
        the broker's build gives it one; `__post_init__` wires its reader of
        held values (broker.py `held_credential`)."""
        config = egress.parse_egress_config(json.dumps(test_egress.HELD), test_egress.BUSINESSES)
        process.egress = egress.EgressDesk(config, self.egress_dir, self.app_dir, send=self.github, clock=lambda: self.now)
        process.__post_init__()

    def resolve(self, process: "broker.Broker", grant: str):
        port = egress.EgressPort(desk=process.egress, log=lambda **f: self.lines.append(f))
        return port.handle("POST", "/v1/egress/resolve", {"authorization": f"Bearer {test_egress.PROXY_TOKEN}"}, "192.0.2.30",
                           json.dumps({"grant": grant}).encode())

    def paid_start(self) -> tuple[str, dict]:
        """The ticket job asks, the model job redeems: the start is paid."""
        status, body = self.ask(test_broker.sign(test_broker.claims()), "author",
                                json.dumps({"purpose": "author", "repository": "example-org/app", "issue": 4}).encode())
        self.assertEqual(status, 200, self.last())
        status, answer = self.redeem(body["ticket"])
        self.assertEqual(status, 200, self.last())
        # The model's machine holds a stand-in; the proxy gets the real token.
        self.assertNotEqual(answer["token"], test_broker.ACCOUNT_ONE)
        status, resolved = self.resolve(self.broker, answer["egress"]["grant"])
        self.assertEqual(status, 200)
        self.assertEqual(resolved["credentials"][0]["value"], test_broker.ACCOUNT_ONE)
        return body["ticket"], answer

    def restart(self, forget_held: bool = False) -> "broker.Broker":
        """The lab rolls the broker: the old process writes its state at the
        stop and marks it, a new process with an empty memory reads both."""
        self.assertTrue(self.state.flush())
        broker.mark_stopped(self.state_dir)
        keys = broker.Jwks(self.source, 3600, 21600, 30, clock=lambda: self.mono)
        process = broker.Broker(settings=self.settings, accounts_dir=self.dir.name, jwks=keys, clock=lambda: self.now,
                                log=lambda **f: self.lines.append(f))
        self.wire(process)
        if forget_held:
            # A broker that does not read the held values again (before
            # 2026-12-14): the restored grant has no real value to give.
            process.egress.held_value = None
        self.previous_stop = broker.read_previous_stop(self.state_dir)
        restored = broker.state_file(process, self.state_dir).load()
        self.assertGreaterEqual(restored.get("egress", 0), 1)
        self.broker = process
        return process

    def redeems(self) -> int:
        return len([line for line in self.lines if line.get("event") == "redeem" and line.get("decision") == "redeemed"])

    def tickets(self) -> int:
        return len([line for line in self.lines if line.get("event") == "ticket" and line.get("decision") == "issued"])

    def finish_job_asks(self, jobs: list[dict]) -> tuple[str, datetime | None, str]:
        """The run's finish job: the real `broker_restart_during`, its /healthz
        answered by the new process's own handler and its job list by GitHub's
        stand-in."""
        asked = []

        def urlopen(url, timeout=None):
            asked.append(url)
            if url != f"{BROKER_URL}/healthz":
                raise urllib.error.URLError("not served")
            status, body = self.broker.handle("GET", "/healthz", {})
            self.assertEqual(status, 200)
            return Answer(json.dumps(body).encode())

        control = FakeGitHub()
        control.jobs[RUN_ID] = jobs
        with mock.patch.dict(os.environ, {"AGENT_BROKER_URL": BROKER_URL, "GITHUB_RUN_ID": str(RUN_ID)}), \
             mock.patch.object(broker, "STARTED_AT", markers.iso(RESTART)), \
             mock.patch.object(broker, "PREVIOUS_STOP", self.previous_stop), \
             mock.patch.object(work.urllib.request, "urlopen", urlopen):
            found = work.broker_restart_during(control, self.cfg, FINISH)
        self.assertEqual(asked, [f"{BROKER_URL}/healthz"])
        return found

    def refunds_counted(self, found: tuple[str, datetime | None, str]) -> dict:
        """The shift doctor's count of starts voided per restart, over the
        refund line the finish job writes for what it found (none when it
        found nothing)."""
        lost, restarted, cause = found
        comments = []
        if lost:
            line = markers.run_marker("refund", "app", 4, markers.epoch_of(T0), run=RUN_ID, restart=restarted, cause=cause)
            comments.append({"user": {"login": "github-actions[bot]"}, "body": line + f"\nexample-org/app#4: {lost}; this start does not count"})
        return markers.restart_refunds(markers.run_entries(comments, "github-actions[bot]"))

    def test_a_paid_start_resumes_across_a_restart_and_is_not_counted_as_voided(self):
        ticket, answer = self.paid_start()
        self.assertEqual((self.tickets(), self.redeems()), (1, 1))

        process = self.restart()
        self.assertEqual(self.previous_stop, "shutdown")

        # The model job carries on: the same grant, the account's real token.
        status, resolved = self.resolve(process, answer["egress"]["grant"])
        self.assertEqual(status, 200)
        self.assertEqual([(c["field"], c["stand_in"], c["value"]) for c in resolved["credentials"]],
                         [("token", answer["token"], test_broker.ACCOUNT_ONE), ("scout_key", answer["scout_key"], test_egress.SCOUT)])
        self.assertEqual((resolved["run"], resolved["repository"]), (str(RUN_ID), "example-org/app"))

        # No second payment: nothing was asked or redeemed again, the ticket
        # stays spent, and the run attempt cannot be given another one.
        self.assertEqual((self.tickets(), self.redeems()), (1, 1))
        self.spent(ticket, "unknown_or_used_ticket")
        self.refused(test_broker.sign(test_broker.claims()), "ticket_already_issued", "author")
        self.assertEqual((self.tickets(), self.redeems()), (1, 1))

        # The run's jobs all finished across the restart: not voided.
        found = self.finish_job_asks([job("Ticket (author)", T0, T0 + timedelta(minutes=1), "success"),
                                      job("Agent", T0 + timedelta(minutes=2), T0 + timedelta(minutes=50), "success")])
        self.assertEqual(found, ("", None, ""))
        self.assertEqual(self.refunds_counted(found), {})

    def test_a_start_with_forgotten_credentials_is_voided(self):
        """The contrast: the same restart, by a broker that forgot what the
        paid start held, ends the start and the finish job counts it."""
        ticket, answer = self.paid_start()
        process = self.restart(forget_held=True)
        status, resolved = self.resolve(process, answer["egress"]["grant"])
        self.assertEqual(status, 200)
        # The proxy has nothing to put in place of the stand-in: Anthropic
        # refuses it and the model job fails.
        self.assertNotIn("credentials", resolved)

        found = self.finish_job_asks([job("Ticket (author)", T0, T0 + timedelta(minutes=1), "success"),
                                      job("Agent", T0 + timedelta(minutes=2), RESTART + timedelta(minutes=3), "failure")])
        lost, restarted, cause = found
        self.assertIn("the account broker restarted at", lost)
        self.assertIn("it was stopped: a new image or a lab update", lost)
        self.assertEqual((restarted, cause), (RESTART, "shutdown"))
        self.assertEqual(self.refunds_counted(found), {markers.epoch_of(RESTART): 1})


if __name__ == "__main__":
    unittest.main()
