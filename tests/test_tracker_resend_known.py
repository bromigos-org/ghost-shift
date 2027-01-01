"""What the tracker has already is not sent again, and the steps after Act fit
in the job's 25 minutes (scripts/tickets_tick.py `_known`, `report`,
`create`; agentlib/planner.py `listed_keys`; agentlib/jobclock.py).

2026-12-24, run 51521668939: "Plane: 111 item(s) created, 943 made before"
and "271 update(s) posted, 2662 it had already, 272 not sent". The broker had
said 2,857 of the 3,205 updates were known, but its answer (about 100 KB) was
read with the usual 32 KiB, counted as none, and every update was sent. The
job was cancelled at 1,500 s with 1,506 s of steps.

    python3 -m unittest tests/test_tracker_resend_known.py
"""

import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from unittest import mock

import fake_github as fx

import tickets_tick
from agentlib import jobclock, planner, trackers

ITEM = "11111111-2222-3333-4444-555555555555"


def update(key):
    return {"project": "BROMI", "item": ITEM, "key": key, "text": "words", "links": [], "state": ""}


class Response:
    def __init__(self, status, data):
        self.status, self._raw = status, json.dumps(data).encode()

    def read(self, most=-1):
        return self._raw if most < 0 else self._raw[:most]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class KnownIsRead(unittest.TestCase):
    """Through the broker client itself (`brokerclient.answer`), where the answer's size was the fault."""

    def report(self, updates, known_count, env=None):
        sent, asked, printed = [], [], io.StringIO()
        hashes = [tickets_tick._known_hash(u["item"], u["key"]) for u in updates]

        def opened(request, timeout):
            path = request.full_url.split("8080", 1)[1]
            body = json.loads(request.data)
            if path == "/v1/plane/known":
                asked.append(len(body["hashes"]))
                return Response(200, {"schema": 1, "known": hashes[:known_count]})
            sent.extend(u["key"] for u in body["updates"])
            return Response(200, {"schema": 1, "results": [{"item": u["item"], "key": u["key"], "result": "posted"} for u in body["updates"]]})

        cfg = fx.cfg()
        with tempfile.TemporaryDirectory() as directory:
            plan = os.path.join(directory, "plan.json")
            with open(plan, "w") as handle:
                json.dump({"plane_updates": updates}, handle)
            with mock.patch.object(tickets_tick.brokerclient, "_open", opened), \
                    mock.patch.object(tickets_tick.brokerclient, "identity_token", lambda broker: "a.b.c"), \
                    mock.patch.object(tickets_tick, "_broker", lambda c, s: "http://broker:8080"), \
                    mock.patch.object(tickets_tick.config, "load", lambda: cfg), \
                    mock.patch.object(tickets_tick, "_keep_choice_results", lambda *a: None), \
                    mock.patch.dict(os.environ, env or {"JOB_BEGAN": ""}), contextlib.redirect_stdout(printed):
                said = tickets_tick.report(trackers.PLANE, plan, os.path.join(directory, "results.json"))
        return sent, asked, said, printed.getvalue()

    def test_a_long_answer_of_what_it_has_is_read_and_those_are_not_sent(self):
        """That night's numbers: 2,857 of 3,205 known; the answer is about 100 KB."""
        updates = [update(f"closed/app/{n}") for n in range(3205)]
        sent, asked, said, printed = self.report(updates, 2857)
        self.assertEqual(asked, [3205])
        self.assertEqual(len(sent), 3205 - 2857)
        self.assertEqual(sent[0], "closed/app/2857")
        self.assertIn("2857 of 3205 update(s) it has already, as the broker knows: not sent again.", printed)
        self.assertIn("348 update(s) posted", said)

    def test_an_answer_it_cannot_read_sends_everything_and_says_so(self):
        updates = [update(f"closed/app/{n}") for n in range(200)]
        with mock.patch.object(tickets_tick, "MAX_KNOWN_ANSWER_BYTES", 100):
            sent, _asked, _said, printed = self.report(updates, 150)
        self.assertEqual(len(sent), 200, "not known is sent, never dropped")

    def test_near_the_jobs_end_it_leaves_the_updates_and_says_so(self):
        began = int(time.time()) - jobclock.JOB_MINUTES * 60 + 10       # ten seconds left
        sent, _asked, said, printed = self.report([update(f"needs/app/{n}") for n in range(100)], 0, env={"JOB_BEGAN": str(began)})
        self.assertEqual(sent, [])
        self.assertIn("100 update(s) wait for the next round: the job ends in under 20 s", printed)
        self.assertIn("100 not sent (the job's end was near)", said)


