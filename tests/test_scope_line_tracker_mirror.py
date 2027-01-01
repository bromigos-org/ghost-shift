"""A Plane item's issue whose description carries a ghost's key is not a
lead or ghost ticket missing its line.

On 2026-12-08 the system's checks refused control#1910 seven times, and
brodec#726, cutroom#2, #3 and #4 seven more, with "it is a ticket the lead
started, and what it may touch cannot be read from its line in the Lead
ledger". Each was an issue the bot filed for a Plane item ("Filed for a ghost
from Plane."); the item's description, copied into the body, ended with the
ghost's key line ("For the system: key ghost/47881575083/author/1"), because
the ghost's ticket went to Plane first. The planner started it on its Plane
ledger line (`plane_start`), but the work run's `lead_scope_of` saw the key
and the bot's label, found no Ghost tickets line, and called it unreadable:
every writer run on it was spent and refused.

Now such an issue is read by its tracker line: no lead bounds, as the planner
started it. A ticket whose line really cannot be read does not start a writer:
the prepare job stops with `scope_unreadable`, and the finish job takes the
start back."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

import fake_github as fx  # noqa: E402
from fake_github import BOT, FakeGitHub  # noqa: E402

import work  # noqa: E402
import test_plane as tp  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

# control#1910's body as the bot filed it (shortened), from the Plane item
# ticket 1711: the item's text, the ghost's key line in it, then the footer.
BODY_1910 = """For the lead

The lead accepts or declines routine proposals like this one, and writes why here.

What this is

Connect the memory service's consolidation export to the notebook compiler.

Details for whoever does the work

- Kind: follow-up; about 180 changed lines
- Repository: agents

For the system: key ghost/47881575083/author/1

---
Filed for a ghost from Plane.
Plane item: [ACME-7](https://plane.example/acme/browse/ACME-7/) (%s)
The task is the item's title and description as they were when this issue was filed: later edits in Plane do not reach it. What happens here is written back to the item.""" % tp.uid(7)

INPUTS = {"repo": "app", "issue": 501}


def mirrored_issue():
    return dict(fx.issue(501, ("agent-filed", "agent-plane", "agent-ready"), user=BOT), body=BODY_1910)


class TheTrackersIssue(unittest.TestCase):
    def setUp(self):
        self.cfg = tp.cfg()
        self.control, self.gh = FakeGitHub(), FakeGitHub()
        self.control.add_repo(fx.CONTROL)
        # The tick filed it and put its start label on (agentlib/planner.py `plane_start`).
        self.gh.events[("app", 501)] = [fx.labeled("agent-ready", actor=BOT)]

    def test_without_its_plane_line_it_is_still_refused(self):
        """With no Plane line that counts, a ghost's key and the bot's label
        are still a ghost ticket without its line: refused, never unbounded."""
        self.assertEqual(work.lead_scope_of(self.control, self.cfg, INPUTS, self.gh, mirrored_issue()), work.UNREADABLE_LEAD_SCOPE,
                         "without a Plane line that counts it is still refused: a key and the bot's label alone are not bounds")

    def test_with_its_plane_line_it_has_no_lead_bounds(self):
        self.control.state_issue("Plane", tp.PLANE_ISSUE, [tp.ledger_line(issue=501)])
        self.assertEqual(work.lead_scope_of(self.control, self.cfg, INPUTS, self.gh, mirrored_issue()), work.NO_LEAD_SCOPE)
        scope, why = work.read_lead_scope(work.NO_LEAD_SCOPE)
        self.assertEqual((scope, why), (None, ""), "the system's checks pass it on")

    def test_only_a_plane_line_that_counts_lifts_it(self):
        for why, line in (("another issue", tp.ledger_line(issue=502)),
                          ("a person wrote it", tp.ledger_line(issue=501, user="mallory")),
                          ("not a tick run", tp.ledger_line(issue=501, run=fx.work_run("app", 501)))):
            self.control.control_issues.clear()
            self.control.state_issue("Plane", tp.PLANE_ISSUE, [line])
            self.assertEqual(work.lead_scope_of(self.control, self.cfg, INPUTS, self.gh, mirrored_issue()), work.UNREADABLE_LEAD_SCOPE, why)

    def test_a_ghost_tickets_line_still_bounds_it_first(self):
        """A Ghost tickets `start` line for the issue is read before anything
        else, as before: its block is the bounds."""
        import test_ghost_tickets as tg
        self.control.state_issue("Ghost tickets", 9, [tg.ghost_line("ghost/47881575083/author/1", issue=501, outcome="start", rule="start_alone.fix")])
        self.control.state_issue("Plane", tp.PLANE_ISSUE, [tp.ledger_line(issue=501)])
        found = work.lead_scope_of(self.control, self.cfg, INPUTS, self.gh, mirrored_issue())
        self.assertNotIn(found, (work.NO_LEAD_SCOPE, work.UNREADABLE_LEAD_SCOPE))

    def test_a_plane_ledger_that_cannot_be_read_fails_the_job(self):
        """Not read is not "none": the prepare job fails, as for the other ledgers."""
        self.control.state_issue("Plane", tp.PLANE_ISSUE, [tp.ledger_line(issue=501)])
        self.control.fail["comments"] = GitHubError(502, "GET", "comments", "Bad Gateway")
        with self.assertRaises(GitHubError):
            work.lead_scope_of(self.control, self.cfg, INPUTS, self.gh, mirrored_issue())


if __name__ == "__main__":
    unittest.main()
