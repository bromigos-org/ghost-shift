"""The lead takes the coordinator's seat on stopped tickets (docs/lead.md,
"Moving stopped work on"; agentlib/unstick.py decides the words and the
ledger, agentlib/unstickplan.py checks the lead's moves in the planner,
act.py carries them out). Each case: the card before, the move, after."""

import json
from datetime import datetime, timedelta, timezone
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

from agentlib import feed, planner, policy as policies, sessions, unstick, unstickplan

import test_triage as tt

UNSTICK = """
unstick:
  enabled: true
  every_hours: 2
  per_tick: 2
  per_day: 5
  ladder: false
"""
# The VECTOR-move tests read the lead's own moves; the hand-off ladder (tests/test_ladder.py) takes these stops first when it is on.
LADDER = UNSTICK.replace("  ladder: false\n", "")
TITLE = "Keep the parser's last line when a file has no newline"
CAP_STOP = ("The reviewer has reviewed this ticket 6 times over all its attempts, which is the cap (`max_reviews_per_ticket` in business.yml). "
            "To give it more reviews, a person writes one line.\n\nNeeds a person: do it by hand, or make the issue clearer.")
DOWN_STOP = "The reviewer has turned down 2 attempts at this issue since `agent-ready` went on.\n\nNeeds a person: do it by hand."
PR_STOP = ("The agent has stopped on this pull request: the reviewer asked for changes, and the reviewer has turned it down 2 times.\n\n"
           "Needs a person: fix it by hand and remove the `agent-stuck` label.")


def pol(extra: str = UNSTICK):
    return tt.policy(lead=True, extra=extra)


def body(why="The finding is about the pull request's own text and every check is green; the code is right.", done="", title=""):
    return json.dumps({"why": why, "done_when": done, "title": title})


def request(card="app#12", move="rule", text=None, request_id="d" * 32, when=None):
    repo, issue = card.split("#")
    return {"request_id": request_id, "business": "acme", "kind": "unstick", "repo": "", "title": f"Stopped {card}: {TITLE}"[:120],
            "body": text if text is not None else body(), "paths": [], "size": 1,
            "source": {"intake_id": "e" * 32, "provenance": "lead_unstick", "quote": f"Stopped {card}"}, "agreement": "agreed",
            "decided_at": "2026-11-27T19:00:00Z", "target": "unstick", "key": unstick.key(repo, int(issue), when or unstick.window(NOW, 2)),
            "decision": move}


def ledger_line(card="app#12", klass="review_cap", move="rule", reset=True, where="issue", pr=0, at=None, refile=None, title="", id=1):
    repo, issue = card.split("#")
    # VECTOR's move: it carries the request it answered (the ladder's own rungs carry none).
    text = unstick.comment((repo, int(issue)), klass, move, reset, where, pr, f"{id:032x}", fx.TICK_RUN,
                           {"why": "The finding was about wording only.", "done_when": "", "title": title}, refile)
    return fx.comment(text, user=ACTIONS_BOT, at=at or fx.ago(hours=3), id=id)