class JobClock(unittest.TestCase):
    def test_the_budget_leaves_the_steps_after_theirs(self):
        now = 1_766_560_000.0
        with mock.patch.dict(os.environ, {"JOB_BEGAN": str(int(now) - (jobclock.JOB_MINUTES - 5) * 60)}):          # 300 s left
            self.assertEqual(jobclock.budget("create", 200, now), 150, "300 left, 150 for the steps after it")
            self.assertEqual(jobclock.budget("report", 150, now), 150, "its own limit when there is room")
        with mock.patch.dict(os.environ, {"JOB_BEGAN": str(int(now) - (jobclock.JOB_MINUTES - 1) * 60)}):          # 60 s left
            self.assertEqual(jobclock.budget("create", 200, now), 0)
        with mock.patch.dict(os.environ, {"JOB_BEGAN": "soon"}):
            self.assertEqual(jobclock.budget("create", 200, now), 200, "not known: as before")


class Items(unittest.TestCase):
    def create(self, n_old, env):
        sent, printed = [], io.StringIO()

        def call(broker, path, body, most):
            batch = json.loads(body)["items"]
            sent.append([i["key"] for i in batch])
            return 200, {"results": [{"key": i["key"], "result": "present"} for i in batch]}

        def item(key):
            return {"kind": "plane", "item": {"key": key, "project": "BROMI", "title": "A title of an item", "text": "x", "labels": [], "assignee": "", "link": None}}
        cfg = fx.cfg()
        with tempfile.TemporaryDirectory() as directory:
            plan = os.path.join(directory, "plan.json")
            with open(plan, "w") as handle:
                json.dump({"tracker_resend": [item(f"finding/{n:016x}/20261223") for n in range(n_old)]}, handle)
            with open(os.path.join(directory, "tracker-create.json"), "w") as handle:
                json.dump({"items": [item("ghost/agents/9/new")]}, handle)
            with mock.patch.object(tickets_tick, "_call", call), mock.patch.object(tickets_tick, "_broker", lambda c, s: "http://broker:8080"), \
                    mock.patch.object(tickets_tick.config, "load", lambda: cfg), mock.patch.dict(os.environ, env), contextlib.redirect_stdout(printed):
                said = tickets_tick.create(trackers.PLANE, plan, directory)
        return sent, said, printed.getvalue()

    def test_this_ticks_own_go_first_and_near_the_end_only_they_go(self):
        began = int(time.time()) - jobclock.JOB_MINUTES * 60 + 60      # a minute left: less than the steps after it need
        sent, said, printed = self.create(100, {"JOB_BEGAN": str(began)})
        self.assertEqual(len(sent), 1, "the first batch only")
        self.assertEqual(sent[0][0], "ghost/agents/9/new", "this tick's own item first")
        self.assertIn("had little time: the job ends soon, and the steps after it go first", printed)
        self.assertIn("left for the next tick", said)

    def test_with_time_every_item_goes(self):
        sent, _said, _printed = self.create(100, {"JOB_BEGAN": ""})
        self.assertEqual(sum(len(b) for b in sent), 101)


class Listed(unittest.TestCase):
    """The planner sends again only what the tracker does not list (`listed_keys`)."""

    def setUp(self):
        from test_tracker_items import Planner, ledger_comment, made
        self.base, self.ledger_comment, self.made = Planner("setUp"), ledger_comment, made
        self.base.setUp()

    def plan(self, doc):
        from test_tracker_items import cfg
        return planner.build_plan(cfg(), self.base.gh, fx.NOW, 2, [self.base.brief], tickets={"plane": doc})

    def test_an_item_the_tracker_lists_is_not_sent_again_and_one_it_does_not_is(self):
        run = self.base.run
        listed, unlisted, closed = (self.made(f"schedule/brief/{run}/{n}") for n in (1, 2, 3))
        self.base.gh.state_issue("Tracker", 9, [self.ledger_comment(line) for line in (listed, unlisted, closed)])
        doc = {"schema": 1, "projects": [{"identifier": "OPS", "id": "p1", "items": [], "more": 0,
                                         "backlog": [{"id": "x", "sequence_id": 3, "name": "n", "labels": [], "state": {"name": "Todo", "group": "unstarted"},
                                                      "priority": "none", "assignees": [], "system": True, "key": listed["key"]}],
                                         "keep": {"cards": [], "closed": [{"id": "y", "ref": "OPS-4", "group": "completed", "updated_at": "2026-12-23T01:00:00Z",
                                                                           "key": closed["key"]}]}}]}
        p = self.plan(doc)
        self.assertEqual([e["item"]["key"] for e in p["tracker_resend"]], [unlisted["key"]])
        self.assertEqual(p["tracker_listed"], 2)

    def test_with_no_list_from_the_tracker_everything_is_sent_again(self):
        line = self.made(f"schedule/brief/{self.base.run}/1")
        self.base.gh.state_issue("Tracker", 9, [self.ledger_comment(line)])
        p = planner.build_plan(__import__("test_tracker_items").cfg(), self.base.gh, fx.NOW, 2, [self.base.brief])
        self.assertEqual([e["item"]["key"] for e in p["tracker_resend"]], [line["key"]])
        self.assertEqual(p["tracker_listed"], 0)


