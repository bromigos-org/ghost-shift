"""A person's choice on a card, carried out by the tick (docs/sessions.md,
"Choices"; agentlib/choices.py): decided by the planner, carried out by Act
after its Choices ledger line, and told back to the store. And the trust
change it makes: the bot's start label counts for an issue only with such a
line, written by the tick. No network.

    python3 -m unittest discover -s tests -v
"""

import json
import os
import sys
import unittest
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW, FakeGitHub

import act
from agentlib import choices, config, planner, trackers
from agentlib.github import ACTIONS_BOT

HERE = os.path.dirname(os.path.abspath(__file__))

CHOICE = "cho_" + "a" * 26


def queued(kind="retry", issue="acme/app#7", brief=None, cid=CHOICE):
    return {"choices": [{"choice_id": cid, "choice": kind, "issue": issue, "brief": brief, "anchor": "github:101#7", "session_id": "ses_x"}]}


def line(kind="retry", repo="app", issue=7, run=fx.TICK_RUN, user=ACTIONS_BOT, cid=CHOICE, edited=False):
    at = fx.ago(minutes=30)
    return {"user": {"login": user}, "created_at": at, "updated_at": fx.ago(minutes=1) if edited else at,
            "body": choices.comment(cid, kind, repo, issue, run, None, None, choices.LINES[kind])}


