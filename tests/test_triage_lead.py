"""The lead's lane of triage (docs/lead.md, "The lead's lane"): routine
proposals, accepted or declined by the lead with a reason, checked again by
code, written down first, then told to the tracker as the lead's account.
An accept is the backlog, never a start.

Business-neutral: every fixture here is made up."""

import json
import os
import sys
import unittest
from unittest import mock

import fake_github as fx
import test_ghost_tickets as gt
import test_triage as tt
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

import act
import tickets_tick
from agentlib import config, feed, ghosttickets, planner, policy as policies, trackeritems, trackers, triage

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def triage_request(key, decision="accept", reason="Small and clear: worth doing.", **over):
    out = {"request_id": "c" * 32, "business": "acme", "kind": "triage", "repo": "app", "title": "Speed up the parser's reads", "body": reason,
           "paths": [], "size": 1, "source": {"intake_id": "d" * 32, "provenance": "lead_triage", "quote": "Speed up the parser's reads"},
           "agreement": "agreed", "decided_at": "2026-11-30T10:00:00Z", "target": "triage", "key": key, "decision": decision}
    out.update(over)
    return out


def lead_line(made_key, rule="size", lane="lead", kind="fix", title="Speed up the parser's reads", at=None):
    block = {"kind": kind, "max_changed_lines": 900, "paths": ["src/parser.py"], "size": 900, "title": title, "source": "author", "ghost": "", "role": "",
             "session": "", "where": "plane", "lane": lane}
    return fx.comment(ghosttickets.comment(made_key, "app", 0, "propose", rule, ("app", 7), 1, fx.TICK_RUN, block, "n"), user=ACTIONS_BOT,
                      at=at or fx.ago(hours=2))


def triage_line(made_key, decision="accept", reason="Small and clear.", at=None):
    return fx.comment(triage.comment(made_key, decision, "c" * 32, fx.TICK_RUN, reason), user=ACTIONS_BOT, at=at or fx.ago(hours=1))


class Requests(unittest.TestCase):
    def test_the_leads_decision_is_a_strict_request(self):
        made = triage_request("ghost/2000001/author/1")
        self.assertEqual(policies.parse_request(made), made)
        for bad in (dict(made, target="tracker"), dict(made, decision="start"), dict(made, key="lead/" + "a" * 32), dict(made, paths=["src/x.py"]),
                    dict(made, size=40), dict(made, agreement="split"), dict(made, source={**made["source"], "provenance": "owner_verified"}),
                    {k: v for k, v in made.items() if k != "decision"}):
            with self.assertRaises(policies.RequestError):
                policies.parse_request(bad)

    def test_triage_is_never_a_listed_kind(self):
        with self.assertRaises(policies.PolicyError):
            policies.parse(tt.POLICY.replace("kinds: [feature-large, release, migration, follow-up]", "kinds: [feature-large, release, triage]"))