class Words(unittest.TestCase):
    def test_narrow_request_retains_the_task_snapshot(self):
        from agentlib import groom
        data = json.loads(body(done="The parser test for a file without a final newline passes."))
        data.update(task_card="app#12", task_hash="a" * 32, task_at="2026-11-27T19:00:00Z")
        parsed, problem = unstick.parse_body("narrow", json.dumps(data), groom.done_shape)
        self.assertEqual(problem, "")
        self.assertEqual(parsed["task_hash"], "a" * 32)

    def test_the_class_of_a_stop(self):
        self.assertEqual([unstick.classify(t) for t in (CAP_STOP, DOWN_STOP, PR_STOP)], ["review_cap", "turned_down", "turned_down"])
        self.assertEqual(unstick.classify("Agents have been started on this issue 3 times since `agent-ready` went on"), "starts")
        self.assertEqual(unstick.classify("2 fix rounds and a clean restart did not make it green"), "checks")
        self.assertEqual(unstick.classify("Marked stuck by a person."), "", "a person's own stop is not the lead's")

    def test_a_line_reads_back_and_a_bad_one_is_never_written(self):
        (found,) = unstick.lines([ledger_line(refile="unstick/app/12", move="drop", reset=False, title="Keep the last line")], ACTIONS_BOT)
        self.assertEqual((found["card"], found["class"], found["move"], found["reset"], found["refile"]), ("app#12", "review_cap", "drop", False, "unstick/app/12"))
        with self.assertRaises(ValueError):
            unstick.comment(("app", 12), "review_cap", "drop", True, "issue", 0, "", 1, {}, None)   # a reset only with a restart
        edited = dict(ledger_line(), updated_at=fx.ago(hours=1))
        self.assertEqual(unstick.lines([edited], ACTIONS_BOT), [], "an edited line does not count")

    def test_what_the_lead_wrote_is_checked(self):
        from agentlib import groom
        self.assertEqual(unstick.parse_body("rule", body(), groom.done_shape)[1], "")
        snapshot = {"task_card": "app#12", "task_hash": "a" * 32, "task_at": "2026-11-27T19:00:00Z"}
        self.assertIn("Done when", unstick.parse_body("narrow", json.dumps(dict(json.loads(body()), **snapshot)), groom.done_shape)[1])
        ok, _ = unstick.parse_body("narrow", json.dumps(dict(json.loads(body(done="The parser test for a file without a final newline passes.")), **snapshot)), groom.done_shape)
        self.assertTrue(ok)
        self.assertIn("title", unstick.parse_body("drop", body(done="The parser test for a file without a final newline passes."), groom.done_shape)[1])
        self.assertIn("one object", unstick.parse_body("rule", "rule it", groom.done_shape)[1])
        follow, _ = unstick.parse_body("rule", body(done="The settings screen test for an empty name passes.", title="Check an empty name on settings"),
                                       groom.done_shape)
        self.assertEqual(follow["title"], "Check an empty name on settings", "a ruling may name a follow-up for what is out of scope")
        self.assertIn("names its title", unstick.parse_body("rule", body(done="The settings screen test for an empty name passes."), groom.done_shape)[1])
        self.assertEqual(unstick.allowed(True, True), ("drop",), "after one restart: only a drop")
        self.assertEqual(unstick.allowed(False, False), ("rule", "narrow", "drop"))

    def test_a_blocked_ticket_may_be_narrowed_once_more_and_then_only_dropped(self):
        """EXAMPLE-1243: a ticket the agent could not do honestly is reshaped
        rather than only dropped: after one restart `narrow` or `drop`, after
        a second only `drop`. Every other class stays drop-only after one."""
        self.assertEqual(unstick.allowed(False, True, "blocked"), ("rule", "narrow", "drop"))
        self.assertEqual(unstick.allowed(1, True, "blocked"), ("narrow", "drop"))
        self.assertEqual(unstick.allowed(True, True, "blocked"), ("narrow", "drop"), "True is one restart")
        self.assertEqual(unstick.allowed(unstick.BLOCKED_RESTARTS, True, "blocked"), ("drop",), "the cap: no third start")
        self.assertEqual(unstick.allowed(5, True, "blocked"), ("drop",))
        for klass in ("review_cap", "turned_down", "aged", "free_wait", "declined", "too_large"):
            self.assertEqual(unstick.allowed(1, True, klass), ("drop",), klass)

    def test_each_follow_up_has_its_own_key(self):
        self.assertEqual(unstick.refile_key("app", 12), "unstick/app/12")
        self.assertEqual(unstick.refile_key("app", 12, follow=True), "unstick/app/12/follow")
        self.assertEqual(unstick.refile_key("app", 12, follow=2), "unstick/app/12/follow2")


class Policy(unittest.TestCase):
    def test_off_unless_switched_on_and_strict(self):
        self.assertIsNone(policies.parse(tt.POLICY).unstick)
        self.assertEqual(pol().unstick, policies.Unstick(every_hours=2, per_tick=2, per_day=5, age_hours=6, ladder=False))
        self.assertTrue(pol(LADDER).unstick.ladder, "the hand-off ladder is on unless policy.yml says `ladder: false`")
        with self.assertRaises(policies.PolicyError):
            policies.parse(tt.POLICY + "unstick:\n  enabled: true\n  forever: yes\n")

    def test_the_request(self):
        self.assertEqual(policies.parse_request(request())["decision"], "rule")
        for bad in (dict(request(), decision="hold"), dict(request(), repo="app"), dict(request(), key="unstick/app#12/now"),
                    dict(request(), agreement="split")):
            with self.assertRaises(policies.RequestError, msg=bad):
                policies.parse_request(bad)


class RestartCutOff(unittest.TestCase):
    def test_the_cut_off_is_when_the_fixes_went_live(self):
        self.assertEqual(unstick.RESTARTS_COUNT_FROM, datetime(2026, 12, 2, 20, 59, tzinfo=timezone.utc))
        self.assertTrue(unstick.counts_as_restart({"move": "rule", "at": None}), "no time: counts (the safe side)")
        self.assertTrue(unstick.counts_as_restart({"move": "narrow", "at": unstick.RESTARTS_COUNT_FROM}))
        self.assertFalse(unstick.counts_as_restart({"move": "rule", "at": unstick.RESTARTS_COUNT_FROM - timedelta(minutes=1)}))
        self.assertFalse(unstick.counts_as_restart({"move": "drop", "at": unstick.RESTARTS_COUNT_FROM}))


