"""The lead's counts read (POST /v1/lead/admin/read; docs/admin.md, "The
lead's counts read"; decision 20261203-000916): only the reads the lab marks
`lead: true`, never an owners-only or a page read; only for a founder's own
turn in their private chat with VECTOR, never a channel, a direction, a
guest or a member; each answer kept 10 minutes; every call one log line
with the reads and their result codes, never a number.

    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import admin  # noqa: E402
import broker  # noqa: E402
import test_broker  # noqa: E402
from test_broker import LEAD_TOKEN, LeadCase  # noqa: E402

SHAPE = {"keys": ["open", "stages", "now", "weekAgo", "change", "total", "asOf"], "dimensions": {"now": ["<3"], "stage": ["researched", "meeting"]},
         "max_items": 50}
CONFIG = {"businesses": {"example": {
    "token_url": "https://admin.example/oauth/token", "mcp_url": "https://admin.example/mcp", "scopes": ["sales.counts.view"],
    "queries": [
        {"name": "sales_counts", "tool": "sales_counts", "arguments": {}, "lead": True, "shape": SHAPE},
        {"name": "reply_counts", "tool": "reply_counts", "arguments": {"window": 30}, "lead": True, "shape": {"keys": ["total"]}},
        {"name": "funnel_health", "tool": "funnel_health", "arguments": {"window": 7}, "shape": {"keys": ["total"]}},
        {"name": "cost_guard", "tool": "get_cost_guard", "arguments": {}, "audience": "owners", "shape": {"keys": ["usd"]}},
    ]}}}
ANSWER = {"open": {"stages": [{"stage": "researched", "now": 41, "weekAgo": 35, "change": 6}, {"stage": "meeting", "now": "<3"}]}}


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Desk:
    """An admin desk: the lab's real configuration, a stand-in system."""

    def __init__(self, config=CONFIG):
        self.sites = admin.parse_admin_config(json.dumps(config), {"example"})
        self.asked, self.fail = [], None

    def read(self, business, names=None, owners=False):
        self.asked.append((business, list(names), owners))
        if self.fail:
            raise admin.AdminError(self.fail)
        return {n: {"status": "ok", "data": ANSWER if n == "sales_counts" else {"total": 14}} for n in names}


