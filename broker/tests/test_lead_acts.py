"""A company's ghosts build lead lists and draft outreach in its admin console
(ticket 1868; acts.py, actrules.py caps; docs/tools.md, "Leads and outreach"):
they add a capped batch of leads, research companies, start a lookalike run
and draft one sequence, which stays held. Approving and sending is a
founder's act: no act may name a tool that approves or releases what waits on
a person, and a send is outward, refused while its connection's outward
switch is off. A stand-in admin console; nothing real is called, every name
is made up.

    python3 -m unittest discover -s broker/tests -p test_lead_acts.py -v
"""

import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import acts  # noqa: E402
import admin  # noqa: E402
import mcp_fake  # noqa: E402
import test_acts  # noqa: E402
from test_acts import FakeStudio  # noqa: E402

SALES_MCP = "https://admin.example/mcp"
SALES_TOKEN = "sales-token-" + "s" * 30
GHOST = "ghost/412.1"

ADD_LEAD = {
    "name": "add_lead", "tool": "add_lead", "connection": "sales",
    "fields": {"company": {"type": "string", "max": 120, "required": True}, "domain": {"type": "string", "max": 120}},
    "answer": {"keys": [], "types": {"account_id": {"type": "id", "prefix": "acc_"}}},
    "result": {"id": "account_id"},
    "cost": {"per_call": 0},
}
RESEARCH = {
    "name": "research_company", "tool": "research_company", "connection": "sales",
    "fields": {"account_id": {"type": "id", "prefix": "acc_", "required": True}},
    "answer": {"keys": [], "types": {"research_id": {"type": "id", "prefix": "res_"}}},
    "result": {"id": "research_id"},
    "cost": {"per_call": 0},
}
LOOKALIKE = {
    "name": "lookalike_run", "tool": "start_lookalike_run", "connection": "sales",
    "fields": {"account_id": {"type": "id", "prefix": "acc_", "required": True}},
    "answer": {"keys": [], "types": {"run_id": {"type": "id", "prefix": "run_"}}},
    "result": {"id": "run_id"},
    "cost": {"per_call": 0},
}
# One outreach sequence drafted for a lead, and kept held: `draft` and `hold`
# are inside the company, and the console sends nothing that is held.
DRAFT_SEQUENCE = {
    "name": "draft_sequence", "tool": "draft_sequence", "connection": "sales",
    "fields": {"sequence_id": {"type": "id", "prefix": "seq_", "required": True}, "body": {"type": "string", "max": 2000, "required": True}},
    "answer": {"keys": [], "types": {"sequence_id": {"type": "id", "prefix": "seq_"}}, "dimensions": {"state": ["held"]}},
    "result": {"id": "sequence_id", "status": "state"},
    "cost": {"per_call": 0},
}
HOLD = {
    "name": "hold_sequence", "tool": "hold_email", "connection": "sales",
    "fields": {"sequence_id": {"type": "id", "prefix": "seq_", "required": True}},
    "answer": {"keys": [], "types": {"sequence_id": {"type": "id", "prefix": "seq_"}}, "dimensions": {"state": ["held"]}},
    "result": {"id": "sequence_id", "status": "state"},
    "cost": {"per_call": 0},
}
TEST_SEND = {
    "name": "test_send", "tool": "test_send_lifecycle_email", "connection": "sales", "outward": True,
    "fields": {"sequence_id": {"type": "id", "prefix": "seq_", "required": True}},
    "answer": {"keys": [], "types": {"sequence_id": {"type": "id", "prefix": "seq_"}}},
    "result": {"id": "sequence_id"},
    "cost": {"per_call": 0},
}
LEAD_CAP = 3
CAPS = [{"name": "leads_per_day", "acts": ["add_lead"], "period": "day", "count": LEAD_CAP},
        {"name": "drafts_per_day", "acts": ["draft_sequence"], "period": "day", "count": 1}]


def config(**changes) -> dict:
    data = test_acts.config()
    entry = data["businesses"]["example"]
    entry["connections"]["sales"] = {"auth": "token", "mcp_url": SALES_MCP}
    entry["acts"] += [copy.deepcopy(a) for a in (ADD_LEAD, RESEARCH, LOOKALIKE, DRAFT_SEQUENCE, HOLD, TEST_SEND)]
    # The company's outward switch is on for its studio alone: the sales
    # connection's sends stay off (a founder's own act).
    entry.update({"outward_switch": "on", "outward_connections": ["studio"], "caps": copy.deepcopy(CAPS)})
    entry.update(changes)
    return data


class FakeConsole(FakeStudio):
    """The studio (FakeStudio) and the company's admin console's lead tools."""

    def __init__(self):
        super().__init__()
        self.sales_calls = []

    def __call__(self, method, url, headers, body, timeout):
        if url != SALES_MCP:
            return super().__call__(method, url, headers, body, timeout)
        assert headers["Authorization"] == f"Bearer {SALES_TOKEN}"
        sent = json.loads(body)
        if sent["method"] in ("server/discover", "initialize"):
            return mcp_fake.login_answer(sent, "sales-1")
        if sent["method"] == "notifications/initialized":
            return 202, {}, b""
        tool, arguments = sent["params"]["name"], sent["params"]["arguments"]
        self.sales_calls.append(tool)
        number = len(self.sales_calls)
        answer = {"add_lead": {"account_id": f"acc_{number:04d}x7q"}, "research_company": {"research_id": f"res_{number:04d}x7q"},
                  "start_lookalike_run": {"run_id": f"run_{number:04d}x7q"},
                  "draft_sequence": {"sequence_id": arguments.get("sequence_id", ""), "state": "held"},
                  "hold_email": {"sequence_id": arguments.get("sequence_id", ""), "state": "held"}}.get(tool, {"sequence_id": "seq_0000x7q"})
        return self.reply(sent["id"], {"content": [{"type": "text", "text": json.dumps(answer)}], "structuredContent": answer})


