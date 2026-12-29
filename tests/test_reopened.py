"""A ticket the system closed or held, and somebody opened again: it goes
back to where it stood (agentlib/reopened.py; docs/how-it-works.md, "A ticket
opened again")."""

from __future__ import annotations

import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
import test_held_copies as copies
import test_sizecheck as ts
import test_triage as tt
import test_unstick as tu

import act
import plan as plan_script
from agentlib import choices, markers, reopened, trackerclose, unstick
from agentlib.github import GitHubError

READY, OWNER, BUILDER = "agent-ready", fx.OWNER, "a-builder"
CHOICE = "cho_" + "a" * 26
LAST_REASON = "Needs fixture access: the eight recorded outputs must be written anew, and no line opens them for this run."
UNTRIED = "The command asks the guard first, with all existing recorded outputs unchanged."


def event(kind, who, hours, name=""):
    return {"event": kind, "actor": {"login": who}, "created_at": fx.ago(hours=hours), **({"label": {"name": name}} if name else {})}


class Base(copies.Base):
    def policy(self):
        return tt.policy(lead=True, extra=ts.SPLIT.format(per_tick=2, per_day=6) + tu.UNSTICK)

    def again(self, *labels, who=BUILDER, by=fx.BOT, before=None, since=(), starter=OWNER, private=True, held=True, number=12, **over):
        """Labelled 9 hours ago, closed 3 hours ago, opened again 2 hours
        ago. `before`: what happened to its labels up to the close; else the
        check took the start label off, 4 hours ago, as a copy of #9."""
        self.gh.repos[0].update(private=private, visibility="private" if private else "public")
        before = [event("unlabeled", fx.BOT, 4, READY)] if before is None else before
        if held:
            self.lines.append(copies.held(number, 9, 4))
        return self.ticket(number, *labels, events=[event("labeled", starter, 9, READY), *before, event("closed", by, 3), event("reopened", who, 2), *since],
                           **{"state_reason": "reopened", **over})

    def moved(self, *lines):
        """VECTOR's moves, by the hours they are old: what makes the bot's own start label count."""
        self.gh.state_issue("Unstick", 88, [tu.ledger_line(klass="blocked", move="narrow", reset=False, at=fx.ago(hours=hours), id=at, fields={"why": "Narrower.", "done_when": done, "title": ""})
                                            for at, (hours, done) in enumerate(lines, 1)])

    def run_line(self, hours, id=1):
        return fx.comment(markers.run_marker("start", "app", 12, "20261127T110000Z", run=fx.TICK_RUN), user=fx.ACTIONS_BOT, at=fx.ago(hours=hours), id=id)

    def ordered(self, *lines):
        """Choices from the ticket's card: (what, by whom, hours ago)."""
        self.gh.state_issue("Choices", 89, [fx.comment(choices.comment(CHOICE[:-1] + "abcdef"[at - 5], kind, "app", 12, fx.TICK_RUN, None, "", "Done.", by=by), user=fx.ACTIONS_BOT, at=fx.ago(hours=hours), id=at)
                                            for at, (kind, by, hours) in enumerate(lines, 5)])

    def fresh(self):
        self.gh.items["app"], self.lines, self.gh.control_issues = [], [], []
        self.gh.events.clear()
        self.gh.comment_map.clear()

    def where(self, p=None):
        """Where #12 is after this tick: in the queue, on VECTOR's list, both or neither."""
        p = p or self.plan(policy=self.policy())
        return ["ready" for a in p["actions"] if a["type"] == "size_again" and a["number"] == 12] + ["VECTOR" for card in p["unstick_queue"] if card["card"] == "app#12"]