class Planned(unittest.TestCase):
    def test_snapshot_drift_refuses_narrowing_before_an_action_is_created(self):
        self.stopped()
        card = self.plan()["unstick_queue"][0]
        fields = json.loads(body(done="The parser test for a file without a final newline passes."))
        fields.update({key: card[key] for key in unstick.TASK_FIELDS})
        sent = request(move="narrow", text=json.dumps(fields))
        self.assertEqual(len(self.moves(self.plan([sent]))), 1)
        self.gh.items["app"][0]["body"] += " A new owner requirement."
        self.assertEqual(self.moves(self.plan([sent])), [])

    def test_wrong_ticket_hash_and_invalid_cutoff_never_create_narrowing(self):
        self.stopped()
        card = self.plan()["unstick_queue"][0]
        fields = json.loads(body(done="The parser test for a file without a final newline passes."))
        fields.update({key: card[key] for key in unstick.TASK_FIELDS})
        for key, value in (("task_card", "other#12"), ("task_hash", "f" * 32), ("task_at", "not-time"),
                           ("task_at", fx.ago(days=2)), ("task_at", fx.ago(minutes=-1))):
            with self.subTest(key=key, value=value):
                sent = request(move="narrow", text=json.dumps(dict(fields, **{key: value})))
                self.assertEqual(self.moves(self.plan([sent])), [])

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.cfg = fx.cfg()
        # These tests' clock is in November 2026, before the restarts' cut-off
        # (unstick.RESTARTS_COUNT_FROM, tested on its own below): every line counts.
        early = mock.patch.object(unstick, "RESTARTS_COUNT_FROM", NOW - timedelta(days=30))
        early.start()
        self.addCleanup(early.stop)

    def stopped(self, number=12, stop=CAP_STOP, title=TITLE, body_text="The parser drops a file's last line."):
        labels = (self.cfg.label("ready"), self.cfg.label("stuck"))
        self.gh.items.setdefault("app", []).append(dict(fx.issue(number, labels, user=fx.OWNER, title=title), body=body_text))
        self.gh.comment_map[("app", number)] = [fx.comment(stop, user=fx.BOT, at=fx.ago(hours=5))]

    def ledger(self, *lines):
        self.gh.state_issue("Unstick", 88, lines)

    def plan(self, requests=(), policy=None):
        policy = policy or pol()
        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                  lead={"requests": list(requests), "policy": policy, "autostart": True})

    def moves(self, p):
        return [a for a in p["actions"] if a["type"] == "unstick"]

    def results(self, p):
        return {r["rule"] for r in p["lead_results"]}

    def test_a_stopped_ticket_is_offered_to_the_lead(self):
        self.stopped()
        p = self.plan()
        (entry,) = p["unstick_queue"]
        self.assertEqual((entry["card"], entry["class"], entry["moves"]), ("app#12", "review_cap", ["rule", "narrow", "drop"]))
        self.assertEqual(entry["writer"], "claude", "no GPT here (no work_gpt): the other writer is not offered")
        self.assertTrue(entry["stop"].startswith("The reviewer has reviewed this ticket 6 times"))
        self.assertEqual(p["unstick"]["day"], {"rule": 0, "narrow": 0, "writer": 0, "drop": 0, "open": 0, "again": 0, "builder": 0})
        self.assertEqual(self.plan(policy=tt.policy(lead=True))["unstick_queue"], [], "off without the block")

    def test_not_the_leads_a_persons_stop_the_owners_kind_or_parked(self):
        self.stopped(12, stop="Marked stuck on purpose.\n\nNeeds a person: look at it.")
        self.stopped(13, title="Choose the paid plan's prices")
        self.stopped(14, body_text="Fix it.\n\nwaits-on: date 2099-01-01")
        self.assertEqual(self.plan()["unstick_queue"], [])

    def test_rule_resets_the_review_count_once_and_starts_it_again(self):
        """Card before: stopped at its review cap. Move: VECTOR rules (a
        finding about the pull request's own text, every check green).
        After: the ruling on the ticket, the one reset, started again."""
        self.stopped()
        p = self.plan([request()])
        (move,) = self.moves(p)
        self.assertEqual((move["move"], move["reset"], move["where"], move["klass"]), ("rule", True, "issue", "review_cap"))
        self.assertTrue(move["line"].startswith("VECTOR ruled: The finding is about the pull request's own text"))
        self.assertIn("unstick.rule", self.results(p))
        self.assertIn("app", p["write_repos"], "the lead's move writes to the ticket's repository")
        self.assertEqual(p["unstick_queue"], [], "a card moved this tick is not offered again")
        self.assertEqual(p["unstick"]["day"]["rule"], 1)

    def test_a_finding_on_unchanged_code_is_ruled_out_of_scope_with_a_follow_up(self):
        """Card before: stopped on a finding about code the change did not
        touch. Move: rule it out of scope and name a follow-up. After: the
        ruling, the reset, and the follow-up filed as its own item."""
        self.stopped()
        text = body(why="The finding is on code this change did not touch; it is out of scope here and filed on its own.",
                    done="The settings screen test for an empty name passes.", title="Check an empty name on the settings screen")
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "ACME")):
            p = self.plan([request(text=text)])
        (move,) = self.moves(p)
        (item,) = [a for a in p["actions"] if a["type"] == "file_tracker_item"]
        self.assertEqual((move["move"], move["reset"], item["item"]["key"]), ("rule", True, "unstick/app/12/follow"))
        self.assertIn("filed as its own ticket", move["line"])

    def test_a_second_stop_after_the_leads_restart_is_a_drop(self):
        self.stopped()
        self.ledger(ledger_line())
        p = self.plan([request()])
        self.assertEqual((self.moves(p), self.results(p)), ([], {"unstick.not-allowed"}))
        self.assertEqual(p["unstick_queue"][0]["moves"], ["drop"])

    def test_a_restart_before_the_fixes_were_live_leaves_the_card_its_moves(self):
        """2 Dec 2026: VECTOR restarted a pull request and eight more before #788
        and #793 were live; each stopped again within the hour on the old
        counts, and was left drop-only. A restart line before
        RESTARTS_COUNT_FROM gives the card its moves back, and still counts
        for the one reset."""
        self.stopped()
        self.ledger(ledger_line(at=fx.ago(hours=3)))
        with mock.patch.object(unstick, "RESTARTS_COUNT_FROM", NOW - timedelta(hours=2)):
            p = self.plan()
            self.assertEqual(p["unstick_queue"][0]["moves"], ["rule", "narrow", "drop"], "restarted before the cut-off: a real try")
            planned = planner._Planner(self.cfg, self.gh, NOW, 2, (), ghost_policy={"policy": pol(), "autostart": True}, lead={"policy": pol()})
            planned.load_ledgers()
            self.assertIsNotNone(planned.unstick_reset_at("app", 12), "its one reset is still spent")
            moved = self.plan([request()])
            (move,) = self.moves(moved)
            self.assertEqual((move["move"], move["reset"]), ("rule", False), "restarted again, without a second reset")
        with mock.patch.object(unstick, "RESTARTS_COUNT_FROM", NOW - timedelta(hours=4)):
            self.assertEqual(self.plan()["unstick_queue"][0]["moves"], ["drop"], "restarted after the cut-off: only a drop")

    def test_a_restart_on_a_pull_request_counts_its_starts_from_then(self):
        """2 Dec 2026: VECTOR ruled on a pull request stopped at its
        fourth start, and the tick stopped it again ten minutes later on the
        starts its earlier attempts had used. Its starts now count from the
        lead's restart, as from a person taking the stuck label off."""
        self.gh.add_pull("app", 12, 7)
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready")]
        self.gh.checks[("app", fx.SHA)] = [fx.check("lint", conclusion="failure")]
        self.gh.run_ledger(*[fx.started("app", 7, mode="new" if n == 0 else "fix", at=fx.ago(minutes=50 - n)) for n in range(4)])
        p = self.plan()
        self.assertIn("started on it 4 times", [a for a in p["actions"] if a["type"] == "stuck"][0]["why"])
        self.ledger(ledger_line("app#7", klass="starts", move="rule", reset=False, where="pr", pr=12, at=fx.ago(minutes=20)))
        p = self.plan()
        self.assertEqual([a for a in p["actions"] if a["type"] == "stuck"], [], "not stopped again on the old starts")
        planned = planner._Planner(self.cfg, self.gh, NOW, 2, (), ghost_policy={"policy": pol(), "autostart": True}, lead={"policy": pol()})
        planned.load_ledgers()
        self.assertIsNotNone(planned.unstick_pr_restart("app", 7))
        self.assertIsNone(planned.unstick_pr_restart("app", 12), "only the ticket the line names")

    def test_the_leads_one_reset_counts_for_the_review_cap(self):
        self.stopped()
        self.ledger(ledger_line(at=fx.ago(hours=1)))
        with mock.patch.object(planner._Planner, "verdicts", return_value=[]):
            p = planner._Planner(self.cfg, self.gh, NOW, 2, (), ghost_policy={"policy": pol(), "autostart": True}, lead={"policy": pol()})
            p.load_ledgers()
            self.assertIsNotNone(p.unstick_reset_at("app", 12))
            self.assertTrue(p.label_counts("app", 12)(fx.BOT), "the Unstick line makes the bot's start label count")
            self.assertIsNone(p.unstick_reset_at("app", 13))

    def test_narrow_needs_a_done_when_and_a_pull_request_stop_comes_off_there(self):
        self.stopped(stop=DOWN_STOP)
        p = self.plan([request(move="narrow")])
        self.assertEqual((self.moves(p), self.results(p)), ([], {"unstick.refused"}))
        self.gh.items["app"] = []
        self.stopped()
        self.gh.items["app"][0]["labels"] = [{"name": self.cfg.label("ready")}]
        self.gh.comment_map[("app", 12)] = []
        pull = dict(fx.pull(40, 12, "app"), labels=[{"name": self.cfg.label("stuck")}], user={"login": fx.BOT})
        self.gh.items["app"].append(dict(fx.issue(40, (self.cfg.label("stuck"),), user=fx.BOT), pull_request={}))
        self.gh.pulls[("app", 40)] = pull
        self.gh.comment_map[("app", 40)] = [fx.comment(PR_STOP, user=fx.BOT, at=fx.ago(hours=5))]
        entry = self.plan()["unstick_queue"][0]
        text = json.dumps(dict(json.loads(body(done="The parser test for a file without a final newline passes.")),
                               **{key: entry[key] for key in unstick.TASK_FIELDS}))
        p = self.plan([request(move="narrow", text=text)])
        (move,) = self.moves(p)
        self.assertEqual((move["where"], move["pr"], move["klass"], move["reset"]), ("pr", 40, "turned_down", True))

    def test_drop_files_it_again_narrower_once_and_then_gives_up(self):
        """Card before: stopped twice. Move: drop. After: closed, a narrower
        item for the tracker; the re-filed one dropped again is closed and
        listed for the founders' brief, never filed a third time."""
        self.stopped()
        drop = body(done="The parser test for a file without a final newline passes.", title="Keep a file's last line in the parser")
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "ACME")):
            p = self.plan([request(move="drop", text=drop)])
        (move,) = self.moves(p)
        self.assertEqual((move["move"], move["refile"], move["gave_up"], move["reset"]), ("drop", "unstick/app/12", False, False))
        (item,) = [a for a in p["actions"] if a["type"] == "file_tracker_item"]
        self.assertIn("Re-filed by VECTOR from app#12", item["item"]["text"])
        self.gh.items["app"] = []
        self.stopped(13, body_text=item["item"]["text"])
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "ACME")):
            p = self.plan([request("app#13", move="drop", text=drop)])
        (move,) = self.moves(p)
        self.assertEqual((move["refile"], move["gave_up"]), (None, True))
        self.assertFalse([a for a in p["actions"] if a["type"] == "file_tracker_item"])
        self.assertIn("gave up", move["line"])

    def test_a_blocked_ticket_is_the_leads_to_answer_and_a_declined_one_only_rescoped_or_dropped(self):
        """Card before: the agent said it cannot do it honestly as asked (no
        question parked). Move offered: rule, narrow or drop, never another
        writer. After VECTOR declined what a parked run asked: narrow or drop."""
        self.gh.add_issue("app", 12, labels=(self.cfg.label("ready"), self.cfg.label("blocked")), labeled_at=fx.ago(hours=6))
        self.gh.comment_map[("app", 12)] = [fx.comment(unstick.BLOCKED_WORDS + ": the ticket asks for two parsers.", user=fx.BOT, at=fx.ago(hours=5))]
        p = self.plan()
        (entry,) = p["unstick_queue"]
        self.assertEqual((entry["class"], entry["moves"]), ("blocked", ["rule", "narrow", "drop"]))
        self.assertEqual(unstick.allowed(False, True, "declined"), ("narrow", "drop"))

    def test_a_blocked_ticket_restarted_once_is_narrowed_with_the_rest_its_own_ticket_and_then_only_dropped(self):
        """EXAMPLE-1243: 46 tickets blocked with "cannot be done honestly as
        asked". Card before: blocked again after VECTOR's ruling started it.
        Moves offered: `narrow` or `drop`. Move: narrow to the doable part,
        the rest named. After: the narrower "Done when", the rest filed as
        its own item with a key of its own (the split); blocked a third
        time, only `drop`."""
        self.gh.add_issue("app", 12, labels=(self.cfg.label("ready"), self.cfg.label("blocked")), labeled_at=fx.ago(hours=6))
        self.gh.comment_map[("app", 12)] = [fx.comment(unstick.BLOCKED_WORDS + ": the ticket asks for two parsers.", user=fx.BOT, at=fx.ago(hours=5))]
        self.gh.items["app"][0]["body"] = "Body text."
        self.ledger(ledger_line(klass="blocked", move="rule", reset=False, title="Check an empty name on settings", at=fx.ago(hours=8)))
        (entry,) = self.plan()["unstick_queue"]
        self.assertEqual((entry["class"], entry["moves"]), ("blocked", ["narrow", "drop"]))
        self.assertEqual(self.results(self.plan([request()])), {"unstick.not-allowed"}, "no second ruling")
        text = body(why="The agent can honestly do the line parser alone; the second parser is its own ticket.",
                    done="The parser test for a file without a final newline passes.", title="Add the second parser on its own")
        text = json.dumps(dict(json.loads(text), **{key: entry[key] for key in unstick.TASK_FIELDS}))
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "ACME")):
            p = self.plan([request(move="narrow", text=text)])
        (move,) = self.moves(p)
        self.assertEqual((move["move"], move["reset"], move["klass"]), ("narrow", False, "blocked"))
        self.assertIn("The rest is filed as its own ticket, \"Add the second parser on its own\"", move["line"])
        (item,) = [a for a in p["actions"] if a["type"] == "file_tracker_item"]
        self.assertEqual(item["item"]["key"], "unstick/app/12/follow2", "the first follow-up's key is the ruling's")
        self.assertIn("The rest of app#12", item["item"]["text"])
        self.assertIn("not this item's", item["item"]["text"], "the narrowed \"Done when\" is not the rest's")
        self.ledger(ledger_line(klass="blocked", move="rule", reset=False, at=fx.ago(hours=8), id=1),
                    ledger_line(klass="blocked", move="narrow", reset=False, at=fx.ago(hours=6), id=2))
        (entry,) = self.plan()["unstick_queue"]
        self.assertEqual(entry["moves"], ["drop"], "the cap: one restart through narrow, then only a drop")
        p = self.plan([request(move="narrow", text=text, request_id="f" * 32)])
        self.assertEqual((self.moves(p), self.results(p)), ([], {"unstick.not-allowed"}))

    def test_a_stop_no_class_takes_gets_a_mover_after_age_hours(self):
        """Card before: marked stuck on purpose, nothing has moved it for a
        day. After: offered to VECTOR as `aged` (rule, narrow or drop)."""
        self.stopped(stop="Marked stuck on purpose.\n\nNeeds a person: look at it.")
        self.assertEqual(self.plan()["unstick_queue"], [], "fresh: not yet")
        self.gh.items["app"][0]["updated_at"] = fx.ago(hours=8)
        (entry,) = self.plan()["unstick_queue"]
        self.assertEqual((entry["class"], entry["moves"]), ("aged", ["rule", "narrow", "drop"]))

    def test_a_card_that_waits_on_nobody_goes_to_vector_after_age_hours(self):
        """Card before: open, not stuck, waiting in a class no one has (the
        store says it waits on nobody: EXAMPLE-911). After `age_hours`
        unchanged: offered to VECTOR as `aged`, as a stop with no mover is."""
        self.gh.add_issue("app", 12, labels=(), labeled_at=fx.ago(days=1))
        self.gh.comment_map[("app", 12)] = []
        with mock.patch.object(planner._Planner, "unowned_waits", return_value={("app", 12)}):
            self.assertEqual(self.plan()["unstick_queue"], [], "fresh: not yet")
            self.gh.items["app"][0]["updated_at"] = fx.ago(hours=8)
            (entry,) = self.plan()["unstick_queue"]
        self.assertEqual((entry["card"], entry["class"], entry["moves"]), ("app#12", "aged", ["rule", "narrow", "drop"]))
        self.assertEqual(self.plan()["unstick_queue"], [], "a card someone has is not offered")
        p = planner._Planner(self.cfg, self.gh, NOW, 2, (), ghost_policy={"policy": pol(), "autostart": True}, lead={"policy": pol()})
        p.waiting = [{"repo": "app", "number": 12, "kind": "experiment", "why": "scored first"},
                     {"repo": "app", "number": 13, "kind": "queued", "why": "ready; no free work slot (2 of 2)"},
                     {"repo": "app", "number": 14, "kind": "ignored", "why": "not ours"}]
        self.assertEqual(p.unowned_waits(), {("app", 12)}, "only a wait of nobody's class, in a lane")

    def test_a_wait_no_one_in_the_system_owns_is_lifted_by_vectors_ruling(self):
        """Card before: "waits on: coordinator review-loop-fix", unchanged for
        a day. Move: VECTOR lifts the wait. After: it holds no more."""
        self.gh.add_issue("app", 12, labels=(self.cfg.label("ready"),), labeled_at=fx.ago(days=1))
        self.gh.items["app"][0].update(body="Fix the review loop.\n\nwaits-on: coordinator review-loop-fix", updated_at=fx.ago(hours=20))
        self.gh.comment_map[("app", 12)] = []
        (entry,) = self.plan()["unstick_queue"]
        self.assertEqual((entry["class"], entry["moves"]), ("free_wait", ["rule", "narrow", "drop"]))
        self.ledger(ledger_line(klass="free_wait", reset=False))
        p = planner._Planner(self.cfg, self.gh, NOW, 2, (), ghost_policy={"policy": pol(), "autostart": True}, lead={"policy": pol()})
        p.load_ledgers()
        self.assertEqual(p.own_waits(self.gh.items["app"][0]["body"], "app", 12), [], "lifted")
        self.assertEqual(len(p.own_waits(self.gh.items["app"][0]["body"], "app", 13)), 1, "only for that ticket")

    def test_an_unusual_day_is_a_notice_never_a_cap(self):
        self.ledger(*[ledger_line(f"app#{n}", at=fx.ago(hours=1), id=n) for n in range(10, 14)])
        p = self.plan()
        self.assertIn("near its allowance", p["unstick"]["notice"])
        self.assertTrue(any(w.startswith("unusual:") for w in p["warnings"]))

    def test_the_queue_turns_so_every_stopped_ticket_reaches_the_lead(self):
        for n in range(12, 20):
            self.stopped(n)
        seen = set()
        for minutes in range(0, 120, 10):
            p = planner.build_plan(self.cfg, self.gh, NOW + timedelta(minutes=minutes), 2, (), ghost_policy={"policy": pol(), "autostart": True},
                                   lead={"requests": [], "policy": pol(), "autostart": True})
            seen |= {e["card"] for e in p["unstick_queue"]}
        self.assertEqual(seen, {f"app#{n}" for n in range(12, 20)}, "in two hours every card was offered")

    def test_the_caps(self):
        for n in (12, 13, 14):
            self.stopped(n)
        p = self.plan([request(f"app#{n}", request_id=f"{n:032x}") for n in (12, 13, 14)])
        self.assertEqual(len(self.moves(p)), 2, "per_tick")
        self.assertEqual(len(p["lead_results"]), 2, "the third waits, unanswered")


