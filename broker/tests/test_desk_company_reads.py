"""VECTOR's desk reads with the company's own tools (ticket 1844; docs/desk.md,
"Signed in as the company"): a desk's session grant lists and reads the
company's reads (its admin queries, the same its scheduled jobs make) on
`POST /v1/session/company`, through the broker that holds every token. Reads
only, never an owners-only one, never another run's grant, and the answer
is never logged.

Run: python3 -m unittest discover -s broker/tests -p test_desk_company_reads.py
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from dataclasses import dataclass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import admin as admin_module  # noqa: E402
import broker  # noqa: E402
import test_broker  # noqa: E402
from test_session_grant import ANCHOR, SessionCase  # noqa: E402

NOW = 1_797_000_000


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


@dataclass
class Query:
    name: str
    audience: str = "members"
    page: dict | None = None


@dataclass
class Site:
    queries: tuple


class FakeAdmin:
    def __init__(self):
        self.sites = {"example": Site((Query("paying_customers", page={"about": "Who pays now"}), Query("signups"),
                                       Query("revenue_and_cost", audience="owners")))}
        self.asked = []
        self.fail = None

    def read(self, business, names=None, owners=False):
        self.asked.append((business, tuple(names or ()), owners))
        if self.fail:
            raise admin_module.AdminError(self.fail)
        return {n: {"status": "ok", "data": {"paying": 412}} for n in names}


class CompanyReads(SessionCase):
    def setUp(self):
        super().setUp()
        self.now = NOW
        self.admin = FakeAdmin()
        self.port.admin = self.admin

    def grant_for(self, purpose="desk"):
        return self.broker.ghost_sessions.grants.issue("example", "7100001", "1", ANCHOR, self.now + 3600, self.now, purpose=purpose)

    def ask(self, grant, body):
        return self.call("POST", "/v1/session/company", grant, body)

    def test_the_desk_lists_the_companys_reads_never_an_owners_one(self):
        status, answer = self.ask(self.grant_for(), {"schema": 1})
        self.assertEqual(status, 200)
        self.assertEqual(answer["reads"], [{"name": "paying_customers", "about": "Who pays now"}, {"name": "signups"}])
        self.assertEqual(self.admin.asked, [], "listing reads nothing")

    def test_the_desk_reads_one_through_the_broker(self):
        status, answer = self.ask(self.grant_for(), {"schema": 1, "read": "paying_customers"})
        self.assertEqual((status, answer), (200, {"schema": 1, "read": "paying_customers", "status": "ok", "data": {"paying": 412}}))
        self.assertEqual(self.admin.asked, [("example", ("paying_customers",), False)], "as a members' read, never the owners'")
        self.assertNotIn("412", json.dumps(self.lines), "an answer is never logged")
        self.assertEqual((self.session_line()["route"], self.session_line()["read"]), ("company", "paying_customers"))

    def test_an_owners_read_or_an_unlisted_one_is_refused(self):
        for name in ("revenue_and_cost", "delete_everything", 7):
            status, answer = self.ask(self.grant_for(), {"schema": 1, "read": name})
            self.assertEqual((status, answer.get("reason")), (404, "not_listed"), name)
        self.assertEqual(self.admin.asked, [])

    def test_only_a_desks_grant(self):
        self.assertEqual(self.ask(self.grant_for("author"), {"schema": 1})[0], 404)
        self.assertEqual(self.session_line()["reason"], "not_a_desk")

    def test_a_company_with_no_reads_or_a_bad_body(self):
        self.assertEqual(self.ask(self.grant_for(), {"schema": 1, "read": "signups", "arguments": {"days": 99}})[0], 400,
                         "the lab's arguments, never the desk's")
        self.port.admin = None
        self.assertEqual(self.ask(self.grant_for(), {"schema": 1})[0], 404)

    def test_a_failed_read_says_why(self):
        self.admin.fail = "token_refused"
        self.assertEqual(self.ask(self.grant_for(), {"schema": 1, "read": "signups"}), (502, {"error": "admin", "reason": "token_refused"}))

    def test_desk_reads_by_name(self):
        self.assertEqual([r["name"] for r in broker.desk_reads(self.admin, "example")], ["paying_customers", "signups"])
        self.assertEqual(broker.desk_reads(self.admin, "other"), [])
        self.assertEqual(broker.desk_reads(None, "example"), [])


if __name__ == "__main__":
    unittest.main()
