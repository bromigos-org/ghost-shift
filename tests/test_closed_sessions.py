"""A session whose issue was closed some other way than a ghost's merge stops
asking anyone for anything (docs/sessions.md, "Closed without the ghost"):
the plan's `status.closed` lists the issue with how it was settled and by
what, and the session step sends its session a `done` state, so its card
leaves Needs you and Proposed on every surface. Every tick looks back 30
days, so the cards that were already stale when this shipped are cleared by
the first tick."""

import unittest
from unittest import mock

import fake_github as fx

from agentlib import config, feed, sessions

import test_status as ts


def closed(number, labels, reason="completed", by="owner", closer=None, at=None, title="A ticket"):
    return {"number": number, "title": title, "labels": list(labels), "closed_at": at or fx.ago(hours=2), "reason": reason, "by": by, "closer": closer}


def close(gh, repo, number, **kwargs):
    """The issue leaves the open list and is closed on GitHub."""
    item = next(i for i in gh.items[repo] if i["number"] == number)
    gh.items[repo].remove(item)
    labels = [label["name"] if isinstance(label, dict) else label for label in item.get("labels") or []]
    gh.closed_issue_map.setdefault(repo, []).append(closed(number, labels, title=item.get("title") or "", **kwargs))


def states(gh) -> dict:
    """The session step's states for this fleet: the feed's, then the closed ones (scripts/session_tick.py)."""
    plan = ts.plan_of(gh)
    built = ts.built(gh, plan)
    ctx = sessions.Context("acme", "acme", ts.CONTROL, "https://github.com", {"app": 101, "web": 102})
    events = sessions.feed_events(ctx, built) + sessions.closed_events(ctx, plan["status"]["closed"], built)
    return {(e["payload"]["repo"], e["payload"]["issue"]): e["payload"] for e in events if e["type"] == "state.changed"}


def closed_of(gh) -> list:
    return [(c["repo"], c["issue"], c["reason"]) for c in ts.plan_of(gh)["status"]["closed"]]


class Closed(unittest.TestCase):
    def test_each_kind_of_waiting_card_resolves_when_its_issue_closes(self):
        gh = ts.proposals()
        before = states(gh)
        self.assertEqual((before[("app", 9)]["lane"], before[("web", 6)]["lane"], before[("app", 40)]["lane"]), ("needs_you", "needs_you", "proposed"),
                         "stuck, blocked, and a proposal that waits for a yes")
        close(gh, "app", 9, closer={"kind": "pull", "repo": "web", "number": 443, "author": "owner", "branch": "fix-lint"})
        close(gh, "web", 6, reason="not_planned", by="owner")
        close(gh, "app", 40, reason="duplicate", closer={"kind": "commit"})
        after = states(gh)
        for key in (("app", 9), ("web", 6), ("app", 40)):
            self.assertEqual((after[key]["lane"], after[key]["next_actor"], after[key].get("ask")), ("done", "nobody", None), key)
        self.assertEqual(after[("app", 9)]["plain"], "Closed on GitHub as done by web#443. Nothing waits on anyone.")
        self.assertEqual(after[("web", 6)]["plain"], "Closed on GitHub as not planned by owner: dropped. Nothing waits on anyone.")
        self.assertEqual(after[("app", 40)]["plain"], "Closed on GitHub as a duplicate by a commit: dropped. Nothing waits on anyone.")
        self.assertEqual(sorted(closed_of(gh)), [("app", 9, "completed"), ("app", 40, "duplicate"), ("web", 6, "not_planned")])
        self.assertNotIn(("app", 9), {(e["repo"], e["issue"]) for e in ts.built(gh)["needs_person"]})
        self.assertNotIn("closed", ts.built(gh), "not a list of the feed: the Status issue is unchanged")

    def test_what_is_not_listed(self):
        gh = ts.fleet()
        # a ghost's own merge closed it: `recent` says so already
        gh.closed_issue_map["app"] = [closed(3, ["agent-ready"], closer={"kind": "pull", "repo": "app", "number": 20, "author": "acme-agent[bot]",
                                                                         "branch": "agent/issue-3"}),
                                      closed(77, ["bug"]),                                       # never the system's
                                      closed(78, ["agent-stuck"], at=fx.ago(days=31)),           # older than the window
                                      closed(8, ["agent-ready"])]                                # open again: the feed lists it
        self.assertEqual(closed_of(gh), [("app", 8, "completed")])
        self.assertEqual(states(gh)[("app", 8)]["lane"], "waiting", "the feed's state, not a closed one")

    def test_a_change_the_merge_line_carried_from_the_forge_is_the_ghosts_merge(self):
        """2026-12-23: the line's App opened 53 of the ghosts' changes; the board named none of them, so the store was told
        of 103 merges of 156 and each ticket read "Closed on GitHub as done by" its own pull request."""
        def carried(label="forge-shipped", body="Closes #3\n<!-- forge-ship {\"issue\":3} -->", login="the-line[bot]"):
            gh = ts.fleet()
            pull = {**ts.closed_pull(21, 3, "Carried", merged=fx.ago(hours=1), user=login), "labels": [{"name": label}], "body": body}
            gh.closed_pull_map["app"] = [pull]
            gh.closed_issue_map["app"] = [closed(3, ["agent-ready"], closer={"kind": "pull", "repo": "app", "number": 21, "author": "the-line", "branch": "agent/issue-3"})]
            facts = ts.plan_of(gh)["status"]
            return [m["pr"] for m in facts["merged"]], facts["closed"], gh
        named = config.parse(fx.BUSINESS + 'merge_queue:\n  app: "the-line[bot]"\n')
        with mock.patch.object(fx, "cfg", lambda: named):
            merged, elsewhere, gh = carried()
            self.assertEqual((merged, elsewhere), ([21], []))
            ctx = sessions.Context("acme", "acme", ts.CONTROL, "https://github.com", {"app": 101, "web": 102})
            told = [e["payload"]["pr"] for e in sessions.feed_events(ctx, ts.built(gh)) if e["type"] == "pr.merged"]
            self.assertEqual(told, [21], "the store hears of it as a merge")
            self.assertEqual(carried(label="other")[0], [], "the App's other pull requests carry no ghost's change")
            self.assertEqual(carried(body="Closes #3")[0], [])
            self.assertEqual(carried(login="another[bot]")[0], [])
        self.assertEqual(carried()[0], [], "a business that names no merge line's App")

    def test_a_repository_that_cannot_be_read_waits(self):
        from agentlib.github import GitHubError
        gh = ts.fleet()
        gh.closed_issue_map["web"] = [closed(5, ["agent-stuck"])]
        gh.fail["closed_issues:app"] = GitHubError(502, "POST", "graphql", "down")
        plan = ts.plan_of(gh)
        self.assertEqual([(c["repo"], c["issue"]) for c in plan["status"]["closed"]], [("web", 5)], "the other repositories are read")
        self.assertTrue(any("closed issues could not be read" in w for w in plan["status"]["warnings"]))