class TooLarge(unittest.TestCase):
    """A run refused as too large for one change (brodec#510, #523, lab#419
    on 2 Dec 2026): before, a person split it. Card before: stuck, its run's
    record with the lines per file. Move: the size check cuts it by file area,
    in the order the parts land. After: the parts filed, the parent waits on
    them, no longer stuck. When it cannot be cut: VECTOR narrows or drops it."""

    RECORD = ("Agent run: result: too large: split the task (1,017 changed lines; the limit is 1,000).\n\n**Lines per file**\n\n"
              "| File | Lines |\n| --- | --- |\n| src/parser.py | 610 |\n| tests/fixtures/dump.json | 407 |\n\nNeeds a person: split it.")

    def setUp(self):
        import test_sizecheck as ts
        self.ts = ts
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.cfg = fx.cfg()
        self.gh.add_issue("app", 12, labels=(self.cfg.label("ready"), self.cfg.label("stuck")), labeled_at=fx.ago(hours=1))
        self.gh.comment_map[("app", 12)] = [fx.comment(self.RECORD, user=fx.BOT, at=fx.ago(minutes=30))]
        self.policy = tt.policy(lead=True, extra=UNSTICK + ts.SPLIT.format(per_tick=2, per_day=6))

    def plan(self, requests=()):
        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), ghost_policy={"policy": self.policy, "autostart": True},
                                  lead={"requests": list(requests), "policy": self.policy, "autostart": True})

    def test_the_size_check_cuts_it_and_the_parent_waits_unstuck(self):
        self.assertEqual(unstick.classify(self.RECORD), "too_large")
        p = self.plan()
        (asked,) = [e for e in p["size_queue"] if e["kind"] == "large"]
        self.assertTrue(asked["key"].startswith("large/app/12/"))
        self.assertIn("1,017 changed lines", asked["findings"][0])
        self.assertEqual(p["unstick_queue"], [], "the size check first: not the lead's yet")
        p = self.plan([self.ts.size_request(key=asked["key"])])
        (size,) = [a for a in p["actions"] if a["type"] == "size"]
        self.assertEqual((size["outcome"], size["unstuck"], size["unready"], len(size["block"]["children"])), ("split", True, True, 3))
        self.assertIn("too large for one change", size["block"]["children"][0]["start"])

    def test_when_it_cannot_be_cut_vector_narrows_or_drops_it(self):
        asked = self.plan()["size_queue"][0]
        self.gh.state_issue("Split", 91, [self.ts.split_line(made=asked["key"], outcome="person", rule="large.cannot", children=[])])
        p = self.plan()
        (entry,) = p["unstick_queue"]
        self.assertEqual((entry["class"], entry["moves"]), ("too_large", ["narrow", "drop"]))


