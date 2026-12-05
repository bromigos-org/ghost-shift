"""The lead's tickets (docs/lead.md, "Tickets"): "file a ticket for X,
assign it to Y" becomes a request of kind `ticket` with `target: tracker`;
policy.yml's `tracker_items` decides it, `file` or `never`, never a start;
the tick writes it down and files it through the broker's create route, and
the lead is answered `filed` with the item's reference."""

import io
import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import own_business, own_policy  # noqa: F401  (this repository's files, for what any business's hold)
from fake_github import ACTIONS_BOT, CONTROL, NOW, FakeGitHub

import act
import lead_tick
import tickets_tick
from agentlib import config, planner, policy, trackeritems

BUSINESS = fx.BUSINESS + """
tickets:
  plane:
    workspace: acme
    projects:
      BROMI:
        default_repo: ""
people:
  louie-gh:
    plane: Louie R
"""
POLICY = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\ntracker_items:\n  enabled: true\n  per_intake: 2\n  per_day: 3\n')


def cfg():
    return config.parse(BUSINESS)


def ticket(n=1, **changes) -> dict:
    base = {
        "request_id": f"{n:032x}", "business": "acme", "kind": "ticket", "repo": "", "title": "Look into zero plan clicks on pricing",
        "body": "Done when: the pricing page's plan buttons are tracked.", "paths": [], "size": 1,
        "source": {"intake_id": "b" * 32, "provenance": "owner_verified", "quote": "file a ticket for the pricing page clicks, assign to Louie"},
        "agreement": "agreed", "decided_at": "2026-11-27T19:00:00Z", "target": "tracker", "assignee": "Louie R",
    }
    source = changes.pop("source", None)
    base.update(changes)
    if source:
        base["source"] = {**base["source"], **source}
    return base


class Policy(unittest.TestCase):
    def counters(self, **changes):
        return policy.Counters(**{"today": NOW.date(), "tracker_configured": True, **changes})

    def test_the_shape(self):
        self.assertEqual(policy.parse_request(ticket()), ticket())
        for bad in (ticket(repo="app"), ticket(paths=["src/x.py"]), ticket(target="github"), ticket(assignee="<x>"),
                    {k: v for k, v in ticket().items() if k != "assignee"}, ticket(source={"provenance": "request_answer_owner"})):
            with self.assertRaises(policy.RequestError, msg=bad):
                policy.parse_request(bad)

    def test_file_or_never_and_never_a_start(self):
        self.assertEqual(policy.check_ticket(ticket(), POLICY, self.counters()), ("file", "tracker_items"))
        cases = {
            "no-tracker": (ticket(), self.counters(tracker_configured=False)),
            "readings-split": (ticket(agreement="split"), self.counters()),
            "provenance": (ticket(source={"provenance": "guest"}), self.counters()),
            "tracker-items.per_intake": (ticket(), self.counters(items_from_intake=2)),
            "tracker-items.per_day": (ticket(), self.counters(items_today=3)),
        }
        for rule, (request, counters) in cases.items():
            self.assertEqual(policy.check_ticket(request, POLICY, counters), ("never", rule))
        off = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\n')
        self.assertEqual(policy.check_ticket(ticket(), off, self.counters()), ("never", "tracker-items-off"), "off unless policy.yml says so")

    def test_the_file(self):
        with self.assertRaises(policy.PolicyError):
            policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\nstart_alone:\n  kinds: [fix, ticket]\n')
        with self.assertRaises(policy.PolicyError):
            policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\ntracker_items:\n  per_day: 500\n')
        here = own_policy()
        self.assertIsInstance(here.tracker_enabled, bool)