if __name__ == "__main__":
    unittest.main()


class Released(unittest.TestCase):
    """Work the system started that was taken off the ghosts without being
    closed (docs/sessions.md, "Taken off the ghosts"): every work label
    removed from its open issue, or its repository left scope. Its session
    gets a `done` state saying how, instead of sitting frozen (GS-70 and two
    more on 2026-12-01)."""

    def test_labels_taken_off_an_open_issue_end_its_session(self):
        gh = ts.proposals()
        gh.run_ledger(fx.started("app", 45, at=fx.ago(days=2)))
        item = next(i for i in gh.items["app"] if i["number"] == 45)
        gh.items["app"].remove(next(i for i in gh.items["app"] if i.get("number") == 46 and i.get("pull_request"))) if any(
            i.get("number") == 46 and i.get("pull_request") for i in gh.items["app"]) else None
        gh.pulls.pop(("app", 46), None)
        item["labels"] = [{"name": "bug"}]
        plan = ts.plan_of(gh)
        (released,) = [r for r in plan["status"]["released"] if r["issue"] == 45]
        self.assertEqual((released["repo"], released["how"]), ("app", "labels-removed"))
        built = ts.built(gh, plan)
        ctx = sessions.Context("acme", "acme", ts.CONTROL, "https://github.com", {"app": 101, "web": 102})
        (event,) = sessions.released_events(ctx, plan["status"]["released"], built)
        self.assertEqual((event["payload"]["lane"], event["payload"]["next_actor"], event["payload"]["phrase"]), ("done", "nobody", "Off the ghosts"))
        self.assertIn("work labels were taken off", event["payload"]["plain"])

    def test_a_repository_that_left_scope_ends_its_sessions_by_its_own_id(self):
        ctx = sessions.Context("acme", "acme", ts.CONTROL, "https://github.com", {"app": 101})
        released = [{"repo": "sandbox-work", "issue": 1, "repo_id": 555, "how": "repo-excluded", "why": "excluded by `sandbox-*`", "at": fx.ago(minutes=1)}]
        (event,) = sessions.released_events(ctx, released, {})
        self.assertEqual(event["session"]["anchor"], "github:555#1", "the session it already has")
        self.assertIn("no longer one ghosts work in (excluded by `sandbox-*`)", event["payload"]["plain"])
        self.assertEqual(sessions.released_events(ctx, released, {"working": [{"repo": "sandbox-work", "issue": 1}]}), [], "one the feed still lists")
        self.assertEqual(sessions.released_events(ctx, [dict(released[0], repo_id=None, repo="gone")], {}), [], "no id: no session to address")
