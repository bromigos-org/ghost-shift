"""The shift doctor's `held_too_long` and `work_flowing` checks (the audit of
2026-12-09; agentlib/statetable.py): a ticket held in one state past that
state's timeout, and the numbers that say whether work flows."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from fake_github import NOW  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
import fake_tick
from agentlib import doctor, schedules, statetable

TAKEN = datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc)


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def card(issue, cls, hours, repo="app"):
    return {"repo": repo, "issue": issue, "title": f"Card {issue}", "url": f"https://github.com/acme/{repo}/issues/{issue}", "class": cls,
            "since": iso(TAKEN - timedelta(hours=hours))}


def held(items, unread=""):
    return doctor.check_held_too_long({"taken_at": iso(TAKEN), "control_repo": "agents", "held_cards": {"items": items, "unread": unread}})


class HeldTooLong(unittest.TestCase):
    def test_only_the_cards_past_their_states_timeout(self):
        parked = statetable.TICKET["parked"].hours
        (finding,) = held([card(1, "parked", parked + 5), card(2, "parked", parked - 1), card(3, "stuck", 30), card(4, "working", 1)])
        self.assertEqual((finding.key, finding.check, finding.action, finding.repo, finding.lane), ("held_too_long", "held_too_long", "ticket", "agents", "coordinator"))
        self.assertEqual(finding.facts, {"cards": ["app#1", "app#3"]})
        self.assertTrue(finding.summary.startswith("2 tickets sat in one state past its timeout: app#1, app#3"), "the oldest first")
        line = next(l for l in finding.evidence[1:] if "app#1" in l)
        self.assertIn("`parked`", line)
        self.assertIn("owner system", line)
        self.assertIn(statetable.ON_TIMEOUT["vector"], line)
        # Why each waits: the tick's kept plan (scripts/cycle_plan.py).
        self.assertIn("artifact `cycle-plan`", finding.evidence[-1])
        self.assertIn("artifact `cycle-plan`", finding.ticket_body)
        (pointed,) = doctor.check_held_too_long({"taken_at": iso(TAKEN), "org": "acme", "control_repo": "agents",
                                                 "held_cards": {"items": [card(1, "parked", parked + 5)]}})
        self.assertIn("(https://github.com/acme/agents/actions/workflows/tick.yml)", pointed.evidence[-1])

    def test_a_class_of_no_row_is_held_to_the_catch_all(self):
        (finding,) = held([card(7, "something-new", statetable.TICKET["other"].hours + 1)])
        self.assertEqual(finding.facts, {"cards": ["app#7"]})

    def test_nothing_overdue_says_nothing(self):
        self.assertEqual(held([card(1, "parked", 1)]), [])
        self.assertEqual(held([]), [])
        self.assertEqual(doctor.check_held_too_long({"taken_at": iso(TAKEN)}), [])

    def test_an_unread_feed_is_said(self):
        (finding,) = held([], unread="the Status issue could not be read")
        self.assertEqual((finding.key, finding.severity, finding.action), ("held_too_long:unread", "info", "none"))


def feed(**over):
    base = {"schema": 1, "generated_at": iso(TAKEN),
            "counts": {"today": {"started": 0}, "seven_days": {"started": 764, "rejected": 449}},
            "merge_counts": {"seven_days": {"ghost_merged": 38}},
            "ready_held": {"ready": 19, "started": 0, "held": {"stuck": 6, "parked": 5}},
            "proposed": [{}] * 30, "omitted": {"proposed": 250}, "needs_person": [{}] * 4, "waiting": [{}] * 4, "working": [],
            "flow": {"seven_days": {"worked_on": 178, "fully_done": 0}, "middle_counts": {"review": 0, "pin": 2}}}
    base.update(over)
    return base


def flowing(numbers):
    return doctor.check_work_flowing({"taken_at": iso(TAKEN), "control_repo": "agents", "work_flow": numbers})


class WorkFlowing(unittest.TestCase):
    def test_the_numbers(self):
        numbers = doctor.work_flowing(feed())
        self.assertEqual((numbers["started_per_hour"], numbers["merged_per_day"], numbers["starts_per_merge"]), (4.55, 5.43, 20.1))
        self.assertEqual(numbers["backlog"]["proposed"], 280, "the listed ones and the ones the feed left out")
        self.assertEqual(numbers["backlog"]["middle_pin"], 2)
        self.assertEqual((numbers["ready"], numbers["held"]), (19, {"stuck": 6, "parked": 5}))
        self.assertIsNone(doctor.work_flowing(None))

    def test_what_the_audit_found_files_each_once_a_week(self):
        found = {f.key: f for f in flowing(doctor.work_flowing(feed()))}
        self.assertEqual(sorted(found), ["work_flowing:live", "work_flowing:proposed", "work_flowing:starts"])
        self.assertTrue(all(f.action == "ticket" and f.lane == "coordinator" and f.repo == "agents" for f in found.values()))
        self.assertEqual(found["work_flowing:starts"].facts, {"what": "starts", "week": "2026-W50"})
        self.assertIn("20.1 starts a merge", found["work_flowing:live"].evidence[1])

    def test_few_merges_and_many_stopped(self):
        numbers = doctor.work_flowing(feed(merge_counts={"seven_days": {"ghost_merged": 14}}, needs_person=[{}] * 12))
        keys = {f.key for f in flowing(numbers)}
        self.assertIn("work_flowing:merged", keys)
        self.assertIn("work_flowing:needs_person", keys)

    def test_a_healthy_week_says_nothing(self):
        numbers = doctor.work_flowing(feed(counts={"seven_days": {"started": 140}}, merge_counts={"seven_days": {"ghost_merged": 70}},
                                           proposed=[], omitted={}, flow={"seven_days": {"worked_on": 90, "fully_done": 40}}))
        self.assertEqual(flowing(numbers), [])
        self.assertEqual(flowing(None), [])

    def test_both_are_checks_a_schedule_may_list(self):
        for name, fn in (("held_too_long", doctor.check_held_too_long), ("work_flowing", doctor.check_work_flowing)):
            self.assertIn(name, schedules.DOCTOR_CHECKS)
            self.assertIn((name, fn), doctor.CHECKS)
            self.assertIn(name, doctor.CONTROL_REPO_CHECKS)


class ShippingStuck(unittest.TestCase):
    """2026-12-16: 27 merged changes waited before live, 13 of them for good at the pin and the
    roll-out, and no check said so (`shipping_stuck`)."""

    def entry(self, pr, hours):
        return {"repo": "agents", "issue": pr - 1, "pr": pr, "url": f"https://github.com/acme/agents/pull/{pr}", "since": iso(TAKEN - timedelta(hours=hours))}

    def stuck(self, middle, counts=None):
        flow = {"middle": middle, "middle_counts": counts or {k: len(v) for k, v in middle.items()}}
        return doctor.check_shipping_stuck({"taken_at": iso(TAKEN), "control_repo": "agents", "flow": flow})

    def test_a_change_past_the_hours_files_one_ticket_a_step(self):
        hours = doctor.SHIPPING_STUCK_HOURS
        found = self.stuck({"pin": [self.entry(3537, hours + 1), self.entry(3440, hours - 1)], "roll": [self.entry(1009, 30)],
                            "publish": [self.entry(986, 300)], "check": [{"repo": "agents", "issue": 3, "pr": 4}]})
        self.assertEqual([f.key for f in found], ["shipping_stuck:pin", "shipping_stuck:roll", "shipping_stuck:publish"], "no `since`, no age")
        pin = found[0]
        self.assertEqual((pin.check, pin.action, pin.repo, pin.lane), ("shipping_stuck", "ticket", "agents", "lead"))
        self.assertEqual(pin.facts, {"step": "pin", "week": TAKEN.strftime("%G-W%V")})
        self.assertEqual(len(pin.evidence), 1)
        self.assertIn("control#3536", pin.evidence[0])
        self.assertIn("lab_charts", pin.ticket_body)

    def test_an_approved_change_that_does_not_merge_says_what_it_waits_for(self):
        # 2026-12-21: 18 changes at the merge, 9 of them for a person, and this check left the step out.
        (found,) = self.stuck({"merge": [dict(self.entry(4804, 40), why="it carries `agent-gated-path`: a person merges it"), self.entry(4875, 1)]})
        self.assertEqual((found.key, found.lane, len(found.evidence)), ("shipping_stuck:merge", "lead", 1))
        self.assertIn("approved", found.evidence[0])
        self.assertIn("for 40 hours: it carries `agent-gated-path`: a person merges it", found.evidence[0])
        self.assertNotIn("shipping/", found.ticket_body, "only a merged change has that comment")

    def test_a_publish_counts_weekday_hours(self):
        friday = datetime(2026, 12, 18, 20, 0, tzinfo=timezone.utc)
        entry = {"repo": "app", "issue": 1, "pr": 2, "since": iso(friday)}

        def at(when):
            return doctor.check_shipping_stuck({"taken_at": iso(when), "control_repo": "agents", "flow": {"middle": {"publish": [entry]}}})
        self.assertEqual(at(datetime(2026, 12, 21, 19, 0, tzinfo=timezone.utc)), [], "Monday: 4 + 19 hours of weekdays")
        (found,) = at(datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc))
        self.assertIn("more than 24 hours of weekdays", found.summary)

    def test_nothing_old_says_nothing(self):
        self.assertEqual(self.stuck({"pin": [self.entry(1, 2)], "roll": []}), [])
        self.assertEqual(doctor.check_shipping_stuck({"taken_at": iso(TAKEN), "flow": None}), [])

    # The night of 2026-12-22: lab-infra#1811, with `validate`'s end for each head it had by then.
    PIN_NIGHT = [("06:48:58", "cancelled"), ("06:51:16", "cancelled"), ("06:59:19", "cancelled"), ("07:04:38", "cancelled"), ("07:12:05", "cancelled"),
                 ("07:17:12", "cancelled"), ("07:25:26", "success"), ("07:37:04", "cancelled"), ("07:48:05", "cancelled"), ("07:51:16", "success"),
                 ("08:07:40", "cancelled"), ("08:17:39", None)]

    def pin_night(self, at, labels=(), user="Bot", repo="acme/lab", base="master"):
        """The doctor's run at `at`: what it collected, and what it says."""
        pull = {"number": 1811, "title": "Lab follows main: agent-lead to 5c89bb5, merge-queue to a39025f", "html_url": "https://github.com/acme/lab/pull/1811",
                "created_at": "2026-12-22T06:48:54Z", "user": {"type": user}, "head": {"ref": "lab-follows-main", "sha": "a" * 40, "repo": {"full_name": repo}}, "base": {"ref": base},
                "labels": [{"name": name} for name in labels]}
        gh = mock.Mock()
        gh.open_pulls.return_value = [{"number": 1, "head": {"ref": "other"}, "user": {"type": "Bot"}, "created_at": "2026-12-20T00:00:00Z"}, pull]
        gh.get.return_value = {"workflow_runs": [{"head_sha": f"{n:040x}", "conclusion": end} for n, (_at, end) in enumerate(self.PIN_NIGHT)]
                               + [{"head_sha": f"{0:040x}", "conclusion": "failure"}]}         # an earlier run of a head that ran again
        now = datetime.fromisoformat(f"2026-12-22T{at}+00:00")
        collector = doctor_steps.Collector(gh, "acme", [{"name": "lab"}], now, lab_repo="lab", control_repo="agents")
        collector.idle_pulls()
        found = collector.pin_pull()
        gh.open_pulls.assert_called_once()      # the list the other checks read
        return gh, doctor.check_shipping_stuck({"taken_at": iso(now), "control_repo": "agents", "lab_repo": "lab", "flow": None, "pin_pull": found})

    def test_the_night_no_pin_landed(self):
        gh, found = self.pin_night("07:20:00")         # the doctor's runs are at :20
        self.assertEqual(found, [])
        gh.get.assert_not_called()
        gh, (late,) = self.pin_night("08:20:00")
        gh.get.assert_called_once()
        self.assertEqual((late.key, late.check, late.action, late.repo, late.lane), ("shipping_stuck:pin_pull", "shipping_stuck", "ticket", "agents", "lead"))
        self.assertEqual(late.facts, {"pull": 1811}, "one ticket a pull request")
        self.assertIn("lab#1811", late.title)
        self.assertIn("open for 91 minutes; it is not in the merge queue", late.evidence[0])
        self.assertEqual(late.evidence[1], "`validate` ran for 12 of its heads: 9 cancelled, 2 success, 1 not finished.")
        self.assertIn("Do not pin the lab by hand", late.ticket_body)
        self.assertIn("it is in the merge queue", self.pin_night("08:20:00", labels=["merge-queue"])[1][0].evidence[0])
        self.assertEqual(self.pin_night("08:20:00", user="User")[1], [], "a person's branch of that name is not the bot's")
        self.assertEqual(self.pin_night("08:20:00", repo="someone/lab")[1], [], "nor is a fork's")
        self.assertEqual(self.pin_night("08:20:00", base="next")[1], [], "nor one onto another branch")
        self.assertEqual(doctor_steps.Collector(mock.Mock(), "acme", [], TAKEN).pin_pull(), {}, "no lab repository")

    def test_a_check_a_schedule_may_list(self):
        self.assertIn("shipping_stuck", schedules.DOCTOR_CHECKS)
        self.assertIn(("shipping_stuck", doctor.check_shipping_stuck), doctor.CHECKS)
        self.assertIn("shipping_stuck", doctor.CONTROL_REPO_CHECKS)