class Ledger(unittest.TestCase):
    def test_a_line_round_trips_and_only_the_ticks_unedited_first_counts(self):
        text = choices.comment(CHOICE, "retry_narrow", "app", 7, 1001, "a" * 40, "Only the $ path -- and `the` launch.", choices.LINES["retry_narrow"])
        self.assertNotIn("--", text.split("```json")[1].split("```")[0], "nothing in it can end the comment")
        (found,) = choices.lines([{"user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=5), "updated_at": fx.ago(minutes=5), "body": text}],
                                 ACTIONS_BOT)
        self.assertEqual((found["kind"], found["repo"], found["issue"], found["sha"], found["brief"]),
                         ("retry_narrow", "app", 7, "a" * 40, "Only the $ path -- and `the` launch."))
        self.assertEqual(choices.lines([line(user="mallory"), line(edited=True)], ACTIONS_BOT), [])
        with self.assertRaises(ValueError):
            choices.comment("dir_" + "a" * 26, "retry", "app", 7, 1, None, None, "x")

    def test_the_issue_ref_and_the_queued_choices(self):
        self.assertEqual(choices.issue_of("acme/app#7", "acme"), ("app", 7))
        for bad in ("other/app#7", "acme/app", None, "acme/app#0"):
            self.assertIsNone(choices.issue_of(bad, "acme"), bad)
        self.assertEqual([c["choice"] for c in choices.parse({"choices": [queued()["choices"][0], {"choice_id": "x", "choice": "retry"},
                                                                          dict(queued()["choices"][0], choice="launch")]})], ["retry"])


class Deciding(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.repos[-1]["id"] = 101

    def plan(self, doc, cfg_=None):
        return planner.build_plan(cfg_ or fx.cfg(), self.gh, NOW, 2, (), choices=doc)

    def test_retry_on_a_stuck_ticket_is_carried_out(self):
        self.gh.add_issue("app", 7, labels=("agent-ready", "agent-stuck"))
        p = self.plan(queued("retry_narrow", brief="Only the $ path."))
        (a,) = [a for a in p["actions"] if a["type"] == "choice"]
        self.assertEqual((a["repo"], a["issue"], a["kind"], a["brief"], a["choice_id"]), ("app", 7, "retry_narrow", "Only the $ path.", CHOICE))
        self.assertIn("app", p["write_repos"])
        self.assertEqual(p["choice_outcomes"], [])

    def test_what_is_refused_says_why_in_plain_words(self):
        self.gh.add_issue("app", 7, labels=("agent-ready",))
        cases = {("retry", "acme/app#7"): choices.LINES["not_stuck"], ("retry", "acme/app#99"): choices.LINES["closed"],
                 ("drop", "other/app#7"): choices.LINES["no_ticket"], ("handoff", "acme/app#7"): choices.LINES["no_coordinator"],
                 ("drop", "acme/elsewhere#7"): choices.LINES["not_ours"]}
        for (kind, issue), words in cases.items():
            p = self.plan(queued(kind, issue))
            self.assertEqual(p["choice_outcomes"], [{"choice_id": CHOICE, "state": "refused", "line": words}], (kind, issue))
            self.assertFalse([a for a in p["actions"] if a["type"] == "choice"])

    def test_handoff_goes_to_the_coordinator_business_yml_names(self):
        self.gh.add_issue("app", 7, labels=("agent-ready", "agent-stuck"))
        cfg_ = config.parse(fx.BUSINESS + "people:\n  coord-person:\n    role: coordinator\n")
        (a,) = [a for a in self.plan(queued("handoff"), cfg_)["actions"] if a["type"] == "choice"]
        self.assertEqual(a["coordinator"], "coord-person")
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS + "people:\n  a:\n    role: boss\n")

    def test_a_choice_already_carried_out_is_told_again_not_done_twice(self):
        self.gh.add_issue("app", 7, labels=("agent-ready", "agent-stuck"))
        self.gh.state_issue("Choices", 30, [line("retry")])
        p = self.plan(queued("retry"))
        self.assertFalse([a for a in p["actions"] if a["type"] == "choice"])
        self.assertEqual(p["choice_outcomes"], [{"choice_id": CHOICE, "state": "done", "line": choices.LINES["retry"]}])


class Trust(unittest.TestCase):
    """What could start work that couldn't before: the bot's start label on
    an issue, after an owner chose "try again" on its card. Only with a
    Choices line github-actions[bot] wrote, unedited, from a tick.yml run of
    this repository; anything else leaves the bot's label untrusted."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 7, actor=BOT)        # a person's ticket, the start label put back by the bot

    def started(self) -> bool:
        p = planner.build_plan(fx.cfg(), self.gh, NOW, 2, ())
        return bool([a for a in p["actions"] if a["type"] == "work"])

    def test_without_a_line_the_bots_label_starts_nothing(self):
        self.assertFalse(self.started())

    def test_a_line_by_the_tick_makes_the_bots_label_count(self):
        self.gh.state_issue("Choices", 30, [line("retry")])
        self.assertTrue(self.started())

    def test_a_line_by_anything_but_the_tick_does_not(self):
        for forged in (line("retry", user="mallory"), line("retry", user=BOT), line("retry", edited=True),
                       line("retry", run=fx.work_run("app", 7)), line("retry", run=fx.register(4002, "tick.yml", "tick", branch="evil")),
                       line("handoff"), line("drop"), line("retry", issue=8)):
            self.gh.control_issues.clear()
            self.gh.state_issue("Choices", 30, [forged])
            self.assertFalse(self.started(), forged["body"][:90])


class Acting(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.actor = act.Actor(fx.cfg(), self.gh, self.gh, "main")

    def do(self, **a):
        self.actor.choice({"type": "choice", "repo": "app", "issue": 7, "choice_id": CHOICE, "brief": None, "labels": ["agent-ready", "agent-stuck"],
                           "coordinator": "", **a})
        return [entry for entry in self.gh.log if entry[0] != "comment" or entry[1] == "app"]

    def test_retry_writes_its_line_first_then_puts_the_label_back(self):
        log = self.do(kind="retry_narrow", brief="Only the $ path.")
        first_comment = next(i for i, e in enumerate(self.gh.log) if e[0] == "comment")
        self.assertIn("agent-choice", str(self.gh.log[first_comment]), "the ledger line before any label")
        kinds = [e[0] for e in log]
        self.assertLess(kinds.index("remove_label"), kinds.index("add_labels"))
        self.assertEqual(self.actor.choice_outcomes, [{"choice_id": CHOICE, "state": "done", "line": choices.LINES["retry_narrow"]}])

    def test_drop_deletes_the_branch_only_when_the_pull_request_had_all_of_it(self):
        for branch_head, deleted, words in (("b" * 40, True, "drop"), ("c" * 40, False, "drop_kept")):
            with self.subTest(deleted=deleted):
                self.gh.log.clear()
                self.actor.choice_outcomes.clear()
                self.gh.branch_pulls[("app", "agent/issue-7")] = [fx.pull(40, 7, sha="b" * 40)]
                self.gh.branches[("app", "agent/issue-7")] = branch_head
                self.do(kind="drop")
                done = [e[0] for e in self.gh.log]
                self.assertIn("close_pull", done)
                self.assertIn("close_issue", done)
                self.assertEqual("delete_branch" in done, deleted)
                self.assertEqual(self.actor.choice_outcomes[0]["line"], choices.LINES[words])
                ledger = next(str(e) for e in self.gh.log if e[0] == "comment" and "agent-choice" in str(e))
                self.assertIn(f"sha={branch_head}", ledger, "the line keeps the branch's last commit")

    def test_handoff_assigns_the_coordinator(self):
        self.do(kind="handoff", coordinator="coord-person")
        self.assertIn(("assign", "app", 7, ("coord-person",)), self.gh.log)


class Narrower(unittest.TestCase):
    def test_the_owners_words_reach_the_next_attempt_as_data(self):
        from unittest import mock
        import work
        narrow = {"user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=5), "updated_at": fx.ago(minutes=5),
                  "body": choices.comment(CHOICE, "retry_narrow", "app", 7, fx.TICK_RUN, None, "Only the $ path.", choices.LINES["retry_narrow"])}
        with mock.patch.object(work.runtime, "ledger_comments", return_value=[narrow]):
            words = work.narrowed_words(None, fx.cfg(), {"repo": "app", "issue": 7})
            self.assertIn("Only the $ path.", words)
            self.assertIn("as data", words)
            self.assertEqual(work.narrowed_words(None, fx.cfg(), {"repo": "app", "issue": 8}), "")
        with mock.patch.object(work.runtime, "ledger_comments", return_value=[dict(narrow, user={"login": "mallory"})]):
            self.assertEqual(work.narrowed_words(None, fx.cfg(), {"repo": "app", "issue": 7}), "", "only the tick's line")



class JobsAndProposals(unittest.TestCase):
    """Run a job now, pause or resume it, accept or decline a proposal in
    the intake: from a card, through the same ledger (FIELDS.md §7)."""

    SCHEDULE = "---\nname: Morning\nwhen: {when}\ntools: [github-read]\n---\nReport on the repositories in scope, bluntly.\n"

    def setUp(self):
        from agentlib import schedules
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.evening = schedules.parse("evening", self.SCHEDULE.format(when="daily 18:00"))   # not due at NOW

    def plan(self, doc=None, cfg_=None):
        return planner.build_plan(cfg_ or fx.cfg(), self.gh, NOW, 2, [self.evening], choices=doc)

    def job_line(self, kind, cid=CHOICE, user=ACTIONS_BOT, minutes=30):
        at = fx.ago(minutes=minutes)
        return {"user": {"login": user}, "created_at": at, "updated_at": at,
                "body": choices.comment(cid, kind, "evening", 0, fx.TICK_RUN, None, None, choices.LINES[kind].format(job="Morning"))}

    def test_run_now_dispatches_a_job_that_is_not_due(self):
        p = self.plan({"choices": [{"choice_id": CHOICE, "choice": "run_again", "target": "evening"}]})
        self.assertEqual([a["id"] for a in p["actions"] if a["type"] == "schedule"], ["evening"])
        (chose,) = [a for a in p["actions"] if a["type"] == "choice"]
        self.assertEqual((chose["kind"], chose["target"], chose["line"]), ("run_again", "evening", "Started: Morning runs now."))
        self.assertNotIn(self.gh.repos[0]["name"], p["write_repos"])

    def test_a_paused_job_does_not_run_until_resumed_and_says_so(self):
        self.gh.state_issue("Choices", 30, [self.job_line("pause_job")])
        p = self.plan({"choices": [{"choice_id": "cho_" + "b" * 26, "choice": "run_again", "target": "evening"}]})
        (report,) = p["schedules"]
        self.assertEqual((report["paused"], report["due"]), (True, False))
        self.assertEqual(p["choice_outcomes"][0]["line"], "Not started: Morning is paused; resume it first.")
        self.gh.state_issue("Choices", 30, [self.job_line("pause_job", minutes=40), self.job_line("resume_job", cid="cho_" + "c" * 26, minutes=10)])
        self.assertNotIn("paused", self.plan()["schedules"][0])
        self.gh.control_issues.clear()
        self.gh.state_issue("Choices", 30, [self.job_line("pause_job", user="mallory")])
        self.assertNotIn("paused", self.plan()["schedules"][0], "only the tick's line pauses a job")

    def test_pause_writes_its_line_which_is_the_pause(self):
        p = self.plan({"choices": [{"choice_id": CHOICE, "choice": "pause_job", "target": "evening"}]})
        (chose,) = [a for a in p["actions"] if a["type"] == "choice"]
        actor = act.Actor(fx.cfg(), None, self.gh, "main")
        actor.choice(chose)
        ledger = next(str(e) for e in self.gh.log if e[0] == "comment" and "agent-choice" in str(e))
        self.assertIn("kind=pause_job repo=evening issue=0", ledger)
        self.assertEqual(actor.choice_outcomes, [{"choice_id": CHOICE, "state": "done", "line": "Paused: Morning won't run until you resume it."}])
        self.assertEqual(self.plan({"choices": [{"choice_id": CHOICE, "choice": "pause_job", "target": "nope"}]})["choice_outcomes"][0]["line"],
                         choices.LINES["job_gone"])

    def test_accept_and_decline_go_to_the_tracker_as_the_leads_decision(self):
        import test_ghost_tickets as gt
        cfg_ = config.parse(gt.TRACKER_BUSINESS)
        doc = {"choices": [{"choice_id": CHOICE, "choice": "decline", "target": "OPS-40", "brief": "Not now: after the release."}]}
        (chose,) = [a for a in self.plan(doc, cfg_)["actions"] if a["type"] == "choice"]
        self.assertEqual((chose["kind"], chose["project"], chose["line"]), ("decline", "OPS", "Declined: OPS-40 is cancelled with your reason."))
        actor = act.Actor(cfg_, None, self.gh, "main")
        actor.choice(chose)
        (update,) = actor.ticket_updates["plane"]
        self.assertEqual((update["item"], update["project"], update["intake"], update["state"], update["lane"]),
                         ("ref:OPS-40", "OPS", "decline", "group:cancelled", "none"))
        self.assertIn("Not now: after the release.", update["text"])
        self.assertEqual(actor.choice_outcomes[0]["state"], "tracker", "said only once the tracker answered")
        refused = self.plan({"choices": [{"choice_id": CHOICE, "choice": "accept", "target": "ELSE-4"}]}, cfg_)["choice_outcomes"]
        self.assertEqual(refused[0]["line"], choices.LINES["no_ticket"])


class TrackerSaysSo(unittest.TestCase):
    """An accept or a decline is said done only from the tracker's own answer,
    read back there: Plane answers a member's change of an intake item with
    200 and keeps it as it was."""

    def test_accept_and_decline_reach_the_broker_from_the_report_step(self):
        """The report step (`tickets_tick.report`) sends Act's updates as they
        are: a card's choice is `ref:<PROJ-n>` with `intake`, which its filter
        once left out, so no accept or decline ever reached the tracker."""
        import tickets_tick
        accept = trackers.update("ref:OPS-40", "OPS", "choice/cho_a", "Accepted by the owner from the Command Center.", (), "",
                                 lane="none", intake="accept")
        decline = trackers.update("ref:OPS-41", "OPS", "choice/cho_b", "Declined by the owner from the Command Center.", (), "group:cancelled",
                                  lane="none", intake="decline")
        kept = tickets_tick._updates([accept, decline])
        self.assertEqual([(u["item"], u["intake"]) for u in kept], [("ref:OPS-40", "accept"), ("ref:OPS-41", "decline")])
        # Still refused: an item in any other form, and a field the broker does not take.
        self.assertEqual(tickets_tick._updates([dict(accept, item="ref:ops-40"), dict(accept, item="OPS-40"), dict(accept, extra=1)]), [])

    def test_an_item_by_its_number_names_its_project_by_identifier(self):
        """2026-12-14: the old security cards' closing (`ref:<PROJ-n>` with the
        project's id) made the broker refuse the lead's decisions' whole batch
        (`plane_updates ... bad_request`), 10 updates holding 33 back. The tick
        leaves out such an update; the broker takes the identifier."""
        import tickets_tick
        with mock.patch.object(sys, "path", [os.path.join(os.path.dirname(HERE), "broker"), *sys.path]):
            import broker
        good = trackers.update("ref:ticket 1935", "BROMI", "secaccept/legacy", "Closed as declined.", (), "group:cancelled", lane="none", intake="decline")
        by_id = dict(good, project="ce90b454-1abd-4bcc-bc8d-878016e3545c")
        self.assertIsNotNone(broker.parse_plane_updates(json.dumps({"updates": [good]}).encode("ascii")))
        self.assertIsNone(broker.parse_plane_updates(json.dumps({"updates": [by_id]}).encode("ascii")), "the broker refuses the batch")
        self.assertEqual(tickets_tick._updates([by_id, good]), [good])

    def test_a_decline_carries_the_owners_reason_when_sent_and_when_sent_again(self):
        """docs/sessions.md: a decline reaches the tracker with the owner's
        reason as its comment, the first time (Act) and when a later tick
        asks the tracker again from the Choices ledger (the planner)."""
        self.assertEqual(choices.tracker_words("decline", "Out of scope for this quarter."),
                         "Declined by the owner from the Command Center: Out of scope for this quarter.")
        self.assertEqual(choices.tracker_words("decline", None), "Declined by the owner from the Command Center.")
        self.assertEqual(choices.tracker_words("accept", None), "Accepted by the owner from the Command Center.")
        self.assertEqual(choices.tracker_words("accept", "Smallest fix.", "vector"), "Accepted by VECTOR from the Command Center: Smallest fix.")
        self.assertEqual(choices.tracker_words("decline", "Not now.", "VECTOR, asked by Nick"),
                         "Declined by VECTOR, asked by Nick, from the Command Center: Not now.")

    def test_the_outcome_comes_from_the_trackers_answer(self):
        import tickets_tick
        planned = {"choice_id": CHOICE, "state": "tracker", "line": "Declined: OPS-40 is cancelled with your reason."}
        key = f"choice/{CHOICE}"
        for answer, state in (({"result": "posted", "intake": "ordinary", "state": "ok"}, "done"), ({"result": "posted", "intake": "ok"}, "done"),
                              ({"result": "present", "intake": "ok"}, "done"), ({"result": "posted", "intake": "not_taken"}, "refused"),
                              ({"result": "failed", "why": "no_item_for_key"}, "refused"), ({"result": "posted", "intake": "ok", "state": "failed_404"}, "refused")):
            said = tickets_tick.tracker_outcome(planned, {key: {"key": key, **answer}})
            self.assertEqual(said["state"], state, answer)
            if state == "refused":
                self.assertTrue(said["line"].startswith("Refused: the tracker did not take the change"), said)
        self.assertIn("project admin", tickets_tick.tracker_outcome(planned, {key: {"result": "posted", "intake": "not_taken"}})["line"])
        self.assertIsNone(tickets_tick.tracker_outcome(planned, {}), "no answer yet: said on a later tick, never guessed")
        for why in ("deadline", "tail_failed", "rate_limited", "no_answer:TimeoutError", "comment_502", "comment_429", "get_projects_503", "comment_0"):
            self.assertIsNone(tickets_tick.tracker_outcome(planned, {key: {"result": "failed", "why": why}}), f"{why}: sent again, not refused")
        for why in ("no_item_for_key", "comment_400", "comment_404", "no_token", ""):
            self.assertEqual(tickets_tick.tracker_outcome(planned, {key: {"result": "failed", "why": why}})["state"], "refused", why)

    def test_a_choice_already_written_down_is_asked_of_the_tracker_again(self):
        import test_ghost_tickets as gt
        gh = FakeGitHub()
        gh.add_repo("app")
        at = fx.ago(minutes=30)
        gh.state_issue("Choices", 30, [{"user": {"login": ACTIONS_BOT}, "created_at": at, "updated_at": at,
                                        "body": choices.comment(CHOICE, "decline", "OPS-40", 0, fx.TICK_RUN, None, "x", "Declined: OPS-40 is cancelled.")}])
        p = planner.build_plan(config.parse(gt.TRACKER_BUSINESS), gh, NOW, 2, (), choices={"choices": [{"choice_id": CHOICE, "choice": "decline", "target": "OPS-40"}]})
        self.assertEqual(p["choice_outcomes"][0]["state"], "tracker")
        (update,) = [u for u in p["plane_updates"] if u.get("intake") == "decline" and u["item"] == "ref:OPS-40"]
        # Asked again with the owner's reason from the ledger line ("x" here), never a generic line.
        self.assertEqual(update["text"], "Declined by the owner from the Command Center: x")

class ClosingACard(unittest.TestCase):
    """Closing a card (docs/sessions.md, "Closing a card"): a ghost's issue
    closed as the person said, with their reason; a tracker item closed
    through its tracker, said only from the tracker's answer."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def test_vectors_close_says_who_asked_it(self):
        """VECTOR's seat (the coordinator's, renamed in place 2026-12-12): its close reads "by VECTOR",
        with the person who asked when one did."""
        self.gh.add_issue("app", 7, labels=("agent-ready",))
        doc = {"choices": [{"choice_id": CHOICE, "choice": "close_done", "issue": "acme/app#7", "brief": "Shipped in lab-infra#489.",
                            "detail": {"by": "vector", "asked_by_name": "Nick"}}]}
        p = planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), choices=doc)
        (a,) = [a for a in p["actions"] if a["type"] == "choice"]
        self.assertEqual(a["by"], "VECTOR, asked by Nick")
        actor = act.Actor(fx.cfg(), self.gh, self.gh, "main")
        actor.choice(a)
        done = [e for e in self.gh.log if e[0] in ("comment", "close_issue")]
        self.assertIn("Closed as done by VECTOR, asked by Nick, from a card: Shipped in lab-infra#489.", str(done[1]))
        self.assertEqual(choices.close_words("close_done", "x", "vector"), "Closed as done by VECTOR from a card: x")
        self.assertEqual(choices.close_detail({"by": "vector", "asked_by_name": "<b>"}), {"by": "vector"}, "a name held to its shape")

    def test_a_ghosts_issue_is_closed_with_the_reason(self):
        self.gh.add_issue("app", 7, labels=("agent-ready",))
        doc = {"choices": [{"choice_id": CHOICE, "choice": "close_done", "issue": "acme/app#7", "brief": "Shipped in lab-infra#489.",
                            "detail": {"by": "coordinator"}}]}
        p = planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), choices=doc)
        (a,) = [a for a in p["actions"] if a["type"] == "choice"]
        self.assertEqual((a["repo"], a["issue"], a["kind"], a["by"]), ("app", 7, "close_done", "coordinator"))
        self.assertIn("app", p["write_repos"])
        actor = act.Actor(fx.cfg(), self.gh, self.gh, "main")
        actor.choice(a)
        done = [e for e in self.gh.log if e[0] in ("comment", "close_issue")]
        self.assertIn("agent-choice", str(done[0]), "the ledger line first")
        self.assertIn("Closed as done by a session using VECTOR's account from a card: Shipped in lab-infra#489.", str(done[1]))
        self.assertEqual(done[2][0], "close_issue")
        self.assertIn("completed", str(done[2]))
        self.assertEqual(actor.choice_outcomes, [{"choice_id": CHOICE, "state": "done", "line": "Closed as done: app#7."}])
        self.gh.log.clear()
        actor.choice(dict(a, kind="close_not_planned", by=""))
        self.assertIn("not_planned", str([e for e in self.gh.log if e[0] == "close_issue"]))
        self.assertIn("Closed as not planned by an owner from a card", str(self.gh.log))

    def test_an_issue_closed_already_is_refused(self):
        doc = {"choices": [{"choice_id": CHOICE, "choice": "close_not_planned", "issue": "acme/app#99", "brief": "x"}]}
        p = planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), choices=doc)
        self.assertEqual(p["choice_outcomes"], [{"choice_id": CHOICE, "state": "refused", "line": choices.LINES["closed"]}])

    def test_a_tracker_item_closes_through_its_tracker(self):
        import test_ghost_tickets as gt
        cfg_ = config.parse(gt.TRACKER_BUSINESS)
        doc = {"choices": [{"choice_id": CHOICE, "choice": "close_not_planned", "target": "OPS-41", "brief": "Superseded by OPS-50.",
                            "detail": {"by": "coordinator", "tracker": "plane", "item": "a" * 8}}]}
        p = planner.build_plan(cfg_, self.gh, NOW, 2, (), choices=doc)
        (chose,) = [a for a in p["actions"] if a["type"] == "choice"]
        self.assertNotIn(self.gh.repos[0]["name"], p["write_repos"], "a tracker item writes to no repository")
        self.assertEqual((chose["kind"], chose["project"], chose["tracker"], chose["line"]),
                         ("close_not_planned", "OPS", "plane", "Closed as not planned: OPS-41."))
        actor = act.Actor(cfg_, None, self.gh, "main")
        actor.choice(chose)
        (update,) = actor.ticket_updates["plane"]
        self.assertEqual((update["item"], update["project"], update["key"], update["state"], update["lane"]),
                         ("ref:OPS-41", "OPS", f"choice/{CHOICE}", "group:cancelled", "none"))
        self.assertNotIn("intake", update)
        self.assertEqual(update["text"], "Closed as not planned by a session using VECTOR's account from a card: Superseded by OPS-50.")
        self.assertEqual(actor.choice_outcomes[0]["state"], "tracker", "said only once the tracker answered")
        import tickets_tick
        self.assertEqual(tickets_tick._updates([update]), [update], "the report step sends it as it is")
        # Done: the completed group. Linear: by the item's own id, no lane.
        done = choices.close_update("linear", "ENG-3", "0b1c2d3e-0000-4000-8000-000000000001", "ENG", CHOICE, "close_done", "Shipped.", None, "")
        self.assertEqual((done["item"], done["state"], done.get("lane")), ("0b1c2d3e-0000-4000-8000-000000000001", "group:completed", None))
        self.assertEqual(done["text"], "Closed as done by an owner from a card: Shipped.")

    def test_a_tracker_item_with_no_tracker_or_project_is_refused(self):
        import test_ghost_tickets as gt
        cfg_ = config.parse(gt.TRACKER_BUSINESS)
        for detail in ({"tracker": "plane", "item": "a" * 8}, {}, {"tracker": "jira", "item": "a"}):
            target = "ELSE-4" if detail else "OPS-41"
            doc = {"choices": [{"choice_id": CHOICE, "choice": "close_done", "target": target, "brief": "x", "detail": detail}]}
            p = planner.build_plan(cfg_, self.gh, NOW, 2, (), choices=doc)
            self.assertEqual(p["choice_outcomes"], [{"choice_id": CHOICE, "state": "refused", "line": choices.LINES["no_ticket"]}], detail)

    def test_a_close_already_written_down_is_asked_of_the_tracker_again(self):
        import test_ghost_tickets as gt
        at = fx.ago(minutes=30)
        self.gh.state_issue("Choices", 30, [{"user": {"login": ACTIONS_BOT}, "created_at": at, "updated_at": at,
                                             "body": choices.comment(CHOICE, "close_done", "OPS-41", 0, fx.TICK_RUN, None, "Shipped.",
                                                                     "Closed as done: OPS-41.")}])
        doc = {"choices": [{"choice_id": CHOICE, "choice": "close_done", "target": "OPS-41", "brief": "Shipped.",
                            "detail": {"tracker": "plane", "item": "a" * 8}}]}
        p = planner.build_plan(config.parse(gt.TRACKER_BUSINESS), self.gh, NOW, 2, (), choices=doc)
        self.assertFalse([a for a in p["actions"] if a["type"] == "choice"])
        self.assertEqual(p["choice_outcomes"], [{"choice_id": CHOICE, "state": "tracker", "line": "Closed as done: OPS-41."}])
        (update,) = [u for u in p["plane_updates"] if u["key"] == f"choice/{CHOICE}"]
        self.assertEqual((update["item"], update["state"], update["text"]), ("ref:OPS-41", "group:completed", "Closed as done by an owner from a card: Shipped."))

    def test_the_queued_close_keeps_only_its_detail(self):
        (found,) = choices.parse({"choices": [{"choice_id": CHOICE, "choice": "close_done", "target": "OPS-41",
                                               "detail": {"by": "coordinator", "tracker": "plane", "item": "a" * 8, "extra": "x"}}]})
        self.assertEqual(found["detail"], {"by": "coordinator", "tracker": "plane", "item": "a" * 8})
        self.assertEqual(choices.close_detail({"by": "owner", "tracker": "plane", "item": "bad id!"}), {})