class WhereItStood(Base):
    def test_ready_before_the_check_held_it_is_ready_again(self):
        self.again("already-done", "for:coordinator")
        p = self.plan(policy=self.policy())
        (action,) = [a for a in p["actions"] if a["type"] == "size_again"]
        self.assertEqual((action["said"], action["lanes"]), (reopened.STARTED.format(who=BUILDER), ["already-done", "for:coordinator"]))
        self.assertEqual(self.where(p), ["ready"])
        self.assertIn("app", p["write_repos"])
        self.assertIn("Tickets opened again after the system closed them: 1; 1 started again, 0 wait for the next round's places, 0 on VECTOR's list.", p["groom_report"])
        self.assertEqual(plan_script.describe(action), "start it again: it was opened again after the system closed it")

    def test_ready_when_a_run_closed_it_as_done(self):
        """work.py puts the label for that on, takes the start label off and closes, in that order."""
        self.again(held=False, before=[event("labeled", fx.BOT, 3.02, "already-done"), event("unlabeled", fx.BOT, 3.01, READY)], starter=fx.BOT)
        self.moved((9.5, ""))
        self.gh.run_ledger(self.run_line(8))
        self.assertEqual(self.where(), ["ready"])

    def test_a_stop_before_the_close_is_vectors(self):
        """Stopped, or its label taken off by another step of the system: it was not ready, so opening it starts nothing."""
        for name, before, held in (("stuck", [event("labeled", fx.BOT, 5, "agent-stuck"), event("unlabeled", fx.BOT, 4, READY), event("unlabeled", fx.BOT, 2.5, "agent-stuck")], True),
                                   ("label off long before", [event("unlabeled", fx.BOT, 5, READY)], False)):
            with self.subTest(name):
                self.fresh()
                self.again(before=before, held=held, starter=fx.BOT)
                self.moved((9.5, ""))
                self.gh.run_ledger(self.run_line(8))
                self.assertEqual(self.where(), ["VECTOR"])

    def test_the_label_counts_already_or_it_is_vectors(self):
        """This rule vouches for no start: a label the bot may not put on starts nothing (planner `label_counts`)."""
        self.again(held=False, before=[event("labeled", fx.BOT, 3.02, "already-done"), event("unlabeled", fx.BOT, 3.01, READY)])
        self.assertEqual(self.where(), ["VECTOR"])

    def test_in_public_it_counts_who_opened_it(self):
        for who, want in ((OWNER, ["ready"]), (BUILDER, ["VECTOR"]), ("a-stranger", ["VECTOR"])):
            with self.subTest(who):
                self.fresh()
                self.again(who=who, private=False)
                self.assertEqual(self.where(), want)

    def test_no_more_than_there_is_room_for(self):
        self.slots = 1
        for number in (12, 13):
            self.again(number=number)
        p = self.plan(policy=self.policy())
        self.assertEqual(len([a for a in p["actions"] if a["type"] == "size_again"]), 1)
        self.assertIn("Tickets opened again after the system closed them: 2; 1 started again, 1 wait for the next round's places, 0 on VECTOR's list.", p["groom_report"])


