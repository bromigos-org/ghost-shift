"""A person's choice on a card, carried out by the tick (docs/sessions.md,
"Choices"; agentlib/choices.py): decided by the planner, carried out by Act
after its Choices ledger line, and told back to the store. And the trust
change it makes: the bot's start label counts for an issue only with such a
line, written by the tick. No network.

    python3 -m unittest discover -s tests -v
"""

import unittest

import fake_github as fx
from fake_github import BOT, NOW, FakeGitHub

import act
from agentlib import choices, config, planner, trackers
from agentlib.github import ACTIONS_BOT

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

    def test_a_decline_carries_the_owners_reason_when_sent_and_when_sent_again(self):
        """docs/sessions.md: a decline reaches the tracker with the owner's
        reason as its comment, the first time (Act) and when a later tick
        asks the tracker again from the Choices ledger (the planner)."""
        self.assertEqual(choices.tracker_words("decline", "Out of scope for this quarter."),
                         "Declined by the owner from the Command Center: Out of scope for this quarter.")
        self.assertEqual(choices.tracker_words("decline", None), "Declined by the owner from the Command Center.")
        self.assertEqual(choices.tracker_words("accept", "ignored"), "Accepted by the owner from the Command Center.")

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

if __name__ == "__main__":
    unittest.main()
