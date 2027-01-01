"""Every closing a doctor orders is carried out, or it orders it again and says so (agentlib/closings.py; docs/shift-doctor.md,
"An order is not a closed ticket"). 2026-12-24: 53 of 499 orders had been cut out of the records and counted as told."""

import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import fake_github as fx
import fake_tick
from fake_github import ACTIONS_BOT, NOW

import doctor as doctor_steps
import schedule
import session_tick
from agentlib import closings, doctor, planner, schedroute, schedules
from agentlib.markers import iso
from test_copilot_notice_planner import CopilotNoticePlanner

JOB = "shift-doctor"


def key(name, day="20261119"):
    return f"finding/{schedroute.finding_fp(JOB, name)}/{day}"


def order(name):
    return {"key": key(name), "finding": name, "title": f"{name} is down", "text": "Closing.", "close": True}


def row(name, **more):
    return {"ref": f"OPS-{len(name)}", "job": JOB, "title": f"{name} is down", **more}


def at(hours):
    return NOW - timedelta(hours=hours)


class Memory(unittest.TestCase):
    def test_an_order_not_carried_out_is_written_again_then_a_day_later(self):
        kept = closings.told({}, [order("a"), order("bb")], at(30))
        listed = {key("a"): row("a")}
        after, again, still = closings.follow(kept, listed, set(), at(29))
        self.assertEqual((again, still), ([], []), "the tick has not had its time")
        after, again, still = closings.follow(after, listed, set(), at(27))
        self.assertEqual([o["key"] for o in again], [key("a")])
        self.assertEqual(after["runs"], {iso(at(30)): [2, 1]}, "two written, one carried out")
        after = closings.told(after, again, at(27))
        self.assertEqual(after["orders"][key("a")]["times"], 2)
        for hours, orders in ((26, 0), (20, 0), (2, 1)):
            _after, again, still = closings.follow(after, listed, set(), at(hours))
            self.assertEqual((len(again), len(still)), (orders, 1 if hours < 26 else 0), hours)
        done, again, still = closings.follow(after, {}, set(), at(20))
        self.assertEqual((done["orders"], again, still), ({}, [], []))
        self.assertEqual(done["runs"], {iso(at(30)): [2, 1], iso(at(27)): [1, 1]}, "the first order was never carried out, the second was")
        self.assertEqual(closings.counts(done["runs"]), [(iso(at(30)), 2, 1)])

    def test_the_words_differ_each_time_since_the_broker_writes_the_same_only_once(self):
        first = {"at": iso(at(30)), "times": 1}
        self.assertNotEqual(closings.again_text(first, "Shift doctor", "2026-11-20 10:00"), closings.again_text({**first, "at": iso(at(3))}, "Shift doctor", "2026-11-21 10:00"))

    def test_one_a_person_opened_again_is_never_ordered_again(self):
        kept, _again, _still = closings.follow(closings.told({}, [order("a")], at(30)), {}, set(), at(29))
        self.assertEqual(closings.follow(kept, {key("a"): row("a")}, set(), NOW)[1], [])

    def test_whose_tickets_are_left_alone(self):
        kept = closings.told({}, [order(name) for name in ("a", "bb", "ccc", "dddd")], at(5))
        listed = {key("a"): row("a", kept="a person has it"), key("bb"): row("bb", busy="a ghost works on app#7"), key("ccc"): row("ccc"), key("dddd"): row("dddd")}
        held = closings.held({"findings": {"ccc": {}}, "clearing": {}}, JOB)
        after, again, still = closings.follow(kept, listed, held, NOW)
        self.assertEqual([o["finding"] for o in again], ["dddd"])
        self.assertEqual(sorted(after["orders"]), sorted([key("bb"), key("dddd")]), "a person's, and one found again, are orders no more")
        self.assertEqual(after["runs"], {iso(at(5)): [2, 0]})
        self.assertEqual([o["finding"] for o in closings.follow(after, {key("bb"): row("bb")}, set(), NOW)[1]], ["bb"], "once the ghost is done")

    def test_no_feed_and_no_memory_conclude_nothing(self):
        kept = closings.told({}, [order("a")], at(5))
        self.assertEqual(closings.follow(kept, None, set(), NOW), (kept, [], []))
        self.assertEqual(closings.follow(None, {key("a"): row("a")}, set(), NOW), (None, [], []))
        self.assertEqual(closings.follow({"orders": {"x": 1, key("a"): {"at": "soon"}}, "runs": {"y": [1]}}, {}, set(), NOW)[0], {"orders": {}, "runs": {}})

    def test_a_state_from_before_it_reads_its_own_records_the_cut_orders_too(self):
        names = [f"n{n}" for n in range(28)]
        cut = "\n".join(["Its tickets in the tracker, told by the system's next tick:"] + [f"- {key(n)}: done, its check passes again" for n in names]
                        + [f"- {key('facts')}: new facts", schedroute.update_block(JOB, 5, [order(n) for n in names[:20]])])
        records = [{"created_at": iso(at(40)), "body": cut}, {"created_at": iso(at(9)), "body": cut.replace(f"schedule={JOB}", "schedule=media-doctor")}]
        before = closings.from_records(records, JOB)
        self.assertEqual(before, {key(n): iso(at(40)) for n in names})
        listed = {key(n): row(n) for n in names[20:]}
        after, again, still = closings.follow(None, listed, set(), NOW, before)
        self.assertEqual({o["key"] for o in again}, set(listed))
        self.assertEqual(after["runs"], {iso(at(40)): [28, 20]})


