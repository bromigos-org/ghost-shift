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
from agentlib import config, filedtests, planner, policy, trackeritems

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
            # One reading (docs/lead.md, "One reading is not two"): never agreement, so no item.
            "readings-split ": (ticket(agreement="one-reading"), self.counters()),
            "provenance": (ticket(source={"provenance": "guest"}), self.counters()),
            "tracker-items.per_intake": (ticket(), self.counters(items_from_intake=2)),
            "tracker-items.per_day": (ticket(), self.counters(items_today=3)),
        }
        for rule, (request, counters) in cases.items():
            self.assertEqual(policy.check_ticket(request, POLICY, counters), ("never", rule.strip()))
        off = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\n')
        self.assertEqual(policy.check_ticket(ticket(), off, self.counters()), ("never", "tracker-items-off"), "off unless policy.yml says so")

    def test_a_channels_structured_proposal_is_filed_as_one(self):
        """The coordinator's propose_ticket (docs/lead.md, "Messages in a
        channel"): filed whatever `tracker_items.enabled` and its provenance
        list say; one per message, within the day's proposals."""
        proposal = ticket(assignee="", source={"provenance": policy.CHANNEL_PROPOSAL})
        off = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\n')
        for pol in (POLICY, off):
            self.assertEqual(policy.check_ticket(proposal, pol, self.counters()), ("file", "tracker_items.proposal"))
        cases = {
            "no-tracker": (proposal, self.counters(tracker_configured=False), POLICY),
            "tracker-items.proposals-off": (proposal, self.counters(), policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\n'
                                                                                    'tracker_items:\n  proposals: false\n')),
            "proposal-shape": (dict(proposal, assignee="Louie R"), self.counters(), POLICY),
            "tracker-items.per_intake": (proposal, self.counters(items_from_intake=1), POLICY),
            "tracker-items.proposals_per_day": (proposal, self.counters(items_today=20), POLICY),
        }
        for rule, (request, counters, pol) in cases.items():
            self.assertEqual(policy.check_ticket(request, pol, counters), ("never", rule))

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

    def test_a_channel_proposal_is_filed_with_its_own_text(self):
        body = "Why: nothing turned the call into tickets.\n\nDone when: the wrap-up reads Meet.\n\nSize: small"
        off = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\n')
        (action,) = self.items(self.plan(ticket(assignee="", body=body, source={"provenance": policy.CHANNEL_PROPOSAL}), pol=off))
        item = action["item"]
        self.assertEqual((action["rule"], item["assignee"], item["labels"]), ("tracker_items.proposal", "", []))
        self.assertTrue(item["text"].startswith(body), "the proposal's fields as sent")
        self.assertEqual(filedtests.own_field(" ".join(item["text"].split())), "the wrap-up reads Meet.", "the shape agentlib/filedtests.py knows")
        self.assertIn("filed by the lead as a proposal: nothing starts on it until it is accepted", item["text"])
        self.assertNotIn("Asked by the owner", item["text"])
        self.assertNotIn("intake", item, "into Plane's intake only with `proposals: intake` and a broker that takes it")

    def test_who_proposed_it_is_kept_on_the_tracker_line(self):
        off = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\n')
        for provenance, who in (("channel_proposal", ""), ("channel_proposal_owner", ":owner"), ("channel_proposal_carried", ":carried"),
                                ("channel_proposal_seat", ":seat")):
            made = ticket(assignee="", body="Why: slow.\n\nDone when: fast.", source={"provenance": provenance})
            (action,) = self.items(self.plan(made, pol=off))
            self.assertEqual((action["rule"], action["source"]), ("tracker_items.proposal", f"lead:{made['source']['intake_id']}{who}"))
            self.assertTrue(trackeritems._SOURCE_RE.fullmatch(action["source"]))

    def test_a_channel_proposal_goes_to_triage_not_the_owner(self):
        """2026-12-16: every builder's and VECTOR's `propose_ticket` went to the
        owner's intake (20 decision-ready tickets in his Needs you in a day).
        Triage decides it, by code: the lead's lane, the coordinator's, and the
        owner's only for a reserved matter."""
        import test_triage as tt
        pol = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\n' + tt.TRIAGE.format(lead="true"))
        lead = {"requests": [ticket(assignee="", title="Speed up the parser's reads", body="Why: reading is slow.\n\nDone when: a test reads it.",
                                    source={"provenance": policy.CHANNEL_PROPOSAL})], "policy": pol, "policy_error": "", "autostart": True}
        p = planner.build_plan(cfg(), self.gh, NOW, 2, (), lead=lead, plane={**tt.BROKER, "assignment": True})
        (action,) = self.items(p)
        self.assertEqual(action["item"]["labels"], ["for:lead"])
        self.assertNotIn("intake", action["item"])
        self.assertIn("On the lead's lane", action["item"]["text"])
        lead["requests"] = [ticket(assignee="", title="Buy a new license for the build server", body="Why: the old one ends.",
                                   source={"provenance": policy.CHANNEL_PROPOSAL})]
        (owners,) = self.items(planner.build_plan(cfg(), self.gh, NOW, 2, (), lead=lead, plane={**tt.BROKER, "assignment": True}))
        self.assertNotIn("for:lead", owners["item"]["labels"], "a purchase stays the owner's")

    def test_past_the_days_cap_a_proposal_waits_and_is_never_dropped(self):
        """2026-12-14: every proposal past the 20th in 24 hours was answered
        `never` and lost, after the lead had said "within a tick". Past the
        cap it waits at the broker (no answer) and is listed for the shift
        doctor; the first tick with room files it."""
        capped = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\nlimits:\n  proposals_per_day: 1\n')
        first = ticket(1, assignee="", title="Phone push and steering contract", source={"provenance": policy.CHANNEL_PROPOSAL, "intake_id": "c" * 32})
        second = ticket(2, assignee="", title="Wake every ready ticket", source={"provenance": policy.CHANNEL_PROPOSAL, "intake_id": "d" * 32},
                        decided_at="2026-11-27T19:00:00Z")
        p = self.plan(first, second, pol=capped)
        self.assertEqual([a["lead_request"] for a in self.items(p)], [f"{1:032x}"], "the first is filed")
        self.assertEqual(p["lead_results"], [], "the second is not answered: it waits at the broker")
        (waiting,) = p["unfiled_tickets"]["waiting"]
        self.assertEqual((waiting["request_id"], waiting["title"], waiting["why"], waiting["since"]),
                         (f"{2:032x}", "Wake every ready ticket", "tracker-items.proposals_per_day", "2026-11-27T19:00:00Z"))
        self.assertTrue(any("waits: tracker-items.proposals_per_day is full" in w for w in p["warnings"]))
        # Room again (the cap raised, or the 24 hours gone by): it is filed.
        roomy = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\nlimits:\n  proposals_per_day: 5\n')
        p = self.plan(second, pol=roomy)
        self.assertEqual([a["lead_request"] for a in self.items(p)], [f"{2:032x}"])
        self.assertEqual(p["unfiled_tickets"]["waiting"], [])
        # An owner's ticket past `tracker_items.per_day` waits the same way.
        p = self.plan(ticket(1, source={"intake_id": "1" * 32}), ticket(2, source={"intake_id": "2" * 32}), ticket(3, source={"intake_id": "3" * 32}),
                      ticket(4, source={"intake_id": "4" * 32}))
        self.assertEqual(len(self.items(p)), 3)
        self.assertEqual([w["why"] for w in p["unfiled_tickets"]["waiting"]], ["tracker-items.per_day"])
        self.assertEqual(p["lead_results"], [])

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


    def test_the_systems_own_filings_under_the_leads_name_do_not_use_the_cap(self):
        """2026-12-15: 64 `lead:unstick` follow-ups and `lead:pile` items in a
        day filled `proposals_per_day` (60) with no proposal among them, and 17
        proposals waited. Only the lead's own requests (`lead:<intake id>`) count."""
        capped = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\nlimits:\n  proposals_per_day: 2\n')
        comments = []
        for n, source in enumerate(("lead:unstick", "lead:unstick", "lead:pile", "lead:unstick")):
            made = trackeritems.item(f"unstick/app/{n + 1}", "BROMI", f"Follow-up {n}", "x")
            comments.append(fx.comment(trackeritems.comment("plane", source, fx.TICK_RUN, made, "n"), user=ACTIONS_BOT, at=fx.ago(minutes=30)))
        self.gh.state_issue("Tracker", 9, comments)
        proposal = ticket(1, assignee="", title="Phone push and steering contract", source={"provenance": policy.CHANNEL_PROPOSAL, "intake_id": "c" * 32})
        p = self.plan(proposal, pol=capped)
        self.assertEqual([a["lead_request"] for a in self.items(p)], [f"{1:032x}"], "filed: the four system filings use none of the cap")
        # The lead's own requests do count.
        for n in (2, 3):
            made = trackeritems.item(f"lead/{n:032x}", "BROMI", f"Proposal {n}", "x")
            comments.append(fx.comment(trackeritems.comment("plane", "lead:" + f"{n:x}" * 32, fx.TICK_RUN, made, "n"), user=ACTIONS_BOT,
                                        at=fx.ago(minutes=30)))
        self.gh.state_issue("Tracker", 9, comments)
        p = self.plan(proposal, pol=capped)
        self.assertEqual(self.items(p), [])
        self.assertEqual([w["why"] for w in p["unfiled_tickets"]["waiting"]], ["tracker-items.proposals_per_day"])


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
        # And how many tickets wait for a free place, for the other companies' shares (research 1.4).
        self.assertEqual(reported, [{"schema": 1, "holds": []}, {"schema": 1, "ready": 0},
                                    {"results": [{"request_id": f"{1:032x}", "outcome": "filed", "rule": "tracker_items", "repo": "", "issue": 0,
                                                  "ref": "ACME-41"}]}])

    def test_without_a_reference_the_request_waits(self):
        results = lead_tick._with_refs([{"request_id": "a" * 32, "outcome": "filed", "rule": "tracker_items", "repo": "", "issue": 0,
                                         "tracker_key": "lead/" + "a" * 32}, {"request_id": "b" * 32, "outcome": "start", "rule": "r", "repo": "app", "issue": 3}],
                                       {"results": [{"key": "lead/" + "a" * 32, "result": "failed", "ref": None}]})
        self.assertEqual([r["request_id"] for r in results], ["b" * 32])

    def test_a_request_that_is_an_open_ticket_already_names_it(self):
        joined = {"request_id": "a" * 32, "outcome": "filed", "rule": "tracker_items.joined", "repo": "", "issue": 0, "ref": "ACME-7"}
        self.assertEqual(lead_tick._with_refs(lead_tick._results({"lead_results": [joined]}), {}), [joined])
        for bad in ({"ref": "7"}, {"ref": None}, {"rule": "tracker_items"}):
            with self.subTest(bad=bad):
                self.assertEqual(lead_tick._results({"lead_results": [{**joined, **bad}]}), [], "only that rule names a ticket itself")


if __name__ == "__main__":
    unittest.main()
