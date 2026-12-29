"""The company's words from outside a run's repository lower what it may still send out (docs/security.md, "After it got the company's words")."""

from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import broker  # noqa: E402
import recordreads  # noqa: E402
import runreads  # noqa: E402
from test_broker import setUpModule  # noqa: E402,F401
from test_run_words import Store  # noqa: E402
from test_session_grant import ANCHOR, SessionCase  # noqa: E402

APP = "example-org/app"


class Reads:
    """The runs and the records as the port has them, with their own judgement and a fixed answer."""
    MAX_A_RUN = 50

    def __init__(self, homes, control="", clock=None):
        self.real = (recordreads.RecordReads({"example": "bot"}, None, homes, control={"example": control}, clock=clock) if control
                     else runreads.RunReads(("example",), None, homes, clock=clock))
        self.asked, self.from_elsewhere = [], self.real.from_elsewhere

    def on(self, business):
        return True

    def answer(self, business, own, issue, reads, ask):
        self.asked.append(ask)
        return 200, {"schema": 1, "text": "words"}, "ok"


class CompanyWords(SessionCase):
    def setUp(self):
        super().setUp()
        self.store = self.broker.ghost_sessions.send = Store()
        self.lowered, self.disk = [], True
        self.broker.__post_init__()
        self.assertEqual(self.broker.ghost_sessions.lower_web, self.broker.egress.may_have_words, "the broker as it starts is joined to the web's cap")
        self.broker.ghost_sessions.lower_web = lambda business, run: self.lowered.append((business, run)) or self.disk
        self.broker.homes.replace("example", {"app": "github", "site": "github", "code": "github", "agents": "github"}, 5, self.now, public=("site",))
        clock = lambda: self.now  # noqa: E731
        self.port.runs, self.port.records = Reads(self.broker.homes, clock=clock), Reads(self.broker.homes, "example-org/agents", clock=clock)
        self.number = 9000

    def grant(self, repository=APP, reads="company"):
        self.number += 1
        return self.broker.ghost_sessions.grants.issue("example", str(self.number), "1", ANCHOR, self.now + 600, self.now, repository=repository, issue=4, reads=reads)

    def ask_for(self, route, grant, **ask):
        return self.call("POST", f"/v1/session/{route}", grant, {"schema": 1, **ask})[0]

    def test_another_private_repository_lowers_it_and_its_own_or_a_public_one_does_not(self):
        for route, ask in (("runs", {}), ("records", {"what": "issues"})):
            for name, private in (("", False), ("app", False), ("App", False), ("site", False), ("code", True), ("nobody-said", True)):
                with self.subTest(route=route, repository=name):
                    self.lowered.clear()
                    self.assertEqual(self.ask_for(route, self.grant(), repository=name, **ask), 200)
                    self.assertEqual(self.lowered, [("example", str(self.number))] if private else [])
            self.lowered.clear()
            self.ask_for(route, self.grant(reads="public"), repository="code", **ask)
            self.assertEqual(self.lowered, [], "it is told nothing of that one anyway")

    def test_a_ledger_lowers_it_but_for_the_control_repositorys_runs(self):
        ask = {"what": "ledger", "ledger": "runs"}
        self.ask_for("records", self.grant("example-org/agents"), **ask)
        self.assertEqual(self.lowered, [])
        self.ask_for("records", self.grant(), **ask)
        self.assertEqual(len(self.lowered), 1)

    def test_nothing_is_read_when_it_could_not_be_written_down(self):
        self.disk = False
        grant = self.grant()
        for route, ask in (("runs", {"repository": "code"}), ("records", {"what": "issues", "repository": "code"})):
            self.assertEqual(self.ask_for(route, grant, **ask), 503)
            self.assertEqual(self.session_line()["reason"], "web_not_lowered")
        self.assertEqual(self.port.runs.asked + self.port.records.asked, [])
        self.assertEqual(self.ask_for("runs", grant), 200, "its own goes on")
        self.assertEqual(self.ask_for("pages", grant), 503)
        self.disk = True
        self.assertEqual(self.ask_for("runs", grant, repository="code"), 200)
        asked = len(self.lowered)
        self.ask_for("runs", grant, repository="code")
        self.assertEqual(len(self.lowered), asked, "once it is on disk nothing asks again")

    def test_every_route_that_is_not_the_runs_own_lowers_it(self):
        self.enterContext(mock.patch.object(broker.SessionPort, "lab_reads_on", True))
        for path, method in broker.SessionPort.ROUTES.items():
            route = path.rsplit("/", 1)[1]
            if "{id}" in path or "/wheel/" in path or (route in broker.INSIDE_ROUTES | broker.JUDGED_ROUTES and path != "/v1/session/lab/read"):
                continue
            if path.startswith("/v1/session/page") and path.removeprefix("/v1/session/").replace("/", "_") in broker.INSIDE_ROUTES:
                continue
            with self.subTest(path):
                self.lowered.clear()
                self.disk = False
                self.assertEqual(self.call(method, path, self.grant(), None if method == "GET" else {})[0], 503)
                self.assertEqual(len(self.lowered), 1)

    def test_a_note_from_another_ghost_does_and_a_persons_does_not(self):
        for kind, times in (("person", 0), ("ghost", 1), (None, 1)):
            for self.disk in (True, False):
                self.lowered.clear()
                inbox = {"schema": 1, "resolutions": [], "next": 0, "notes": [{"message_id": "m", "text": "x", "from": {"kind": kind}}]}
                self.broker.ghost_sessions.send = lambda *a: (200, json.dumps(inbox).encode())
                status, _said = self.call("GET", "/v1/session/inbox?after=0&wait=0", self.grant())
                self.assertEqual((status, len(self.lowered)), (200 if self.disk or not times else 503, times), kind)


if __name__ == "__main__":
    unittest.main()
