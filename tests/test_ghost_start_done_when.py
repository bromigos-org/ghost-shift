"""The planner's ghost-ticket intake: a ticket the system files by itself with
no "Done when", or a blank one, stays a proposal and never dispatches a
ghost; one with a "Done when" starts as before (control#2265, ticket 451, as
the lead narrowed it on 2026-12-15).

Each case runs a real tick (planner.build_plan) on the fixtures of
test_ghost_tickets.py's `Starting`, in which a ghost's small fix starts by
itself (`start_alone.fix`). The tick's own planner and the arguments it
decided the ticket with are kept, and the same decision is asked again with
only the ticket's "Done when" changed: everything else that makes it
startable stays as the tick had it.

The ledger intake test uses ghosttickets.parse_file and request_comment for
a dash, which both allow. For missing and whitespace-only acceptance it
edits the serialized ledger row directly because parse_file refuses those
inputs. It runs the real request reader, planner and filing action.
"""

import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_github as fx  # noqa: E402,F401  (sets sys.path for agentlib)
import test_ghost_tickets as gt  # noqa: E402
from agentlib import ghosttickets, planner, policy as policies  # noqa: E402

BLANKS = {"missing": None, "empty": "", "spaces": "  \n\t ", "a dash": "-"}

SPLIT_POLICY = gt.POLICY + "split:\n  enabled: true\n"
SCHEDULE_POLICY = gt.POLICY.replace("provenance: [owner_verified, ghost_filed]", "provenance: [owner_verified, ghost_filed, schedule_filed]")


def without_done_when(item: dict, blank) -> dict:
    changed = dict(item)
    if blank is None:
        changed.pop("acceptance", None)
    else:
        changed["acceptance"] = blank
    return changed


