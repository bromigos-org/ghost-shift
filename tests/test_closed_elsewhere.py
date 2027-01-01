"""Re-checked right before a start and between fix rounds (2026-12-12; the
throughput analysis: 156 of 1,067 attempts, 15%, started on tickets that
were closed as not planned, re-scoped or done by a person): a ticket another
pull request already closes is not started (open: it waits; merged: the lead
closes or narrows it), and a fix round is not started on a ticket closed
while the round before ran. Business-neutral: made-up fixtures only."""
import unittest
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW, OWNER, FakeGitHub
from agentlib import planner
from agentlib.github import GitHubError

import work


def plan(gh):
    return planner.build_plan(fx.cfg(), gh, NOW, 2, ())


def works(p):
    return [a for a in p["actions"] if a["type"] == "work"]


def closer(number, state="open", author=OWNER, head="fix-parser", repo="example-org/app"):
    return {"number": number, "state": state, "merged_at": "2026-12-12T17:00:00Z" if state == "merged" else None, "author": author, "head": head,
            "repo": repo}


class BeforeAStart(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 7)
        self.gh.closers = {}
        self.org = fx.cfg().org

    def wait(self, p):
        (found,) = [w for w in p["waiting"] if w["number"] == 7]
        return found

    def test_with_no_other_pull_request_it_starts(self):
        self.assertEqual(len(works(plan(self.gh))), 1)

    def test_an_open_pull_request_that_closes_it_holds_the_start(self):
        self.gh.closers[("app", 7)] = [closer(31, repo=f"{self.org}/app")]
        p = plan(self.gh)
        self.assertEqual(works(p), [])
        self.assertEqual(self.wait(p)["kind"], "has-pr")
        self.assertIn(f"pull request #31 by {OWNER} already closes it", self.wait(p)["why"])
        # Closed without merging: it starts again.
        self.gh.closers[("app", 7)] = [closer(31, state="closed", repo=f"{self.org}/app")]
        self.assertEqual(len(works(plan(self.gh))), 1)

    def test_merged_work_that_closes_it_goes_to_the_lead_not_a_writer(self):
        self.gh.closers[("app", 7)] = [closer(12, state="merged", repo=f"{self.org}/site")]
        p = plan(self.gh)
        self.assertEqual(works(p), [])
        self.assertEqual(self.wait(p)["kind"], "cannot-pass")
        self.assertIn(f"pull request {self.org}/site#12 merged and says it closes this ticket", self.wait(p)["why"])

    def test_its_own_agent_branch_is_the_start_rules_and_a_failed_read_holds_nothing(self):
        self.gh.closers[("app", 7)] = [closer(40, author=BOT, head="agent/issue-7", repo=f"{self.org}/app", state="closed")]
        self.assertEqual(len(works(plan(self.gh))), 1)
        self.gh.closers[("app", 7)] = [closer(31)]
        self.gh.fail["closing_pulls"] = GitHubError(502, "POST", "graphql", "Bad Gateway")
        self.assertEqual(len(works(plan(self.gh))), 1)


    def test_with_no_writer_room_the_link_is_not_read(self):
        """2026-12-19: read first for every ready ticket, 166 GraphQL reads a tick with every writer out of room, and the
        Plan ran out of time before VECTOR's moves, choices and acts for nine hours. Now only for a ticket a writer can take."""
        self.gh.closers[("app", 7)] = [closer(31, repo=f"{self.org}/app")]
        self.gh.fail["closing_pulls"] = AssertionError("read only once a writer has room")
        no_room = ("claude", None, "no Claude account is free for it (limits reported in the last 5 h)")
        with mock.patch.object(planner._Planner, "writer_for", return_value=no_room):
            p = plan(self.gh)
        self.assertEqual(works(p), [])
        self.assertEqual(self.wait(p)["kind"], "queued")
        self.assertIn("no Claude account is free", self.wait(p)["why"])
        # Room again: the link is read before the start, and it holds it as before.
        del self.gh.fail["closing_pulls"]
        p = plan(self.gh)
        self.assertEqual((works(p), self.wait(p)["kind"]), ([], "has-pr"))


    def test_a_held_start_takes_no_account(self):
        """The review of control#4498: a start the closing link holds after a writer was found leaves the account choice as it was."""
        self.gh.add_issue("app", 8)

        def account_of(p, number):
            (work,) = [a for a in works(p) if a["issue"] == number]
            return work.get("account")
        self.gh.closers[("app", 7)] = [closer(31, repo=f"{self.org}/app")]
        held = plan(self.gh)
        self.assertEqual([a["issue"] for a in works(held)], [8])
        self.gh.closers[("app", 7)] = []
        both = plan(self.gh)
        alone = {7: account_of(both, 7), 8: account_of(both, 8)}
        self.assertNotEqual(alone[7], alone[8], "two starts in one tick go to two accounts")
        self.assertEqual(account_of(held, 8), alone[7], "#8 gets the account #7 would have had: #7 took none")


    def test_an_unreadable_permission_still_reads_the_closing_link_first(self):
        """The second review of control#4498: a restart skips the checks before the start (preflight_hold), so the permission
        read right before it is its first; failing, the ticket is held for a merged closing pull request, as before."""
        self.gh.closers[("app", 7)] = [closer(12, state="merged", repo=f"{self.org}/site")]
        with mock.patch.object(planner._Planner, "preflight_hold", return_value=False), \
                mock.patch.object(planner._Planner, "permissions", side_effect=GitHubError(502, "GET", "x", "Bad Gateway")) as read:
            p = plan(self.gh)
        self.assertEqual((works(p), self.wait(p)["kind"]), ([], "cannot-pass"))
        self.assertEqual(read.call_count, 1, "the one read right before the start, uncached because it failed")
        # With no closing pull request the read error is what holds it, as before.
        self.gh.closers[("app", 7)] = []
        with mock.patch.object(planner._Planner, "preflight_hold", return_value=False), \
                mock.patch.object(planner._Planner, "permissions", side_effect=GitHubError(502, "GET", "x", "Bad Gateway")):
            p = plan(self.gh)
        self.assertEqual(self.wait(p)["kind"], "queued")
        self.assertIn("could not read whether VECTOR's permission", self.wait(p)["why"])

    def test_a_held_start_leaves_no_words_of_its_writer_choice(self):
        self.gh.closers[("app", 7)] = [closer(31, repo=f"{self.org}/app")]
        seen = {}
        real = planner._Planner.dispatch_work

        def spy(self_, *args, **kwargs):
            done = real(self_, *args, **kwargs)
            seen[args[1]] = (self_.__dict__.get("choice"), self_.__dict__.get("choice_code"))
            return done
        with mock.patch.object(planner._Planner, "dispatch_work", spy):
            p = plan(self.gh)
        self.assertEqual(works(p), [])
        self.assertEqual(seen[7], ("", ""), "the held start's choice is put back")


class BetweenRounds(unittest.TestCase):
    def test_no_fix_round_on_a_ticket_closed_while_the_round_before_ran(self):
        run = {"repo": "app", "issue": 7, "round": 1}
        for issue, words in (({"state": "closed", "state_reason": "not_planned"}, "closed as not planned"),
                             ({"state": "closed", "state_reason": "completed"}, "closed as done"), ({"state": "closed"}, "closed while")):
            with mock.patch.object(work, "review_counts", side_effect=AssertionError("nothing more is read")):
                found, why = work.start_round(fx.cfg(), None, run, lambda name, default="": default, {}, NOW, issue=issue)
            self.assertIsNone(found)
            self.assertIn(words, why)
            self.assertIn("no further round starts", why)


if __name__ == "__main__":
    unittest.main()