class LeftAlone(Base):
    def test_what_an_owner_closed_stays_as_they_left_it(self):
        for name, over in {"by hand": {"by": OWNER}, "by hand, held before": {"by": OWNER, "held": True}, "another person, not held": {"by": "a-person", "held": False}}.items():
            with self.subTest(name):
                self.fresh()
                self.again(**over)
                self.assertEqual(self.where(), [])

    def test_nor_what_an_owner_closed_or_stopped_from_a_card(self):
        for kind in ("close_done", "close_not_planned", "stop", "pause", "drop"):
            for by, want in (("", []), ("vector", ["VECTOR"])):
                with self.subTest(kind, by=by):
                    self.fresh()
                    self.again()
                    self.ordered((kind, by, 3.1))
                    self.assertEqual(self.where(), want)

    def test_an_order_counts_from_the_last_start_until_it_is_taken_back(self):
        for name, who, lines, want in (("before its last start", BUILDER, [("stop", "", 10)], ["ready"]), ("taken back", BUILDER, [("pause", "", 3.5), ("resume", "", 3.2)], ["ready"]),
                                       ("stopped after an owner opened it", OWNER, [("stop", "", 1)], [])):
            with self.subTest(name):
                self.fresh()
                self.again(who=who)
                self.ordered(*lines)
                self.assertEqual(self.where(), want)

    def test_an_owner_who_opens_their_own_close_again_is_heard(self):
        self.again(by=OWNER, who=OWNER)
        self.assertEqual(self.where(), ["VECTOR"], "not ready by that alone")

    def test_one_that_something_has_or_that_moved_since(self):
        cases = {"a builder's": {"labels": ("agent-builder",)}, "an owner's": {"labels": ("needs-owner",)},
                 "a person's": {"assignees": [{"login": "a-person"}]},
                 "its label changed since": {"since": [event("labeled", fx.BOT, 1.5, READY), event("unlabeled", fx.BOT, 1, READY)]},
                 "a person took the label off": {"before": [event("unlabeled", "a-person", 4, READY)]},
                 "a run is on it": {"labels": ("agent-working",)}}
        for name, over in cases.items():
            with self.subTest(name):
                self.fresh()
                self.again(*over.pop("labels", ()), **over)
                self.assertEqual(self.where(), [])

    def test_a_stopped_one_is_the_stops(self):
        """Its own stop is what VECTOR reads, and nothing is said of the close."""
        self.again("agent-stuck")
        self.gh.comment_map[("app", 12)] = [fx.comment(tu.DOWN_STOP, user=fx.BOT, at=fx.ago(hours=1))]
        (card,) = self.plan(policy=self.policy())["unstick_queue"]
        self.assertNotIn("opened it again", card["stop"])

    def test_an_open_pull_request_has_it(self):
        self.again()
        with mock.patch.object(self.gh, "closing_pulls", return_value=[{"number": 40, "state": "open", "repo": "app"}]):
            self.assertEqual(self.where(), [])

    def test_never_a_ghosts_ticket(self):
        self.again(held=False)
        self.gh.events[("app", 12)] = [event("closed", fx.BOT, 3), event("reopened", BUILDER, 2)]
        self.assertEqual(self.where(), [])

    def test_a_history_that_cannot_be_read_decides_nothing(self):
        self.again()
        with mock.patch.object(self.gh, "issue_history", side_effect=GitHubError(502, "GET", "events", "Bad gateway")):
            p = self.plan(policy=self.policy())
        self.assertEqual(self.where(p), [])
        self.assertTrue(any("app#12" in w and "could not be read (502)" in w for w in p["warnings"]))


