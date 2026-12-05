"""Worked on -> fully done (EXAMPLE-1235): the status feed's `flow` (each day's
tickets a ghost started and how many are fully done, the stuck middle by
step), each card's `flow_step` and its way into the session store's state,
and the shift doctor's report of it."""

import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
from agentlib import doctor, feed, sessions
from test_status import built, fleet, one, plan_of

SHIPPING = [
    {"repo": "app", "issue": 3, "pr": 20, "step": "publish", "why": "waits for a published app release that carries it", "check": None},
    {"repo": "app", "issue": 2, "pr": 18, "step": "live", "why": "runs from its default branch since the merge", "check": "not_checkable"},
]


def with_shipping(gh, shipping=SHIPPING):
    plan = plan_of(gh)
    plan["status"]["shipping"] = [dict(e) for e in shipping]
    return built(gh, plan)


class Feed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gh = fleet()
        cls.feed = with_shipping(cls.gh)
        cls.flow = cls.feed["flow"]

    def test_each_day_worked_on_and_fully_done(self):
        days = {d["day"]: d for d in self.flow["days"]}
        self.assertEqual(len(self.flow["days"]), feed.FLOW_DAYS)
        self.assertEqual(self.flow["days"][-1]["day"], "2026-11-27")
        self.assertTrue(self.flow["days"][-1]["partial"])
        # Today (America/Los_Angeles): app#7 twice and web#3; web#99's start was taken back.
        today = days["2026-11-27"]
        self.assertEqual((today["worked_on"], today["fully_done"]), (2, 0))
        self.assertEqual([(t["repo"], t["issue"], t["done"]) for t in today["tickets"]], [("app", 7, False), ("web", 3, False)])
        # app#2, started three days ago, is live now: fully done.
        self.assertEqual((days["2026-11-24"]["worked_on"], days["2026-11-24"]["fully_done"]), (1, 1))
        self.assertEqual(self.flow["seven_days"], {"worked_on": 3, "fully_done": 1})
        self.assertTrue(self.flow["shipping_known"])

    def test_the_middle_by_step(self):
        middle, counts = self.flow["middle"], self.flow["middle_counts"]
        self.assertEqual(list(middle), list(feed.FLOW_MIDDLE))
        self.assertEqual(sorted((e["repo"], e["pr"]) for e in middle["review"]), [("app", 12), ("app", 14)])
        self.assertEqual([(e["repo"], e["issue"], e["pr"]) for e in middle["publish"]], [("app", 3, 20)])
        self.assertEqual(middle["publish"][0]["why"], "waits for a published app release that carries it")
        self.assertEqual((counts["review"], counts["publish"], counts["merge"], counts["pin"]), (2, 1, 0, 0))

    def test_each_card_says_its_step(self):
        self.assertEqual(one(self.feed["working"], "app", 12)["flow_step"], "review")
        self.assertEqual(one(self.feed["working"], "app", 14)["flow_step"], "review")
        self.assertIsNone(one(self.feed["working"], "web", 3)["flow_step"], "being written: before the middle")
        merged = {e["pr"]: e for e in self.feed["recent"] if e.get("outcome") == "merged"}
        self.assertEqual((merged[20]["flow_step"], merged[18]["flow_step"]), ("publish", "live"))

    def test_without_shipping_nothing_is_called_done(self):
        # A plan from before the planner wrote `shipping` (#1198): the feed calls nothing done.
        gh = fleet()
        plan = plan_of(gh)
        plan["status"].pop("shipping", None)
        flow = built(gh, plan)["flow"]
        self.assertFalse(flow["shipping_known"])
        self.assertIsNone(flow["seven_days"]["fully_done"])
        self.assertEqual(flow["seven_days"]["worked_on"], 3)
        self.assertTrue(all(t["done"] is None for d in flow["days"] for t in d["tickets"]))
        self.assertEqual(flow["middle_counts"]["publish"], 0)
        self.assertEqual(flow["middle_counts"]["review"], 2, "review and merge come from the feed itself")

    def test_the_steps_of_a_card(self):
        self.assertEqual(feed.flow_step("working", {"stage": "merging"}), "merge")
        self.assertEqual(feed.flow_step("working", {"stage": "fixing", "pr": 4}), "review")
        self.assertIsNone(feed.flow_step("working", {"stage": "fixing", "pr": None}))
        self.assertIsNone(feed.flow_step("working", {"stage": "agent"}))
        self.assertEqual(feed.flow_step("waiting", {"kind": "merge"}), "merge")
        self.assertEqual(feed.flow_step("waiting", {"kind": "review"}), "review")
        self.assertIsNone(feed.flow_step("waiting", {"kind": "queued"}))
        self.assertEqual(feed.flow_step("recent", {"outcome": "merged", "repo": "a", "pr": 1}, {("a", 1): "pin"}), "pin")
        self.assertIsNone(feed.flow_step("recent", {"outcome": "merged", "repo": "a", "pr": 1}, None), "no Shipping: unknown")

    def test_the_status_issue_keeps_it(self):
        _cut, body = feed.fit(self.feed)
        from agentlib import feedtext
        self.assertEqual(feedtext.parse_body(body)["flow"]["seven_days"], {"worked_on": 3, "fully_done": 1})