class Ledger(unittest.TestCase):
    def test_a_line_round_trips_and_the_first_counts(self):
        first, second = triage_line("ghost/1/author/1", "decline", "Repeats an open item."), triage_line("ghost/1/author/1", "accept", at=fx.ago(minutes=5))
        (line,) = triage.lines([second, first], ACTIONS_BOT)
        self.assertEqual((line["key"], line["decision"], line["reason"]), ("ghost/1/author/1", "decline", "Repeats an open item."))
        self.assertEqual(triage.lines([fx.comment(triage.comment("ghost/1/author/1", "accept", "c" * 32, 1, "x"), user="someone")], ACTIONS_BOT), [])
        with self.assertRaises(ValueError):
            triage.comment("ghost/1/author/1", "start", "c" * 32, 1, "x")
        self.assertEqual(triage.reason_line("Fine.\n<b>@here</b> `code`"), "Fine. bhere/b code")

    def test_two_readings_must_agree(self):
        yes, no = {"decision": "accept", "reason": "Worth it.", "question": ""}, {"decision": "decline", "reason": "Not now.", "question": ""}
        ask = {"decision": "ask", "reason": "Unsure.", "question": "Is this a product call?"}
        self.assertEqual(triage.combine(yes, yes), ("accept", "Worth it."))
        self.assertEqual(triage.combine(no, no), ("decline", "Not now."))
        self.assertEqual(triage.combine(yes, no)[0], "ask")
        self.assertEqual(triage.combine(yes, ask), ("ask", "The lead isn't sure: Is this a product call?"))
        self.assertEqual(triage.combine(None, yes)[0], "ask")
        self.assertEqual(triage.combine(yes, no, yes), ("accept", "Worth it."), "the third says one of the two")
        self.assertEqual(triage.combine(yes, ask, no)[0], "ask", "no two say the same")
        self.assertEqual(triage.combine(yes, yes, no)[0], "accept", "two that agree are not overruled")

    def test_the_leads_image_has_the_same_rule(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lead"))
        import triaging
        readings = [None] + [{"decision": d, "reason": f"{d}.", "question": "Which?" if d == "ask" else ""} for d in ("accept", "decline", "ask")]
        for a in readings:
            for b in readings:
                for c in readings:
                    self.assertEqual(triage.combine(a, b, c), triaging.combine(a, b, c), (a, b, c))

    def test_the_trackers_words(self):
        self.assertTrue(triage.update_words("accept", "Worth it.", "LEAD").startswith("Accepted by LEAD: Worth it. It waits in the backlog"))
        self.assertTrue(triage.update_words("decline", "Not now").startswith("Declined by the lead: Not now."))


class Planning(unittest.TestCase):
    setUp_planning = tt.Planning.setUp

    def setUp(self):
        self.setUp_planning()
        self.made = f"ghost/{self.run}/author/1"

    def plan(self, *requests, ledger=(), triaged=(), tracked=(), pol=None, reviews=True):
        pol = tt.policy(lead=True) if pol is None else pol
        if reviews:
            self.gh.state_issue("Reviews", 4, [gt.request_line(gt.items(gt.proposal("Speed up the parser's reads", size=900, paths=["src/parser.py"],
                                                                                   what="The parser reads the files people upload.",
                                                                                   why="Reading a large file takes over a minute.")))])
        self.gh.state_issue("Ghost tickets", 9, list(ledger))
        self.gh.state_issue("Triage", 10, list(triaged))
        self.gh.state_issue("Tracker", 8, list(tracked))
        return planner.build_plan(config.parse(tt.BUSINESS), self.gh, NOW, 2, (), plane=tt.BROKER, ghost_policy={"policy": pol, "autostart": True},
                                  lead={"requests": list(requests), "policy": pol, "autostart": True})

    def triaged(self, p):
        return [a for a in p["actions"] if a["type"] == "triage"]

    def test_the_leads_lane_is_an_ordinary_item_not_the_intake(self):
        (found,) = [a for a in self.plan(reviews=True)["actions"] if a["type"] == "file_ghost_ticket"]
        self.assertEqual((found["lane"], found["tracked"].get("intake"), found["tracked"]["labels"]), ("lead", None, ["for:lead"]))
        self.assertEqual(found["tracked"]["doc"]["sections"][0]["heading"], "For the lead")

    def test_without_a_tracker_a_routine_proposal_stays_the_owners(self):
        self.gh.state_issue("Reviews", 4, [gt.request_line(gt.items(gt.proposal("Speed up the parser's reads", size=900, paths=["src/parser.py"])))])
        p = planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), ghost_policy={"policy": tt.policy(lead=True), "autostart": True})
        (found,) = [a for a in p["actions"] if a["type"] == "file_ghost_ticket"]
        self.assertEqual((found["where"], found["lane"]), ("github", "owner"))

    def test_the_feed_lists_what_waits_for_the_lead(self):
        p = self.plan(ledger=[lead_line(self.made)])
        (entry,) = p["lead_queue"]
        self.assertEqual((entry["key"], entry["repo"], entry["kind"], entry["size"], entry["rule"]), (self.made, "app", "fix", 900, "size"))
        self.assertEqual(entry["why"], "Reading a large file takes over a minute.")
        self.assertEqual(self.plan(ledger=[lead_line(self.made)], triaged=[triage_line(self.made)])["lead_queue"], [], "decided: not again")
        self.assertEqual(self.plan(ledger=[lead_line(self.made)], pol=tt.policy(lead=False))["lead_queue"], [], "the lead switched off")
        self.assertEqual(self.plan(ledger=[lead_line(self.made, lane="coordinator")])["lead_queue"], [], "not the lead's")
        shown = feed._Feed(fx.cfg(), None, {"lead_queue": p["lead_queue"] + [{"key": "x", "repo": "../etc"}]}, (), NOW, True).for_lead()
        self.assertEqual([e["key"] for e in shown], [self.made], "the feed takes each field of its kind")

    def test_a_routine_decision_is_written_down_first(self):
        p = self.plan(triage_request(self.made, "accept", "It is small and clear."), ledger=[lead_line(self.made)])
        (found,) = self.triaged(p)
        self.assertEqual((found["key"], found["decision"], found["reason"], found["repo"]), (self.made, "accept", "It is small and clear.", "app"))
        self.assertEqual(p["lead_results"], [], "answered once it is written down")
        self.assertEqual(p["plane_updates"], [], "the tracker hears of it from the line, never before")

    def test_a_declined_follow_up_goes_to_the_coordinator_with_the_leads_reason(self):
        (found,) = self.triaged(self.plan(triage_request(self.made, "decline", "It repeats an open item."), ledger=[lead_line(self.made)]))
        self.assertEqual(found["decision"], "coordinator")
        self.assertIn("It repeats an open item.", found["reason"])

    def test_unsure_is_the_coordinators_and_only_a_reserved_matter_the_owners(self):
        """2026-12-17: a ghost's follow-up, a reviewer's and an alert's, each "not sure",
        went to the owner's Needs you in one tick."""
        (found,) = self.triaged(self.plan(triage_request(self.made, "ask", "Is this a product call?"), ledger=[lead_line(self.made)]))
        self.assertEqual((found["decision"], found["reason"]), ("coordinator", "Is this a product call?"))
        alone = policies.parse(tt.POLICY + "triage:\n  lead:\n    enabled: true\n")
        (found,) = self.triaged(self.plan(triage_request(self.made, "ask", "Is this a product call?"), ledger=[lead_line(self.made)], pol=alone))
        self.assertEqual(found["decision"], "owner", "nobody else is set up")
        stricter = policies.parse(tt.POLICY.replace("kinds: [feature-large, release, migration, follow-up]", "kinds: [feature-large, release, migration, follow-up, fix]")
                                  .replace("kinds: [fix, test, docs, chore, ci-fix, research]", "kinds: [test, docs, chore, ci-fix, research]")
                                  + tt.TRIAGE.format(lead="true"))
        (found,) = self.triaged(self.plan(triage_request(self.made, "accept"), ledger=[lead_line(self.made)], pol=stricter))
        self.assertEqual(found["decision"], "owner", "policy now makes it the owner's: the lead's accept does not count")
        self.assertIn("no longer a routine proposal", found["reason"])

    def test_what_the_lead_may_not_decide(self):
        p = self.plan(triage_request(self.made), ledger=[lead_line(self.made, lane="owner")])
        self.assertEqual((self.triaged(p), p["lead_results"][0]["outcome"], p["lead_results"][0]["rule"]), ([], "never", "triage-not-the-leads"))
        p = self.plan(triage_request(self.made), ledger=[lead_line(self.made, lane="coordinator")])
        self.assertEqual(p["lead_results"][0]["rule"], "triage-not-the-leads")
        p = self.plan(triage_request(self.made), ledger=[lead_line(self.made)], pol=tt.policy(lead=False))
        self.assertEqual(p["lead_results"][0]["rule"], "triage-off")
        p = self.plan(triage_request("ghost/9/author/1"), ledger=[lead_line(self.made)])
        self.assertEqual(p["lead_results"][0]["rule"], "triage-not-the-leads", "no such proposal")
        p = self.plan(triage_request(self.made), ledger=[lead_line(self.made)], triaged=[triage_line(self.made, "decline")])
        self.assertEqual((self.triaged(p), p["lead_results"][0]["outcome"], p["lead_results"][0]["rule"]), ([], "never", "triage.decline"),
                         "decided before: answered as recorded")

    def test_the_days_cap_holds_and_the_rest_wait(self):
        pol = tt.policy(lead=True, extra="")
        capped = policies.parse(tt.POLICY + tt.TRIAGE.format(lead="true").replace("    enabled: true\n", "    enabled: true\n    per_day: 1\n"))
        p = self.plan(triage_request(self.made), ledger=[lead_line(self.made)], triaged=[triage_line("ghost/5/author/1")], pol=capped)
        self.assertEqual((self.triaged(p), p["lead_results"]), ([], []))
        self.assertTrue(any("waits" in w for w in p["warnings"]))
        self.assertEqual(len(self.triaged(self.plan(triage_request(self.made), ledger=[lead_line(self.made)], pol=pol))), 1)

    def test_the_tracker_is_told_from_the_line_as_the_lead(self):
        tracked = trackeritems.item(self.made, "OPS", "Speed up the parser's reads", "", ["for:lead"])
        tracker_line = fx.comment(trackeritems.comment("plane", "ghost", fx.TICK_RUN, tracked, "n"), user=ACTIONS_BOT, at=fx.ago(hours=3))
        # What a ghost left out of its own ticket (`author`) may be a part of what the owner asked
        # for: declined, it goes to the coordinator, never Cancelled (the owner, 2026-12-17).
        for decision, state, lane, words in (("accept", "", "none", "Accepted by"), ("decline", "", "for:coordinator", "The lead would decline it"),
                                             ("coordinator", "", "for:coordinator", "the lead is not sure")):
            p = self.plan(ledger=[lead_line(self.made)], triaged=[triage_line(self.made, decision)], tracked=[tracker_line])
            (update,) = [u for u in p["plane_updates"] if u["key"].startswith("triage/")]
            self.assertEqual((update["item"], update["key"], update["state"], update["lane"]), (f"key:{self.made}", f"triage/{decision}", state, lane))
            self.assertTrue(update["text"].startswith(words), update["text"])
            self.assertNotIn("ready", json.dumps(update))
        old = self.plan(ledger=[lead_line(self.made)], triaged=[triage_line(self.made, at=fx.ago(hours=60))], tracked=[tracker_line])
        self.assertEqual([u for u in old["plane_updates"] if u["key"].startswith("triage/")], [], "two days, then it is done")

    def test_a_not_sure_already_written_down_as_the_owners_leaves_his_list_by_itself(self):
        """2026-12-17 03:07Z: three "not sure" answers were in the ledger as `owner` before the fix."""
        tracked = trackeritems.item(self.made, "OPS", "Speed up the parser's reads", "", ["for:lead"])
        tracker_line = fx.comment(trackeritems.comment("plane", "ghost", fx.TICK_RUN, tracked, "n"), user=ACTIONS_BOT, at=fx.ago(hours=3))
        question = "The lead isn't sure: Is this a product call?"

        def told(pol=None, labels=None, rows=None, more=0):
            rows = [{"id": "e" * 8, "key": self.made, "labels": labels}] if labels is not None else rows
            broker = tt.BROKER if rows is None else dict(tt.BROKER, projects=[{"identifier": "OPS", "id": "p", "backlog": rows, "backlog_more": more}])
            with mock.patch.object(tt, "BROKER", broker):
                p = self.plan(ledger=[lead_line(self.made)], triaged=[triage_line(self.made, "owner", question)], tracked=[tracker_line], pol=pol)
            return [(u["key"], u.get("lane"), u["state"], question.rstrip("?") in u["text"]) for u in p["plane_updates"] if u["key"].startswith("triage/")]

        moved = [("triage/owner-to-coordinator", "for:coordinator", "", True)]
        self.assertEqual(told(), moved)
        self.assertEqual(told(labels=["for:lead"]), moved, "his label was not put on yet")
        self.assertEqual(told(labels=["needs-owner"]), moved, "told as his already: a key of its own, or the broker changes nothing")
        for labels in (["for:coordinator"], [], ["agent-ready"]):
            self.assertEqual(told(labels=labels), [], "someone took it since: nothing is said over them")
        self.assertEqual(told(rows=[]), [], "closed since")
        self.assertEqual(told(rows=[], more=5), moved, "the list is cut: not seeing it says nothing")
        alone = policies.parse(tt.POLICY + "triage:\n  lead:\n    enabled: true\n")
        his = [("triage/owner", "needs-owner", "", True)]
        self.assertEqual(told(pol=alone), his, "nobody else is set up")
        stricter = policies.parse(tt.POLICY.replace("kinds: [feature-large, release, migration, follow-up]", "kinds: [feature-large, release, migration, follow-up, fix]")
                                  .replace("kinds: [fix, test, docs, chore, ci-fix, research]", "kinds: [test, docs, chore, ci-fix, research]")
                                  + tt.TRIAGE.format(lead="true"))
        self.assertEqual(told(pol=stricter, labels=["needs-owner"]), his, "a reserved matter stays his")

    def test_nothing_the_lead_decides_starts_work(self):
        tracked = trackeritems.item(self.made, "OPS", "Speed up the parser's reads", "", ["for:lead"])
        tracker_line = fx.comment(trackeritems.comment("plane", "ghost", fx.TICK_RUN, tracked, "n"), user=ACTIONS_BOT, at=fx.ago(hours=3))
        p = self.plan(triage_request(self.made), ledger=[lead_line(self.made)], triaged=[triage_line(self.made)], tracked=[tracker_line])
        self.assertFalse([a for a in p["actions"] if a["type"] in ("work", "file_ghost_ticket", "file_lead_ticket") and a.get("outcome") == "start"])


