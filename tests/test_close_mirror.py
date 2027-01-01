"""A Plane item finished or cancelled closes its open GitHub copy
(agentlib/trackerclose.py, Planner.close_mirrors, act.py close_mirror;
docs/plane.md, "When the item closes in Plane"). The work-flow audit
(control#2149) found copies left open after their item closed, unless the
item was one of the owner's cards: a ghost could start work nobody wanted.
A copy closed this way sends nothing back to its item."""

import os
import unittest
from unittest import mock

import fake_github as fx
from fake_github import BOT, FakeGitHub

import act
from agentlib import markers, planner, trackerclose

import test_groom as tg
import test_plane as tp


class Plans(tp.Base):
    plan = tg.Planned.plan

    def setUp(self):
        super().setUp()
        self.ledger(tp.ledger_line())
        self.mirror()

    def doc(self, group="cancelled", keep=True, n=7):
        doc = tg.document()
        if keep:
            doc["keep"] = True
            doc["projects"][0]["keep"] = {"cards": [], "closed": [{"id": tp.uid(n), "ref": f"ACME-{n}", "group": group, "updated_at": fx.ago(hours=1)}]}
        return doc

    def closes(self, p):
        return [a for a in p["actions"] if a["type"] == "close_mirror"]

    def test_a_cancelled_item_closes_its_copy_as_not_planned(self):
        p = self.plan(doc=self.doc())
        (close,) = self.closes(p)
        self.assertEqual((close["repo"], close["issue"], close["item"], close["ref"], close["reason"]), ("app", 501, tp.uid(7), "ACME-7", "not_planned"))
        self.assertIn("ACME-7 was cancelled in the tracker, so this copy is closed as not planned", close["comment"])
        self.assertIn("app", p["write_repos"])
        self.assertEqual([u for u in p["plane_updates"] if u["item"] == tp.uid(7)], [], "no \"picked up\": it would reopen the item")

    def test_a_finished_item_closes_its_copy_as_completed(self):
        (close,) = self.closes(self.plan(doc=self.doc("completed")))
        self.assertEqual(close["reason"], "completed")

    def test_nothing_without_the_closed_list_or_for_another_item(self):
        self.assertEqual(self.closes(self.plan(doc=self.doc(keep=False))), [])
        self.assertEqual(self.closes(self.plan(doc=self.doc(n=8))), [])

    def handed_off(self, group="completed", merged=True, labels=("agent-builder",), user=BOT):
        """ACME-7, a builder's hand-off of app#4: its own ticket app#501 is closed, merged as app#13 or not."""
        self.gh.items["app"] = [fx.issue(4, list(labels), user=user)]
        doc = self.doc(group)
        doc["projects"][0]["keep"]["closed"][0]["key"] = "builder/app/4"
        if merged:
            self.gh.run_ledger(fx.comment(markers.merged_marker("app", 501, 13, fx.SHA, fx.TICK_RUN, "tick"), user=fx.ACTIONS_BOT))
        return self.closes(self.plan(doc=doc))

    def test_a_done_handoff_closes_the_ticket_it_was_for(self):
        (close,) = self.handed_off()
        self.assertEqual((close["repo"], close["issue"], close["reason"]), ("app", 4, "completed"))
        self.assertIn("ACME-7: app#13 merged, and the card is done", close["comment"])

    def test_the_first_ticket_stays_open_while_nothing_of_it_merged_or_somebody_took_it(self):
        for why in ({"merged": False}, {"group": "cancelled"}, {"labels": ("agent-ready",)}, {"user": "nick"}):
            self.assertEqual(self.handed_off(**why), [], why)

    def test_only_the_systems_own_copy(self):
        self.gh.items["app"][0]["user"] = {"login": "nick"}
        self.assertEqual(self.closes(self.plan(doc=self.doc())), [])

    def test_the_closed_copy_says_nothing_back(self):
        self.gh.items["app"] = []                     # closed now, without a merge
        p = self.plan(doc=self.doc())
        self.assertEqual(self.closes(p), [])
        self.assertEqual([u for u in p["plane_updates"] if u["item"] == tp.uid(7)], [], "the item is closed already: no loop")

    def test_the_cap(self):
        with mock.patch.object(planner, "MIRROR_CLOSES_PER_TICK", 0):
            p = self.plan(doc=self.doc())
        self.assertEqual(self.closes(p), [])
        self.assertTrue(any("more copies of closed items" in w for w in p["warnings"]))


