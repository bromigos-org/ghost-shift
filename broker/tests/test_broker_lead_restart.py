"""A founder's "restart GS-n" to VECTOR, the broker's side (ticket 423;
broker.py `parse_lead_request`, `LeadPort.request`): a request of kind
`restart` that names one session (GS-n) and its ticket (`org/repo#n`), held
to its shape, and refused when the ticket is another business's (not of the
organisation of the business whose lead token came with it). The tick
checks the ticket itself. Business-neutral fixtures."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import broker  # noqa: E402


def request(ticket="example-org/app#7", session="GS-41", **changes) -> dict:
    repo, number = ticket.split("/", 1)[1].split("#")
    base = {"request_id": "c" * 32, "business": "example", "kind": "restart", "repo": repo, "title": f"Restart {session}",
            "body": f"A founder asked VECTOR to restart {session}.", "paths": [], "size": 1,
            "source": {"intake_id": "f" * 32, "provenance": "lead_restart", "quote": f"restart {session}"}, "agreement": "agreed",
            "decided_at": "2026-11-27T19:30:00Z", "target": "restart", "key": f"restart/{repo}#{number}/20261127T19", "decision": "restart",
            "session": session, "ticket": ticket}
    base.update(changes)
    return base


def parsed(data: dict, business: str = "example"):
    return broker.parse_lead_request(json.dumps(data).encode(), business)


class Shape(unittest.TestCase):
    def test_one_session_and_its_ticket(self):
        self.assertIsNotNone(parsed(request()))
        for bad in ({"key": "restart/app#8/20261127T19"}, {"repo": "other"}, {"ticket": "example-org/app"}, {"session": "ses_x"},
                    {"session": "GS-0"}, {"decision": "start"}, {"paths": ["x"]}, {"size": 2}, {"target": "unstick"},
                    {"source": {"intake_id": "f" * 32, "provenance": "owner_verified", "quote": "q"}}, {"agreement": "split"},
                    {"agreement": "one-reading"}):
            self.assertIsNone(parsed({**request(), **bad}), bad)
        self.assertIsNone(parsed({k: v for k, v in request().items() if k != "session"}))
        self.assertIsNone(parsed(request(), business="other"), "another business's token")


class AnotherBusiness(unittest.TestCase):
    def port(self, orgs):
        return broker.LeadPort(queue=broker.LeadQueue(), feeds=broker.Feeds(), businesses=("example",), accounts_dir="/nonexistent",
                               log=lambda **fields: None, orgs=orgs)

    def test_a_session_of_another_business_is_refused(self):
        port = self.port({"example": "example-org"})
        self.assertEqual(port.request("example", json.dumps(request()).encode(), "192.0.2.12", 1800000000.0), (200, {"status": "queued"}))
        status, _ = port.request("example", json.dumps(request(ticket="someone-else/app#7", request_id="d" * 32)).encode(), "192.0.2.12",
                                 1800000000.0)
        self.assertEqual(status, 400, "a ticket of another organisation")
        status, _ = self.port({}).request("example", json.dumps(request(request_id="e" * 32)).encode(), "192.0.2.12", 1800000000.0)
        self.assertEqual(status, 400, "no organisation known: nothing restarts")


if __name__ == "__main__":
    unittest.main()
