"""Tickets the engine stopped by a fault of its own that is mended (agentlib/ownstops.py): which stops those are, what the
tick does with them (unstickplan `free_own_stops`), what Act does, and what the next writer is told."""

import json
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

import act
import work
from agentlib import backoff, config, effectivescope, handoffnote, markers, ownstops, planner, policy, sessions, task, unstick

import test_act_and_work as aw
import test_unstick as tu

APP = "q[bot]"
QUEUE = "a commit is not authored and committed as the agent's bot identity (it says author {}, committer {})".format(
    work.inert_identity(f"{fx.BOT}\x001+{fx.BOT}@users.noreply.github.com"), work.inert_identity("merge queue\x00merge-queue@example.invalid"))
MAINS = "a commit is not authored and committed as the agent's bot identity (it says author {}, committer {})".format(
    work.inert_identity("somebody\x00somebody@example.org"), work.inert_identity("GitHub\x00noreply@github.com"))
REWRITTEN = "the branch was rewritten: it no longer contains the commit the run started from"
ELSEWHERE = "the branch brings in commits that do not descend from the commit the run started from"
MOVED = "agent/issue-12 moved on the remote while the agent worked; this push would not be a fast-forward"
CANNOT = "no pull request (the agent said it cannot be done honestly as asked; its reason is in the comment above)"


def refused(why: str) -> dict:
    return {"stop": "checks", "ended": f"no pull request (the agent's commits were not published: {why})"}


BLOCKED = {"stop": "blocked", "ended": CANNOT}


class Known(unittest.TestCase):
    def test_each_refusal_by_the_engines_own_words(self):
        for why, cause in ((QUEUE, "queue"), (MAINS, "depth"), (REWRITTEN, "depth"), (ELSEWHERE, "depth"), (ELSEWHERE + ". The run started from 0123456789ab; not descending from it: 89abcdef0123 (parents 0123 4567; "
                                                         "not made by the workspace keeper)", "depth"), (MOVED, "moved"), ("no new commits", ""),
                           (QUEUE.replace("merge queue <", "Somebody <"), ""), ("it changes scripts/x.py: " + REWRITTEN, "")):
            with self.subTest(why=why):
                self.assertEqual(ownstops.cause(refused(why)), cause)
        self.assertEqual(ownstops.cause({**refused(REWRITTEN), "stop": "blocked"}), "")
        self.assertEqual(ownstops.cause({"stop": "checks", "ended": "", "ghost": {"dead_ends": [refused(QUEUE)["ended"]]}}), "", "a ghost's words are no record")

    def test_the_words_are_the_checks_own(self):
        with open(work.__file__, encoding="utf-8") as handle:
            source = handle.read()
        for words in (REWRITTEN, ELSEWHERE, "moved on the remote while the agent worked; this push would not be a fast-forward", "a commit is not authored and committed as the agent's bot identity "):
            self.assertIn(words, source)

    def test_only_the_last_thing_the_engine_said(self):
        self.assertEqual(ownstops.stopped_by([refused(QUEUE), BLOCKED, BLOCKED])[0], "queue", "those runs began on the same commits")
        for notes in ([], [BLOCKED], [refused(QUEUE), refused("no new commits")], [refused(QUEUE), {"stop": "review", "ended": "changes asked for"}, BLOCKED],
                      [refused(REWRITTEN), BLOCKED], [refused(QUEUE), {"ended": "handed to the lab forge"}, BLOCKED]):
            with self.subTest(notes=notes):
                self.assertEqual(ownstops.stopped_by(notes), ("", None))
        self.assertEqual(ownstops.lost([refused(QUEUE), refused(ELSEWHERE), refused(MOVED), BLOCKED]), 2)