class AnotherDay(unittest.TestCase):
    """2026-12-24: ticket 5026 stood under its first day's key; the order named the third day's, and nothing closed it."""

    def test_an_order_names_the_ticket_that_is_open(self):
        listed = {key("a", "20261117"): row("a"), key("a", "20261118"): row("a"), key("b", "20261117"): row("b")}
        keys = lambda *orders, rows=listed: [o["key"] for o in closings.at_home(list(orders), rows)]  # noqa: E731
        self.assertEqual(keys(order("a")), [key("a", "20261118")], "the newest that is open")
        self.assertEqual(keys(order("a"), rows={**listed, key("a"): row("a")}), [key("a")], "its own, when it has one")
        self.assertEqual(keys(order("c")), [key("c")], "another finding's ticket is never taken for it")
        self.assertEqual(keys(order("a"), rows=None), [key("a")], "no list: nothing is concluded")
        self.assertEqual(keys(order("b"), {**order("b"), "key": key("b", "20261117")}), [key("b", "20261117")], "one ticket is closed once")
        self.assertEqual(len(keys({**order("a"), "close": False}, order("a"))), 2, "its new facts are still said")

    def test_an_order_kept_under_a_day_without_a_ticket_is_not_carried_out(self):
        memory = closings.told({"orders": {}, "runs": {}}, [order("a")], at(3))
        kept, again, still = closings.follow(memory, {key("a", "20261117"): row("a")}, set(), NOW)
        self.assertEqual(([o["key"] for o in again], [o["key"] for o in still]), ([key("a", "20261117")],) * 2)
        self.assertEqual((list(kept["orders"]), kept["runs"]), ([key("a", "20261117")], {iso(at(3)): [1, 0]}))
        self.assertEqual(closings.follow(kept, {}, set(), NOW)[0], {"orders": {}, "runs": {iso(at(3)): [1, 1]}}, "closed now: carried out")
        found = closings.follow(memory, {key("a", "20261117"): row("a")}, {schedroute.fp_of(key("a"))}, NOW)
        self.assertEqual((found[0]["orders"], found[1]), ({}, []), "found again: nothing closes it")