class Acts(unittest.TestCase):
    def run_one(self, reason, labels=("agent-filed", "agent-plane", "agent-ready"), said=False):
        gh = FakeGitHub()
        gh.items["app"] = [fx.issue(501, list(labels), user=BOT)]
        gh.branch_pulls[("app", "agent/issue-501")] = [fx.pull(13, 501), fx.pull(14, 501, user="nick")]
        if said:
            gh.comment_map[("app", 501)] = [fx.comment(trackerclose.mirror_comment("ACME-7", "cancelled", "id-7"))]
        actor = act.Actor(fx.cfg(), gh, gh, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": [{"type": "close_mirror", "repo": "app", "issue": 501, "item": "id-7", "ref": "ACME-7", "reason": reason,
                                    "comment": trackerclose.mirror_comment("ACME-7", "cancelled" if reason == "not_planned" else "completed", "id-7"),
                                    "labels": list(labels), "why": "closed"}]})
        return gh

    def test_cancelled_closes_the_issue_and_the_bots_pull_request(self):
        gh = self.run_one("not_planned")
        self.assertEqual([e[1:] for e in gh.did("close_issue")], [("app", 501, "not_planned")])
        self.assertEqual([e[1:] for e in gh.did("close_pull")], [("app", 13)])
        self.assertEqual([e[1:] for e in gh.did("remove_label")], [("app", 501, "agent-ready")])
        (comment,) = gh.did("comment")
        self.assertIn("<!-- agent-tracker-closed item=id-7 -->", comment[3])

    def test_finished_leaves_the_pull_request_and_says_it_once(self):
        gh = self.run_one("completed", labels=("agent-filed", "agent-plane"), said=True)
        self.assertEqual([e[1:] for e in gh.did("close_issue")], [("app", 501, "completed")])
        self.assertEqual((gh.did("close_pull"), gh.did("comment"), gh.did("remove_label")), ([], [], []))