import test_plane as tp  # noqa: E402  (after its own helpers above)


class ClosingStartsNothing(tp.Base):
    """A tracker item in progress whose copy waits with the start label, closed from its card. The tick decides its starts
    before it carries a choice out, and the copy closes a tick after its item: no plan in between starts it once more."""

    REF, ITEM = "ACME-7", tp.uid(7)

    def setUp(self):
        super().setUp()
        self.ledger(tp.ledger_line())
        self.mirror()

    def close(self, kind="close_done"):
        return {"choices": [{"choice_id": CHOICE, "choice": kind, "target": self.REF, "brief": "It is on main.",
                             "detail": {"by": "coordinator", "tracker": "plane", "item": self.ITEM}}]}

    def written(self, **ago):
        at = fx.ago(**ago)
        self.gh.state_issue("Choices", 30, [{"user": {"login": ACTIONS_BOT}, "created_at": at, "updated_at": at,
                                             "body": choices.comment(CHOICE, "close_done", self.REF, 0, fx.TICK_RUN, None, "It is on main.",
                                                                     "Closed as done: ACME-7.")}])

    def pass_(self, choice=None, closed=False):
        """A plan: {starts, waits, closes, updates of the item, outcomes, choices carried out}."""
        doc = tp.document()
        if closed:
            doc["keep"] = True
            doc["projects"][0]["keep"] = {"cards": [], "closed": [{"id": self.ITEM, "ref": self.REF, "group": "completed", "updated_at": fx.ago(minutes=5)}]}
        p = planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=doc, choices=choice)
        kinds = lambda kind: [a for a in p["actions"] if a["type"] == kind]  # noqa: E731
        return {"starts": [(a["repo"], a["issue"]) for a in kinds("work")], "waits": [w["why"] for w in p["waiting"] if w["number"] == 501],
                "closes": [(a["repo"], a["issue"], a["reason"]) for a in kinds("close_mirror")], "chosen": [a.get("target") for a in kinds("choice")],
                "said": [(u["key"], u["state"]) for u in p["plane_updates"] if u["item"] in (self.ITEM, f"ref:{self.REF}")], "outcomes": p["choice_outcomes"]}

    def test_from_the_close_to_the_closed_copy_no_plan_starts_it(self):
        self.assertEqual(self.pass_()["starts"], [("app", 501)], "without the close it is next")
        first = self.pass_(self.close())
        self.assertEqual((first["starts"], first["chosen"], first["outcomes"]), ([], [self.REF], []), "the plan that carries the close out")
        self.assertIn("nothing starts on it, and this ticket closes with it", first["waits"][0])
        self.assertEqual(first["said"], [], "no \"picked up\" or \"in review\" beside the close: sent after it, that would reopen the item")
        # Its line is written; the tracker did not answer yet, or this tick's list of its items is older than the close.
        self.written(minutes=5)
        again = self.pass_(self.close())
        self.assertEqual((again["starts"], again["said"]), ([], [(f"choice/{CHOICE}", "group:completed")]))
        late = self.pass_()
        self.assertEqual((late["starts"], late["said"], late["closes"]), ([], [], []), "told, and the list still has it open")
        done = self.pass_(closed=True)
        self.assertEqual((done["starts"], done["closes"], done["said"]), ([], [("app", 501, "completed")], []), "the GitHub issue closes with it, as today")

    def test_an_item_the_tracker_lists_closed_is_not_started_before_its_copy_closes(self):
        self.written(hours=30)
        found = self.pass_(closed=True)
        self.assertEqual((found["starts"], found["closes"]), ([], [("app", 501, "completed")]))

    def test_a_close_the_tracker_did_not_take_holds_nothing_for_good(self):
        self.written(minutes=61)
        self.assertEqual(self.pass_()["starts"], [("app", 501)], "an hour later it is still open there: its work goes on")

    def test_an_item_filed_again_after_its_close_starts(self):
        self.written(minutes=50)
        self.ledger(tp.ledger_line(), dict(tp.ledger_line(), created_at=fx.ago(minutes=20), updated_at=fx.ago(minutes=20)))
        self.assertEqual(self.pass_()["starts"], [("app", 501)])

    def test_a_run_that_started_meanwhile_refuses_the_close(self):
        self.gh.runs = [fx.run("work app#501 new a1")]
        found = self.pass_(self.close())
        self.assertEqual((found["chosen"], found["outcomes"]),
                         ([], [{"choice_id": CHOICE, "state": "refused", "line": "Refused: a ghost started on ACME-7 meanwhile (app#501); stop it first."}]))

    def test_its_pull_requests_get_no_fix_round_either(self):
        self.gh.add_pull("app", 13, 501)
        self.gh.checks[("app", fx.SHA)] = [fx.check()]
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 501, fx.SHA, "request_changes", "medium")])
        self.assertEqual(self.pass_()["starts"], [("app", 501)], "without the close")
        self.assertEqual(self.pass_(self.close())["starts"], [])

    def test_a_ghosts_own_issue_closed_from_its_card_does_not_start_either(self):
        self.assertEqual(self.pass_(queued("close_done", issue="acme/app#501", brief="It is on main."))["starts"], [])
        self.assertEqual(self.pass_(queued("close_done", issue="acme/app#502", brief="It is on main."))["starts"], [("app", 501)], "another's close")


if __name__ == "__main__":
    unittest.main()