class LeadAdminRead(LeadCase):
    def setUp(self):
        super().setUp()
        self.desk = Desk()
        self.port.admin = self.desk

    def ask(self, queries=("sales_counts", "reply_counts"), provenance="owner_verified", token=LEAD_TOKEN, extra=None):
        body = {"schema": 1, "queries": list(queries), "asked": {"provenance": provenance, "intake_id": "a1b2c3"}}
        body.update(extra or {})
        return self.lead("POST", "/v1/lead/admin/read", json.dumps(body).encode(), token)

    def test_a_founders_own_chat_gets_the_reads_marked_for_the_lead(self):
        status, answer = self.ask()
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["results"]["sales_counts"], {"status": "ok", "data": ANSWER})
        self.assertEqual(answer["results"]["reply_counts"]["data"], {"total": 14})
        self.assertEqual(self.desk.asked, [("example", ["sales_counts", "reply_counts"], False)], "never an owners' read")
        line = self.lines[-1]
        self.assertEqual((line["route"], line["decision"], line["intake"], line["provenance"]), ("/v1/lead/admin/read", "answered", "a1b2c3", "owner_verified"))
        self.assertEqual(line["results"]["sales_counts"], {"status": "ok", "read": True})
        self.assertNotIn("41", json.dumps(self.lines), "the log line never holds a number of the answer")

    def test_the_leads_founder_question_reads_the_same_marked_reads(self):
        # A figure a tracker item quotes, read now for the question only owners answer (docs/lead.md, "Figures in a question").
        status, answer = self.ask(("sales_counts", "funnel_health"), provenance="founder_question")
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["results"]["sales_counts"]["status"], "ok")
        self.assertEqual(answer["results"]["funnel_health"]["status"], "not_for_the_lead", "never a read the lab did not mark")
        self.assertEqual(self.lines[-1]["provenance"], "founder_question")

    def test_unmarked_and_owners_only_reads_are_never_called(self):
        status, answer = self.ask(("funnel_health", "cost_guard", "sales_counts", "no_such"))
        self.assertEqual(status, 200)
        self.assertEqual(answer["results"]["funnel_health"]["status"], "not_for_the_lead")
        self.assertEqual(answer["results"]["cost_guard"]["status"], "not_for_the_lead")
        self.assertEqual(answer["results"]["no_such"]["status"], "not_listed")
        self.assertEqual(self.desk.asked, [("example", ["sales_counts"], False)])
        self.assertEqual(list(answer["results"]), ["funnel_health", "cost_guard", "sales_counts", "no_such"], "in the order asked")

    def test_anyone_but_a_founder_in_their_own_chat_is_refused_and_nothing_is_read(self):
        # A message in a channel or the direction bar (owner_direction), a member's
        # (member_message), a guest's, a group's: refused, whatever the lead asks.
        for provenance in ("owner_direction", "member_message", "guest", "group", "request_answer_owner"):
            status, answer = self.ask(provenance=provenance)
            self.assertEqual((status, answer.get("reason")), (403, "not_a_founders_own_chat"), provenance)
            self.assertEqual((self.lines[-1]["reason"], self.lines[-1]["provenance"]), ("not_a_founders_own_chat", provenance))
        self.assertEqual(self.desk.asked, [])
        self.assertEqual(self.ask(token="lead-token-" + "y" * 40)[0], 403)
        self.assertEqual(self.desk.asked, [])

    def test_a_plain_request_only(self):
        for extra in ({"tool": "sales_counts"}, {"asked": {"provenance": "owner_verified"}}, {"queries": []},
                      {"queries": ["a", "b", "c", "d", "e"]}, {"queries": ["sales_counts", "sales_counts"]}, {"queries": ["Bad Name"]}, {"schema": 2}):
            self.assertEqual(self.ask(extra=extra)[0], 400, extra)
        self.assertEqual(self.lead("POST", "/v1/lead/admin/read?x=1", b"{}")[0], 400)
        self.assertEqual(self.desk.asked, [])

    def test_kept_ten_minutes_and_a_failure_one(self):
        self.ask()
        self.now += broker.LEAD_ADMIN_SECONDS - 5
        status, answer = self.ask()
        self.assertEqual(answer["results"]["sales_counts"]["status"], "ok")
        self.assertEqual(len(self.desk.asked), 1, "served from what was kept")
        self.assertFalse(self.lines[-1]["results"]["sales_counts"]["read"])
        self.now += 10
        self.desk.fail = "token_timeout"
        status, answer = self.ask()
        self.assertEqual((status, answer["results"]["sales_counts"]), (200, {"status": "failed", "why": "token_timeout"}))
        self.ask()
        self.assertEqual(len(self.desk.asked), 2, "a failure is kept a minute")
        self.now += broker.LEAD_ADMIN_FAILED_SECONDS + 1
        self.desk.fail = None
        self.assertEqual(self.ask()[1]["results"]["sales_counts"]["status"], "ok")
        self.assertEqual(len(self.desk.asked), 3)

    def test_no_admin_system_or_no_desk(self):
        self.desk.sites = {}
        self.assertEqual(self.ask()[0], 404)
        self.port.admin = None
        self.assertEqual(self.ask()[0], 404)


class TheMark(unittest.TestCase):
    """`lead: true` in the lab's configuration: counts only."""

    def query(self, **more):
        data = json.loads(json.dumps(CONFIG))
        data["businesses"]["example"]["queries"][2].update(more)
        return admin.parse_admin_config(json.dumps(data), {"example"})["example"].queries[2]

    def test_left_out_the_lead_never_reads_it(self):
        self.assertFalse(self.query().lead)
        self.assertTrue(self.query(lead=True).lead)

    def test_never_owners_only_a_page_or_words(self):
        for more in ({"lead": "yes"}, {"lead": 1}, {"lead": True, "audience": "owners"},
                     {"lead": True, "page": {"every": 300, "about": "x", "audience": "members", "min_group": 3, "counts": ["total"]}},
                     {"lead": True, "shape": {"keys": ["total"], "types": {"name": {"type": "own_text", "max": 40}}}},
                     {"lead": True, "shape": {"keys": ["people"], "types": {"text": {"type": "phrase", "k": 3, "k_field": "people"}}}}):
            with self.assertRaises(admin.AdminConfigError, msg=more):
                self.query(**more)


if __name__ == "__main__":
    unittest.main()