class Finished(tp.Base):
    """The ghost's own pull request of a ticket that closed with its item (2026-12-25: control#6076 stood open for a day, and
    control#6239 was opened by a run that was still going when its ticket closed)."""

    plan = tg.Planned.plan
    SAID = trackerclose.mirror_comment("ACME-7", "completed", "id-7")

    def setUp(self):
        super().setUp()
        self.gh.items["app"], self.gh.pulls[("app", 13)] = [fx.pr_item(13)], fx.pull(13, 501)
        self.ticket()

    def ticket(self, said=SAID, by=BOT, **over):
        self.closed = {**fx.issue(501, ["agent-filed"], user=BOT), "body": "", "state": "closed", "state_reason": "completed", "closed_by": {"login": by}, **over}
        self.gh.comment_map[("app", 501)] = [fx.comment(said)] if said else []
        real = FakeGitHub.issue
        self.gh.issue = lambda owner, name, number: dict(self.closed) if (name, number) == ("app", 501) else real(self.gh, owner, name, number)

    def closing(self):
        return [a for a in self.plan()["actions"] if a["type"] == "close_finished"]

    def test_it_is_closed_with_the_reason_and_its_branch_stays(self):
        (close,) = self.closing()
        self.assertEqual((close["repo"], close["number"], close["issue"], close["sha"]), ("app", 13, 501, fx.SHA))
        self.assertIn("ACME-7 was finished in the tracker and its ticket #501 is closed", close["comment"])
        self.assertIn("its branch stays", close["comment"])

    def test_a_cancelled_items_late_one_too(self):
        self.ticket(trackerclose.mirror_comment("ACME-7", "cancelled", "id-7"), state_reason="not_planned")
        self.assertIn("ACME-7 was cancelled", self.closing()[0]["comment"])

    def test_not_while_something_goes_for_it(self):
        for name, change in (("a run", lambda: self.gh.items["app"][0]["labels"].append({"name": self.cfg.label("working")})),
                             ("the queue", lambda: self.gh.items["app"][0]["labels"].append({"name": "merge-queue"})),
                             ("a merge on its way", lambda: self.gh.pulls[("app", 13)].update(auto_merge={"enabled_by": {}})),
                             ("a run that is going", None)):
            with self.subTest(name):
                self.setUp()
                if change is None:
                    with mock.patch.object(planner._Planner, "active_work", {("app", 501)}, create=True):
                        p = planner._Planner.__new__(planner._Planner)
                        p.open_issues, p.unlisted, p.cfg, p.forge_pending = {}, set(), self.cfg, set()
                        self.assertFalse(p.close_finished("app", 13, self.gh.pulls[("app", 13)], 501, set()))
                    continue
                change()
                self.assertEqual(self.closing(), [])

    def test_never_a_persons(self):
        for name, change in (("opened by one", lambda: self.gh.pulls[("app", 13)].update(user={"login": "nick"})),
                             ("a comment", lambda: self.gh.comment_map.update({("app", 13): [fx.comment("Wait, I want this.", user="nick")]})),
                             ("a review", lambda: setattr(self.gh, "searches", {f"repos/{self.cfg.org}/app/pulls/13/reviews": {"items": [{"user": {"login": "nick"}}]}})),
                             ("a label", lambda: self.gh.events.update({("app", 13): [{"event": "labeled", "actor": {"login": "nick"}, "label": {"name": "x"}, "created_at": fx.ago(hours=1)}]}))):
            with self.subTest(name):
                self.setUp()
                change()
                self.assertEqual(self.closing(), [])
        self.setUp()
        self.gh.comment_map[("app", 13)] = [fx.comment("A run's report.", user=BOT), fx.comment("The tick's.", user=fx.ACTIONS_BOT)]
        self.assertEqual(len(self.closing()), 1, "the system's own words keep nothing open")

    def test_only_a_ticket_that_closed_with_its_item(self):
        for name, ticket in (("open", {"state": "open"}), ("closed by a person", {"by": "nick"}), ("closed for another reason", {"said": ""})):
            with self.subTest(name):
                self.ticket(**ticket)
                self.assertEqual(self.closing(), [])
        self.ticket()
        self.gh.fail["paginate"] = fx.GitHubError(502, "GET", "x", "no")
        self.assertEqual(self.closing(), [], "what cannot be read closes nothing")

    def act(self, **over):
        action = {"type": "close_finished", "repo": "app", "number": 13, "issue": 501, "sha": fx.SHA, "comment": "Its ticket is closed.", "why": "finished", **over}
        actor = act.Actor(fx.cfg(), self.gh, self.gh, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": [action]})
        return [e[1:] for e in self.gh.did("close_pull")], [e[1:4] for e in self.gh.did("comment")], self.gh.did("delete_branch")

    def test_act_reads_it_again_and_closes_it_once(self):
        self.assertEqual(self.act(), ([("app", 13)], [("app", 13, "Its ticket is closed.")], []))
        for name, change in (("a new commit", lambda: self.gh.pulls[("app", 13)]["head"].update(sha="e" * 40)), ("the ticket open again", lambda: self.ticket(state="open")),
                             ("a person's word", lambda: self.gh.comment_map.update({("app", 13): [fx.comment("Keep it.", user="nick")]})),
                             ("the queue", lambda: self.gh.pulls[("app", 13)].update(labels=[{"name": "merge-queue"}]))):
            with self.subTest(name):
                self.setUp()
                change()
                self.assertEqual(self.act(), ([], [], []))


if __name__ == "__main__":
    unittest.main()