def setUpModule():
    test_acts.setUpModule()


class LeadActs(unittest.TestCase):
    # The desk and its ledger as test_acts.Desk makes them, without its tests.
    make, ledger_text = test_acts.Desk.make, test_acts.Desk.ledger_text

    def setUp(self):
        test_acts.Desk.setUp(self)
        os.makedirs(os.path.join(self.creds, "example@sales"), exist_ok=True)
        with open(os.path.join(self.creds, "example@sales", "token"), "w") as handle:
            handle.write(SALES_TOKEN + "\n")
        self.studio = FakeConsole()
        self.desk = self.make(config())

    def one(self, name, arguments, key):
        return self.desk.act("example", [{"key": key, "act": name, "arguments": arguments}], GHOST)[0]

    def ledger_lines(self) -> list:
        return [json.loads(line) for line in self.ledger_text().splitlines() if line.strip()]

    def test_ghosts_add_a_capped_batch_of_leads_and_one_held_draft_and_nothing_is_sent(self):
        made = [self.one("add_lead", {"company": f"Studio {n}", "domain": f"studio{n}.example"}, f"lead-{n}") for n in range(LEAD_CAP + 1)]
        self.assertEqual([m["result"] for m in made], ["made"] * LEAD_CAP + ["refused"], made)
        self.assertIn("cap", made[-1]["why"], "the batch stops at the company's cap")
        account = made[0]["made"]["id"]
        self.assertEqual(self.one("research_company", {"account_id": account}, "research-1")["result"], "made")
        self.assertEqual(self.one("lookalike_run", {"account_id": account}, "lookalike-1")["result"], "made")
        draft = self.one("draft_sequence", {"sequence_id": "seq_0001x7q", "body": "Hi, a short note about your next shoot."}, "draft-1")
        self.assertEqual((draft["result"], draft["made"]["status"]), ("made", "held"), draft)
        self.assertEqual(self.one("hold_sequence", {"sequence_id": "seq_0001x7q"}, "hold-1")["made"]["status"], "held")
        second = self.one("draft_sequence", {"sequence_id": "seq_0002x7q", "body": "Another one."}, "draft-2")
        self.assertEqual(second["result"], "refused", "one draft a day, by the company's cap")

        # A send is outward, and the company's outward switch does not list
        # the sales connection: refused before anything reaches the console.
        sent = self.one("test_send", {"sequence_id": "seq_0001x7q"}, "send-1")
        self.assertEqual((sent["result"], sent["why"]), ("refused", "outward_off:sales"))
        self.assertEqual(self.studio.sales_calls, ["add_lead"] * LEAD_CAP + ["research_company", "start_lookalike_run", "draft_sequence", "hold_email"])
        self.assertFalse({"test_send_lifecycle_email", "approve_sequence", "release_email"} & set(self.studio.sales_calls))

        # The actions ledger records each act the ghost made, by who and which act, and each refusal.
        lines = self.ledger_lines()
        reserved = {line["id"]: line for line in lines if line.get("t") == "reserve"}
        settled = [reserved[line["id"]] for line in lines if line.get("t") == "settle" and line.get("result") == "made"]
        self.assertEqual(sorted(line["act"] for line in settled),
                         sorted(["add_lead"] * LEAD_CAP + ["research_company", "lookalike_run", "draft_sequence", "hold_sequence"]))
        self.assertTrue(all(line.get("who") == GHOST for line in settled), settled)
        refused = {(line["act"], line["why"]) for line in lines if line.get("t") == "refuse"}
        self.assertLessEqual({("add_lead", "over_cap"), ("draft_sequence", "over_cap"), ("test_send", "outward_off")}, refused, refused)
        text = self.ledger_text()
        self.assertNotIn("Hi, a short note", text, "never an argument in the ledger")

    def test_an_act_that_approves_or_releases_is_refused_by_the_configuration_whatever_the_switches(self):
        for tool in ("approve_sequence", "release_email", "release_hold", "bulk_approve_sequences"):
            for marked in (False, True):
                spec = {**copy.deepcopy(HOLD), "name": "founders_only", "tool": tool, "outward": marked}
                data = config(outward_connections=["studio", "sales"])
                data["businesses"]["example"]["acts"].append(spec)
                with self.subTest(tool=tool, outward=marked), self.assertRaises(admin.AdminConfigError) as caught:
                    admin.parse_admin_config(json.dumps(data), {"example"})
                self.assertIn("founder", str(caught.exception))
        # Its act's name cannot dress it up either.
        data = config()
        data["businesses"]["example"]["acts"].append({**copy.deepcopy(HOLD), "name": "approve_it", "tool": "hold_email"})
        with self.assertRaises(admin.AdminConfigError):
            admin.parse_admin_config(json.dumps(data), {"example"})

    def test_the_lead_acts_are_off_until_the_owner_turns_them_on(self):
        self.desk = self.make(config(acts_switch="off"))
        refused = self.one("add_lead", {"company": "Studio X"}, "lead-off")
        self.assertEqual(refused["result"], "refused")
        self.desk = self.make(config(connection_switches={"studio": "on"}))
        refused = self.one("add_lead", {"company": "Studio X"}, "lead-off-2")
        self.assertEqual(refused["result"], "refused", "a connection the map does not turn on stays off")
        self.assertEqual(self.studio.sales_calls, [])
        self.assertIn("approve", acts.FOUNDER_WORDS)


if __name__ == "__main__":
    unittest.main()
