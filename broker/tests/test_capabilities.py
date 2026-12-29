"""A company's capability card (capabilities.py; docs/capabilities.md): built from the lab's configuration, so a read added there is on
the card with no prompt edited; served to a schedule's observe job by its
identity and to a run by its session grant; never a host, a tool's real name
or a value.

    python3 -m unittest discover -s broker/tests -p test_capabilities.py -v
"""

import copy
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import acts  # noqa: E402
import admin  # noqa: E402
import broker  # noqa: E402
import capabilities  # noqa: E402
import credentials  # noqa: E402
import test_broker  # noqa: E402
from test_broker import Case, sign  # noqa: E402
from test_observe import observe_claims  # noqa: E402

CONFIG = {
    "token_url": "https://admin.example/oauth/token", "mcp_url": "https://admin.example/mcp", "auth": "basic", "scopes": [],
    "queries": [
        {"name": "comment_trends", "tool": "get_comment_trends", "arguments": {"days": 14}, "any_job": True,
         "about": "Comments and replies per day on Instagram, last 14 days.",
         "shape": {"keys": ["days", "date", "comments", "replies", "total"], "dimensions": {"platform": ["instagram"]}, "max_items": 100}},
        {"name": "cost_guard", "tool": "get_cost_guard_secret_tool", "arguments": {"days": 1}, "audience": "owners",
         "shape": {"keys": ["spend", "usd"], "max_items": 20}},
    ],
    "connections": {"studio": {"auth": "token", "api_url": "https://studio.example/"}},
    "acts": [{"name": "make_note", "tool": "make_proof_note", "connection": "studio", "via": "http", "path": "/v1/notes",
              "fields": {"text": {"type": "string", "max": 120, "required": True}},
              "answer": {"keys": ["id", "state"], "dimensions": {"state": ["made"]}, "types": {"id": {"type": "id"}}},
              "result": {"id": "id", "status": "state"}, "cost": {"per_call": 3}, "outward": False}],
    "budgets": {"studio": {"unit": "credits", "period": "month", "amount": 5000}},
    "acts_switch": "on", "outward_switch": "off", "time_zone": "UTC"}


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Card(Case):
    def setUp(self):
        super().setUp()
        self.broker.book = credentials.CredentialBook(lambda: self.now)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.configure(CONFIG)

    def configure(self, config):
        sites = admin.parse_admin_config(json.dumps({"businesses": {"example": config}}), {"example"})
        self.broker.admin = admin.AdminDesk(sites, self.tmp.name)
        self.broker.acts = acts.ActDesk(self.broker.admin, None, self.tmp.name, clock=lambda: self.now)

    def card(self):
        return {e["id"]: e for e in capabilities.card(self.broker, "example")["entries"]}

    def test_each_read_and_act_with_a_sentence_and_its_cost(self):
        card = self.card()
        read = card["read.comment_trends"]
        self.assertEqual(read["says"], "Comments and replies per day on Instagram, last 14 days.")
        self.assertEqual(read["who"], "any_job")
        self.assertEqual(read["reads"][0], "platform")
        self.assertIn("free", read["cost"])
        # No sentence configured: the card says it from the shape.
        self.assertIn("`cost_guard`", card["read.cost_guard"]["says"])
        self.assertEqual(card["read.cost_guard"]["who"], "owners")
        act = card["act.make_note"]
        self.assertEqual(act["changes"], "inside")
        self.assertIn("3 credits a call", act["cost"])
        self.assertIn("5000 credits a month", act["cost"])
        self.assertEqual(act["fields"], ["text"])
        # The connections are the Connections screen's own rows, by name.
        self.assertIn("connection.admin", card)
        self.assertIn("comment_trends", card["connection.admin"]["says"])
        self.assertIn("make_note", card["connection.tool.studio"]["says"])

    def test_a_new_read_is_on_the_card_with_no_prompt_edit(self):
        self.assertNotIn("read.signups", self.card())
        config = copy.deepcopy(CONFIG)
        config["queries"].append({"name": "signups", "tool": "signups", "arguments": {"days": 7}, "about": "Sign-ups per day, last 7 days.",
                                  "shape": {"keys": ["date", "signups"], "max_items": 10}})
        self.configure(config)
        card = self.card()
        self.assertEqual(card["read.signups"]["says"], "Sign-ups per day, last 7 days.")
        self.assertEqual(card["read.signups"]["who"], "named")

    def test_never_a_host_a_tools_real_name_or_an_argument(self):
        text = json.dumps(capabilities.card(self.broker, "example"))
        for word in ("admin.example", "studio.example", "get_cost_guard_secret_tool", "make_proof_note", "/v1/notes"):
            self.assertNotIn(word, text)

    def test_about_is_one_plain_line(self):
        config = copy.deepcopy(CONFIG)
        config["queries"][0]["about"] = "two\nlines"
        with self.assertRaises(admin.AdminConfigError):
            admin.parse_admin_config(json.dumps({"businesses": {"example": config}}), {"example"})

    def ask(self, body=b'{"schema": 1}'):
        self.now += 1
        token = sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        return self.broker.handle("POST", "/v1/capabilities", {"authorization": f"Bearer {token}"}, "192.0.2.50", body)

    def test_the_observe_job_reads_it_by_its_identity(self):
        status, payload = self.ask()
        self.assertEqual(status, 200, self.lines[-1])
        answer = json.loads(payload)
        self.assertEqual(answer["business"], "example")
        self.assertIn("read.comment_trends", {e["id"] for e in answer["entries"]})
        self.assertTrue(any("capabilities" in json.dumps(line) for line in self.lines))
        self.assertEqual(self.ask(b'{"schema": 1, "all": true}')[0], 400)
        self.assertEqual(self.broker.handle("POST", "/v1/capabilities", {}, "192.0.2.50", b'{"schema": 1}')[0], 403)
        self.assertEqual(self.broker.handle("GET", "/v1/capabilities", {}, "192.0.2.50", b"")[0], 405)


class SessionRoute(unittest.TestCase):
    """A run's grant reads the card, with what the grant was given."""

    def test_the_grant_reads_the_card_and_what_it_was_given(self):
        grant = broker.SessionGrant(business="example", run_id="1", run_attempt="1", anchor="github:1#2", expires_at=10 ** 10, acts=2)
        port = broker.SessionPort(desk=None, card=lambda business: {"schema": 1, "business": business, "entries": []}, log=lambda **f: None)
        status, answer = port.capabilities(grant, "", "192.0.2.9", 1.0)
        self.assertEqual(status, 200)
        self.assertEqual(answer["this_run"]["acts"], 2)
        self.assertEqual(answer["this_run"]["google"], ["default"])
        self.assertEqual(port.capabilities(grant, "x=1", "192.0.2.9", 1.0)[0], 400)
        self.assertEqual(broker.SessionPort(desk=None, log=lambda **f: None).capabilities(grant, "", "192.0.2.9", 1.0)[0], 404)
        self.assertIn("/v1/session/capabilities", broker.SessionPort.ROUTES)


if __name__ == "__main__":
    unittest.main()