class Acted(unittest.TestCase):
    def test_bound_narrowing_is_one_immutable_ledger_write_and_task_drift_writes_nothing(self):
        from agentlib import task
        import act
        for change in ("unchanged", "body", "authorized-comment", "card", "future", "stale", "read-failure"):
            with self.subTest(change=change):
                actor, gh = self.actor()
                item = fx.issue(12, ("agent-ready", "agent-stuck"), user=fx.OWNER)
                item["body"] = "Body text."
                gh.items["app"] = [item]
                cutoff = NOW - timedelta(minutes=1)
                fields = {"why": "Keep only the parser acceptance.", "done_when": "The parser's existing check passes.", "title": "",
                          "task_card": "app#12", "task_at": planner.markers.iso(cutoff),
                          "task_hash": task.read(gh, fx.cfg(), "app", item, cutoff).fingerprint}
                if change == "body":
                    item["body"] += " Added requirement."
                if change == "authorized-comment":
                    gh.opt_comments[("app", 12)] = [fx.opt_comment("agent-may-edit: scripts/new.py", created=fx.ago(seconds=10))]
                if change == "card":
                    fields["task_card"] = "other#12"
                if change == "future":
                    fields["task_at"] = fx.ago(minutes=-1)
                if change == "stale":
                    fields["task_at"] = fx.ago(days=2)
                action = self.move(move="narrow", fields=fields)
                with mock.patch.object(act.runtime, "now", return_value=NOW):
                    if change == "unchanged":
                        actor.unstick(action)
                    elif change == "read-failure":
                        with mock.patch.object(gh, "issue", side_effect=fx.GitHubError(503, "GET", "issue", "unavailable")):
                            with self.assertRaises(fx.GitHubError):
                                actor.unstick(action)
                    else:
                        with self.assertRaises(ValueError):
                            actor.unstick(action)
                writes = [entry for entry in gh.log if entry[0] == "comment" and entry[1] == fx.CONTROL]
                self.assertEqual(len(writes), 1 if change == "unchanged" else 0)
                if writes:
                    (line,) = unstick.lines([fx.comment(writes[0][3], user=ACTIONS_BOT)], ACTIONS_BOT)
                    self.assertEqual({key: line[key] for key in unstick.TASK_FIELDS}, {key: fields[key] for key in unstick.TASK_FIELDS})

    def actor(self):
        import act
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.state_issue("Unstick", 88, [])
        return act.Actor(fx.cfg(), gh, gh, "main"), gh

    def move(self, **over):
        cfg = fx.cfg()
        a = {"repo": "app", "issue": 12, "number": 12, "card": "app#12", "klass": "review_cap", "move": "rule", "reset": True, "where": "issue", "pr": 0,
             "request_id": "d" * 32, "fields": {"why": "Wording only; the code is right.", "done_when": "", "title": ""}, "refile": None, "gave_up": False,
             "writer": "", "labels": [cfg.label("ready"), cfg.label("stuck")], "line": "VECTOR ruled: Wording only; the code is right."}
        a.update(over)
        return a

    def test_the_line_first_then_started_again(self):
        actor, gh = self.actor()
        gh.items["app"] = [fx.issue(12, ("agent-ready", "agent-stuck"))]
        actor.unstick(self.move())
        kinds = [entry[:2] for entry in gh.log]
        self.assertLess(kinds.index(("comment", fx.CONTROL)), kinds.index(("add_labels", "app")), "the ledger line comes first")
        (written,) = unstick.lines([{"user": {"login": ACTIONS_BOT}, "body": e[3], "created_at": fx.ago(minutes=1)} for e in gh.log
                                    if e[0] == "comment" and e[1] == fx.CONTROL], ACTIONS_BOT)
        self.assertEqual((written["card"], written["move"], written["reset"]), ("app#12", "rule", True))
        self.assertIn(("add_labels", "app", 12, ("agent-ready",)), [entry[:4] for entry in gh.log])
        said = [e[3] for e in gh.log if e[0] == "comment" and e[1] == "app"]
        self.assertTrue(any("VECTOR's one reset" in s for s in said))

    def test_writer_labels_the_other_model_and_drop_closes(self):
        actor, gh = self.actor()
        gh.items["app"] = [fx.issue(12, ("agent-ready", "agent-stuck"))]
        actor.unstick(self.move(move="writer", writer="gpt"))
        self.assertIn(("add_labels", "app", 12, ("model:gpt",)), [entry[:4] for entry in gh.log])
        actor.unstick(self.move(move="drop", reset=False, line="VECTOR dropped this: no way to pass."))
        self.assertIn("close_issue", [entry[0] for entry in gh.log])


