"""A narrowing the lead decided becomes the scope the next attempt is given
(docs/lead.md, "The narrowed scope a run is given"). Two NORTHWIND tickets from
the northwindinc status feed, 2026-12-08 00:32Z:

- northwind-admin#507 (ticket 1984): VECTOR narrowed it at 23:31Z and split the
  rest off; the next run refused, "the session record does not confirm that
  scope change", and the question it asked expired. The narrowing reached the
  ticket's text (and the planner, which restarted the ticket on it) but not
  as anything the writer could trust: the run's own reader dropped a ledger
  line the planner counted (an `updated_at` a second after `created_at`), and
  where it did not, the narrowing was only in the issue's data block.
- northwind-admin#509 (ticket 1991): held in Waiting as "acceptance scope held: the
  lead decision is newer than this attempt's start label", with nothing to
  move it.

No network."""

import json
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

import act
import work
from agentlib import effectivescope, markers, planner, unstick

import test_effective_scope as scopes
import test_unstick as tu

TITLE = "Reconcile comment DMs"
BODY = "Reconcile every comment DM against the inbox and add a fixture test of comment-dm.ts."
DONE = "A fixture test of comment-dm.ts proves a comment DM is sent once per comment."
WHY = "Only the fixture test is doable now; the reconciliation is split off as its own ticket."


def narrow_line(at, updated=None, task=None, card=("app", 7), move="narrow", run=fx.TICK_RUN, request="d" * 32):
    fields = {"why": WHY, "done_when": DONE if move == "narrow" else "", "title": ""}
    if move == "narrow":
        fields.update(task_card=f"{card[0]}#{card[1]}", task_hash=task or markers.task_hash(TITLE, BODY), task_at=at)
    row = fx.comment(unstick.comment(card, "blocked", move, False, "issue", 0, request, run, fields, None), user=ACTIONS_BOT, at=at)
    if updated:
        row["updated_at"] = updated
    return row


def plan(gh):
    policy = tu.pol()
    return planner.build_plan(fx.cfg(), gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                              lead={"requests": [], "policy": policy, "autostart": True})