class Planner(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def plan(self, *requests, pol=POLICY, business=None):
        lead = {"requests": list(requests), "policy": pol, "policy_error": "", "autostart": True}
        return planner.build_plan(business or cfg(), self.gh, NOW, 2, (), lead=lead)

    def items(self, p):
        return [a for a in p["actions"] if a["type"] == "file_tracker_item"]

    def test_an_agreed_ticket_is_written_down_for_the_tracker_and_starts_nothing(self):
        p = self.plan(ticket())
        (action,) = self.items(p)
        self.assertEqual((action["kind"], action["source"], action["lead_request"], action["rule"]), ("plane", "lead:" + "b" * 32, f"{1:032x}", "tracker_items"))
        item = action["item"]
        self.assertEqual((item["key"], item["project"], item["assignee"], item["labels"]), (f"lead/{1:032x}", "BROMI", "Louie R", []))
        self.assertIn("Asked by the owner: \"file a ticket for the pricing page clicks", item["text"])
        self.assertEqual([a for a in p["actions"] if a["type"] == "file_lead_ticket"], [], "no GitHub issue, no start label")
        self.assertEqual(p["lead_results"], [], "answered once the item has its reference")

    def test_a_split_or_a_cap_files_nothing_and_says_why(self):
        p = self.plan(ticket(agreement="split"))
        self.assertEqual((self.items(p), p["lead_results"]), ([], [{"request_id": f"{1:032x}", "outcome": "never", "rule": "readings-split", "repo": "",
                                                                      "issue": 0}]))
        p = self.plan(ticket(1), ticket(2), ticket(3))
        self.assertEqual(len(self.items(p)), 2)
        self.assertEqual(p["lead_results"][0]["rule"], "tracker-items.per_intake")

    def test_an_owner_nobody_knows_is_filed_without_one(self):
        (action,) = self.items(self.plan(ticket(assignee="Somebody")))
        self.assertEqual((action["item"]["assignee"], action["rule"]), ("", "tracker_items.no-owner"))
        (action,) = self.items(self.plan(ticket(assignee="louie-gh")))
        self.assertEqual(action["item"]["assignee"], "Louie R", "a login of `people` is that person")

    def test_without_a_tracker_never(self):
        p = self.plan(ticket(), business=fx.cfg())
        self.assertEqual(p["lead_results"][0]["rule"], "no-tracker")

    def test_a_ticket_written_down_before_is_answered_from_the_ledger(self):
        made = trackeritems.item(f"lead/{1:032x}", "BROMI", "Look into zero plan clicks on pricing", "x")
        body = trackeritems.comment("plane", "lead:" + "b" * 32, fx.TICK_RUN, made, "n")
        self.gh.state_issue("Tracker", 9, [fx.comment(body, user=ACTIONS_BOT, at=fx.ago(minutes=20))])
        p = self.plan(ticket())
        self.assertEqual(self.items(p), [])
        self.assertEqual(p["lead_results"], [{"request_id": f"{1:032x}", "outcome": "filed", "rule": "tracker_items", "repo": "", "issue": 0,
                                              "tracker_key": f"lead/{1:032x}"}])
        self.assertEqual(p["tracker_resend"], [{"kind": "plane", "item": made}])


class EndToEnd(unittest.TestCase):
    """A DM gives a Plane item within one tick: plan, Act (the ledger line),
    the create step (the broker), and the lead's answer with the reference."""

    def test_one_tick(self):
        gh, control = FakeGitHub(), FakeGitHub()
        gh.add_repo("app")
        lead = {"requests": [ticket()], "policy": POLICY, "policy_error": "", "autostart": True}
        plan = planner.build_plan(cfg(), gh, NOW, 2, (), lead=lead)
        actor = act.Actor(cfg(), None, control, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run(plan)
        self.assertEqual(actor.failed, 0, actor.results)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, data in (("plan.json", plan), ("tracker-create.json", {"items": actor.tracker_creates}), ("lead-results.json", {"results": actor.lead_results})):
            with open(os.path.join(tmp.name, name), "w") as handle:
                json.dump(data, handle)
        sent = []

        def broker(url, path, body, max_bytes):
            items = json.loads(body)["items"]
            sent.append((path, items))
            return 200, {"schema": 1, "results": [{"key": i["key"], "result": "created", "why": "ok", "ref": "ACME-41", "url": None, "assignee": "ok"}
                                                  for i in items]}

        env = {"AGENT_BROKER_URL": "http://broker:8080", "GITHUB_REPOSITORY": "acme/control"}
        with mock.patch.dict(os.environ, env), mock.patch.object(tickets_tick.config, "load", cfg), mock.patch.object(tickets_tick, "_call", broker), \
             mock.patch("sys.stdout", io.StringIO()):
            tickets_tick.main(["create", os.path.join(tmp.name, "plan.json"), tmp.name])
        [(path, items)] = sent
        self.assertEqual((path, items[0]["assignee"], items[0]["key"]), ("/v1/plane/create", "Louie R", f"lead/{1:032x}"))
        reported = []
        with mock.patch.object(lead_tick.config, "load", cfg), mock.patch.object(lead_tick, "_broker", lambda c: "http://broker:8080"), \
             mock.patch.object(lead_tick, "_identity", lambda b: "id"), \
             mock.patch.object(lead_tick, "_call", lambda b, m, p, i, body=None, max_bytes=0: (reported.append(json.loads(body)), (200, {}))[1]):
            lead_tick.report(os.path.join(tmp.name, "plan.json"), os.path.join(tmp.name, "lead-results.json"))
        # The plan's limit reports go too, none here (docs/accounts.md, "Held for every business that shares it").
        self.assertEqual(reported, [{"schema": 1, "holds": []},
                                    {"results": [{"request_id": f"{1:032x}", "outcome": "filed", "rule": "tracker_items", "repo": "", "issue": 0,
                                                  "ref": "ACME-41"}]}])

    def test_without_a_reference_the_request_waits(self):
        results = lead_tick._with_refs([{"request_id": "a" * 32, "outcome": "filed", "rule": "tracker_items", "repo": "", "issue": 0,
                                         "tracker_key": "lead/" + "a" * 32}, {"request_id": "b" * 32, "outcome": "start", "rule": "r", "repo": "app", "issue": 3}],
                                       {"results": [{"key": "lead/" + "a" * 32, "result": "failed", "ref": None}]})
        self.assertEqual([r["request_id"] for r in results], ["b" * 32])


if __name__ == "__main__":
    unittest.main()