class Fed(unittest.TestCase):
    def test_a_protected_file_is_vectors_not_the_founders(self):
        """Decision 20261202-180000 (the owner: 14 "Needs you" cards, nearly all
        "a ghost needs <file> opened"): VECTOR opens it or re-scopes it."""
        f = feed._Feed.__new__(feed._Feed)
        f.plan, f.triage = {"unstick": {"day": {}}}, {"engine#665": {"lane": "coordinator", "why": "what went wrong is an engineering call"}}
        entry = {"repo": "engine", "issue": 665, "kind": "needs-file", "why": "scripts/agentlib/policy.py: a gated engine path",
                 "plain": "Needs a file opened.", "ask": {"choices": ["handoff", "retry"]}}
        f.decider(entry)
        self.assertEqual((entry["owner_level"], entry["triage_lane"]), (False, "lead"))
        self.assertTrue(entry["plain"].startswith("VECTOR is sorting this out. A ghost needs scripts/agentlib/policy.py opened"))
        self.assertEqual(entry["ask"]["choices"], ["retry"])

    def test_for_unstick_is_cleaned_and_only_with_the_block(self):
        f = feed._Feed.__new__(feed._Feed)
        f.now = NOW
        f.plan = {"unstick_queue": [{"key": unstick.key("app", 12, "20261127T18"), "card": "app#12", "class": "review_cap", "title": TITLE, "text": "x" * 5000,
                                     "stop": "s", "findings": ["f"] * 9, "reviews": {"used": 6, "cap": 6}, "starts": 2, "writer": "claude",
                                     "moves": ["rule", "hold"], "refiled": False}, {"key": "nope", "class": "review_cap"}]}
        (entry,) = f.for_unstick()
        self.assertEqual((len(entry["text"]), len(entry["findings"]), entry["moves"]), (1200, 6, ["rule"]))

    def test_for_unstick_carries_twelve(self):
        """EXAMPLE-1243: VECTOR was offered 4 stopped tickets a tick with 47
        blocked or stuck. The planner queues 12 of the 16 it reads, and the
        feed carries them all."""
        self.assertEqual((feed.FOR_UNSTICK, unstickplan.MAX_QUEUE, unstickplan.MAX_READS), (12, 12, 16))
        f = feed._Feed.__new__(feed._Feed)
        f.now = NOW
        f.plan = {"unstick_queue": [{"key": unstick.key("app", n, "20261127T18"), "card": f"app#{n}", "class": "review_cap", "title": TITLE, "text": "t",
                                     "stop": "s", "findings": [], "reviews": None, "starts": 1, "writer": "claude", "moves": ["rule"], "refiled": False}
                                    for n in range(1, 21)]}
        carried = f.for_unstick()
        self.assertEqual(len(carried), 12)
        self.assertEqual([e["card"] for e in carried], [f"app#{n}" for n in range(1, 13)], "in the planner's order")