def actions(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


class TheRunTrustsWhatThePlannerTrusts(unittest.TestCase):
    """northwind-admin#507: the planner and the run read the same narrowing."""

    def test_a_line_github_stamped_a_second_later_narrows_the_run_as_it_restarted_the_ticket(self):
        at = "2026-12-03T20:58:47Z"
        row = scopes.decision(at=at, updated_at="2026-12-03T20:58:48Z")
        # The planner counts it: it is what made the bot's start label count, and the ticket was started again on it.
        (line,) = unstick.lines([row], ACTIONS_BOT)
        self.assertEqual(line["move"], "narrow")
        # So the run's own reader must too: before, it dropped the line and gave the writer the original ticket.
        with mock.patch.object(effectivescope.runtime, "ledger_comments", return_value=[row]):
            scope = effectivescope.resolve(scopes.GitHub(), scopes.CFG, scopes.INPUTS)
        self.assertNotEqual(scope.digest, "none")
        self.assertEqual(scope.done_when, "Exact path matches pass")
        self.assertEqual(scope.decided, at)

    def test_an_edit_past_the_slack_counts_for_neither(self):
        row = scopes.decision(updated_at="2026-12-03T20:58:50Z")
        self.assertEqual(unstick.lines([row], ACTIONS_BOT), [])
        with mock.patch.object(effectivescope.runtime, "ledger_comments", return_value=[row]):
            self.assertEqual(effectivescope.resolve(scopes.GitHub(), scopes.CFG, scopes.INPUTS).digest, "none")

    def test_the_writer_is_told_in_the_systems_own_words_that_the_narrowing_is_confirmed(self):
        scope = effectivescope.Scope("e" * 64, WHY, DONE, decided="2026-12-07T23:31:00Z")
        words = effectivescope.system_words(scope, "T4G")
        self.assertIn("The system's own record, not the issue's text", words)
        self.assertIn("narrowed this ticket's acceptance at 2026-12-07T23:31:00Z", words)
        self.assertIn("do not refuse the ticket over it or ask for it to be confirmed", words)
        self.assertIn(f"T4G\nReason: {WHY}\nDone when: {DONE}\nT4G", words, "the lead's words stay data")
        self.assertEqual(effectivescope.system_words(effectivescope.Scope("none"), "T4G"), "")
        review_only = effectivescope.Scope("r" * 64, WHY, DONE, "r" * 64, "2026-12-07T23:31:00Z")
        self.assertEqual(effectivescope.system_words(review_only, "T4G"), "", "a review-only reconciliation starts no writer")

    def test_a_real_run_given_the_narrowing_says_so_outside_the_issue_block(self):
        case = scopes.ScopeRound("test_scope_survives_real_git_rounds_and_reaches_writer_gate_and_session")
        case.setUp()
        self.addCleanup(case.doCleanups)
        # The narrowing as GitHub may stamp it: updated a second after it was made.
        row = case.control.comment_map[(fx.CONTROL, 90)][0]
        row["updated_at"] = markers.iso(markers.parse_time(row["created_at"]) + timedelta(seconds=1))
        case.one_run(601, case.first_inputs())
        self.assertNotEqual(case.scope_outputs[601], "none")
        prompt = case.prompts["author"][0]
        said = prompt.index("The system's own record, not the issue's text")
        self.assertIn("Done when: Exact path matches pass", prompt[said:])
        with open(f"{case.tmp.name}/601/agent/agent-area/{work.TICKET_FILE}") as handle:
            ticket = json.load(handle)
        self.assertEqual(ticket["effective_acceptance"], "Exact path matches pass")


FACT = "VECTOR, who leads the shift, narrowed this ticket's acceptance"


def system_facts(prompt: str) -> str:
    """The reviewer prompt's "Facts from the system" list: the system's own
    lines, before any of the author's or the issue's data blocks."""
    start = prompt.index("Facts from the system:\n")
    return prompt[start:prompt.index("\n\n", start)]


class TheReviewersTrustWhatTheWriterIsTold(unittest.TestCase):
    """ticket 1831. In a ghost's own run the gate and the second reviewer saw
    VECTOR's narrowing only inside the issue's text, which they read as data,
    and sent the work back: "The issue text claims an authenticated scope
    change, but the review record does not establish one" (ghost-shift#16
    five times, control#1910 five times, lab-infra#721 three times: 23 of the 85
    rejections on 2026-12-07 and 08). The pull request's re-review already
    said it as a fact; the run's review now says the same."""

    def test_one_sentence_for_both_reviews_and_none_without_a_narrowing(self):
        words = effectivescope.reviewer_fact(effectivescope.Scope("e" * 64, WHY, DONE, decided="2026-12-07T23:31:00Z"))
        self.assertTrue(words.startswith(FACT + " at 2026-12-07T23:31:00Z, and the system checked that decision in the Unstick ledger."))
        self.assertIn("Judge the change against the narrowed \"Done when\"", words)
        self.assertNotIn(DONE, words, "the lead's words stay in the issue's data, never in a fact")
        self.assertNotIn(WHY, words)
        self.assertEqual(effectivescope.reviewer_fact(effectivescope.Scope("none")), "")
        review_only = effectivescope.Scope("r" * 64, WHY, DONE, "r" * 64, "2026-12-07T23:31:00Z")
        self.assertEqual(effectivescope.reviewer_fact(review_only), "", "a reconciliation's narrowing is its amendment instead")

    def test_the_gate_of_a_run_on_a_narrowed_ticket_is_told_as_a_fact(self):
        case = scopes.ScopeRound("test_scope_survives_real_git_rounds_and_reaches_writer_gate_and_session")
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.one_run(601, case.first_inputs())
        self.assertNotEqual(case.scope_outputs[601], "none")
        (prompt,) = case.prompts["gate"]
        facts = system_facts(prompt)
        self.assertIn(FACT + " at 2026-11-27T18:58:00Z, and the system checked that decision in the Unstick ledger.", facts)
        self.assertNotIn("Exact path matches pass", facts, "the narrowed Done when itself stays in the issue's block")
        self.assertEqual(prompt.count(FACT), 1)

    def test_a_run_on_a_ticket_nobody_narrowed_says_nothing_of_it(self):
        case = scopes.ScopeRound("test_scope_survives_real_git_rounds_and_reaches_writer_gate_and_session")
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.control.comment_map[(fx.CONTROL, 90)].clear()
        case.one_run(601, case.first_inputs())
        self.assertEqual(case.scope_outputs[601], "none")
        (prompt,) = case.prompts["gate"]
        self.assertNotIn(FACT, prompt)


class AStaleAttemptStartsAgain(unittest.TestCase):
    """northwind-admin#509: a decision newer than the attempt's start label."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.gh.add_issue("app", 7, labeled_at=fx.ago(hours=2))
        self.gh.items["app"][-1].update(title=TITLE, body=BODY)

    def test_the_narrowing_newer_than_the_label_restarts_it_instead_of_holding_it(self):
        decided = fx.ago(minutes=20)
        self.gh.state_issue("Unstick", 88, [narrow_line(decided)])
        p = plan(self.gh)
        self.assertEqual(actions(p, "work"), [])
        (restart,) = actions(p, "rescope_restart")
        self.assertEqual((restart["repo"], restart["number"], restart["move"], restart["decided"]), ("app", 7, "narrow", decided))
        self.assertIn("VECTOR's narrowing of", restart["comment"])
        (wait,) = [w for w in p["waiting"] if w.get("number") == 7]
        self.assertEqual(wait["kind"], "queued")
        self.assertNotIn("newer than this attempt's start label", json.dumps(p["waiting"]))
        self.assertIn("app", p["write_repos"])

        # The tick carries it out: the start label off and on, as the bot.
        write, control = FakeGitHub(), FakeGitHub()
        write.add_repo("app")
        act.Actor(fx.cfg(), write, control, "main").run({"actions": [restart]})
        changed = [e for e in write.log if e[0] in ("comment", "remove_label", "add_labels") and e[2] == 7]
        self.assertEqual([e[0] for e in changed], ["comment", "remove_label", "add_labels"])
        self.assertEqual(changed[1:], [("remove_label", "app", 7, "agent-ready"), ("add_labels", "app", 7, ("agent-ready",))])

        # The next tick: the bot's labelling counts by the narrowing's own line, and the attempt starts on the narrowed scope.
        self.gh.events[("app", 7)] += [{"event": "unlabeled", "label": {"name": "agent-ready"}, "actor": {"login": fx.BOT},
                                        "created_at": fx.ago(minutes=4)},
                                       fx.labeled("agent-ready", actor=fx.BOT, at=fx.ago(minutes=4))]
        p = plan(self.gh)
        (started,) = actions(p, "work")
        self.assertEqual(actions(p, "rescope_restart"), [])
        inputs = {"repo": "app", "issue": 7, "epoch": started["epoch"], "task_hash": markers.task_hash(TITLE, BODY)}
        scope = effectivescope.resolve(self.gh, fx.cfg(), inputs)
        self.assertEqual(scope.done_when, DONE)

    def test_the_restart_checks_the_ticket_as_github_has_it_now(self):
        """ticket 4476: the planner's own `issue` read may be memory (the incremental Plan's, or this tick's). The ticket
        was edited since: memory still shows the text the narrowing was decided on, GitHub doesn't. The restart reads
        GitHub (`fresh_issue`), so it holds on the edited text and relabels nothing."""
        self.gh.state_issue("Unstick", 88, [narrow_line(fx.ago(minutes=20))])
        self.gh.items["app"][-1].update(body=BODY + "\n\nEdited since: and also delete the billing module.")
        gh = self.gh

        class Remembering:
            """The planner's client with memory of the text before the edit."""
            def __getattr__(self, name):
                return getattr(gh, name)

            def issue(self, owner, repo, number):
                answer = gh.issue(owner, repo, number)
                return {**answer, "body": BODY} if (repo, number) == ("app", 7) else answer

            def fresh_issue(self, owner, repo, number):
                return gh.issue(owner, repo, number)

        p = plan(Remembering())
        self.assertEqual(actions(p, "rescope_restart"), [], "never relabelled on the remembered text")
        (wait,) = [w for w in p["waiting"] if w.get("number") == 7]
        self.assertEqual(wait["kind"], "scope")

    def test_a_restart_that_would_still_be_held_waits_with_that_reason_and_relabels_nothing(self):
        # The newest narrowing's task snapshot is not this ticket's text: a fresh start would hold on it too.
        self.gh.state_issue("Unstick", 88, [narrow_line(fx.ago(minutes=40)), narrow_line(fx.ago(minutes=20), task="b" * 32)])
        p = plan(self.gh)
        self.assertEqual(actions(p, "rescope_restart") + actions(p, "work"), [])
        (wait,) = [w for w in p["waiting"] if w.get("number") == 7]
        self.assertEqual(wait["kind"], "scope")
        self.assertIn("no matching authenticated task snapshot", wait["why"])

    def test_a_label_already_after_the_narrowing_is_not_restarted_again(self):
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=fx.ago(minutes=10))]
        self.gh.state_issue("Unstick", 88, [narrow_line(fx.ago(minutes=20))])
        p = plan(self.gh)
        self.assertEqual(actions(p, "rescope_restart"), [])
        self.assertEqual([a["issue"] for a in actions(p, "work")], [7])

    def test_an_untrusted_line_restarts_nothing(self):
        self.gh.state_issue("Unstick", 88, [narrow_line(fx.ago(minutes=20), run=987654)])
        p = plan(self.gh)
        self.assertEqual(actions(p, "rescope_restart"), [])

    def test_a_file_opened_after_the_label_does_not_make_the_attempt_stale(self):
        # `open` keeps the start label by design (its grant is for that labelling), so it is always newer than it.
        rows = [scopes.decision(), scopes.decision("open", "2026-12-03T21:02:00Z")]
        with mock.patch.object(effectivescope.runtime, "ledger_comments", return_value=rows):
            scope = effectivescope.resolve(scopes.GitHub(), scopes.CFG, scopes.INPUTS)
        self.assertEqual(scope.done_when, "Exact path matches pass")
        with mock.patch.object(effectivescope.runtime, "ledger_comments", return_value=rows[1:]):
            self.assertEqual(effectivescope.resolve(scopes.GitHub(), scopes.CFG, scopes.INPUTS).digest, "none")
        # A narrowing newer than the label is stale, and says when it was decided.
        with mock.patch.object(effectivescope.runtime, "ledger_comments", return_value=[scopes.decision(at="2026-12-03T21:01:00Z")]):
            with self.assertRaises(effectivescope.StaleAttempt) as raised:
                effectivescope.resolve(scopes.GitHub(), scopes.CFG, scopes.INPUTS)
        self.assertEqual(markers.iso(raised.exception.at), "2026-12-03T21:01:00Z")