class Planned(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.cfg = config.parse(fx.BUSINESS + f'merge_queue:\n  app: "{APP}"\n')
        self.ticket()

    def ticket(self, label="blocked", by=fx.BOT, body="The parser drops a file's last line.", notes=((3, QUEUE), (1, None))):
        """#12, stopped an hour ago; `notes`: (hours ago, the engine's refusal, or None where the ghost said it cannot)."""
        self.gh.items["app"] = [dict(fx.issue(12, (self.cfg.label("ready"), self.cfg.label(label)), user=fx.OWNER), body=body)]
        self.gh.events[("app", 12)] = [fx.labeled(self.cfg.label("ready"), fx.OWNER, fx.ago(hours=9)), fx.labeled(self.cfg.label(label), by, fx.ago(hours=1))]
        self.gh.comment_map[("app", 12)] = [fx.comment(f"{unstick.BLOCKED_WORDS}, and why:\n\n> The branch can't be published.", user=fx.BOT, at=fx.ago(hours=1))]
        self.noted(notes)

    def noted(self, notes):
        lines = []
        for hours, why in notes:
            end = BLOCKED if why is None else refused(why)
            note = handoffnote.note("app#12: a ticket", end["ended"], "kept", 70 + hours, NOW - timedelta(hours=hours), None, "none", stop=end["stop"], state="failed")
            lines.append(fx.comment(handoffnote.comment("app", 12, "d" * 32, note), user=ACTIONS_BOT, at=fx.ago(hours=hours)))
        self.gh.state_issue("Reviews", 2, lines)

    def plan(self):
        mine = {"policy": tu.pol(tu.LADDER), "autostart": True}
        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), ghost_policy=mine, lead={"requests": [], **mine})

    def freed(self):
        return [a for a in self.plan()["actions"] if a["type"] == "unstick" and a["move"] == "freed"]

    def test_it_starts_again_as_it_is(self):
        for label, notes in (("blocked", ((3, QUEUE), (1, None))), ("blocked", ((1, REWRITTEN),)), ("stuck", ((4, ELSEWHERE), (2, ELSEWHERE)))):
            with self.subTest(label=label, notes=notes):
                self.ticket(label=label, notes=notes)
                if label == "stuck":
                    self.gh.comment_map[("app", 12)] = [fx.comment("Agents have been started on this issue 3 times since `agent-ready` went on.\n\nNeeds a person: do it by hand.",
                                                                   user=fx.BOT, at=fx.ago(hours=1))]
                p = self.plan()
                (move,) = [a for a in p["actions"] if a["type"] == "unstick"]
                self.assertEqual((move["move"], move["klass"], move["reset"], move["fields"]["done_when"]), ("freed", "own_stop", False, ""))
                self.assertIn("a fault of its own", move["line"])
                self.assertEqual(p["unstick_queue"], [], "nobody is asked about it")

    def test_once_ever(self):
        line = tu.ledger_line(klass="own_stop", move="freed", reset=False, at=fx.ago(days=20))
        for made in (line, {**line, "updated_at": fx.ago(hours=1)}):
            self.gh.state_issue("Unstick", 88, [made])
            self.assertEqual(self.freed(), [])
        self.gh.state_issue("Unstick", 88, [tu.ledger_line(move="narrow", klass="blocked", reset=False, at=fx.ago(hours=5))])
        self.assertEqual(len(self.freed()), 1, "a move of VECTOR's before it changes nothing")

    def test_what_else_holds_it_keeps_it_where_it_is(self):
        def person_set():
            self.ticket(by=fx.OWNER)

        def set_before():
            self.gh.events[("app", 12)][1]["created_at"] = fx.ago(hours=5)

        def person_said():
            self.gh.comment_map[("app", 12)].append(fx.comment("Leave this until Monday.", user=fx.OWNER, at=fx.ago(minutes=20)))

        def waits():
            self.ticket(body="Text.\n\nwaits-on: issue app#99 closed\n")
            self.gh.items["app"].append(fx.issue(99, (), user=fx.OWNER))

        def other_refusal():
            self.noted(((3, QUEUE), (1, "it changes an existing test file")))

        def reviewed_since():
            self.ticket(label="stuck", notes=((3, QUEUE),))
            self.gh.comment_map[("app", 12)][0]["body"] = tu.CAP_STOP
            note = handoffnote.note("g", "the reviewer asked for changes", "kept", 90, NOW - timedelta(hours=2), None, "none", stop="review", state="failed")
            self.gh.state_issue("Reviews", 2, [*self.gh.comments(fx.ORG, fx.CONTROL, 2), fx.comment(handoffnote.comment("app", 12, "d" * 32, note), user=ACTIONS_BOT, at=fx.ago(hours=2))])

        def waits_in_the_lab():
            self.gh.items["app"][0]["labels"].append({"name": "agent-lab-pr"})

        for change in (person_set, set_before, person_said, waits, other_refusal, reviewed_since, waits_in_the_lab):
            with self.subTest(change.__name__):
                self.ticket()
                self.assertEqual(len(self.freed()), 1)
                change()
                self.assertEqual(self.freed(), [])

    def test_an_open_question_holds_it(self):
        self.ticket()
        parked = {"repo": "app", "issue": 12, "epoch": markers.epoch_of(NOW - timedelta(hours=9)), "attempt": 2, "run": 71, "question": 41, "at": NOW - timedelta(minutes=59)}
        for state, close, count in (("", False, 0), ("expired", False, 1), ("lead", False, 1), ("lead", True, 0)):      # the last: VECTOR answered to close the ticket
            with self.subTest(state=state, close=close), mock.patch.object(planner._Planner, "parked_asker", lambda self, line: line), \
                    mock.patch.object(planner.parking, "settled", lambda *_: state), mock.patch.object(planner._Planner, "load_ledgers", autospec=True,
                                                                                                      side_effect=self.with_parked(planner._Planner.load_ledgers, parked, close)):
                self.assertEqual(len(self.freed()), count)

    @staticmethod
    def with_parked(load, parked, close):
        def loaded(self, *args, **kw):
            answer = load(self, *args, **kw)
            self.parked_lines, self.questions = [parked], {41: {"run": 71, "state": "answered", "by": "lead", "kind": None, "at": None, "close": close}}
            return answer
        return loaded

    def test_a_branch_that_moved_counts_only_with_the_merge_queues_proof(self):
        self.ticket(notes=((3, MOVED), (1, None)))
        self.assertEqual(self.freed(), [])
        pull = fx.pull(40, 12, user=APP, sha="a" * 40)
        pull.update(state="closed", merged_at=None, closed_at=fx.ago(hours=6), labels=[{"name": "forge-shipped"}], body='<!-- forge-ship {"forge":5} -->')
        self.gh.branch_pulls[("app", "agent/issue-12")] = [pull]
        proof = {"base": "b" * 40, "forge": 5, "head": "c" * 40, "issue": 12, "sha": "a" * 40}
        words = [(APP, f"<!-- forge-ship-proof {json.dumps(proof)} -->"), (fx.BOT, "<!-- forge-shipped-back person=no -->\nNot merged as it is: failing checks.")]
        self.gh.comment_map[("app", 40)] = [dict(fx.comment(body, user=who, id=50 + n), node_id=f"IC_{n}") for n, (who, body) in enumerate(words)]
        self.assertEqual(len(self.freed()), 1)

    def test_one_that_cannot_be_read_waits_for_the_next_tick(self):
        with mock.patch.object(planner._Planner, "held_by_more", side_effect=fx.GitHubError(502, "GET", "events", "Bad Gateway")):
            p = self.plan()
        self.assertEqual([a for a in p["actions"] if a.get("move") == "freed"], [])
        self.assertTrue(any("the system's own fault" in w for w in p["warnings"]))

    def test_attempts_nobody_could_have_passed_dont_use_up_the_tickets_starts(self):
        """Six starts in a week hold a ticket for VECTOR to narrow (agentlib/backoff.py). Three of these six were lost to the fault."""
        self.ticket()
        self.gh.items["app"][0]["labels"] = [{"name": self.cfg.label("ready")}]
        self.gh.events[("app", 12)] = [fx.labeled(self.cfg.label("ready"), fx.OWNER, fx.ago(minutes=30))]
        for notes, held in (((), True), (((9, QUEUE), (7, QUEUE), (5, REWRITTEN)), False), (((9, MOVED), (7, None)), True)):
            with self.subTest(notes=notes), mock.patch.object(backoff, "spent", return_value=(6, 2)):
                self.noted(notes)
                self.assertEqual("cannot-pass" in {w["kind"] for w in self.plan()["waiting"]}, held)


