"""Every card that needs a person carries its reason.

On 3 Dec 2026 the status feed listed 46 blocked cards, 23 of them with no
`why`: the plan step read the comments of only 30 of the 73 marked items a
tick, and the rest went out empty, so neither VECTOR nor the owner's Status
could act on them. Each source of a reason is tested here, in its order:
the planner's parked line, the system's own words on the item, those on its
open pull request (a fix run's), the last run's result, who put the label
on and when, and the planner's word."""

import unittest

import fake_github as fx
from fake_github import BOT, NOW, OWNER, FakeGitHub

from agentlib import feed, markers, planner
from agentlib.github import GitHubError

TICK = 9001
BLOCKED_RECORD = ("Agent run (new work) for #{n}: started x, took 9m 2s (limit 90 min), turns 31 (limit 150), account 1, result: no pull request "
                  "(the agent said it cannot be done honestly as asked; its reason is in the comment above). Labelled `agent-blocked`: decide what the "
                  "agent asked, then remove `agent-blocked` (that one step; leave `agent-ready` on).")


class Batching(FakeGitHub):
    """A client with GitHub's batched comment read (agentlib/github.py
    `comments_many`), counting what it is asked one by one."""

    def __init__(self):
        super().__init__()
        self.alone = 0
        self.batched = []

    def comments_many(self, owner, wanted):
        self.batched.append(list(wanted))
        return {(repo, number): list(self.comment_map.get((repo, number), [])) for repo, number in wanted}

    def comments(self, owner, name, number, since=None):
        self.alone += 1
        return super().comments(owner, name, number, since)


def blocked_issue(gh, number, repo="app", by=OWNER, at=None, comments=()):
    """An issue its start label is on and that `by` then blocked."""
    gh.items.setdefault(repo, []).append(fx.issue(number, ("agent-ready", "agent-blocked")))
    gh.events[(repo, number)] = [fx.labeled("agent-ready", OWNER, fx.ago(hours=5)), fx.labeled("agent-blocked", by, at or fx.ago(hours=2))]
    if comments:
        gh.comment_map[(repo, number)] = list(comments)


def feed_of(gh, plan=None):
    plan = plan if plan is not None else planner.build_plan(fx.cfg(), gh, NOW, 2, [], facts=feed.collect)
    return plan, feed.build(fx.cfg(), gh, plan, [], NOW, True, TICK)


def card(f, repo, number):
    (found,) = [e for e in f["needs_person"] if e["repo"] == repo and number in (e.get("issue"), e.get("pr"))]
    return found


class EveryMarkedItemIsRead(unittest.TestCase):
    def test_past_thirty_every_blocked_card_has_its_reason_from_the_batched_read(self):
        gh = Batching()
        gh.add_repo("app")
        for n in range(1, 47):
            blocked_issue(gh, n, comments=[fx.comment(BLOCKED_RECORD.format(n=n), at=fx.ago(hours=3))])
        plan, f = feed_of(gh)
        self.assertEqual(len(f["needs_person"]), 46)
        self.assertEqual([e for e in f["needs_person"] if not e["why"]], [])
        self.assertTrue(all(e["why"].startswith("no pull request (the agent said it cannot be done honestly") for e in f["needs_person"]))
        self.assertEqual(gh.alone, 0, "all of them in the batched query, none on its own")
        self.assertNotIn("without their reason", " ".join(plan["status"]["warnings"]))

    def test_one_by_one_reads_stay_bounded_and_the_rest_still_say_who_blocked_them(self):
        gh = FakeGitHub()          # no batched read: every read is one of its own
        gh.add_repo("app")
        count = feed.MAX_EXPLAINED + 5
        for n in range(1, count + 1):
            blocked_issue(gh, n, comments=[fx.comment(BLOCKED_RECORD.format(n=n), at=fx.ago(hours=3))])
        plan, f = feed_of(gh)
        whys = [e["why"] for e in f["needs_person"]]
        self.assertEqual(len(whys), count)
        self.assertTrue(all(whys), whys)
        self.assertEqual(sum(w.startswith("no pull request") for w in whys), feed.MAX_EXPLAINED)
        self.assertEqual(sum(w.startswith(f"blocked by {OWNER} at ") for w in whys), 5)