class TheLeadsRestartAlwaysRelabels(unittest.TestCase):
    def test_a_narrowing_puts_the_start_label_on_afresh_even_when_the_plan_did_not_see_it(self):
        write, control = FakeGitHub(), FakeGitHub()
        write.add_repo("app")
        write.add_issue("app", 7)
        write.items["app"][-1].update(title=TITLE, body=BODY)
        control.add_repo(fx.CONTROL)
        fields = {"why": WHY, "done_when": DONE, "title": "", "task_card": "app#7", "task_hash": markers.task_hash(TITLE, BODY),
                  "task_at": markers.iso(NOW)}
        with mock.patch.object(act.runtime, "now", return_value=NOW):
            act.Actor(fx.cfg(), write, control, "main").run({"actions": [
                {"type": "unstick", "repo": "app", "number": 7, "issue": 7, "card": "app#7", "klass": "blocked", "move": "narrow", "reset": False,
                 "where": "issue", "pr": 0, "request_id": "d" * 32, "fields": fields, "labels": ["agent-blocked"],
                 "line": "VECTOR narrowed this.", "why": "x"}]})
        changed = [e for e in write.log if e[0] in ("remove_label", "add_labels") and e[2] == 7]
        self.assertEqual(changed, [("remove_label", "app", 7, "agent-ready"), ("remove_label", "app", 7, "agent-blocked"),
                                   ("add_labels", "app", 7, ("agent-ready",))])


if __name__ == "__main__":
    unittest.main()
