"""VECTOR's desk's tickets while the call is on (docs/desk.md; the broker's
desktickets.py): the tick writes a new one down as a ghost tickets line of
its own (source `call`) and reports it recorded under that line's key; the
next tick decides that line like any ghost's and reports what became of it;
a ticket of another shape is never filed; and the steps that talk to the
broker carry it there and back. Fixtures only."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

import act
import lead_tick
import plan as plan_script
import test_ghost_tickets as tg
from agentlib import ghosttickets, planner
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)

ANCHOR = "github:1475073738#40"


def desk(*tickets):
    return {"tickets": list(tickets)}


def waiting(key="7100001.1/1", ticket=None, made=None):
    entry = {"key": key, "anchor": ANCHOR, "ticket": ticket or tg.proposal(paths=["src/parser.py"])}
    if made:
        entry["made"] = made
    return entry


class TheTick(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def plan(self, desk_in):
        return planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), desk=desk_in)

    def test_a_new_ticket_is_written_down_for_the_next_tick(self):
        p = self.plan(desk(waiting(), waiting("7100001.1/2", tg.proposal("A missing test for the empty file case", kind="test"))))
        (line,) = [a for a in p["actions"] if a["type"] == "desk_tickets_line"]
        self.assertEqual((line["repo"], line["issue"], line["keys"]), ("control", 40, ["7100001.1/1", "7100001.1/2"]))
        made = [r["made"] for r in p["desk_results"]]
        self.assertEqual([r["outcome"] for r in p["desk_results"]], ["recorded", "recorded"])
        self.assertTrue(all(m.startswith("ghost/") and "/call/" in m for m in made))

    def test_one_calls_tickets_a_tick(self):
        """A ticket's key is the tick's run and its number, so a second call's first ticket would be the first call's."""
        other = dict(waiting("7100001.2/1", tg.proposal("A second call's own ticket")), anchor=ANCHOR.replace("#40", "#41"))
        p = self.plan(desk(other, waiting()))
        self.assertEqual([a["issue"] for a in p["actions"] if a["type"] == "desk_tickets_line"], [40])
        self.assertEqual([r["key"] for r in p["desk_results"]], ["7100001.1/1"], "the other is not answered, so the next tick has it again")
        p = self.plan(desk(other))
        self.assertEqual([a["issue"] for a in p["actions"] if a["type"] == "desk_tickets_line"], [41])

    def test_a_ticket_of_another_shape_is_never_filed(self):
        p = self.plan(desk(waiting(ticket={"title": "x"})))
        self.assertEqual([a for a in p["actions"] if a["type"] == "desk_tickets_line"], [])
        self.assertEqual([(r["outcome"], r["rule"]) for r in p["desk_results"]], [("never", "shape")])

    def test_one_written_down_is_answered_from_its_line(self):
        made = ghosttickets.key(fx.TICK_RUN, "call", 1)
        self.gh.state_issue("Ghost tickets", 9, [tg.ghost_line(made, issue=77, outcome="start", rule="start_alone.fix")])
        p = self.plan(desk(waiting(made=made)))
        self.assertEqual(p["desk_results"], [{"key": "7100001.1/1", "outcome": "started", "rule": "start_alone.fix", "ref": "app#77", "url": None}])
        self.assertEqual(self.plan(desk(waiting(made=ghosttickets.key(fx.TICK_RUN, "call", 2))))["desk_results"], [], "not decided yet")

    def test_the_tick_written_line_is_decided_like_a_ghosts(self):
        entries = tg.items(tg.proposal(paths=["src/parser.py"]))
        self.gh.state_issue("Reviews", 4, [fx.comment(ghosttickets.request_comment("control", 40, 0, fx.TICK_RUN, "call", entries), user=ACTIONS_BOT,
                                                      at=fx.ago(minutes=5))])
        p = planner.build_plan(fx.cfg(), self.gh, NOW, 2, ())
        (filed,) = [a for a in p["actions"] if a["type"] == "file_ghost_ticket"]
        self.assertEqual(filed["key"], ghosttickets.key(fx.TICK_RUN, "call", 1))
        other = FakeGitHub()
        other.add_repo("app")
        other.state_issue("Reviews", 4, [fx.comment(ghosttickets.request_comment("app", 40, 0, fx.TICK_RUN, "call", entries), user=ACTIONS_BOT,
                                                    at=fx.ago(minutes=5))])
        self.assertEqual([a for a in planner.build_plan(fx.cfg(), other, NOW, 2, ())["actions"] if a["type"] == "file_ghost_ticket"], [],
                         "only for a call page in this repository")

    def test_a_calls_own_tickets_count_from_either_desks_run(self):
        entries = tg.items(tg.proposal(paths=["src/parser.py"]))
        runs = ((fx.register(7_300_001, "desk.yml", "desk 2026-11-27"), 1), (fx.register(7_300_002, "desk-finish.yml", "desk finish 2026-11-27"), 1),
                (fx.register(7_300_003, "work.yml", "work app#7 new a1"), 0), (fx.register(7_300_004, "desk-prepare.yml", "desk prepare 2026-11-27"), 0))
        for run, count in runs:
            with self.subTest(run=run):
                gh = FakeGitHub()
                gh.add_repo("app")
                gh.state_issue("Reviews", 4, [fx.comment(ghosttickets.request_comment("control", 40, 0, run, "desk", entries), user=ACTIONS_BOT,
                                                         at=fx.ago(minutes=5))])
                filed = [a for a in planner.build_plan(fx.cfg(), gh, NOW, 2, ())["actions"] if a["type"] == "file_ghost_ticket"]
                self.assertEqual(len(filed), count)

    def test_act_writes_the_line(self):
        gh = FakeGitHub()
        actor = act.Actor(fx.cfg(), gh, gh, "main")
        entries = tg.items(tg.proposal(paths=["src/parser.py"]))
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": [{"type": "desk_tickets_line", "repo": "control", "issue": 40, "items": entries, "keys": ["7100001.1/1"],
                                    "why": "filed in the call"}]})
        bodies = [e[3] for e in gh.did("comment")]
        [entry] = ghosttickets.request_entries([{"body": b, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=1)} for b in bodies],
                                               ACTIONS_BOT)
        self.assertEqual((entry["source"], entry["repo"], entry["issue"], entry["run"]), ("call", "control", 40, fx.TICK_RUN))


class TheSteps(unittest.TestCase):
    def test_fetch_leaves_the_file_and_report_sends_the_results(self):
        sent = []

        def call(broker, method, path, identity, body=None, max_bytes=0):
            sent.append((path, json.loads(body) if body else None))
            if path == "/v1/lead/pending":
                return 200, {"schema": 1, "requests": []}
            if path == "/v1/desk/tickets":
                return 200, {"schema": 1, "tickets": [waiting()]}
            return 200, {"status": "recorded"}

        with tempfile.TemporaryDirectory() as d, mock.patch.object(lead_tick, "_call", side_effect=call), \
                mock.patch.object(lead_tick, "_identity", return_value="a.b.c"), mock.patch.object(lead_tick, "_broker", return_value="http://broker:8080"), \
                mock.patch.object(lead_tick.config, "load", return_value=fx.cfg()):
            said = lead_tick.fetch(os.path.join(d, "lead.json"))
            self.assertIn("1 ticket(s) from VECTOR's desk", said)
            self.assertEqual(plan_script.desk_inputs(os.path.join(d, "lead.json"))["tickets"][0]["key"], "7100001.1/1")
            with open(os.path.join(d, "plan.json"), "w") as handle:
                json.dump({"desk_results": [{"key": "7100001.1/1", "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": "ghost/9/call/1"}]},
                          handle)
            lead_tick.report(os.path.join(d, "plan.json"), os.path.join(d, "lead-results.json"))
        self.assertEqual(sent[-1], ("/v1/desk/results", {"results": [{"key": "7100001.1/1", "outcome": "recorded", "made": "ghost/9/call/1"}]}))

    def test_when_the_lead_last_read_its_feed_reaches_the_plan(self):
        """docs/how-it-works.md, "The size check": `split.no-lead`."""
        answers = [{"schema": 1, "requests": [], "lead": {"heard_at": "2026-11-27T19:40:00Z", "since": "2026-11-26T00:00:00Z"}},
                   {"schema": 1, "requests": [], "lead": {"heard_at": None, "since": "2026-11-26T00:00:00Z"}},
                   {"schema": 1, "requests": []},
                   {"schema": 1, "requests": [], "lead": {"heard_at": "yesterday", "since": "2026-11-26T00:00:00Z"}},
                   {"schema": 1, "requests": [], "lead": {"heard_at": None, "since": "2026-11-26T00:00:00Z", "more": 1}}]
        wanted = [{"heard_at": fx.NOW.replace(hour=19, minute=40), "since": fx.NOW.replace(day=26, hour=0)},
                  {"heard_at": None, "since": fx.NOW.replace(day=26, hour=0)}, None, None, None]
        for answer, want in zip(answers, wanted):
            def call(broker, method, path, identity, body=None, max_bytes=0, answer=answer):
                return (200, answer) if path == "/v1/lead/pending" else (404, {})

            with tempfile.TemporaryDirectory() as d, mock.patch.object(lead_tick, "_call", side_effect=call), \
                    mock.patch.object(lead_tick, "_identity", return_value="a.b.c"), mock.patch.object(lead_tick, "_broker", return_value="http://broker:8080"), \
                    mock.patch.object(lead_tick.config, "load", return_value=fx.cfg()):
                lead_tick.fetch(os.path.join(d, "lead.json"))
                self.assertEqual(plan_script.lead_seen_inputs(fx.cfg(), os.path.join(d, "lead.json")), want, answer)

    def test_the_claude_pool_is_counted_by_the_brokers_tokens(self):
        """docs/accounts.md, "How many accounts there are": the tick counts the accounts the broker
        holds a token for, from 1 to the first gap; an older broker says nothing, and then
        AGENT_ACCOUNT_COUNT counts, as before."""
        for held, want in (([1, 2, 3], 3), ([3, 1, 2, 2], 3), ([1, 2, 4], 2), ([2, 3], 0), ([], 0), (None, None), ("1,2", None),
                           ([1, True, 2, "3", 0, 100], 2)):
            answer = {"schema": 1, "requests": [], **({"accounts": held} if held is not None else {})}

            def call(broker, method, path, identity, body=None, max_bytes=0, answer=answer):
                return (200, answer) if path == "/v1/lead/pending" else (404, {})

            with tempfile.TemporaryDirectory() as d, mock.patch.object(lead_tick, "_call", side_effect=call), \
                    mock.patch.object(lead_tick, "_identity", return_value="a.b.c"), mock.patch.object(lead_tick, "_broker", return_value="http://broker:8080"), \
                    mock.patch.object(lead_tick.config, "load", return_value=fx.cfg()):
                lead_tick.fetch(os.path.join(d, "lead.json"))
                self.assertEqual(plan_script.held_accounts(fx.cfg(), os.path.join(d, "lead.json")), want, held)

    def test_an_older_broker_leaves_none(self):
        def call(broker, method, path, identity, body=None, max_bytes=0):
            return (200, {"schema": 1, "requests": []}) if path == "/v1/lead/pending" else (404, {})

        with tempfile.TemporaryDirectory() as d, mock.patch.object(lead_tick, "_call", side_effect=call), \
                mock.patch.object(lead_tick, "_identity", return_value="a.b.c"), mock.patch.object(lead_tick, "_broker", return_value="http://broker:8080"), \
                mock.patch.object(lead_tick.config, "load", return_value=fx.cfg()):
            self.assertIn("keeps no desk tickets yet", lead_tick.fetch(os.path.join(d, "lead.json")))
            self.assertIsNone(plan_script.desk_inputs(os.path.join(d, "lead.json")))


if __name__ == "__main__":
    unittest.main()


class TheDesk(unittest.TestCase):
    """The desk's `ticket` tool: handed to the broker now and said on the
    screen; read back as it moves; written down for the call's end when the
    broker cannot take it."""

    def setUp(self):
        import test_desk  # noqa: F401  (puts the desk on the path)
        import deskd
        self.deskd = deskd
        # No desk's dash thread outlives its test.
        self.addCleanup(deskd.close_all)
        self.home = mkdtemp()
        os.makedirs(os.path.join(self.home, "calls"))
        with open(os.path.join(self.home, "calls", "call.json"), "w") as handle:
            json.dump({"date": "2026-12-04", "repo": "org/agents", "issue": 12, "business": "Example", "records": [], "earlier": []}, handle)
        call = deskd.Call(os.path.join(self.home, "calls"))
        self.board = deskd.Board(os.path.join(self.home, "shown"), call)
        artifacts = deskd.Artifacts(os.path.join(self.home, "out"), None, self.board)
        self.api = deskd.Desk(self.home, call, self.board, artifacts, {"grant": "g", "url": "http://broker:8084"}, mock.Mock(width=10, height=10, env={}))

    def said(self):
        return [s["text"] for s in json.load(open(os.path.join(self.board.shown, "state.json")))["says"]]

    def test_handed_over_now_and_read_back(self):
        calls = []

        def broker_call(grant, method, path, body=None, **kw):
            calls.append((method, path, body))
            if path == "/v1/session/tickets":
                return 200, json.dumps({"schema": 1, "tickets": [{"key": "1", "state": "started", "ref": "app#77", "rule": "start"}]}).encode()
            return 200, b'{"status": "queued", "key": "1"}'

        with mock.patch.object(self.deskd, "broker_call", side_effect=broker_call):
            answer = self.api.handle("ticket", {"ticket": tg.proposal()})
            self.assertEqual((answer["ok"], answer["now"]), (True, True))
            self.assertEqual(calls[0][:2], ("POST", "/v1/session/ticket"))
            self.assertEqual(calls[0][2]["key"], "1")
            self.assertIn("Ticket handed over: Parser drops the last line of a file", self.said()[-1])
            self.api.read_tickets(force=True)
            self.assertIn("a ghost started on it, app#77", self.said()[-1])
            self.api.read_tickets(force=True)
            self.assertEqual(sum("a ghost started on it" in s for s in self.said()), 1, "each change said once")

    def test_without_the_broker_it_is_filed_when_the_call_ends(self):
        with mock.patch.dict(os.environ, {"DESK_OUT": self.home}), mock.patch.object(self.deskd, "broker_call", return_value=(404, b"")):
            answer = self.api.handle("ticket", {"ticket": tg.proposal()})
        self.assertFalse(answer["now"])
        self.assertEqual(json.load(open(os.path.join(self.home, "tickets.json")))[0]["title"], "Parser drops the last line of a file")
        self.assertIn("filed when the call ends", self.said()[-1])
        for n in range(2):
            with mock.patch.object(self.deskd, "broker_call", return_value=(200, b"{}")):
                self.api.handle("ticket", {"ticket": tg.proposal(f"Ticket number {n}")})
        self.assertFalse(self.api.handle("ticket", {"ticket": tg.proposal("A fourth one")})["ok"], "three a call")