class TheCheck(unittest.TestCase):
    def said(self, memory, listed, **more):
        return doctor.check_orders_unheard({"taken_at": iso(NOW), "doctor_job": JOB, "control_repo": "agents", "closings": memory,
                                            "schedule_filing": {"open_findings": listed}, **more})

    def test_it_says_when_the_numbers_differ_and_files_a_ticket_when_the_second_order_was_lost_too(self):
        once = closings.told({}, [order("a"), order("bb")], at(5))
        (found,) = self.said(once, {key("a"): row("a")})
        self.assertEqual((found.action, found.severity), ("none", "info"))
        self.assertIn("ordered 2 closed, 1 were", "\n".join(found.evidence))
        twice = closings.told(once, [order("a")], at(3))
        (found,) = self.said(twice, {key("a"): row("a")})
        self.assertEqual((found.action, found.severity, found.repo), ("ticket", "block", "agents"))
        self.assertIn("OPS-1", found.ticket_body)
        self.assertEqual(self.said(twice, {}), [])
        self.assertEqual(self.said(twice, None), [], "the feed was not read")
        self.assertEqual(self.said(twice, {key("a"): row("a", busy="a ghost works on app#7")}), [])
        self.assertEqual(self.said(twice, {key("a"): {**row("a"), "job": "media-doctor"}}), [], "another doctor's")

    def test_it_is_registered(self):
        self.assertIn(("orders_unheard", doctor.check_orders_unheard), doctor.CHECKS)
        self.assertIn("orders_unheard", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("orders_unheard", schedules.DOCTOR_CHECKS)

    def test_the_open_tickets_are_kept_beside_the_feed_not_in_it(self):
        """The feed had 7,500 of its 1,000,000 bytes left on 2026-12-24, and the list is about 22,500."""
        self.assertIn("open_findings", session_tick.PLAN_KEYS)
        gh = fake_tick.keeps(mock.Mock(), {"schema": 1, "ended_findings": {}})
        listed = {key("a"): row("a")}
        for plan, wanted in (({"open_findings": listed}, listed), ({}, None), ({"open_findings": "x"}, None)):
            kept = fake_tick.zipped({"schema": 1, "run_id": 700, "by": "heartbeat", "plan": plan, "feed": {"schema": 1, "ended_findings": {}}})
            gh.artifact_zip.side_effect = lambda *_a: kept
            reads = doctor_steps.Collector(gh, "acme", [], NOW, control_repo="agents")
            with mock.patch.object(schedroute, "tracker", lambda _cfg: ("plane", "x")), mock.patch("agentlib.config.load"), \
                    mock.patch.object(reads, "searched", lambda *_a: {"items": []}):
                got = reads.schedule_filing()
            self.assertEqual((got["open_findings"], got["ended_findings"]), (wanted, {}))

    def test_the_records_are_read_once(self):
        record = {"created_at": iso(at(40)), "user": {"login": ACTIONS_BOT}, "body": f"- {key('a')}: done, its check passes again\n{schedroute.update_block(JOB, 5, [])}"}
        reads = doctor_steps.Collector.__new__(doctor_steps.Collector)
        reads.now, reads.org, reads.control_repo, reads.job, reads.closings_seen, reads.problems = NOW, "acme", "agents", JOB, None, []
        reads.engine = SimpleNamespace(issues=lambda *_a, **_k: [record, {**record, "user": {"login": "mallory"}, "created_at": iso(NOW)}])
        self.assertEqual(reads.closings_before({}), {key("a"): iso(at(40))})
        self.assertIsNone(reads.closings_before(None), "no list to hold them to yet")
        reads.engine = SimpleNamespace(issues=mock.Mock(side_effect=OSError("no answer")))
        self.assertIsNone(reads.closings_before({}), "the next run asks again")
        reads.closings_seen = {"orders": {}, "runs": {}}
        self.assertIsNone(reads.closings_before({}))
        self.assertEqual(reads.engine.issues.call_count, 1)


class OpenFound(unittest.TestCase):
    ITEM = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"

    def said(self, labels=(), assignees=(), group="backlog", listed="backlog", issue=None, copies=(("app", 7),), working=False, pull=False, whole=True, source=f"schedule:{JOB}"):
        p = planner._Planner.__new__(planner._Planner)
        p.now, p.cfg, p.gh, p.unlisted, p.review_lines = NOW, fx.cfg(), SimpleNamespace(), set(), []
        p.schedule_list = [SimpleNamespace(id=JOB, kind="doctor", name="Shift doctor")]
        item = {"id": self.ITEM, "sequence_id": 12, "labels": list(labels), "assignees": list(assignees), "state": {"group": group}}
        project = {"identifier": "OPS", "backlog": [], "by_bot": [], "items": [], "unlisted": [], "listed_cut": not whole}
        if listed:
            project[listed] = [item]
        p.docs = {"plane": {"projects": [project]}}
        p.finding_refs = {key("a"): {"kind": "plane", "item": self.ITEM, "ref": "OPS-12", "at": at(90), "run": 1}}
        p.tracker_lines = [{"key": key("a"), "kind": "plane", "source": source, "run": 1, "at": at(90), "item": {"key": key("a"), "title": "a is down", "text": "It is down."}}]
        p.lead_line_ok = lambda _line: True
        p.ticket_lines = {"plane": [{"item": self.ITEM, "repo": repo, "issue": number} for repo, number in copies]}
        p.open_issues = {"app": {7: fx.issue(7, title="a is down (OPS-12)", labels=issue, user=p.cfg.bot_login)}} if issue is not None else {}
        p.active_work, p.plane_pulls, p.stuck_pulls = {("app", 7)} if working else set(), {("app", 7): {}} if pull else {}, {}
        found = p.open_found()
        return found if found is None else {k: v for k, v in (found.get(key("a")) or {"gone": True}).items() if k in ("gone", "kept", "busy")}

    def test_what_the_doctor_is_told_of_its_open_tickets(self):
        for case, said in (({}, {}), ({"listed": ""}, {"gone": True}), ({"group": "completed"}, {"gone": True}), ({"whole": False}, None),
                           ({"source": "schedule:ci-digest"}, {"gone": True}),
                           ({"labels": ["needs-owner"]}, {"kept": "the owner's list"}),
                           ({"assignees": [{"id": "x", "bot": False}]}, {"kept": "a person has it"}), ({"assignees": [{"id": "x", "bot": True}]}, {}),
                           ({"issue": ["agent-stuck"]}, {}), ({"issue": ["agent-blocked"], "group": "started", "listed": "items"}, {}),
                           ({"issue": ["agent-ready"], "working": True}, {"busy": "a ghost works on app#7"}),
                           ({"issue": ["agent-stuck"], "pull": True}, {"busy": "app#7 has an open pull request"}),
                           ({"listed": "unlisted"}, {"busy": "the tracker lists it without its labels"})):
            with self.subTest(case=case):
                self.assertEqual(self.said(**case), said)

    def test_a_ticket_the_owner_asked_for_is_kept(self):
        with mock.patch.object(planner._Planner, "origin_asked", return_value=True):
            self.assertIn("kept", self.said(issue=["agent-stuck"]))


class ThePlan(CopilotNoticePlanner):
    def run_of(self, date, listed, state=None, due=(), before=None):
        real = schedule.doctor_inputs

        def inputs(path):
            github, saved = real(path)
            return {**github, "checks": ["orders_unheard"], "doctor_job": JOB, "schedule_filing": {"open_findings": listed}, "closings_before": before}, saved
        clearing = {name: {"ticket": f"tracker:{key(name)}", "title": f"{name} is down", "check": "outage", "passes": 2, "gone_at": "2026-12-20T09:00:00Z",
                           "passed_at": "2026-12-20T11:00:00Z"} for name in due}
        with mock.patch.object(schedule, "doctor_inputs", inputs):
            return self.plan("bromigos", "agents", date, None, state={"schema": 1, "findings": {}, "clearing": clearing, **(state or {})})

    def test_the_doctor_orders_again_what_was_lost_and_remembers_what_it_wrote(self):
        names = [f"n{n}" for n in range(45)]
        first = self.run_of("2026-12-20", {}, {"closings": {"orders": {}, "runs": {}}}, due=names)
        self.assertEqual(len([u for u in first["tracker_updates"] if u["close"]]), 45)
        self.assertEqual(first["state"]["closings"]["runs"], {"2026-12-20T12:00:00Z": [45, 0]})
        lost = names[20:]
        second = self.run_of("2026-12-21", {key(n): row(n) for n in lost}, {"closings": first["state"]["closings"]})
        self.assertEqual({u["key"] for u in second["tracker_updates"]}, {key(n) for n in lost})
        self.assertEqual(second["state"]["closings"]["runs"], {"2026-12-20T12:00:00Z": [45, 20], "2026-12-21T12:00:00Z": [25, 0]})
        self.assertIn("orders to close a fixed ticket were not carried out", str(second["findings"]))
        third = self.run_of("2026-12-22", {}, {"closings": second["state"]["closings"]})
        self.assertEqual((third["tracker_updates"], third["state"]["closings"]["orders"]), ([], {}))

    def test_it_closes_the_ticket_of_the_findings_first_day(self):
        first = key("a", "20261117")
        plan = self.run_of("2026-12-21", {first: row("a")}, {"closings": {"orders": {}, "runs": {}}}, due=["a"])
        self.assertEqual([(u["key"], u["close"]) for u in plan["tracker_updates"]], [(first, True)])
        self.assertEqual(list(plan["state"]["closings"]["orders"]), [first])

    def test_a_state_from_before_it_starts_with_the_records(self):
        plan = self.run_of("2026-12-21", {key("a"): row("a")}, before={key("a"): "2026-12-19T09:00:00Z", key("b"): "2026-12-19T09:00:00Z"})
        self.assertEqual([u["key"] for u in plan["tracker_updates"]], [key("a")])
        self.assertNotIn("closings", self.run_of("2026-12-21", {key("a"): row("a")})["state"], "the records were not read: asked again")


for _name in [n for n in dir(CopilotNoticePlanner) if n.startswith("test_")]:
    setattr(ThePlan, _name, None)
del CopilotNoticePlanner


if __name__ == "__main__":
    unittest.main()