class Intake(unittest.TestCase):
    """A ghost's, a scheduled job's and a split part's ticket at the start
    decision, after a tick in which it would start. The fixtures are
    Starting's own, borrowed (not inherited, so its tests do not run twice)."""
    setUp_planning, reviews, filed = gt.Planning.setUp, gt.Planning.reviews, gt.Planning.filed
    setUp, plan, small = gt.Starting.setUp, gt.Starting.plan, gt.Starting.small

    def test_ledger_intake_files_a_proposal_without_a_ready_label(self):
        valid = gt.items(self.small())[0]
        for name, blank in BLANKS.items():
            with self.subTest(name=name):
                if blank == "-":
                    request = gt.request_line(gt.items(dict(self.small(), acceptance=blank)))
                else:
                    request = gt.request_line([valid])
                    marker, payload = request["body"].split("\n", 1)
                    body = json.loads(payload)
                    body["items"][0] = without_done_when(body["items"][0], blank)
                    request["body"] = f"{marker}\n{json.dumps(body)}"
                self.reviews(request)

                plan = self.plan()
                self.assertEqual(
                    [(action["outcome"], action["rule"]) for action in self.filed(plan)],
                    [("propose", "ghost.no-done-when")],
                )
                (entry,) = ghosttickets.request_entries([request], gt.ACTIONS_BOT)
                (item,) = entry["items"]
                self.assertEqual(item["acceptance"], "")
                acting = gt.Acting()
                acting.setUp()
                with mock.patch.dict(os.environ, {"LEAD_AUTOSTART": "true"}):
                    actor = acting.act(*self.filed(plan))
                self.assertEqual(actor.failed, 0, actor.results)
                self.assertEqual(acting.gh.did("add_labels"), [])
                (line,) = acting.ledger()
                self.assertEqual((line["outcome"], line["rule"]), ("propose", "ghost.no-done-when"))

    def tick(self, policy_text=gt.POLICY):
        """One tick with a ghost's small fix; returns its filed actions and
        each (planner, args, kwargs, result) the start decision was asked."""
        self.policy = policies.parse(policy_text)
        self.reviews(gt.request_line(gt.items(self.small())))
        asked = []
        real = planner._Planner.ghost_start_decision

        def kept(me, *args, **kwargs):
            result = real(me, *args, **kwargs)
            # As they were when asked: the tick appends a start to its open
            # starts afterwards, which would count against asking again.
            asked.append((me, tuple(list(a) if isinstance(a, list) else a for a in args), kwargs, result))
            return result

        with mock.patch.object(planner._Planner, "ghost_start_decision", autospec=True, side_effect=kept):
            filed = self.filed(self.plan())
        self.assertTrue(asked, "the tick asked the start decision")
        return filed, asked

    def again(self, asked, item=None, **over):
        """The tick's own decision asked again, with another item or family."""
        me, args, kwargs, _result = asked[0]
        kwargs = dict(kwargs, **over)
        return me.ghost_start_decision(item if item is not None else args[0], *args[1:], **kwargs)

    def test_a_ghosts_ticket_with_a_done_when_starts_by_the_existing_path(self):
        filed, asked = self.tick()
        (found,) = filed
        self.assertEqual((found["outcome"], found["rule"]), ("start", "start_alone.fix"))
        self.assertEqual(asked[0][3], ("start", "start_alone.fix"))
        self.assertEqual(self.again(asked), ("start", "start_alone.fix"), "asked again unchanged, it still starts")

    def test_a_ghosts_ticket_with_no_or_a_blank_done_when_stays_a_proposal(self):
        _filed, asked = self.tick()
        item = asked[0][1][0]
        for name, blank in BLANKS.items():
            with self.subTest(name):
                self.assertEqual(self.again(asked, without_done_when(item, blank)), ("propose", "ghost.no-done-when"))
        self.assertEqual(self.again(asked, dict(item, acceptance="`python3 -m unittest tests.test_parser` exits 0")),
                         ("start", "start_alone.fix"), "any Done when that says something starts as before")

    def test_a_scheduled_jobs_ticket_with_no_or_a_blank_done_when_stays_a_proposal(self):
        _filed, asked = self.tick(SCHEDULE_POLICY)
        item = asked[0][1][0]
        self.assertEqual(self.again(asked, scheduled=True, family="schedule"), ("start", "start_alone.fix"),
                         "the scheduled job's ticket with its Done when starts")
        for name, blank in BLANKS.items():
            with self.subTest(name):
                self.assertEqual(self.again(asked, without_done_when(item, blank), scheduled=True, family="schedule"),
                                 ("propose", "schedule.no-done-when"))

    def test_a_split_parts_ticket_with_no_or_a_blank_done_when_stays_a_proposal(self):
        _filed, asked = self.tick(SPLIT_POLICY)
        item = asked[0][1][0]
        self.assertEqual(self.again(asked, family="split"), ("start", "start_alone.fix"), "the split part with its Done when starts")
        for name, blank in BLANKS.items():
            with self.subTest(name):
                self.assertEqual(self.again(asked, without_done_when(item, blank), family="split"), ("propose", "split.no-done-when"))

    def test_a_proposal_held_without_a_done_when_is_never_queued_to_start(self):
        """Held by a cap, it would be queued to start once the window is
        free (triage `would_start`); without a Done when it is not."""
        _filed, asked = self.tick(gt.POLICY + "triage:\n  lead:\n    enabled: true\n")
        me, args, _kwargs, _result = asked[0]
        item, made, origin, depth, repo, policy = args[:6]
        lane_with, _why = me.triage_lane(item, made, origin, depth, repo, policy, "ghost.starts_per_day", False)
        lane_without, _why = me.triage_lane(without_done_when(item, ""), made, origin, depth, repo, policy, "ghost.starts_per_day", False)
        self.assertEqual(lane_with, "queued", "with its Done when it waits for the window")
        self.assertEqual(lane_without, "lead", "without one it is a proposal on the lead's lane")


if __name__ == "__main__":
    unittest.main()
