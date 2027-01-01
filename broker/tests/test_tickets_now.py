"""broker/ticketsnow.py (docs/lead.md, "Filed at once"): a ticket the owner
asks for is in the tracker, and the lead told so, as the request is left; the
tick decides it later as before, and there is one ticket and one answer.
Whatever the tick would not file, or this can't, waits for the tick."""

import json
import os
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_broker
from test_broker import PLANE_TOKEN, PLANE_URL, LeadCase, broker, lead_request, sign, tick_claims
from test_create import CreatingPlane

import ticketsnow

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_github as fx  # noqa: E402
import test_lead_tickets as tick_side  # noqa: E402
from agentlib import planner  # noqa: E402

RULE = {"schema": 1, "tracker": "plane", "project": "ACME", "provenance": ["owner_verified"], "per_intake": 2, "per_day": 3, "review_by": "2027-02-27",
        "people": {"nick": "nick", "nick-gh": "nick"}}


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def ticket(n=1, **changes) -> dict:
    return lead_request(**{"request_id": f"{n:032x}", "kind": "ticket", "repo": "", "paths": [], "size": 1, "target": "tracker", "assignee": "",
                           "title": "Look into zero plan clicks", "body": "Done when: the clicks are tracked.", **changes})


class AtOnce(LeadCase):
    def setUp(self):
        super().setUp()
        plane_dir = os.path.join(self.dir.name, "plane")
        os.makedirs(os.path.join(plane_dir, "example"))
        with open(os.path.join(plane_dir, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(PLANE_TOKEN + "\n")
        self.fake = CreatingPlane(self.now)
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": PLANE_URL, "workspace": "acme", "web": "https://plane.example"}}}),
                                          {"example", "empty"})
        self.broker.plane = broker.PlaneDesk(sites, plane_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)
        self.broker.creates = broker.CreateBudget(clock=lambda: self.now)
        self.use(self.broker.lead)
        self.tell()

    def use(self, queue):
        self.now_desk = ticketsnow.TicketsNow(queue, {"plane": self.broker.plane}, broker.parse_create_request, self.broker.creates,
                                              lambda **f: self.lines.append(f), lambda: self.now)
        self.now_desk.take = self.now_desk.file      # on the caller's thread, so a test sees it done
        self.broker.tickets_now = self.port.tickets_now = self.now_desk

    def token(self):
        return sign(tick_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))

    def pending(self, token=None):
        return super().pending(token or self.token())

    def report(self, results, token=None):
        status, answer = super().report(results, token or self.token())
        self.assertEqual(status, 200)
        return status, answer

    def post(self, route, body):
        return self.broker.handle("POST", route, {"authorization": f"Bearer {self.token()}"}, "192.0.2.11", json.dumps(body).encode())

    def tell(self, **changes):
        self.assertEqual(self.post("/v1/lead/ticket-rule", {**RULE, **changes}), (200, {"status": "recorded"}))

    def said(self) -> str:
        return [line for line in self.lines if line.get("event") == "ticket_now"][-1]["result"]

    def left_to_the_tick(self, why):
        self.assertEqual(self.said(), why)
        self.assertEqual((self.fake.created, self.outcomes()["results"]), ({}, []))
        self.assertEqual(len(self.waiting()), 1, "it still waits for the tick")

    def test_it_is_in_the_tracker_and_the_lead_told_before_any_tick(self):
        self.assertEqual(self.send(ticket(assignee="Nick-GH")), (200, {"status": "queued"}))
        [made] = self.fake.created.values()
        self.assertEqual((made["name"], made["external_id"], len(made["assignees"])), ("Look into zero plan clicks", f"lead/{1:032x}", 1))
        [told] = self.outcomes()["results"]
        self.assertEqual((told["request_id"], told["outcome"], told["rule"], told["ref"]), (f"{1:032x}", "filed", "tracker_items", "ACME-41"))
        self.assertNotIn("clicks", json.dumps(self.lines), "never a word of it in the log")

    def test_the_tick_then_finds_it_there_and_no_second_ticket_or_answer_comes(self):
        self.send(ticket())
        [waiting] = self.waiting()
        self.assertEqual(waiting, ticket(), "the tick decides it all the same, and writes its line")
        made = {"key": f"lead/{1:032x}", "project": "ACME", "title": "t", "text": "x", "labels": [], "assignee": "", "link": None}
        status, answer = self.post("/v1/plane/create", {"items": [made]})
        self.assertEqual((status, answer["results"][0]["result"], answer["results"][0]["ref"]), (200, "present", "ACME-41"))
        done = {"request_id": f"{1:032x}", "outcome": "filed", "rule": "tracker_items", "repo": "", "issue": 0, "ref": "ACME-41"}
        self.assertEqual(self.report([done])[0], 200)
        self.report([done])     # told again by the next tick
        self.assertEqual((len(self.fake.created), len(self.outcomes()["results"]), self.waiting()), (1, 1, []))

    def test_the_item_is_the_planners_own(self):
        asked = tick_side.ticket(business="example", title="Look into <b>zero</b> clicks", assignee="Louie R")
        planned = planner.build_plan(tick_side.cfg(), fx.FakeGitHub(), fx.NOW, 1, (),
                                     lead={"requests": [dict(asked, business="acme")], "policy": tick_side.POLICY, "autostart": True})
        [wanted] = [a["item"] for a in planned["actions"] if a["type"] == "file_tracker_item"]
        sent = []

        class Desk:
            sites = {"example": {}}

            def create(self, business, items, allowance):
                sent.extend(items)
                return [{"result": "created", "ref": "ticket 1"}]
        self.now_desk.desks["plane"] = Desk()
        self.tell(project="BROMI", people={"louie r": "Louie R"})
        self.send(asked)
        self.assertEqual(sent, broker.parse_create_request(json.dumps({"items": [wanted]}).encode()))

    def test_what_the_rule_does_not_let_through_waits_for_the_tick(self):
        for changes, rule, why in (({"source": {"provenance": "channel_proposal"}}, {}, "provenance"), ({"agreement": "split"}, {}, "readings_split"),
                                   ({}, {"review_by": "2027-01-14"}, "review_by_passed"), ({}, {"per_day": 0}, "per_day"),
                                   ({}, {"per_intake": 0}, "per_intake"), ({}, {"tracker": "linear"}, "no_tracker")):
            with self.subTest(why=why):
                self.use(broker.LeadQueue())
                self.broker.lead = self.port.queue = self.now_desk.queue
                self.tell(**rule)
                self.send(ticket(**changes))
                self.left_to_the_tick(why)

    def test_with_the_tick_stopped_or_the_rule_off_nothing_is_filed_at_once(self):
        self.now += ticketsnow.RULE_SECONDS + 1
        self.send(ticket())
        self.left_to_the_tick("no_rule")
        self.tell()
        self.assertEqual(self.post("/v1/lead/ticket-rule", {"schema": 1, "tracker": ""})[0], 200)
        self.send(ticket(2))
        self.assertEqual((self.said(), self.fake.created), ("no_rule", {}))

    def test_a_start_is_never_filed_here(self):
        self.send(lead_request())
        self.assertEqual((self.fake.created, [line for line in self.lines if line.get("event") == "ticket_now"]), ({}, []))

    def test_the_caps_count_the_ticks_tickets_too(self):
        self.tell(per_intake=3, per_day=2)
        self.send(ticket(1))
        self.now += 3601        # the rule is old: the tick files this one
        self.send(ticket(2))
        self.report([{"request_id": f"{2:032x}", "outcome": "filed", "rule": "tracker_items", "repo": "", "issue": 0, "ref": "ACME-50"}])
        self.tell(per_intake=3, per_day=2)
        self.send(ticket(3, source={"intake_id": "c" * 32}))
        self.assertEqual((self.said(), len(self.fake.created)), ("per_day", 1))
        self.now += 86401
        self.tell(per_intake=2, per_day=9)
        self.send(ticket(4))
        self.assertEqual(self.said(), "per_intake", "one message's, whatever day")

    def test_a_ticket_a_tick_may_be_filing_counts_as_filed(self):
        self.tell(per_intake=3, per_day=2)
        self.send(ticket(1, source={"provenance": "channel_proposal", "intake_id": "d" * 32}))    # the tick's own, waiting
        self.send(ticket(2))
        self.assertEqual(self.said(), "created")
        self.send(ticket(3, source={"intake_id": "c" * 32}))
        self.assertEqual((self.said(), len(self.fake.created)), ("per_day", 1))

    def test_on_their_own_threads_the_last_place_is_taken_once_and_the_lead_never_waits(self):
        self.tell(per_intake=9, per_day=1)
        del self.now_desk.take      # the real one
        create, gate, entered = self.broker.plane.create, threading.Event(), threading.Event()

        def held(*args):
            entered.set()
            self.assertTrue(gate.wait(10))
            return create(*args)
        self.broker.plane.create = held
        before = set(threading.enumerate())
        self.assertEqual(self.send(ticket(1)), (200, {"status": "queued"}), "answered with the tracker still held")
        self.assertTrue(entered.wait(10))
        self.assertEqual(self.send(ticket(2)), (200, {"status": "queued"}), "the queue is not locked meanwhile")
        gate.set()
        for thread in set(threading.enumerate()) - before:
            thread.join(10)
        self.assertEqual([i["external_id"] for i in self.fake.created.values()], [f"lead/{1:032x}"])
        self.assertEqual([r["request_id"] for r in self.outcomes()["results"]], [f"{1:032x}"])
        self.assertEqual(sorted(line["result"] for line in self.lines if line.get("event") == "ticket_now"), ["created", "per_day"])

    def test_a_tracker_that_changed_before_the_tick_makes_no_second_ticket(self):
        made = {"key": f"lead/{1:032x}", "project": "NEWER", "title": "t", "text": "x", "labels": [], "assignee": "", "link": None}
        create, during = self.broker.plane.create, []

        def slow(*args):      # the tick comes while this one's answer is on its way, and then the answer is lost
            self.broker.plane.create = create
            create(*args)
            during.append(self.post("/v1/plane/create", {"items": [made]})[1]["results"][0])
            return [{"result": "failed", "why": "timeout", "ref": None}]      # as the desk says it: it raises nothing
        self.broker.plane.create = slow
        self.send(ticket())
        self.assertEqual((self.said(), during[0]["result"], during[0]["ref"]), ("not_taken_timeout", "present", "ACME-41"))
        status, answer = self.post("/v1/plane/create", {"items": [made]})
        self.assertEqual((status, answer["results"][0]["result"], len(self.fake.created)), (200, "present", 1))
        self.assertEqual(self.outcomes()["results"], [], "the tick tells the lead, as before")
        self.assertEqual(self.broker.lead.ticket_where("example", f"lead/{1:032x}"), ("plane", "ACME", ""))

    def test_another_tracker_altogether_is_answered_from_what_was_filed(self):
        self.send(ticket())
        self.broker.linear = type("Linear", (), {"sites": {"example": {}}, "create": lambda *_a: self.fail("a second one")})()
        made = {"key": f"lead/{1:032x}", "project": "ENG", "title": "t", "text": "x", "labels": [], "assignee": "", "link": None}
        status, answer = self.post("/v1/linear/create", {"items": [made]})
        self.assertEqual((status, answer["results"][0]["result"], answer["results"][0]["ref"]), (200, "present", "ACME-41"))

    def test_another_tracker_and_a_lost_answer_ask_the_first_tracker_by_the_key(self):
        create = self.broker.plane.create

        def lost(*args):
            self.broker.plane.create = create
            create(*args)
            return [{"result": "failed", "why": "timeout", "ref": None}]
        self.broker.plane.create = lost
        self.send(ticket())
        self.broker.linear = type("Linear", (), {"sites": {"example": {}}, "create": lambda *_a: self.fail("a second one")})()
        made = {"key": f"lead/{1:032x}", "project": "ENG", "title": "t", "text": "x", "labels": [], "assignee": "", "link": None}
        [result] = self.post("/v1/linear/create", {"items": [made]})[1]["results"]
        self.assertEqual((result["result"], result["ref"], len(self.fake.created)), ("present", "ACME-41", 1))
        self.broker.plane.sites.clear()      # the lab no longer has that tracker
        [result] = self.post("/v1/linear/create", {"items": [made]})[1]["results"]
        self.assertEqual((result["result"], result["ref"], result["why"]), ("failed", None, "first_tracker_gone"))

    def test_the_same_id_asked_again_after_a_week_gets_its_answer(self):
        self.send(ticket(assignee="Somebody"))
        self.report([{"request_id": f"{1:032x}", "outcome": "filed", "rule": "tracker_items.no-owner", "repo": "", "issue": 0, "ref": "ACME-41"}])
        self.now += broker.LEAD_SEEN_SECONDS + 1
        self.assertEqual(self.send(ticket(assignee="Somebody")), (200, {"status": "queued"}))
        self.assertEqual((len(self.fake.created), [(r["ref"], r["rule"]) for r in self.outcomes()["results"]], self.waiting()),
                         (1, [("ACME-41", "tracker_items.no-owner")] * 2, []))

    def test_a_place_is_held_a_day_from_the_ticks_own_word(self):
        self.tell(per_intake=9, per_day=1)
        self.send(ticket())
        self.now += 1200
        self.report([{"request_id": f"{1:032x}", "outcome": "filed", "rule": "tracker_items", "repo": "", "issue": 0, "ref": "ACME-41"}])
        self.now += 86400 - 600
        self.tell(per_intake=9, per_day=1)
        self.send(ticket(2))
        self.assertEqual(self.said(), "per_day")

    def test_a_rule_that_changes_while_one_is_filed_is_the_next_ones(self):
        reserve, sent = self.broker.lead.reserve_ticket, []
        create = self.broker.plane.create

        def changing(*args):
            self.tell(project="OTHER", provenance=[])
            return reserve(*args)
        self.broker.lead.reserve_ticket = changing
        self.broker.plane.create = lambda business, items, allowance: sent.extend(items) or create(business, items, allowance)
        self.send(ticket())
        self.assertEqual([i["project"] for i in sent], ["ACME"])

    def test_a_tracker_that_does_not_take_it_leaves_it_to_the_tick(self):
        create = self.broker.plane.create
        self.tell(per_day=2)
        self.broker.plane.create = lambda *_a: [{"result": "refused", "why": "daily_cap", "ref": None}]
        self.send(ticket())
        self.left_to_the_tick("not_taken_daily_cap")
        self.assertIsNone(self.broker.lead.ticket_where("example", f"lead/{1:032x}"))
        self.broker.plane.create = create
        self.send(ticket(2))
        self.assertEqual(self.said(), "created")
        self.assertEqual(self.broker.creates.take("example", 5), 5)

    def test_a_project_that_is_not_there_never_binds_the_tick_to_it(self):
        self.tell(project="GONE")
        self.send(ticket())
        self.left_to_the_tick("not_taken_unknown_project")
        made = {"key": f"lead/{1:032x}", "project": "ACME", "title": "t", "text": "x", "labels": [], "assignee": "", "link": None}
        self.assertEqual(self.post("/v1/plane/create", {"items": [made]})[1]["results"][0]["result"], "created", "where business.yml says now")
        for why, kept in (("create_400", False), ("create_refused", True), ("create_502", True), ("unreachable", True), ("lookup_500", True)):
            with self.subTest(why=why):
                self.use(broker.LeadQueue())
                self.broker.lead = self.port.queue = self.now_desk.queue
                self.tell()
                self.broker.plane.create = lambda *_a, why=why: [{"result": "failed", "why": why, "ref": None}]
                self.send(ticket(2))
                self.assertEqual(self.broker.lead.ticket_where("example", f"lead/{2:032x}") is not None, kept)

    def test_a_tracker_away_before_anything_was_made_frees_the_place(self):
        def away(*_args):
            raise broker.PlaneError("get_projects")
        self.broker.plane._projects = away      # inside the real client's create
        self.send(ticket())
        self.left_to_the_tick("failed_get_projects")
        self.assertIsNone(self.broker.lead.ticket_where("example", f"lead/{1:032x}"))

    def test_the_tick_first_is_one_answer(self):
        create = self.broker.plane.create

        def slow(*args):
            made = create(*args)
            self.report([{"request_id": f"{1:032x}", "outcome": "filed", "rule": "tracker_items", "repo": "", "issue": 0, "ref": "ACME-41"}])
            return made
        self.broker.plane.create = slow
        self.send(ticket())
        self.assertEqual([r["ref"] for r in self.outcomes()["results"]], ["ACME-41"])

    def test_a_restart_and_a_day_without_a_tick_never_say_nothing_was_filed(self):
        self.send(ticket())
        kept = json.loads(json.dumps(self.broker.lead.snapshot(self.now)))
        fresh = broker.LeadQueue()
        self.assertEqual(fresh.restore(kept, self.now), 1)
        self.assertEqual(fresh.reserve_ticket("example", f"{1:032x}", RULE, self.now), "not_waiting", "known as filed")
        later = self.now + broker.LEAD_PENDING_SECONDS + 1
        self.assertEqual([r["outcome"] for r in json.loads(fresh.results("example", 0, later))["results"]], ["filed"])
        self.assertNotIn("expired", json.loads(fresh.pending("example", later)), "nor is it one of the shift doctor's unfiled tickets")
        # A snapshot from before this; and one taken while an item was being made.
        del kept["tickets"]
        self.assertEqual(broker.LeadQueue().restore(kept, self.now), 1)
        making = broker.LeadQueue()
        making.add("example", f"{2:032x}", json.dumps(ticket(2)), self.now)
        self.assertEqual(making.reserve_ticket("example", f"{2:032x}", RULE, self.now), "")
        again = broker.LeadQueue()
        again.restore(json.loads(json.dumps(making.snapshot(self.now))), self.now)
        self.assertEqual(again.ticket_where("example", f"lead/{2:032x}"), ("plane", "ACME", ""), "it may be there: the tick asks for it there")
        self.assertEqual(len(json.loads(again.pending("example", self.now))["requests"]), 1)

    def test_a_ticket_the_tick_filed_survives_a_restart_too(self):
        queue = broker.LeadQueue()
        queue.add("example", f"{1:032x}", json.dumps(ticket()), self.now)
        queue.record("example", [{"request_id": f"{1:032x}", "outcome": "filed", "rule": "tracker_items", "repo": "", "issue": 0, "ref": "ACME-9"}], self.now)
        kept = json.loads(json.dumps(queue.snapshot(self.now)))
        fresh = broker.LeadQueue()
        self.assertEqual(fresh.restore(kept, self.now), 0)
        self.assertEqual(fresh.snapshot(self.now)["tickets"], kept["tickets"])
        self.assertIsNone(fresh.ticket_where("example", f"lead/{1:032x}"), "the tick's own: its ledger line says where")

    def test_only_the_tick_leaves_a_rule_and_only_a_rule(self):
        body = json.dumps(RULE).encode()
        self.assertEqual(self.broker.handle("POST", "/v1/lead/ticket-rule", {"authorization": f"Bearer {test_broker.LEAD_TOKEN}"}, "192.0.2.11", body)[0], 403)
        self.assertEqual(self.lead("POST", "/v1/lead/ticket-rule", body)[0], 404, "not on the lead's own port")
        self.assertEqual(self.broker.handle("GET", "/v1/lead/ticket-rule", {}, "192.0.2.11")[0], 405)
        for bad in ({"tracker": "jira"}, {"project": "x y"}, {"per_day": True}, {"per_day": -1}, {"review_by": "soon"}, {"people": {"a": "b\nc"}},
                    {"people": []}, {"provenance": ["Owner"]}, {"extra": 1}, {"schema": 2}):
            self.assertEqual(self.post("/v1/lead/ticket-rule", {**RULE, **bad})[0], 400, bad)
        self.assertEqual(self.now_desk.rule("example", self.now)["project"], "ACME", "a bad one changes nothing")


if __name__ == "__main__":
    unittest.main()
