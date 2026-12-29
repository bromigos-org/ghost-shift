"""The event bus's tickets for alerts (docs/events.md, slices 4 and 5; the
broker's eventtickets.py): the tick writes a new one down as a ghost tickets
line of its own (source `event`, in the control repository) and reports it
recorded under that line's key; the next tick decides that line like any
ghost's (policy.yml, the ghosts' daily caps, no origin cap) and reports what
became of it; a ticket the broker marked `start: false` always asks; an
incident that closed closes a ticket nothing was started for, and notes one
that was; and the steps that talk to the broker carry it there and back.
Fixtures only."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

import act
import lead_tick
import plan as plan_script
import test_ghost_tickets as tg
from agentlib import config, ghosttickets, planner, ticketstyle

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker"))
import relay  # noqa: E402  (the broker's own ticket for an alert, held to the tick's shape)

KEY = "e" + "a" * 24
OTHER = "e" + "b" * 24
SOURCE = relay.parse_events_config(json.dumps({"relay": "", "businesses": {"example": {"sources": [
    {"name": "gcp-alerts", "kind": "pubsub", "arrives": "held", "subscription": "projects/example-prod/subscriptions/alerts-lab",
     "facts": {"repo": {"from": "policy", "map": {"5xx": "app"}}}, "rules": [{"when": {"type": "incident.opened"}, "then": ["ticket"]}]}]}}}),
    {"example"}).businesses["example"]["gcp-alerts"]
FACTS = {"policy": "5xx on /api", "incident": "0.nq3x", "state": "opened", "resource": "cloud_run_revision", "project": "example-prod",
         "severity": "critical", "repo": "app"}
PAYLOAD = {"source": "gcp-alerts", "type": "incident.opened", "subject": "incident/0.nq3x", "delivery": "9001", "at": "2026-11-27T19:00:00Z"}


def alert(start=True):
    return relay.alert_ticket(SOURCE, PAYLOAD, FACTS, "app", start)


def waiting(key=KEY, ticket=None, made=None, start=True):
    entry = {"key": key, "source": "gcp-alerts", "subject": "incident/0.nq3x", "delivery": "9001", "start": start, "ticket": ticket or alert(start)}
    if made:
        entry["made"] = made
    return entry


class TheShape(unittest.TestCase):
    def test_the_brokers_ticket_is_of_the_tickets_shape(self):
        for start in (True, False):
            found, problems = ghosttickets.parse_file(json.dumps([alert(start)]))
            self.assertEqual(problems, [], start)
            self.assertEqual(ticketstyle.check(found[0]), [], "it meets the ticket standard as the broker writes it")
        self.assertEqual(alert(False)["kind"], "ops", "an investigation always asks")

    def test_who_raised_it(self):
        self.assertEqual(ticketstyle.who_raised({"source": "event"}, {"repo": "control", "issue": 0}), "A cloud alert, through the event bus.")
        self.assertEqual(ghosttickets.from_label("control", 0), "", "no piece of work to tie it to")


class TheTick(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def plan(self, event_in):
        return planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), event_tickets=event_in)

    def test_a_new_ticket_is_written_down_for_the_next_tick(self):
        p = self.plan({"tickets": [waiting(), waiting(OTHER)], "closes": []})
        (line,) = [a for a in p["actions"] if a["type"] == "event_tickets_line"]
        self.assertEqual((line["repo"], line["issue"], line["keys"]), ("control", 0, [KEY, OTHER]))
        self.assertEqual([r["outcome"] for r in p["event_results"]], ["recorded", "recorded"])
        self.assertEqual([r["made"].rsplit("/", 2)[1:] for r in p["event_results"]], [["event", "1"], ["event", "2"]])

    def test_three_a_tick_the_rest_wait(self):
        keys = ["e" + c * 24 for c in "abcdef"]
        p = self.plan({"tickets": [waiting(k) for k in keys], "closes": []})
        (line,) = [a for a in p["actions"] if a["type"] == "event_tickets_line"]
        self.assertEqual(line["keys"], keys[:3])

    def test_start_false_is_filed_as_a_kind_that_asks(self):
        p = self.plan({"tickets": [waiting(ticket=dict(alert(), kind="fix"), start=False)], "closes": []})
        (line,) = [a for a in p["actions"] if a["type"] == "event_tickets_line"]
        self.assertEqual(line["items"][0]["kind"], "ops")

    def test_a_ticket_of_another_shape_is_never_filed(self):
        p = self.plan({"tickets": [waiting(ticket={"title": "x"})], "closes": []})
        self.assertEqual([a for a in p["actions"] if a["type"] == "event_tickets_line"], [])
        self.assertEqual([(r["outcome"], r["rule"]) for r in p["event_results"]], [("never", "shape")])

    def test_one_written_down_is_answered_from_its_line(self):
        made = ghosttickets.key(fx.TICK_RUN, "event", 1)
        self.gh.state_issue("Ghost tickets", 9, [tg.ghost_line(made, issue=77, outcome="start", rule="start_alone.fix", origin=("control", 0))])
        p = self.plan({"tickets": [waiting(made=made)], "closes": []})
        self.assertEqual(p["event_results"], [{"key": KEY, "outcome": "started", "rule": "start_alone.fix", "ref": "app#77", "url": None}])

    def test_the_tick_written_line_is_decided_like_a_ghosts(self):
        entries = tg.items(alert())
        self.gh.state_issue("Reviews", 4, [fx.comment(ghosttickets.request_comment("control", 0, 0, fx.TICK_RUN, "event", entries), user=ACTIONS_BOT,
                                                      at=fx.ago(minutes=5))])
        p = planner.build_plan(fx.cfg(), self.gh, NOW, 2, ())
        (filed,) = [a for a in p["actions"] if a["type"] == "file_ghost_ticket"]
        self.assertEqual((filed["key"], filed["repo"], filed["origin"]["issue"]), (ghosttickets.key(fx.TICK_RUN, "event", 1), "app", 0))
        other = FakeGitHub()
        other.add_repo("app")
        other.state_issue("Reviews", 4, [fx.comment(ghosttickets.request_comment("app", 0, 0, fx.TICK_RUN, "event", entries), user=ACTIONS_BOT,
                                                    at=fx.ago(minutes=5))])
        self.assertEqual([a for a in planner.build_plan(fx.cfg(), other, NOW, 2, ())["actions"] if a["type"] == "file_ghost_ticket"], [],
                         "only a line in the control repository, by the tick")

    def test_how_soon_goes_to_the_tracker_for_an_alert_only(self):
        """An alert's words are the broker's own; how urgent a ghost's ticket
        is isn't the ghost's to say."""
        document = {"schema": 1, "workspace": "acme", "projects": [{"identifier": "OPS", "id": None, "items": [], "catalog": {
            "modules": [], "cycles": [], "labels": [], "estimates": [], "refs": []}}]}
        for source, repo, issue, expected in (("event", "control", 0, "urgent"), ("author", "app", 7, None)):
            gh = FakeGitHub()
            gh.add_repo("app")
            request = (ghosttickets.request_comment("control", 0, 0, fx.TICK_RUN, "event", tg.items({**alert(False), "priority": "urgent"}))
                       if source == "event" else tg.request_line(tg.items(tg.proposal(priority="urgent")))["body"])
            gh.state_issue("Reviews", 4, [fx.comment(request, user=ACTIONS_BOT, at=fx.ago(minutes=5))])
            p = planner.build_plan(config.parse(tg.TRACKER_BUSINESS), gh, NOW, 2, (), tickets={"plane": document})
            found = [a for a in p["actions"] if a["type"] == "file_ghost_ticket"]
            self.assertEqual([f["tracked"].get("fields", {}).get("priority") for f in found], [expected], source)

    def test_no_origin_cap_for_alerts(self):
        """Every alert's line has the same origin (control#0): the ghosts'
        per-origin cap of 3 would stop the fourth incident for good."""
        lines = [tg.ghost_line(ghosttickets.key(fx.TICK_RUN - n, "event", 1), issue=60 + n, origin=("control", 0), title=f"Earlier alert {n}")
                 for n in range(1, 5)]
        self.gh.state_issue("Ghost tickets", 9, lines)
        entries = tg.items(alert())
        self.gh.state_issue("Reviews", 4, [fx.comment(ghosttickets.request_comment("control", 0, 0, fx.TICK_RUN, "event", entries), user=ACTIONS_BOT,
                                                      at=fx.ago(minutes=5))])
        (filed,) = [a for a in planner.build_plan(fx.cfg(), self.gh, NOW, 2, ())["actions"] if a["type"] == "file_ghost_ticket"]
        self.assertNotIn("per_origin", filed["rule"])

    def test_a_closed_incident_closes_or_notes_its_ticket(self):
        self.gh.add_issue("app", 79, labels=("agent-ready", "agent-working"))         # a run works on it
        self.gh.add_issue("app", 80, labels=("agent-ready",))                         # started, waiting for a slot
        closes = [{"key": KEY, "made": None, "ref": "app#78", "outcome": "proposed"}, {"key": OTHER, "made": None, "ref": "app#79", "outcome": "started"},
                  {"key": "e" + "c" * 24, "made": None, "ref": "ticket 12", "outcome": "proposed"},
                  {"key": "e" + "d" * 24, "made": None, "ref": "app#80", "outcome": "started"}]
        p = self.plan({"tickets": [], "closes": closes})
        acts = [(a["repo"], a["issue"], a["close"], a["queued"]) for a in p["actions"] if a["type"] == "event_ticket_close"]
        self.assertEqual(acts, [("app", 78, True, False), ("app", 79, False, False), ("app", 80, True, True)],
                         "the alert cleared before a run began: no run starts, the ticket closes")
        self.assertEqual([a for a in p["actions"] if a["type"] == "work" and a.get("issue") == 80], [], "not dispatched in the same tick")
        self.assertEqual([(r["key"], r["closed"]) for r in p["event_results"]],
                         [(KEY, "closed"), (OTHER, "noted"), ("e" + "c" * 24, "noted"), ("e" + "d" * 24, "closed")])

    def test_act_writes_the_line_and_closes(self):
        gh = FakeGitHub()
        actor = act.Actor(fx.cfg(), gh, gh, "main")
        entries = tg.items(alert())
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": [{"type": "event_tickets_line", "repo": "control", "issue": 0, "items": entries, "keys": [KEY], "why": "an alert"},
                                   {"type": "event_ticket_close", "repo": "app", "issue": 78, "close": True, "why": "closed"},
                                   {"type": "event_ticket_close", "repo": "app", "issue": 79, "close": False, "why": "noted"},
                                   {"type": "event_ticket_close", "repo": "app", "issue": 80, "close": True, "queued": True, "why": "cleared"}]})
        bodies = [e[3] for e in gh.did("comment")]
        [entry] = ghosttickets.request_entries([{"body": b, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=1)} for b in bodies
                                                if b.startswith("<!-- agent-ghost-tickets")], ACTIONS_BOT)
        self.assertEqual((entry["source"], entry["repo"], entry["issue"], entry["run"]), ("event", "control", 0, fx.TICK_RUN))
        self.assertEqual([e[2] for e in gh.did("close_issue")], [78, 80])
        self.assertEqual(sum(1 for b in bodies if b.startswith("The alert this ticket was filed for has closed")), 2)
        self.assertEqual(sum(1 for b in bodies if b.startswith("The alert this ticket was filed for cleared by itself before a run began")), 1)


class TheSteps(unittest.TestCase):
    def test_fetch_leaves_the_file_and_report_sends_the_results(self):
        sent = []

        def call(broker, method, path, identity, body=None, max_bytes=0):
            sent.append((path, json.loads(body) if body else None))
            if path == "/v1/lead/pending":
                return 200, {"schema": 1, "requests": []}
            if path == "/v1/desk/tickets":
                return 200, {"schema": 1, "tickets": []}
            if path == "/v1/events/tickets":
                return 200, {"schema": 1, "tickets": [waiting()], "closes": [{"key": OTHER, "made": None, "ref": "app#3", "outcome": "proposed"}],
                             "waiting": 0, "known": False, "private_reads": {"lab": ["7"], "company": []}, "left_out": {"ghost/8/event/1": {"why": "closed", "at": "2026-12-22T11:45:00Z", "x": 1}}}
            return 200, {"status": "recorded"}

        with tempfile.TemporaryDirectory() as d, mock.patch.object(lead_tick, "_call", side_effect=call), \
                mock.patch.object(lead_tick, "_identity", return_value="a.b.c"), mock.patch.object(lead_tick, "_broker", return_value="http://broker:8080"), \
                mock.patch.object(lead_tick.config, "load", return_value=fx.cfg()):
            said = lead_tick.fetch(os.path.join(d, "lead.json"))
            self.assertIn("1 alert ticket(s) and 1 closed incident(s) from the event bus", said)
            self.assertIn("The broker has not yet read what fires since it started", said)
            got = plan_script.event_ticket_inputs(os.path.join(d, "lead.json"))
            self.assertEqual((got["tickets"][0]["key"], got["closes"][0]["key"]), (KEY, OTHER))
            self.assertEqual(got["private_reads"], {"lab": ["7"], "company": []}, "which runs were given private words")
            self.assertEqual((got["known"], got["left_out"]), (False, {"ghost/8/event/1": {"why": "closed", "at": "2026-12-22T11:45:00Z"}}),
                             "whether the broker knows what fires, and why each filed ticket is left out: its fields alone")
            with open(os.path.join(d, "plan.json"), "w") as handle:
                json.dump({"event_results": [{"key": KEY, "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": "ghost/9/event/1"},
                                             {"key": OTHER, "closed": "closed", "ref": "app#3"}]}, handle)
            lead_tick.report(os.path.join(d, "plan.json"), os.path.join(d, "lead-results.json"))
        self.assertEqual(sent[-1], ("/v1/events/results", {"results": [{"key": KEY, "outcome": "recorded", "made": "ghost/9/event/1"},
                                                                       {"key": OTHER, "closed": "closed", "ref": "app#3"}]}))

    def test_an_older_broker_leaves_none(self):
        def call(broker, method, path, identity, body=None, max_bytes=0):
            return (200, {"schema": 1, "requests": []}) if path == "/v1/lead/pending" else (404, {})

        with tempfile.TemporaryDirectory() as d, mock.patch.object(lead_tick, "_call", side_effect=call), \
                mock.patch.object(lead_tick, "_identity", return_value="a.b.c"), mock.patch.object(lead_tick, "_broker", return_value="http://broker:8080"), \
                mock.patch.object(lead_tick.config, "load", return_value=fx.cfg()):
            self.assertIn("keeps no alert tickets yet", lead_tick.fetch(os.path.join(d, "lead.json")))
            self.assertIsNone(plan_script.event_ticket_inputs(os.path.join(d, "lead.json")))

    def test_one_that_does_not_answer_is_not_taken_for_one_that_names_no_run(self):
        def call(broker, method, path, identity, body=None, max_bytes=0):
            return (200, {"schema": 1, "requests": []}) if path == "/v1/lead/pending" else (503, {})

        with tempfile.TemporaryDirectory() as d, mock.patch.object(lead_tick, "_call", side_effect=call), \
                mock.patch.object(lead_tick, "_identity", return_value="a.b.c"), mock.patch.object(lead_tick, "_broker", return_value="http://broker:8080"), \
                mock.patch.object(lead_tick.config, "load", return_value=fx.cfg()):
            self.assertIn("were not read (the broker answered 503)", lead_tick.fetch(os.path.join(d, "lead.json")))
            self.assertEqual(plan_script.event_ticket_inputs(os.path.join(d, "lead.json")), {"tickets": [], "closes": [], "private_reads": None})


if __name__ == "__main__":
    unittest.main()