class Acting(unittest.TestCase):
    def test_the_line_and_nothing_else(self):
        gh, control = FakeGitHub(), FakeGitHub()
        actor = act.Actor(fx.cfg(), gh, control, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": [{"type": "triage", "repo": "app", "key": "ghost/1/author/1", "decision": "accept", "request_id": "c" * 32,
                                    "reason": "Worth it.", "why": "the lead decided"}]})
        self.assertEqual(actor.failed, 0, actor.results)
        (line,) = triage.lines([fx.comment(entry[3], user=ACTIONS_BOT) for entry in control.did("comment")], ACTIONS_BOT)
        self.assertEqual((line["key"], line["decision"], line["run"]), ("ghost/1/author/1", "accept", fx.TICK_RUN))
        self.assertEqual(gh.log, [], "nothing in any repository")


class Telling(unittest.TestCase):
    def test_the_leads_decisions_go_in_a_batch_of_their_own(self):
        plain = trackers.update("key:ghost/1/author/1", "OPS", "started/app/1", "Started.", [], "group:started")
        laned = trackers.update("key:ghost/1/author/2", "OPS", "triage/accept", "Accepted.", [], "", ghost="lead_one", lane="none")
        self.assertEqual(laned["lane"], "none")
        self.assertNotIn("lane", trackers.update("key:ghost/1/author/2", "OPS", "x/y", "t", lane="anything"))
        self.assertEqual(tickets_tick._updates([plain, laned]), [plain, laned])


if __name__ == "__main__":
    unittest.main()