class ToTheStore(unittest.TestCase):
    """Each move of the lead's on the ticket's own history: what VECTOR did
    and why, as a `decision.recorded` (the card says it, never "a person")."""

    def test_unstick_events(self):
        ctx = sessions.Context.__new__(sessions.Context)
        ctx.tenant = "bromigos"
        lines = [{"card": "app#12", "move": "rule", "reset": True, "why": "Wording only; the code stands.", "run": 7, "at": fx.ago(hours=1)},
                 {"card": "app#13", "move": "hold", "run": 7, "at": fx.ago(hours=1)}, {"card": "ACME-9", "move": "drop", "run": 7, "at": fx.ago(hours=1)}]
        with mock.patch.object(sessions.Context, "session", return_value={"id": "ses_x", "anchor": "github:1#12", "kind": "fleet_task"}), \
                mock.patch.object(sessions.Context, "common", return_value={"repo": "app", "issue": 12}):
            (event,) = sessions.unstick_events(ctx, lines)
        self.assertEqual((event["type"], event["actor"], event["source"]["adapter"]), ("decision.recorded", {"kind": "lead", "id": "lead"}, "keeper"))
        self.assertTrue(event["payload"]["what"].startswith("VECTOR ruled") and "one reset" in event["payload"]["what"])
        self.assertTrue(event["source"]["key"].startswith("keeper/app#12/7/"))
        import re
        self.assertTrue(re.fullmatch(r"keeper/([A-Za-z0-9._-]{1,100}#[0-9]{1,9}|[A-Z0-9]{1,12}-[0-9]{1,9})/([0-9]{1,15})/[0-9a-f]{64}", event["source"]["key"]),
                        "the store's keeper key")


if __name__ == "__main__":
    unittest.main()