class AnOwnersReopening(Base):
    """Opening a closed ticket again is asking for it: no machine closes it then (docs/lead.md, "What a drop never closes")."""

    DROP = "Nobody needs this any more: the company decided to leave the parser as it is."

    def offered(self, *requests):
        """(#12's card, what became of the lead's drop, the closes this tick)."""
        p = self.plan(*requests, policy=self.policy())
        card = next((c for c in p["unstick_queue"] if c["card"] == "app#12"), None)
        return card, {r["rule"] for r in p["lead_results"]}, [a["move"] for a in p["actions"] if a["type"] == "unstick"]

    def drop(self):
        return tu.request(move="drop", text=tu.body(why=self.DROP, done="The parser test for a file without a final newline passes.", title="Test the parser with a file without a final newline"))

    def test_no_drop_is_offered_and_one_answered_anyway_is_refused(self):
        self.again(by=OWNER, who=OWNER)
        card, _rules, _moves = self.offered()
        self.assertNotIn("drop", card["moves"])
        self.assertIn("narrow", card["moves"])
        self.assertIn(f"It is never dropped: {reopened.BY_OWNER}.", card["stop"])
        self.assertEqual(self.offered(self.drop())[1:], ({"unstick.refused"}, []))

    def test_one_the_bot_or_another_person_opened_is_dropped_as_before(self):
        for who in (BUILDER, fx.BOT, "a-person"):
            with self.subTest(who):
                self.fresh()
                self.again(who=who, private=False, before=[event("unlabeled", fx.BOT, 5, READY)], held=False)
                self.assertIn("drop", self.offered()[0]["moves"])
                self.assertEqual(self.offered(self.drop())[1:], ({"unstick.drop"}, ["drop"]))

    def stopped_since(self, *turns, **over):
        """Opened again, started again since, and stopped."""
        self.again(READY, "agent-stuck", held=False, since=[event("labeled", fx.BOT, 1.5, READY), event("labeled", fx.BOT, 1, "agent-stuck"), *turns], **over)
        self.gh.comment_map[("app", 12)] = [fx.comment(tu.DOWN_STOP, user=fx.BOT, at=fx.ago(hours=1))]

    def test_it_holds_once_it_started_again_and_stopped(self):
        self.stopped_since(who=OWNER)
        self.assertNotIn("drop", self.offered()[0]["moves"])
        self.assertEqual(self.offered(self.drop())[1:], ({"unstick.refused"}, []))

    def test_until_it_is_closed_again(self):
        self.stopped_since(event("closed", OWNER, 0.8), event("reopened", BUILDER, 0.5), who=OWNER)
        self.assertIn("drop", self.offered()[0]["moves"])

    def test_the_labs_forge_is_asked_when_its_label_is_gone(self):
        for there, want in ((True, False), (False, True)):
            with self.subTest(there):
                self.fresh()
                self.stopped_since(who=OWNER, state_reason=None)
                with mock.patch.object(reopened.homes, "on_forge", return_value=there):
                    self.assertEqual("drop" in self.offered()[0]["moves"], want)

    def test_what_cannot_be_read_is_not_dropped_this_round(self):
        for name, broken in (("no answer", mock.Mock(side_effect=GitHubError(502, "GET", "events", "Bad gateway"))), ("no word of it", mock.Mock(return_value=[]))):
            with self.subTest(name):
                self.fresh()
                self.stopped_since(who=BUILDER)
                with mock.patch.object(self.gh, "issue_history", broken):
                    self.assertNotIn("drop", self.offered()[0]["moves"])
                    self.assertEqual(self.offered(self.drop())[1:], ({"unstick.refused"}, []))


class OnTheLabsForge(Base):
    """It doesn't say of an open ticket that it was opened again: the label the system closes with does."""

    def test_its_label_says_it(self):
        self.again("already-done", state_reason=None)
        self.ended(9, "completed")
        self.assertEqual(self.where(), ["ready"])

    def test_a_close_that_died_on_its_way_is_not_one(self):
        """The label is on and the close did not come: the held copies' rule finishes it, as before."""
        self.again("already-done", state_reason=None)
        self.gh.events[("app", 12)] = [event("labeled", OWNER, 9, READY), event("unlabeled", fx.BOT, 4, READY)]
        self.ended(9, "completed")
        self.assertEqual([a["type"] for a in self.plan(policy=self.policy())["actions"] if a["type"].startswith("size_")], ["size_landed"])


class HeldOnceMore(Base):
    def test_held_after_it_was_opened_again_is_held_and_never_closed_again(self):
        """The word is newer than the reopening, so the hold is the held copies' rule's to end; the other one landing closes no ticket somebody opened again."""
        self.again(held=False, before=[], since=[event("labeled", fx.BOT, 1.5, READY), event("unlabeled", fx.BOT, 1, READY)])
        self.lines.append(copies.held(12, 9, 1))
        self.ended(9, "completed")
        (action,) = [a for a in self.plan(policy=self.policy())["actions"] if a["type"].startswith("size_")]
        self.assertEqual((action["type"], action["says"]), ("size_again", "#9 has landed, but this one was closed once and opened again, so a ghost checks that nothing of it is missing"))

    def test_a_ticket_held_as_a_copy_of_it_waits_for_it(self):
        self.again()
        self.copy(20, 12)
        self.assertEqual([a["number"] for a in self.plan(policy=self.policy())["actions"] if a["type"] == "size_again"], [12])
        self.fresh()
        self.again(held=False, before=[event("unlabeled", fx.BOT, 5, READY)])
        self.copy(20, 12)
        p = self.plan(policy=self.policy())
        self.assertEqual(([a["number"] for a in p["actions"] if a["type"] == "size_again"], self.where(p)), ([], ["VECTOR"]))


