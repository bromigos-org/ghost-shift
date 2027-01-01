"""A ticket requeued once at its review cap that reaches the cap a second time
gets one card listing every unresolved finding, and goes on up the hand-off
ladder, never to a person and never into a second requeue (ticket 2455, as
VECTOR narrowed it on 2026-12-15; decision 20261202-210000;
agentlib/caprequeue.py `second`). The ledger lines are the real formats,
written and read by markers.py and caprequeue.py; the stop's class is
unstick.classify's and the rungs are ladder.py's. No network."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from types import SimpleNamespace  # noqa: E402

from agentlib import approvals, caprequeue, ladder, markers, planner, reviewcap  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

UTC = timezone.utc
LABEL = datetime(2026, 12, 14, 8, tzinfo=UTC)
CAP = 6
REPO, ISSUE = "agents", 2455
HEAD = "c" * 40
HEAD2 = "f" * 40
BASE = "b" * 40
CONTRACT = "d" * 64
ARCHIVE_SHA = "e" * 64


def review(n, at, reasons=None, verdict="request_changes", engine="gate", sha=None, issue=ISSUE):
    return markers.ReviewEntry(REPO, issue, sha or f"{n:040x}", verdict, "high", at=at, run=49000000000 + n, engine=engine,
                               reasons=list(reasons if reasons is not None else [f"[new] Finding {n}: something"]))


def comment(body, at, who=ACTIONS_BOT):
    return {"user": {"login": who}, "body": body, "created_at": markers.iso(at)}


def kept_comment(at, findings=(), run=49100000000, head=HEAD, attempt=3):
    line = markers.kept_marker(REPO, ISSUE, attempt, run, 7001, ARCHIVE_SHA, head, BASE, CONTRACT, [run], False)
    return comment(line + "".join(f"\n- [{state}] {text}" for state, text in findings), at)


FIRST_FINDINGS = (("fixed", "Swallowed error: scripts/x.py:10 now raises"),
                  ("still open", "Stand-in more generous than the real thing: tests/test_x.py:40"),
                  ("new", "Report does not match what ran: the receipt says 12 tests"))

# The kept work of the attempt after the requeue, and its latest send-back (the gate's and the second reviewer's on one commit).
KEPT_AFTER = (("fixed", "Stand-in more generous than the real thing: tests/test_x.py:40"),
              ("still open", "Report does not match what ran: the receipt says 12 tests"),
              ("passed", "Contract line 2"))
LAST_GATE = ["[still open] Report does not match what ran: the receipt says 12 tests",
             "[new] Fix without a failing reproduction: no test fails before scripts/y.py changes",
             "[fixed] Swallowed error: scripts/x.py:10 now raises"]
LAST_SECOND = ["[new] Design judge, blocking: the card has no heading", "Unanswered finding with no state word"]


# The findings the returned ticket's earlier send-backs raised (review's default reasons) that no later row closes.
EARLIER = [f"[new] Finding {n}: something" for n in range(101, 101 + CAP - 1)]


class SecondCap(unittest.TestCase):
    def setUp(self):
        start = LABEL + timedelta(hours=1)
        # The first cap: CAP reviews, then kept work, then the bot's requeue line.
        self.first = [review(n, start + timedelta(minutes=20 * n)) for n in range(1, CAP + 1)]
        kept_at = start + timedelta(hours=3)
        self.requeued_at = kept_at + timedelta(minutes=30)
        self.kept_lines = markers.kept_entries([kept_comment(kept_at, FIRST_FINDINGS)], ACTIONS_BOT)
        self.run_lines = markers.run_entries([comment(markers.run_marker("start", REPO, ISSUE, "0", mode="new"), LABEL + timedelta(minutes=5))],
                                             ACTIONS_BOT)
        requeue, why = caprequeue.plan(self.first, self.kept_lines, self.run_lines, [], REPO, ISSUE, CAP, self.requeued_at, LABEL)
        self.assertEqual(why, "")
        self.lines = caprequeue.requeues([comment(requeue["line"], self.requeued_at)], ACTIONS_BOT)
        # The returned ticket: CAP more reviews after the requeue, the last one on a new commit by two reviewers.
        again = self.requeued_at + timedelta(minutes=10)
        self.second = [review(100 + n, again + timedelta(minutes=20 * n)) for n in range(1, CAP)]
        last_at = again + timedelta(minutes=20 * CAP)
        self.second += [review(200, last_at, LAST_GATE, sha=HEAD2), review(200, last_at + timedelta(seconds=30), LAST_SECOND, engine="second", sha=HEAD2)]
        self.entries = self.first + self.second
        self.kept_lines += markers.kept_entries([kept_comment(last_at + timedelta(minutes=5), KEPT_AFTER, run=49100000200, head=HEAD2, attempt=4)],
                                                ACTIONS_BOT)
        self.now = last_at + timedelta(minutes=10)
        # The kept line the requeue carried, with every finding it records already closed: for the tests of later rows alone.
        self.closed = [dict(self.kept_lines[0], findings=[(state, text) for state, text in FIRST_FINDINGS if state in ("fixed", "passed")])]

    def card(self, entries=None, lines=None, reset_at=None, kept_lines=None):
        return caprequeue.second(self.entries if entries is None else entries, self.kept_lines if kept_lines is None else kept_lines,
                                 self.lines if lines is None else lines, REPO, ISSUE, CAP, reset_at)

    def test_a_returned_ticket_at_the_cap_a_second_time_gets_a_card_of_every_unresolved_finding_and_climbs_the_ladder(self):
        self.assertEqual(caprequeue.budget(self.entries, self.lines, REPO, ISSUE, CAP), (CAP, CAP))
        card = self.card()
        self.assertIsNotNone(card)
        self.assertEqual((card["used"], card["cap"]), (CAP, CAP))
        self.assertEqual(card["requeued"]["head"], HEAD)
        # Every unresolved finding, once each, still open ones first; nothing fixed or passed, nothing from before the requeue;
        # the earlier send-backs' findings stand too, since no later row closes them.
        self.assertEqual(card["findings"], [
            "[still open] Report does not match what ran: the receipt says 12 tests",
            "[still open] Unanswered finding with no state word",
            *EARLIER,
            "[new] Fix without a failing reproduction: no test fails before scripts/y.py changes",
            "[new] Design judge, blocking: the card has no heading",
        ])
        for finding in card["findings"]:
            self.assertIn(f"- {finding}", card["text"])
        self.assertIn(f"Unresolved findings ({4 + len(EARLIER)}):", card["text"])
        self.assertNotIn("Swallowed error", card["text"])
        self.assertNotIn("Contract line 2", card["text"])
        self.assertNotIn("tests/test_x.py:40", card["text"])
        # No second requeue: part 1's plan sends the second cap on to the ladder.
        requeue, why = caprequeue.plan(self.entries, self.kept_lines, self.run_lines, self.lines, REPO, ISSUE, CAP, self.now, LABEL)
        self.assertIsNone(requeue)
        self.assertIn("the second cap goes on to the ladder", why)
        self.assertEqual(card["klass"], "review_cap")
        # Its rungs are the tick's and VECTOR's, never a person's: the same writer, then another family, then VECTOR.
        self.assertEqual(ladder.next_rung(ladder.rung_of([]), ["claude"], ["claude", "gpt"]), ("again", ""))
        self.assertEqual(ladder.next_rung(1, ["claude"], ["claude", "gpt"]), ("writer", "gpt"))
        self.assertEqual(ladder.next_rung(2, ["claude", "gpt"], ["claude", "gpt"]), ("vector", ""))
        self.assertNotIn("agent-reviews-reset", card["text"])
        self.assertNotIn("a person", card["text"])

    def route(self, card, body="", climbed=()):
        """Hand the card to the planner's own stop routing, as the tick does at
        a stop: the real `_Planner.ladder_or_stuck`, `ladder_on`, `ladder_step`
        and `one_family` (scripts/agentlib/planner.py), run on a tick that has
        the hand-off ladder on (policy.yml `unstick.ladder`), the moves in
        `climbed` as its Unstick lines (none yet) and one Claude start, in a
        business that writes on GPT too and merges a gated path on two
        approvals. The tick's state is given as the planner holds it
        (`unstick_ok()`, `run_lines`, `cfg`); `act` records what the tick would
        carry out instead of calling GitHub."""
        acts = []
        tick = SimpleNamespace(
            whole=lambda repo, issue: True,         # the tick has every line of the ticket
            number_filed=lambda repo, issue: issue,  # it never moved
            ghost_policy={}, lead=None, open_issues={REPO: {ISSUE: {"title": "Handle second exhaustion", "labels": [{"name": "agent-ready"}], "body": body,
                                                                       "created_at": markers.iso(LABEL)}}},
            unstick_policy=SimpleNamespace(ladder=True), run_lines=[{"repo": REPO, "issue": ISSUE, "kind": "start", "family": "claude"}],
            cfg=SimpleNamespace(work_gpt_model="gpt", accounts_source="broker", writers_weights={"claude": 1}, work_local_model="",
                                review_gated_merge=approvals.TWO),
            control=REPO, now=self.now, runs_edited="", comment_opens_gated=lambda *a: False, engine_changed=lambda *a: False, handoff_ghost_for=lambda *a: (None, ""),
            stricter_paths=planner._Planner.stricter_paths, opens_gated=planner._Planner.opens_gated,
            unstick_ok=lambda: [{"repo": REPO, "issue": ISSUE, "move": move, "at": self.now, "request": ""} for move in climbed],
            gpt_ready=lambda: True, findings=lambda name, issue: list(card["findings"]),
            act=lambda kind, why, **fields: acts.append((kind, fields)))
        for name in ("ladder_or_stuck", "ladder_on", "ladder_step", "one_family", "writers", "judged_since"):
            setattr(tick, name, getattr(planner._Planner, name).__get__(tick))
        tick.ladder_or_stuck(REPO, ISSUE, ISSUE, card["stop"], "0", None, card["text"])
        return acts

    def test_the_planners_own_routing_takes_the_card_up_the_ladder_not_to_a_person(self):
        acts = self.route(self.card())
        # One move, the ladder's first rung (the same writer once more), recorded as an Unstick line of class review_cap; never `stuck`.
        self.assertEqual([kind for kind, _ in acts], ["unstick"])
        fields = acts[0][1]
        self.assertEqual((fields["klass"], fields["move"], fields["gave_up"]), ("review_cap", "again", False))
        self.assertTrue(fields["line"].startswith("Stopped: At the cap a second time"))
        self.assertIn("Rung 1 of 4", fields["line"])
        # The hand-off note the next writer reads carries the card's first unresolved finding.
        self.assertIn("Report does not match what ran", fields["fields"]["why"])
        # Its next stop hands it to the other family; when the ticket opens a gated path, whose two approvals need the other
        # families, one family alone may write, so it goes to VECTOR and never to a second writer.
        ((kind, fields),) = self.route(self.card(), climbed=("again",))
        self.assertEqual((kind, fields["move"], fields["writer"]), ("unstick", "writer", "gpt"))
        ((kind, fields),) = self.route(self.card(), body="agent-may-edit: scripts/agentlib/planner.py", climbed=("again",))
        self.assertEqual(kind, "stuck")
        self.assertIn("VECTOR", fields["comment"].split("\n")[0])
        self.assertEqual([f["move"] for _, f in self.route(self.card(), body="agent-may-edit: scripts/agentlib/planner.py")], ["again"], "its own writer once more first")

    def test_a_stop_the_ladder_does_not_take_is_marked_stuck_by_the_same_routing(self):
        # The control for the test above: the same routing, given words it does not class as a ladder stop, marks the ticket stuck.
        card = dict(self.card(), stop="something else stopped it", text="something else stopped it")
        self.assertEqual([kind for kind, _ in self.route(card)], ["stuck"])

    def test_never_requeued_there_is_no_second_cap_card(self):
        # At its first cap the ticket goes to part 1's requeue, not to this card.
        self.assertIsNone(self.card(entries=self.first, lines=[]))
        self.assertIsNone(self.card(lines=[]))

    def test_never_counts_a_requeue_line_anyone_but_the_bot_wrote(self):
        forged = caprequeue.requeues([comment(caprequeue.marker(REPO, ISSUE, self.kept_lines[0]), self.requeued_at, who="someone")], ACTIONS_BOT)
        self.assertIsNone(self.card(lines=forged))

    def test_below_the_cap_after_the_requeue_there_is_no_card(self):
        self.assertIsNone(self.card(entries=self.first + self.second[:CAP - 2]))
        # The first cap's reviews never count again after the requeue.
        self.assertIsNone(self.card(entries=self.first))

    def test_below_the_cap_after_a_reset_there_is_no_card_and_at_it_again_there_is(self):
        reset_at = self.second[2].at
        self.assertIsNone(self.card(reset_at=reset_at))
        # Three reviews after the reset already (the last on one commit by two reviewers counts once): three more reach the cap.
        later = self.entries + [review(300 + n, self.now + timedelta(minutes=20 * n)) for n in range(1, 4)]
        card = self.card(entries=later, reset_at=reset_at)
        self.assertEqual(card["used"], CAP)
        self.assertEqual(card["findings"][-1], "[new] Finding 303: something")

    def test_an_approval_last_closes_no_finding_it_does_not_mark_passed(self):
        approved = self.entries + [review(400, self.now, ["[passed] all"], verdict="approve", sha=HEAD2)]
        card = self.card(entries=approved)
        self.assertEqual(card["findings"], self.card()["findings"])

    def test_an_approval_closes_the_findings_it_names_fixed_or_passed_and_only_those(self):
        named = ["[passed] Fix without a failing reproduction: no test fails before scripts/y.py changes",
                 "[fixed]  Design judge, blocking: the card has no heading",
                 "[new] An approval's note is not a finding that stands", "An approval's row with no state word"]
        approved = self.entries + [review(400, self.now, named, verdict="approve", sha=HEAD2)]
        before = self.card()["findings"]
        after = self.card(entries=approved)["findings"]
        closed = ["[new] Fix without a failing reproduction: no test fails before scripts/y.py changes",
                  "[new] Design judge, blocking: the card has no heading"]
        for finding in closed:
            self.assertIn(finding, before)
        # The two it names are closed; every finding it does not mention stays open, in its place; its own other rows add nothing.
        self.assertEqual(after, [f for f in before if f not in closed])
        self.assertTrue(after)

    def test_with_nothing_recorded_the_card_says_so(self):
        bare = self.first + [review(500 + n, self.requeued_at + timedelta(minutes=n), []) for n in range(1, CAP + 1)]
        card = self.card(entries=bare, kept_lines=self.closed)
        self.assertEqual(card["findings"], [])
        self.assertIn("Unresolved findings: none recorded since the requeue.", card["text"])
        self.assertEqual([(kind, fields["move"]) for kind, fields in self.route(card)], [("unstick", "again")])

    def test_a_long_list_is_shown_whole_on_the_card(self):
        many = [f"[new] Finding {n}" for n in range(35)]
        entries = self.first + [review(600 + n, self.requeued_at + timedelta(minutes=n), many if n == CAP else None) for n in range(1, CAP + 1)]
        card = self.card(entries=entries, kept_lines=self.closed)
        earlier = [f"[new] Finding {600 + n}: something" for n in range(1, CAP)]
        self.assertEqual(card["findings"], earlier + many)
        self.assertIn(f"Unresolved findings ({len(earlier) + 35}):", card["text"])
        for finding in many:
            self.assertIn(f"\n- {finding}", card["text"])
        self.assertNotIn("more", card["text"])

    def test_a_finding_open_on_the_kept_work_and_fixed_in_a_later_send_back_is_closed(self):
        kept_at = self.requeued_at + timedelta(minutes=5)
        kept = self.closed + markers.kept_entries([kept_comment(kept_at, (("still open", "Swallowed error: scripts/z.py:3"),
                                                                                    ("still open", "Report does not match what ran")),
                                                                         run=49100000300, head=HEAD2, attempt=4)], ACTIONS_BOT)
        entries = self.first + [review(800 + n, kept_at + timedelta(minutes=n),
                                       ["[fixed] Swallowed error: scripts/z.py:3"] if n == CAP else None) for n in range(1, CAP + 1)]
        card = self.card(entries=entries, kept_lines=kept)
        earlier = [f"[new] Finding {800 + n}: something" for n in range(1, CAP)]
        self.assertEqual(card["findings"], ["[still open] Report does not match what ran", *earlier])
        # The other way round: fixed on the kept work, open again in the later send-back, it stands.
        entries[-1] = review(806, kept_at + timedelta(minutes=CAP), ["[still open] Report does not match what ran"])
        kept[-1]["findings"] = [("fixed", "Report does not match what ran")]
        self.assertEqual(self.card(entries=entries, kept_lines=kept)["findings"], ["[still open] Report does not match what ran", *earlier])

    def test_a_kept_finding_fixed_in_an_intermediate_send_back_stays_closed(self):
        # Kept work lists a finding open; a send-back after it marks it fixed; the latest send-back (another commit) does not mention it.
        kept_at = self.requeued_at + timedelta(minutes=5)
        kept = self.closed + markers.kept_entries([kept_comment(kept_at, (("still open", "Swallowed error: scripts/z.py:3"),
                                                                                    ("still open", "Report does not match what ran")),
                                                                         run=49100000500, head=HEAD2, attempt=4)], ACTIONS_BOT)
        middle = ["[fixed] Swallowed error: scripts/z.py:3", "[new] Old finding the latest send-back no longer raises"]
        entries = self.first + [review(1100 + n, kept_at + timedelta(minutes=n),
                                       middle if n == CAP - 1 else (["[new] Contract line 4"] if n == CAP else []))
                                for n in range(1, CAP + 1)]
        card = self.card(entries=entries, kept_lines=kept)
        # The intermediate fix closes the kept finding; the intermediate send-back's own other finding, which no later row
        # marks fixed or passed, still stands though the latest send-back does not repeat it.
        self.assertEqual(card["findings"], ["[still open] Report does not match what ran",
                                            "[new] Old finding the latest send-back no longer raises", "[new] Contract line 4"])
        # Once a later send-back marks it fixed, it is closed.
        entries[-1] = review(1100 + CAP, kept_at + timedelta(minutes=CAP), ["[new] Contract line 4", "[fixed] Old finding the latest send-back no longer raises"])
        self.assertEqual(self.card(entries=entries, kept_lines=kept)["findings"], ["[still open] Report does not match what ran", "[new] Contract line 4"])

    def test_a_send_back_fix_before_the_kept_work_that_lists_it_open_again_does_not_close_it(self):
        # The other order: a send-back marks it fixed, then later kept work records it still open; the later kept line wins.
        fixed_at = self.requeued_at + timedelta(minutes=5)
        kept_at = fixed_at + timedelta(minutes=CAP + 5)
        kept = self.closed + markers.kept_entries([kept_comment(kept_at, (("still open", "Swallowed error: scripts/z.py:3"),),
                                                                         run=49100000700, head=HEAD2, attempt=4)], ACTIONS_BOT)
        entries = self.first + [review(1300 + n, fixed_at + timedelta(minutes=n),
                                       ["[fixed] Swallowed error: scripts/z.py:3"] if n == 1 else (["[new] Contract line 5"] if n == CAP else []))
                                for n in range(1, CAP + 1)]
        self.assertEqual(self.card(entries=entries, kept_lines=kept)["findings"],
                         ["[still open] Swallowed error: scripts/z.py:3", "[new] Contract line 5"])

    def test_a_closure_leaves_a_finding_whose_path_differs_only_by_inner_whitespace(self):
        # Two findings on two files, `foo bar.py` and `foo  bar.py`: fixing one never closes the other.
        kept_at = self.requeued_at + timedelta(minutes=5)
        kept = self.closed + markers.kept_entries([kept_comment(kept_at, (("still open", "Swallowed error: scripts/foo  bar.py:3"),
                                                                           ("still open", "Swallowed error: scripts/foo bar.py:3")),
                                                                run=49100000600, head=HEAD2, attempt=4)], ACTIONS_BOT)
        self.assertIn("foo  bar.py", kept[-1]["findings"][0][1])
        entries = self.first + [review(1200 + n, kept_at + timedelta(minutes=n),
                                       ["[fixed] Swallowed error: scripts/foo bar.py:3"] if n == CAP else []) for n in range(1, CAP + 1)]
        self.assertEqual(self.card(entries=entries, kept_lines=kept)["findings"], ["[still open] Swallowed error: scripts/foo  bar.py:3"])
        # Space around the text (after the state word, at the end) is not part of the finding: the same text with it is closed.
        entries[-1] = review(1200 + CAP, kept_at + timedelta(minutes=CAP),
                             ["[fixed]   Swallowed error: scripts/foo bar.py:3  ", "[fixed] Swallowed error: scripts/foo  bar.py:3"])
        self.assertEqual(self.card(entries=entries, kept_lines=kept)["findings"], [])

    def test_one_reviewer_approving_does_not_hide_anothers_findings_on_the_same_commit(self):
        last_at = self.second[-1].at + timedelta(minutes=20)
        mixed = self.entries + [review(900, last_at, ["[new] Contract line 3 does not hold"], sha=HEAD2),
                                review(900, last_at + timedelta(seconds=30), ["[passed] all"], verdict="approve", engine="second", sha=HEAD2)]
        card = self.card(entries=mixed, kept_lines=self.closed)
        self.assertIn("[new] Contract line 3 does not hold", card["findings"])
        self.assertEqual(card["findings"], self.card(kept_lines=self.closed)["findings"] + ["[new] Contract line 3 does not hold"])

    def test_findings_from_before_a_reset_still_stand_on_the_card(self):
        # A kept line between the requeue and a reset, its finding never answered since; reviews after the reset reach the cap.
        kept_at = self.requeued_at + timedelta(minutes=5)
        kept = self.closed + markers.kept_entries([kept_comment(kept_at, (("still open", "Stand-in refuses nothing"),),
                                                                         run=49100000400, head=HEAD2, attempt=4)], ACTIONS_BOT)
        reset_at = kept_at + timedelta(minutes=5)
        entries = self.first + [review(1000 + n, reset_at + timedelta(minutes=n), []) for n in range(1, CAP + 1)]
        card = self.card(entries=entries, kept_lines=kept, reset_at=reset_at)
        self.assertEqual(card["used"], CAP)
        self.assertEqual(card["findings"], ["[still open] Stand-in refuses nothing"])

    def test_a_finding_of_the_requeued_kept_work_survives_though_no_later_row_repeats_it(self):
        # The requeue carried the first kept work (FIRST_FINDINGS); no send-back since repeats or closes its open findings.
        quiet = self.first + [review(1400 + n, self.requeued_at + timedelta(minutes=n), []) for n in range(1, CAP + 1)]
        card = self.card(entries=quiet, kept_lines=self.kept_lines[:1])
        self.assertEqual(card["findings"], ["[still open] Stand-in more generous than the real thing: tests/test_x.py:40",
                                            "[new] Report does not match what ran: the receipt says 12 tests"])
        self.assertIn("- [still open] Stand-in more generous than the real thing: tests/test_x.py:40", card["text"])
        # What it had already fixed stays off the card.
        self.assertNotIn("Swallowed error", card["text"])
        # Only the kept line the requeue names counts: an older kept line of the same ticket adds nothing.
        older = markers.kept_entries([kept_comment(LABEL + timedelta(minutes=30), (("still open", "An older attempt's finding"),),
                                                   run=49099999999, head="a" * 40, attempt=2)], ACTIONS_BOT)
        self.assertEqual(self.card(entries=quiet, kept_lines=older + self.kept_lines[:1])["findings"], card["findings"])

    def test_an_approval_closure_leaves_a_finding_whose_path_differs_only_by_case(self):
        upper = "[new] Swallowed error: scripts/Agentlib/x.py:3"
        lower = "[new] Swallowed error: scripts/agentlib/x.py:3"
        entries = self.first + [review(1500 + n, self.requeued_at + timedelta(minutes=n), [upper, lower] if n == 1 else [])
                                for n in range(1, CAP + 1)]
        before = self.card(entries=entries)["findings"]
        self.assertIn(upper, before)
        self.assertIn(lower, before)
        approved = entries + [review(1600, self.now, ["[fixed] Swallowed error: scripts/agentlib/x.py:3"], verdict="approve", sha=HEAD2)]
        after = self.card(entries=approved)["findings"]
        self.assertNotIn(lower, after)
        self.assertIn(upper, after)
        self.assertEqual(after, [f for f in before if f != lower])
        # The state word itself is still read whatever its case.
        shouted = entries + [review(1600, self.now, ["[FIXED] Swallowed error: scripts/agentlib/x.py:3"], verdict="approve", sha=HEAD2)]
        self.assertEqual(self.card(entries=shouted)["findings"], after)

    def test_an_undated_send_back_after_the_requeue_adds_no_finding(self):
        dated = self.first + [review(1700 + n, self.requeued_at + timedelta(minutes=n), []) for n in range(1, CAP + 1)]
        undated = dated + [review(1800, None, ["[new] Undated finding of unknown order"])]
        card = self.card(entries=undated, kept_lines=self.kept_lines[:1])
        self.assertIsNotNone(card)
        self.assertNotIn("Undated finding", card["text"])
        self.assertEqual(card["findings"], self.card(entries=dated, kept_lines=self.kept_lines[:1])["findings"])

    def test_every_kept_line_since_the_requeue_counts_not_only_the_latest(self):
        # Two kept lines after the requeue: the earlier one raises a finding and records a fix of a carried one; the latest
        # mentions neither. Neither is lost: the finding stands and the fix holds.
        first_at = self.requeued_at + timedelta(minutes=5)
        later_at = first_at + timedelta(minutes=30)
        kept = self.kept_lines[:1] + markers.kept_entries([
            kept_comment(first_at, (("new", "Hollow test: tests/test_y.py:12 asserts nothing"),
                                    ("fixed", "Stand-in more generous than the real thing: tests/test_x.py:40")),
                         run=49100000800, head=HEAD2, attempt=4),
            kept_comment(later_at, (("still open", "Report does not match what ran: the receipt says 12 tests"),),
                         run=49100000900, head="9" * 40, attempt=5)], ACTIONS_BOT)
        quiet = self.first + [review(1900 + n, later_at + timedelta(minutes=n), []) for n in range(1, CAP + 1)]
        self.assertEqual(self.card(entries=quiet, kept_lines=kept)["findings"],
                         ["[still open] Report does not match what ran: the receipt says 12 tests",
                          "[new] Hollow test: tests/test_y.py:12 asserts nothing"])

    def test_after_a_reset_the_stop_counts_since_the_reset(self):
        reset_at = self.second[2].at
        later = self.entries + [review(300 + n, self.now + timedelta(minutes=20 * n)) for n in range(1, 4)]
        card = self.card(entries=later, reset_at=reset_at)
        self.assertIn(f"{CAP} times since the reset of its review count ({markers.iso(reset_at)})", card["stop"])
        self.assertIn(f"requeued once already ({markers.iso(self.requeued_at)}", card["stop"])
        # With no reset, the count is since the requeue.
        self.assertIn(f"{CAP} times since its requeue ({markers.iso(self.requeued_at)}", self.card()["stop"])

    def test_another_tickets_lines_do_not_count(self):
        other = [review(700 + n, self.requeued_at + timedelta(minutes=n), issue=1) for n in range(1, CAP + 1)]
        self.assertIsNone(self.card(entries=self.first + other))
        self.assertEqual(reviewcap.used(self.first + other, REPO, 1), CAP)


if __name__ == "__main__":
    unittest.main()