class Sources(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def test_a_block_set_by_a_person_names_them_and_when(self):
        at = fx.ago(hours=2)
        blocked_issue(self.gh, 9, by="nick", at=at, comments=[fx.comment("Can we hold this until Monday?", user="nick")])
        plan, f = feed_of(self.gh)
        entry = card(f, "app", 9)
        self.assertEqual(entry["why"], f"blocked by nick at {at}; no reason was recorded")
        self.assertEqual(entry["since"], at)
        self.assertEqual(next(i for i in plan["status"]["items"] if i["number"] == 9)["marked"], {"by": "nick", "at": at})

    def test_a_fix_run_block_takes_its_reason_from_the_pull_request(self):
        # The reviewer's finding contradicts the issue: the fix run labels the
        # issue, and its record, with the reason, is on the pull request.
        blocked_issue(self.gh, 7, comments=[fx.comment("Agent run (new work) for #7: started x, took 3m 0s (limit 90 min), turns 9 (limit 150), "
                                                       "account 1, result: pull request #12.", at=fx.ago(hours=6))])
        self.gh.add_pull("app", 12, 7)
        self.gh.comment_map[("app", 12)] = [fx.comment(
            "Agent run (fix) for #12: started x, took 4m 0s (limit 90 min), turns 12 (limit 150), account 1, result: start 2 pushed nothing "
            "(the reviewer's finding contradicts the issue). Labelled `agent-blocked`: decide what the reviewer raised, then remove `agent-blocked`.",
            at=fx.ago(hours=2))]
        _, f = feed_of(self.gh)
        entry = card(f, "app", 7)
        self.assertEqual(entry["why"], "start 2 pushed nothing (the reviewer's finding contradicts the issue)")
        self.assertEqual(entry["since"], fx.ago(hours=2))

    def test_the_newer_of_the_issues_and_the_pull_requests_reason_wins(self):
        old = ("Agent run (new work) for #7: started x, took 1m 0s (limit 90 min), turns 2 (limit 150), account 1, result: no pull request (a later stop). "
               "Labelled `agent-stuck`: remove that label to let an agent try again.")
        fix = ("Agent run (fix) for #12: started x, took 4m 0s (limit 90 min), turns 12 (limit 150), account 1, result: start 2 pushed nothing "
               "(the reviewer's finding contradicts the issue). Labelled `agent-blocked`: decide what the reviewer raised, then remove `agent-blocked`.")
        blocked_issue(self.gh, 7, comments=[fx.comment(old, at=fx.ago(days=2))])
        self.gh.add_pull("app", 12, 7)
        self.gh.comment_map[("app", 12)] = [fx.comment(fix, at=fx.ago(hours=2))]
        _, f = feed_of(self.gh)
        self.assertEqual(card(f, "app", 7)["why"], "start 2 pushed nothing (the reviewer's finding contradicts the issue)")
        self.gh.comment_map[("app", 7)] = [fx.comment(old, at=fx.ago(hours=1))]
        _, f = feed_of(self.gh)
        self.assertEqual(card(f, "app", 7)["why"], "no pull request (a later stop)")

    def test_without_the_systems_words_the_last_runs_result_is_the_reason(self):
        blocked_issue(self.gh, 5, comments=[
            fx.comment("Agent run (new work) for #5: started x, took 1m 0s (limit 90 min), turns 2 (limit 150), account 1, result: no pull request "
                       "(the agent's note was withheld).", at=fx.ago(hours=4)),
            fx.comment("Agent run (new work) for #5: started x, took 2m 0s (limit 90 min), turns 5 (limit 150), account 2, result: no pull request "
                       "(the agent stopped: the file it needs is read-only). [Run](https://github.com/acme/control/actions/runs/7)", at=fx.ago(hours=2)),
            fx.comment("Agent run (new work) for #5: a record by someone else, result: nothing.", user="mallory", at=fx.ago(hours=1)),
        ])
        _, f = feed_of(self.gh)
        entry = card(f, "app", 5)
        self.assertEqual(entry["why"], "its last run: no pull request (the agent stopped: the file it needs is read-only)")
        self.assertEqual(entry["since"], fx.ago(hours=2))

    def test_the_agents_own_note_still_comes_first(self):
        note = "The agent says this cannot be done honestly as asked, and why:\n\n> # Blocked: the reviewer's fix needs a read-only test file opened"
        blocked_issue(self.gh, 4, comments=[fx.comment(note, at=fx.ago(hours=1))])
        _, f = feed_of(self.gh)
        self.assertEqual(card(f, "app", 4)["why"], "the agent said it cannot be done honestly as asked; its reason is in its comment there")

    def test_a_stuck_item_with_no_words_says_who_marked_it(self):
        self.gh.items["app"].append(fx.issue(3, ("agent-stuck",)))
        self.gh.events[("app", 3)] = [fx.labeled("agent-stuck", OWNER, fx.ago(hours=8))]
        _, f = feed_of(self.gh)
        self.assertEqual(card(f, "app", 3)["why"], f"marked stuck by {OWNER} at {fx.ago(hours=8)}; no reason was recorded")

    def test_events_that_cannot_be_read_still_leave_a_reason(self):
        self.gh.items["app"].append(fx.issue(3, ("agent-blocked",)))
        self.gh.fail["issue_events"] = GitHubError(502, "GET", "x", "bad gateway")
        plan = planner.build_plan(fx.cfg(), self.gh, NOW, 2, [], facts=feed.collect)
        _, f = feed_of(self.gh, plan)
        self.assertEqual(card(f, "app", 3)["why"], "blocked; no reason was recorded, and who did it could not be read")
        self.assertIn("app#3: its events could not be read (502), so who marked it is missing", plan["status"]["warnings"])


class Order(unittest.TestCase):
    """`needs_reason` on its own, and on a plan as the planner writes it."""

    def item(self, number, labels=("agent-ready", "agent-blocked"), why="", since="", marked=None):
        return {"repo": "app", "number": number, "pull": False, "bot": False, "title": "A title", "labels": list(labels), "updated_at": "",
                "issue": None, "draft": False, "why": why, "since": since, **({"marked": marked} if marked else {})}

    def build(self, waiting, items):
        plan = {"generated_at": markers.iso(NOW), "actions": [], "waiting": list(waiting), "accounts": {"count": 1, "limited": {}}, "schedules": [],
                "warnings": [], "status": {"items": list(items), "merged": [], "merged_complete": True, "warnings": []}}
        gh = FakeGitHub()
        gh.add_repo("app")
        return feed.build(fx.cfg(), gh, plan, [], NOW, True, TICK)

    def test_a_parked_runs_line_comes_first(self):
        parked = {"repo": "app", "number": 9, "kind": "blocked", "why": "parked on Q-12: it carries on from where it stopped when a person answers Q-12"}
        f = self.build([parked], [self.item(9, why="no pull request (the agent asked a question)", since=fx.ago(hours=1))])
        self.assertEqual(card(f, "app", 9)["why"], parked["why"])

    def test_the_planners_other_words_come_after_who_marked_it(self):
        word = {"repo": "app", "number": 9, "kind": "blocked", "why": "the agent said it cannot do this honestly as asked: VECTOR decides what it asked"}
        at = fx.ago(hours=2)
        f = self.build([word], [self.item(9, marked={"by": "nick", "at": at})])
        self.assertEqual((card(f, "app", 9)["why"], card(f, "app", 9)["since"]), (f"blocked by nick at {at}; no reason was recorded", at))
        f = self.build([word], [self.item(9)])
        self.assertEqual(card(f, "app", 9)["why"], word["why"])

    def test_never_empty(self):
        for kind in ("blocked", "stuck"):
            for said in (None, "", "   "):
                for marked in (None, {}, {"by": ""}):
                    for wait in (None, {}, {"why": ""}):
                        self.assertTrue(feed.needs_reason(kind, said, marked, wait))
        self.assertEqual(feed.needs_reason("stuck", "", None, None), "marked stuck; no reason was recorded, and who did it could not be read")

    def test_who_marked_it_is_the_last_to_put_the_label_on(self):
        events = [fx.labeled("agent-blocked", "nick", fx.ago(hours=5)), {"event": "unlabeled", "label": {"name": "agent-blocked"}, "actor": {"login": OWNER},
                  "created_at": fx.ago(hours=4)}, fx.labeled("agent-blocked", BOT, fx.ago(hours=1)), fx.labeled("agent-ready", OWNER, fx.ago(minutes=5))]
        self.assertEqual(feed.marked_by(events, "agent-blocked"), {"by": BOT, "at": fx.ago(hours=1)})
        self.assertEqual(feed.marked_by([fx.labeled("agent-blocked", "<b>x</b>")], "agent-blocked")["by"], "an unknown account")
        self.assertIsNone(feed.marked_by(events, "agent-stuck"))


if __name__ == "__main__":
    unittest.main()