class AConflictNobodySaw(unittest.TestCase):
    """Pull request #30 for ticket #12, stopped an hour ago as "no checks ever ran on it"."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.cfg = config.parse(fx.BUSINESS)
        self.gh.items["app"] = [fx.issue(12, (self.cfg.label("ready"),), user=fx.OWNER)]
        self.gh.events[("app", 12)] = [fx.labeled(self.cfg.label("ready"), fx.OWNER, fx.ago(hours=9))]
        self.pull = self.gh.add_pull("app", 30, 12, labels=("agent", self.cfg.label("stuck")), created=fx.ago(hours=8), mergeable=False)
        self.gh.checks[("app", "main")] = [fx.check("build")]
        self.gh.events[("app", 30)] = [fx.labeled(self.cfg.label("stuck"), fx.BOT, fx.ago(hours=1))]
        self.stop = fx.comment(f"Stopped again. Rung 3 of 4.\n\n{ownstops.NO_CHECKS}, although `main` has checks.\n\nNeeds a person: find out why.", user=fx.BOT, at=fx.ago(hours=1))
        self.gh.comment_map[("app", 30)] = [self.stop]

    def freed(self):
        return Planned.freed(self)

    plan = Planned.plan

    def test_it_goes_on_once(self):
        (move,) = self.freed()
        self.assertEqual((move["klass"], move["where"], move["pr"], move["number"], move["issue"], move["reset"]), ("own_stop", "pr", 30, 30, 12, False))
        self.assertIn("conflicts with the default branch", move["line"])
        self.gh.state_issue("Unstick", 88, [fx.comment(unstick.comment(("app", 12), "own_stop", "freed", False, "pr", 30, "", fx.TICK_RUN, move["fields"], None),
                                                       user=ACTIONS_BOT, at=fx.ago(minutes=10))])
        self.assertEqual(self.freed(), [])
        self.pull["labels"] = [{"name": "agent"}]
        self.gh.items["app"][-1]["labels"] = [{"name": "agent"}]
        (start,) = [a for a in self.plan()["actions"] if a["type"] == "work"]
        self.assertEqual((start["mode"], start["pr"], start["reason"]), ("fix", 30, "conflict"), "the label off, the rebase follows")

    def test_anything_else_keeps_it(self):
        def no_conflict():
            self.pull["mergeable"] = True

        def not_worked_out():
            self.pull["mergeable"] = None

        def checked_since():
            self.gh.checks[("app", self.pull["head"]["sha"])] = [fx.check("build")]

        def other_stop():
            self.gh.comment_map[("app", 30)].append(fx.comment(tu.PR_STOP, user=fx.BOT, at=fx.ago(minutes=50)))

        def person_said():
            self.gh.comment_map[("app", 30)].append(fx.comment("Leave this one.", user=fx.OWNER, at=fx.ago(minutes=20)))

        def person_set():
            self.gh.events[("app", 30)].append(fx.labeled(self.cfg.label("stuck"), fx.OWNER, fx.ago(minutes=30)))

        def anothers_words():
            self.stop["user"] = {"login": fx.OWNER}

        for change in (no_conflict, not_worked_out, checked_since, other_stop, person_said, person_set, anothers_words):
            with self.subTest(change=change.__name__), mock.patch.object(planner.time, "sleep"):
                self.setUp()
                change()
                self.assertEqual(self.freed(), [])


class RuledAndNotRead(unittest.TestCase):
    """Pull request #30, whose reviewer failed three times; VECTOR ruled two hours ago that it is reviewed again, and it was
    stopped again ten minutes later on the same three."""
    freed, plan = AConflictNobodySaw.freed, Planned.plan

    def setUp(self, tries=(30, 28, 26), ruled=2.0, klass="unreviewed", dead=()):
        AConflictNobodySaw.setUp(self)
        self.sha = self.pull["head"]["sha"]
        self.pull["mergeable"] = True
        self.gh.checks[("app", self.sha)] = [fx.check("build")]
        self.stop["body"] = f"{unstick.UNREVIEWED_WORDS}\nNo reviewer could give a verdict on {self.sha[:12]}: it failed 3 times."
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 12, self.sha, "unavailable", "unknown", engine="gate", error="engine", at=fx.ago(hours=h),
                                                     run=fx.register(950 + n, "review.yml", f"review app#30 {self.sha}")) for n, h in enumerate(tries)])
        self.gh.run_ledger(*[fx.review_started("app", 30, self.sha, at=fx.ago(hours=h)) for h in dead])
        if ruled:
            self.gh.state_issue("Unstick", 88, [tu.ledger_line(card="app#12", klass=klass, move="rule", reset=False, where="pr", pr=30, at=fx.ago(hours=ruled))])

    def test_its_review_starts(self):
        (move,) = self.freed()
        self.assertEqual((move["klass"], move["where"], move["pr"]), ("own_stop", "pr", 30))
        self.assertIn("ruled to be reviewed again", move["line"])
        self.pull["labels"] = [{"name": "agent"}]
        self.gh.items["app"][-1]["labels"] = [{"name": "agent"}]
        self.assertEqual([a["pr"] for a in self.plan()["actions"] if a["type"] == "review"], [30], "the label off, its review follows")

    def test_a_stop_that_was_right_stays(self):
        for name, more in (("read since", {"tries": (30, 28, 1.5)}), ("a run since", {"dead": (1.5,)}), ("never ruled", {"ruled": 0}), ("ruled after the stop", {"ruled": 0.5}),
                           ("another ruling", {"klass": "review_cap"})):
            with self.subTest(name=name):
                self.setUp(**more)
                self.assertEqual(self.freed(), [])


class Started(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(act.runtime, "now", return_value=NOW))      # a reader looks at this month and the last: the ledgers here are November's

    def test_act_writes_the_line_and_puts_the_start_label_on_again(self):
        acted = tu.Acted()
        actor, gh = acted.actor()
        item = dict(fx.issue(12, ("agent-ready", "agent-blocked"), user=fx.OWNER), body="Body text.")
        gh.items["app"] = [item]
        fields = {"why": "The check could not follow its commits back.", "done_when": "", "title": "", "task_card": "app#12", "task_at": markers.iso(NOW - timedelta(minutes=1)),
                  "task_hash": task.read(gh, fx.cfg(), "app", item, NOW).fingerprint}
        move = acted.move(move="freed", klass="own_stop", reset=False, request_id="", fields=fields, labels=["agent-ready", "agent-blocked"], line=unstick.words("freed", fields))
        with mock.patch.object(act.runtime, "now", return_value=NOW):
            actor.unstick(move)
        (line,) = unstick.lines([fx.comment(e[3], user=ACTIONS_BOT, at=fx.ago(minutes=1)) for e in gh.log if e[0] == "comment" and e[1] == fx.CONTROL], ACTIONS_BOT)
        self.assertEqual((line["move"], line["class"], line["reset"]), ("freed", "own_stop", False))
        self.assertIn(("add_labels", "app", 12, ("agent-ready",)), [entry[:4] for entry in gh.log])
        self.assertIn(("remove_label", "app", 12, "agent-blocked"), [entry[:4] for entry in gh.log])
        self.assertFalse(unstick.counts_as_restart(line), "the lead's moves are all left")
        self.assertIn("freed", effectivescope.KEEPS_ACCEPTANCE)
        self.assertIn("fault of its own", sessions.UNSTICK_WHAT["freed"])
        self.assertNotIn("freed", unstick.allowed(0, True, "blocked"), "never the lead's")
        self.assertNotIn("freed", policy.UNSTICK_MOVES)

    def told(self, *lines):
        control = FakeGitHub()
        control.state_issue("Unstick", 3, list(lines))
        return work.unstuck_words(control, fx.cfg(), dict(aw.NEW, issue=12))

    def test_a_pull_request_only_loses_its_stop_label(self):
        acted = tu.Acted()
        actor, gh = acted.actor()
        fields = {"why": "It conflicts.", "done_when": "", "title": "", "task_card": "app#12", "task_at": fx.ago(minutes=1),
                  "task_hash": task.read(gh, fx.cfg(), "app", gh.issue(fx.ORG, "app", 12), NOW).fingerprint}
        with mock.patch.object(act.runtime, "now", return_value=NOW):
            actor.unstick(acted.move(move="freed", klass="own_stop", reset=False, where="pr", pr=30, request_id="", fields=fields, labels=["agent-ready"], line=unstick.words("freed", fields)))
        wrote = [entry[:4] for entry in gh.log if entry[1] == "app"]
        self.assertEqual([(e[0], e[2]) for e in wrote], [("comment", 30), ("remove_label", 30)], wrote)
        self.assertEqual(self.told(tu.ledger_line(klass="own_stop", move="freed", reset=False, where="pr", pr=30, at=fx.ago(hours=1))), "", "no commit of it was refused")

    def test_a_ruling_older_than_the_last_review_is_said_to_be_older(self):
        """lab-infra#2078, 2026-12-25: "No findings exist" was still the order after a later review had found five."""
        ruled = tu.ledger_line(move="rule", at=fx.ago(hours=5), fields={"why": "No findings exist; the code stands as written.", "done_when": "", "title": ""})

        def told(*reviews):
            control = FakeGitHub()
            control.state_issue("Unstick", 3, [ruled])
            control.state_issue("Reviews", 4, list(reviews))
            return work.unstuck_words(control, fx.cfg(), dict(aw.NEW, issue=12))
        found = lambda hours, verdict="request_changes", risk="medium", issue=12, **over: fx.ledger("app", issue, "a" * 40, verdict, risk, reasons=("Handle it.",), at=fx.ago(hours=hours), **over)
        for name, reviews, older in (("no review", (), False), ("the review it ruled on", (found(6),), False), ("a later one with findings", (found(6), found(2)), True),
                                     ("a later one no reviewer answered", (found(6), found(2, "unavailable", "unknown", error="engine")), False),
                                     ("a later approval", (found(2, "approve", "low"),), False), ("another ticket's", (found(2, issue=13),), False)):
            with self.subTest(name):
                said = told(*reviews)
                self.assertIn("No findings exist; the code stands as written.", said, "its words are shown either way")
                self.assertEqual(("older than the last review" in said, "follow the ruling" in said), (older, not older))

    def test_the_next_writer_hears_it_beside_what_was_ruled_before(self):
        freed = tu.ledger_line(klass="own_stop", move="freed", reset=False, at=fx.ago(hours=1))
        ruled = tu.ledger_line(move="rule", at=fx.ago(hours=5))
        narrow = tu.ledger_line(move="narrow", at=fx.ago(hours=5))
        self.assertEqual(self.told(freed), work.FREED)
        self.assertEqual(self.told(narrow, freed), work.FREED)
        both = self.told(ruled, freed)
        self.assertTrue("ruled on the reviewer's last findings" in both and both.endswith(work.FREED))
        self.assertNotIn("fault of its own", self.told(freed, tu.ledger_line(move="rule", at=fx.ago(minutes=5))), "over with the next move")
        self.assertEqual(self.told(narrow), "")


if __name__ == "__main__":
    unittest.main()