class Store(unittest.TestCase):
    def test_the_state_carries_the_step_and_a_new_step_is_a_new_state(self):
        ctx = sessions.Context("acme", "acme", "control", "https://github.com", {"app": 11, "web": 12})
        document = {"generated_at": "2026-11-27T20:00:00Z", "recent": [], "working": [
            {"repo": "app", "issue": 3, "pr": 20, "lane": "working", "phrase": "Reviewing", "flow_step": "review"},
            {"repo": "app", "issue": 4, "pr": None, "lane": "working", "phrase": "Writing", "flow_step": None}]}
        first = [e for e in sessions.feed_events(ctx, document) if e["type"] == "state.changed"]
        self.assertEqual([e["payload"].get("flow_step") for e in first], ["review", None])
        self.assertNotIn("flow_step", first[1]["payload"], "left out when the feed says none")
        document["working"][0]["flow_step"] = "merge"
        again = [e for e in sessions.feed_events(ctx, document) if e["type"] == "state.changed"]
        self.assertNotEqual(first[0]["source"]["key"], again[0]["source"]["key"])
        self.assertEqual(first[1]["source"]["key"], again[1]["source"]["key"], "a card without a step keeps its key")


TAKEN = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)
FLOW = {
    "days": [{"day": "2026-12-01", "partial": False, "worked_on": 4, "fully_done": 1, "tickets": []},
             {"day": "2026-12-02", "partial": True, "worked_on": 3, "fully_done": 0, "tickets": []}],
    "seven_days": {"worked_on": 6, "fully_done": 1},
    "middle": {"review": [{"repo": "app", "issue": 7, "pr": 12, "url": "https://github.com/acme/app/pull/12"}], "merge": [], "pin": [],
               "roll": [], "publish": [{"repo": "brodec", "issue": 9, "pr": 30, "url": "https://github.com/acme/brodec/pull/30"}], "check": []},
    "middle_counts": {"review": 1, "merge": 0, "pin": 0, "roll": 0, "publish": 3, "check": 0},
    "shipping_known": True,
}


class Doctor(unittest.TestCase):
    def test_the_receipt_lists_each_day_and_the_middle_by_step(self):
        text = doctor.render_receipt([], "observe", {}, [], None, FLOW)
        self.assertIn("### Worked on → fully done", text)
        self.assertIn("- 2026-12-01: 4 worked on, 1 fully done", text)
        self.assertIn("- 2026-12-02 (so far): 3 worked on, 0 fully done", text)
        self.assertIn("- 7 days: 6 worked on, 1 fully done", text)
        self.assertIn("- review: 1: [app#7](https://github.com/acme/app/pull/12)", text)
        self.assertIn("- publish: 3: [brodec#9](https://github.com/acme/brodec/pull/30) (and more)", text)
        self.assertNotIn("- lab pin", text)
        self.assertEqual(doctor.render_receipt([], "observe", {}, []), doctor.render_receipt([], "observe", {}, [], None, None), "no flow: as before")

    def test_the_issue_and_the_session_report_say_it_in_a_line(self):
        line = "Today 3 worked on, 0 fully done; waiting in the middle: review 1, publish 3."
        self.assertEqual(doctor.flow_summary(FLOW), line)
        self.assertIn(f"Worked on → fully done: {line}", doctor.render_issue({}, [], "observe", "", [], FLOW))
        text, _refs = doctor.render_report({"new": [], "changed": [], "cleared": []}, [], "observe", FLOW)
        self.assertTrue(text.startswith(line))
        unknown = dict(FLOW, shipping_known=False, days=[dict(FLOW["days"][1], fully_done=None)])
        self.assertIn("unknown how many fully done", doctor.flow_summary(unknown))
        self.assertIn("nothing is called fully done", "\n".join(doctor.flow_lines(unknown)))
        self.assertEqual(doctor.flow_lines(None), [])
        self.assertEqual(doctor.flow_summary({}), "")

    def test_the_collector_reads_it_from_the_status_issue(self):
        status = {"schema": 1, "generated_at": "2026-12-03T03:50:00Z", "flow": FLOW, "waiting": [], "needs_person": []}
        issue = {"number": 5, "title": "Status", "user": {"login": "github-actions[bot]"}, "body": "Status\n\n```json\n" + json.dumps(status) + "\n```\n"}
        gh = mock.Mock()
        gh.paginate.return_value = [issue]
        collector = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="agents")
        found = collector.flow()
        self.assertEqual((found["seven_days"], found["generated_at"]), (FLOW["seven_days"], "2026-12-03T03:50:00Z"))
        collector.cards_unowned()
        self.assertEqual(gh.paginate.call_count, 1, "the Status issue is read once a run")
        self.assertIsNone(doctor_steps.Collector(mock.Mock(), "acme", [], TAKEN).flow(), "no control repository")
        old = dict(issue, body="Status\n\n```json\n" + json.dumps({"schema": 1, "generated_at": "x"}) + "\n```\n")
        gh.paginate.return_value = [old]
        self.assertIsNone(doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="agents").flow(), "a feed from before it")


if __name__ == "__main__":
    unittest.main()