def tick_feed(**lists):
    body = {"schema": 1, "generated_at": iso(TAKEN), "waiting": [], "needs_person": [], "working": []}
    body.update(lists)
    return body


class TheCollector(unittest.TestCase):
    def collector(self, feed, seen=None):
        gh = fake_tick.keeps(mock.Mock(), *([feed] if feed else []))
        return doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="agents", held_seen=seen)

    def test_it_keeps_since_when_while_the_class_stays(self):
        earlier = iso(TAKEN - timedelta(hours=50))
        feed = tick_feed(waiting=[{"repo": "app", "issue": 12, "lane": "waiting", "kind": "parked", "why": "waits on: app#3"},
                                      {"repo": "app", "issue": 13, "lane": "waiting", "kind": "split", "why": "part 1 first"}],
                             needs_person=[{"repo": "app", "issue": 20, "lane": "needs_you", "kind": "stuck"}])
        collector = self.collector(feed, seen={"app#12": {"class": "parked", "since": earlier}, "app#13": {"class": "parked", "since": earlier},
                                                "app#99": {"class": "stuck", "since": earlier}})
        out = collector.held_cards()
        self.assertEqual([(i["issue"], i["class"], i["since"]) for i in out["items"]],
                         [(20, "stuck", iso(TAKEN)), (12, "parked", earlier), (13, "split", iso(TAKEN))])
        self.assertEqual(set(collector.held_seen), {"app#12", "app#13", "app#20"}, "a card gone from the feed is forgotten")
        self.assertEqual(collector.held_seen["app#13"], {"class": "split", "since": iso(TAKEN)}, "a new class starts its clock again")

    def test_a_split_parent_is_held_to_the_splits_timeout(self):
        """2026-12-16: split parents (`proposed`, `not_yet`) were never held to
        a timeout; some waited ten days on parts all closed without being done."""
        earlier = iso(TAKEN - timedelta(hours=60))
        feed = tick_feed(proposed=[{"repo": "app", "issue": 30, "lane": "proposed", "not_yet": True, "phrase": "Split · waits on its 2 parts"},
                                       {"repo": "app", "issue": 31, "lane": "proposed", "phrase": "Proposed by the lead"}])
        out = self.collector(feed, seen={"app#30": {"class": "split", "since": earlier}}).held_cards()
        self.assertEqual([(i["issue"], i["class"], i["since"]) for i in out["items"]], [(30, "split", earlier)], "a proposal waits for a yes, not held")
        (found,) = doctor.check_held_too_long({"taken_at": iso(TAKEN), "control_repo": "agents", "held_cards": out})
        self.assertIn("app#30", found.facts["cards"])

    def test_no_control_repository_or_feed(self):
        self.assertEqual(doctor_steps.Collector(mock.Mock(), "acme", [], TAKEN).held_cards(), {})
        self.assertEqual(self.collector(None).held_cards(), {})
        self.assertIsNone(doctor_steps.Collector(mock.Mock(), "acme", [], TAKEN).work_flow())


if __name__ == "__main__":
    unittest.main()
