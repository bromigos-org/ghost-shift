"""Worked on -> fully done: the status feed's `flow` (each day's
tickets a ghost started and how many are fully done, the stuck middle by
step), each card's `flow_step` and its way into the session store's state,
and the shift doctor's report of it."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
import fake_tick
from agentlib import doctor, feed, refusedstarts, sessions
from agentlib.github import ACTIONS_BOT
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

    def test_a_change_at_the_merge_waits_since_the_approval_of_its_own_commit(self):
        def line(hour, sha="a" * 40, repo="app", mergeable=True):
            return mock.Mock(repo=repo, issue=0, sha=sha, mergeable=mergeable, at=datetime(2026, 11, 27, hour, tzinfo=timezone.utc))

        def since(*lines, sha="a" * 40):
            view = mock.Mock(reviews=list(lines), items={("app", 12): {"sha": sha} if sha else {}})
            return feed._Feed.approved_since(view, {"repo": "app", "issue": None, "pr": 12})
        self.assertEqual(since(line(1, "b" * 40), line(2, mergeable=False), line(3), line(5), line(1, repo="web")), {"since": "2026-11-27T03:00:00Z"},
                         "never an earlier pull request's approval, nor another repository's; the first of its own")
        self.assertEqual(since(line(1, "b" * 40)), {})
        self.assertEqual(since(line(1), sha=None), {}, "a plan that did not read the head")

    def test_the_feed_carries_the_head_the_plan_read(self):
        planner_heads = {(i["repo"], i["number"]): i.get("sha") for i in plan_of(fleet())["status"]["items"] if i.get("pull")}
        self.assertTrue(planner_heads.get(("app", 12)), planner_heads)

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

    def test_the_ticks_file_keeps_it(self):
        self.assertEqual(feed.fit_file(self.feed)["flow"]["seven_days"], {"worked_on": 3, "fully_done": 1})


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


    def test_a_merge_the_feed_no_longer_carries_still_gets_its_step(self):
        # 2026-12-10: the tick's file kept 20 of 381 recent cards; a merge
        # left them before its roll-out, and the store never heard it live.
        ctx = sessions.Context("acme", "acme", "control", "https://github.com", {"app": 11, "web": 12})
        card = {"repo": "app", "issue": 3, "pr": 20, "lane": "done", "phrase": "Merged", "plain": "Merged.", "outcome": "merged",
                "url": "https://github.com/acme/app/pull/20", "flow_step": "live"}
        listed = {"generated_at": "2026-11-27T20:00:00Z", "recent": [card]}
        shipping = [{"repo": "app", "issue": 3, "pr": 20, "step": "live"}, {"repo": "web", "issue": 5, "pr": 9, "step": "roll"},
                    {"repo": "web", "issue": 6, "pr": 10, "step": "shipped"}, {"repo": "../x", "issue": 7, "pr": 11, "step": "live"}]
        self.assertEqual([e["payload"]["issue"] for e in sessions.shipping_events(ctx, shipping, listed)], [5], "a card the feed carries says it itself")
        from_feed = [e for e in sessions.feed_events(ctx, listed) if e["type"] == "state.changed"]
        cut = {"generated_at": "2026-11-27T20:10:00Z", "recent": []}
        events = sessions.shipping_events(ctx, shipping, cut)
        self.assertEqual([(e["type"], e["payload"]["issue"], e["payload"]["flow_step"], e["payload"]["lane"], e["payload"]["phrase"]) for e in events],
                         [("state.changed", 3, "live", "done", "Merged"), ("state.changed", 5, "roll", "done", "Merged")])
        self.assertEqual(events[0]["source"]["key"], from_feed[0]["source"]["key"], "the same card and step: the same state, not written twice")
        self.assertEqual(sessions.shipping_events(ctx, shipping, None), [])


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

    def test_the_starts_act_refused_are_counted_by_day_and_reason(self):
        """2026-12-23: Act refused 21 of the 22 starts of a round, and no report said so."""
        def round_of(run, hours_ago, author=ACTIONS_BOT, **causes):
            at = TAKEN - timedelta(hours=hours_ago)
            return fx.comment(refusedstarts.line(run, at, causes, at + timedelta(minutes=16)), user=author)
        lines = [round_of(1, 0.4, allowance=21), round_of(2, 1, allowance=2, forge=3), round_of(3, 25, limit=1), round_of(4, 60, allowance=9), round_of(5, 1, "someone", allowance=99)]
        collector = doctor_steps.Collector(mock.Mock(), "acme", [], TAKEN, control_repo="agents")
        # The company's own days: 04:00Z is still the day before eight hours west, whatever zone this business's file names.
        here = mock.Mock(tz=timezone(timedelta(hours=-8)))
        with mock.patch.object(collector, "ledger", return_value=lines), mock.patch.object(collector, "_configuration", return_value=here):
            found = collector.starts_refused()
        self.assertEqual(found, [{"day": "2026-12-01", "causes": {"limit": 1}}, {"day": "2026-12-02", "causes": {"allowance": 23, "forge": 3}}])
        flow = dict(FLOW, starts_refused=found)
        self.assertTrue(doctor.flow_summary(flow).startswith("Planned today but refused at the last step: 26 starts (GitHub's allowance 23, no answer from the lab's forge 3). Today 3 worked on"))
        self.assertIn("- 2026-12-01: planned but refused at the last step: 1 start (the tick itself out of GitHub's allowance 1)", doctor.flow_lines(flow))
        self.assertEqual(doctor.flow_summary(dict(FLOW, starts_refused=[])), doctor.flow_summary(FLOW))

    def test_the_collector_reads_it_from_the_ticks_feed(self):
        status = {"schema": 1, "generated_at": "2026-12-03T03:50:00Z", "flow": FLOW, "waiting": [], "needs_person": []}
        gh = fake_tick.keeps(mock.Mock(), status)
        collector = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="agents")
        found = collector.flow()
        self.assertEqual((found["seven_days"], found["generated_at"]), (FLOW["seven_days"], "2026-12-03T03:50:00Z"))
        collector.cards_unowned()
        self.assertEqual(gh.artifact_zip.call_count, 1, "the feed is read once a run")
        self.assertIsNone(doctor_steps.Collector(mock.Mock(), "acme", [], TAKEN).flow(), "no control repository")
        fake_tick.keeps(gh, {"schema": 1, "generated_at": "x"})
        self.assertIsNone(doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="agents").flow(), "a feed from before it")


if __name__ == "__main__":
    unittest.main()