class WhatVectorIsShown(Base):
    def setUp(self):
        super().setUp()
        early = mock.patch.object(unstick, "RESTARTS_COUNT_FROM", fx.NOW - timedelta(days=30))       # these tests' clock is before it
        early.start()
        self.addCleanup(early.stop)

    def stopped(self, **over):
        """PC-Principal#96: two runs, VECTOR narrowed after each, and the last narrowing was closed before a run tried it."""
        self.again("already-done", private=False, before=[event("unlabeled", fx.BOT, 4, READY)], starter=fx.BOT, **over)
        self.gh.comment_map[("app", 12)] = [fx.comment(f"{unstick.BLOCKED_WORDS}, and why:\n\n> {LAST_REASON}", user=fx.BOT, at=fx.ago(hours=6))]
        self.gh.run_ledger(self.run_line(11), self.run_line(7, id=2))

    def card(self):
        (card,) = [c for c in self.plan(policy=self.policy())["unstick_queue"] if c["card"] == "app#12"]
        return card

    def test_it_is_offered_to_be_narrowed_at_once_with_both_texts(self):
        self.stopped()
        self.moved((10, "Ask the guard."), (5, UNTRIED))
        card = self.card()
        self.assertEqual((card["class"], card["moves"]), ("blocked", ["narrow", "drop"]))
        self.assertIn(f"The system closed this ticket and {BUILDER} opened it again. No run has tried your last words on it: \"{UNTRIED}\" "
                      "Where they contradict what the run says, change them.", card["stop"])
        self.assertIn(LAST_REASON, card["stop"])

    def test_words_a_run_has_tried_are_not_called_untried(self):
        self.stopped()
        self.moved((10, "Ask the guard."), (8, UNTRIED))
        self.assertNotIn("No run has tried", self.card()["stop"])

    def test_long_words_keep_their_end(self):
        said = reopened.back_words(BUILDER, {"done_when": "x" * 400 + " the end."})
        self.assertIn('"...', said)
        self.assertIn(' the end."', said)
        self.assertLess(len(said), 340)


class Acting(unittest.TestCase):
    ACTION = {"repo": "app", "number": 12, "of": 0, "why": "opened again", "says": "it was opened again", "said": "Starting again: it was ready before.", "lanes": ["already-done"]}

    def doer(self, **issue):
        gh = mock.Mock()
        gh.issue.return_value = {"number": 12, "state": "open", **issue}
        return mock.Mock(cfg=fx.cfg(), need_write=lambda: gh), gh

    def test_the_label_goes_back_with_its_words(self):
        doer, gh = self.doer()
        act.Actor.size_again(doer, self.ACTION)
        self.assertEqual([c[0] for c in gh.method_calls], ["issue", "remove_label", "add_labels", "comment"])
        self.assertEqual((gh.remove_label.call_args[0][3], gh.add_labels.call_args[0][3], gh.comment.call_args[0][3]), ("already-done", [READY], self.ACTION["said"]))

    def test_one_closed_since_is_left_closed(self):
        doer, gh = self.doer(state="closed")
        act.Actor.size_again(doer, self.ACTION)
        self.assertEqual([c[0] for c in gh.method_calls], ["issue"])

    def test_vectors_move_takes_the_word_that_it_is_done_off(self):
        doer, gh = self.doer()
        doer.line = mock.Mock()
        act.Actor.unstick(doer, {"repo": "app", "number": 12, "issue": 12, "card": "app#12", "klass": "blocked", "move": "narrow", "reset": False, "where": "issue", "pr": 0, "request_id": "d" * 32,
                                 "fields": {"why": "w", "done_when": "d", "title": ""}, "refile": None, "gave_up": False, "writer": "", "labels": ["agent-filed", trackerclose.ALREADY_DONE], "line": "VECTOR narrowed this."})
        self.assertEqual([c[0][3] for c in gh.remove_label.call_args_list], [READY, trackerclose.ALREADY_DONE])
        gh.add_labels.assert_called_once()


if __name__ == "__main__":
    unittest.main()