def plane_doc(*keys):
    """The tracker's list as the broker gives it: each key an open item of the system's in the backlog."""
    return {"schema": 1, "projects": [{"identifier": "BROMI", "id": "p1", "items": [], "more": 0,
                                       "backlog": [{"id": f"id-{n}", "sequence_id": 40 + n, "name": "n", "labels": [], "state": {"name": "Todo", "group": "unstarted"},
                                                    "priority": "none", "assignees": [], "system": True, "key": key} for n, key in enumerate(keys)]}]}


class AnswersThatWait(unittest.TestCase):
    """A listed item is left out only when nothing waits for its `present`: a round that created it and died before telling
    (or could not read its plan, as from 18:56 to 21:36 PT on 2026-12-23) leaves the lead's request and the finding's line to
    the next round, which learns them only from the broker's answer."""

    def test_the_leads_request_is_answered_with_its_ref_the_round_after(self):
        import lead_tick
        from agentlib import trackeritems
        from test_lead_tickets import ACTIONS_BOT, POLICY, FakeGitHub, cfg as lead_cfg, ticket
        gh = FakeGitHub()
        gh.add_repo("app")
        key = f"lead/{1:032x}"
        made = trackeritems.item(key, "BROMI", "Look into zero plan clicks on pricing", "x")
        gh.state_issue("Tracker", 9, [fx.comment(trackeritems.comment("plane", "lead:" + "b" * 32, fx.TICK_RUN, made, "n"), user=ACTIONS_BOT,
                                                 at=fx.ago(minutes=20))])
        lead = {"requests": [ticket()], "policy": POLICY, "policy_error": "", "autostart": True}
        p = planner.build_plan(lead_cfg(), gh, fx.NOW, 2, (), lead=lead, tickets={"plane": plane_doc(key)})
        self.assertEqual([e["item"]["key"] for e in p["tracker_resend"]], [key], "listed, but the lead still waits for its ref")
        self.assertEqual(p["tracker_listed"], 0)
        # The item step's answer for it, and the lead told with the reference.
        told = lead_tick._with_refs(lead_tick._results(p), {"results": [{"key": key, "result": "present", "ref": "ticket 40"}]})
        self.assertEqual(told, [{"request_id": f"{1:032x}", "outcome": "filed", "rule": "tracker_items", "repo": "", "issue": 0, "ref": "ticket 40"}])

    def test_the_findings_line_is_written_the_round_after(self):
        from agentlib import schedroute
        from test_tracker_items import Planner, cfg as items_cfg, ledger_comment, made
        key = "finding/" + "c" * 16 + "/20261223"
        self.assertTrue(schedroute.IDENTITY_RE.fullmatch(key))
        base = Planner("setUp")
        base.setUp()
        base.gh.state_issue("Tracker", 9, [ledger_comment(made(key))])
        p = planner.build_plan(items_cfg(), base.gh, fx.NOW, 2, [base.brief], tickets={"plane": plane_doc(key)})
        self.assertEqual([e["item"]["key"] for e in p["tracker_resend"]], [key], "listed, but no Findings line for it yet")
        bare = planner._Planner.__new__(planner._Planner)
        bare.tracker_resend = [{"kind": "plane", "item": {"key": key}}, {"kind": "plane", "item": {"key": "ghost/agents/1/new"}}]
        bare.tracker_listed_keys, bare.tracker_kind, bare.tracker_listed = {key, "ghost/agents/1/new"}, "plane", 0
        bare.lead_results, bare.finding_refs = [], {}
        self.assertEqual([e["item"]["key"] for e in bare.tracker_resend_now()], [key], "no Findings line for it yet: sent, for its `present`")
        lines = schedroute.new_finding_lines([{"key": key, "kind": "plane", "result": "present", "id": "11111111-2222-3333-4444-555555555555", "ref": "ticket 41"}],
                                             [], 999)
        self.assertEqual(len(lines), 1, "and the status step writes its line from that answer")
        bare.tracker_resend, bare.tracker_listed, bare.finding_refs = [{"kind": "plane", "item": {"key": key}}], 0, {key: {"ref": "ticket 41"}}
        self.assertEqual(bare.tracker_resend_now(), [], "its line written: nothing waits, it is left out")
        self.assertEqual(bare.tracker_listed, 1)


if __name__ == "__main__":
    unittest.main()
