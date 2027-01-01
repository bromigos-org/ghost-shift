"""A public issue waits on private work without naming it (ticket 621,
control#2310; its parts control#2561, #2562, #2563; agentlib/linkedholds.py):
an issue the system filed from a tracker item is held by that item's own
`waits-on:` lines, the hold is written to the private Plane ledger before
any note on the issue, and a saved hold stands whatever a tick's snapshot
lacks."""

import os
import unittest
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW, OWNER, FakeGitHub

import act
from agentlib import linkedholds, planner
from agentlib.github import ACTIONS_BOT, GitHubError

import test_plane as tp

ISSUE = 501
WAIT = "waits-on: ticket ACME-3 done"


def held_item(text=WAIT, **over):
    fields = {"description_html": f"<p>It crashes on empty input.</p><p><code>{text}</code></p>" if text else "<p>It crashes.</p>",
              "written_by": [{"id": tp.MEMBER, "role": 20}], "state": {"name": "In Progress", "group": "started"}}
    return tp.item(7, **{**fields, **over})


def hold_comment(waits=("ticket ACME-3 done",), run=fx.TICK_RUN, at=None, repo="site"):
    return fx.comment(linkedholds.comment(repo, ISSUE, tp.uid(7), list(waits), run), user=ACTIONS_BOT, at=at or fx.ago(minutes=30))


class Holds(tp.Base):
    def public_issue(self, labels=("agent-filed", "agent-plane", "agent-ready"), actor=BOT):
        """The issue for ACME-7 in the public repository: its text names nothing private."""
        body = "### What this is\n\nThe parser crashes on empty input.\n\n---\n" + tp.planetickets.FOOTER_START + f"\nPlane item: tracked internally ({tp.uid(7)})"
        self.gh.items.setdefault("site", []).append(dict(fx.issue(ISSUE, labels, user=BOT, title="Fix the parser"), body=body, created_at=fx.ago(hours=2)))
        self.gh.events[("site", ISSUE)] = [fx.labeled("agent-ready", actor=actor, at=fx.ago(hours=2))]
        return body

    def doc(self, *items, blocker_open=True):
        doc = tp.document(*items)
        # The backlog the broker listed: ACME-3 open, or every open item listed without it.
        doc["projects"][0]["backlog"] = [{"id": tp.uid(3), "sequence_id": 3, "name": "The blocker", "labels": [], "state": {"name": "Todo", "group": "unstarted"},
                                          "assignees": [], "system": False}] if blocker_open else []
        return doc

    def tick(self, doc, lines=()):
        self.gh.control_issues.clear()
        self.ledger(*lines)
        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=doc)

    def work(self, p):
        return [a for a in p["actions"] if a["type"] == "work" and a.get("repo") == "site"]

    def parked(self, p):
        return [w for w in p["waiting"] if w["repo"] == "site" and w["number"] == ISSUE and w["kind"] == "parked"]

    def test_a_public_issue_waits_on_its_items_line_and_starts_once_it_holds(self):
        body = self.public_issue()
        self.assertNotIn("ACME", body)
        p = self.tick(self.doc(held_item()), [tp.ledger_line(repo="site", issue=ISSUE)])
        self.assertEqual(self.work(p), [])
        (wait,) = self.parked(p)
        self.assertEqual(wait["why"], "waits on: work tracked internally", "the public repository's wait names nothing private")
        (hold,) = [a for a in p["actions"] if a["type"] == "linked_hold"]
        self.assertEqual((hold["repo"], hold["issue"], hold["item"], hold["waits"], hold["note"]), ("site", ISSUE, tp.uid(7), ["ticket ACME-3 done"], True))
        self.assertIn("site", p["write_repos"], "the note is written with the App: its repository is minted for")
        # Saved, and the blocker done: it starts, with no new line.
        p = self.tick(self.doc(held_item(), blocker_open=False), [tp.ledger_line(repo="site", issue=ISSUE), hold_comment()])
        self.assertEqual(len(self.work(p)), 1)
        self.assertEqual([a for a in p["actions"] if a["type"] == "linked_hold"], [])

    def test_an_issue_with_no_ledger_link_or_hold_is_unaffected(self):
        self.public_issue(actor=OWNER)
        p = self.tick(self.doc(held_item()))
        self.assertEqual(([a for a in p["actions"] if a["type"] == "linked_hold"], self.parked(p)), ([], []))
        self.assertEqual(len(self.work(p)), 1)

    def test_a_never_held_issue_whose_item_is_not_listed_starts_as_before(self):
        self.public_issue()
        p = self.tick(self.doc(), [tp.ledger_line(repo="site", issue=ISSUE)])
        self.assertEqual(len(self.work(p)), 1)

    def test_the_hold_is_saved_before_the_note_and_a_failed_note_leaves_it(self):
        """control#2561: the note on the issue fails; the hold line is in the
        ledger already, so the next tick, without the item, still holds it."""
        write, control = FakeGitHub(), FakeGitHub()
        write.fail["comment"] = GitHubError(502, "POST", "/repos/acme/site/issues/501/comments", "bad gateway")
        control.state_issue("Plane", tp.PLANE_ISSUE, [])
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor = act.Actor(self.cfg, write, control, "main")
            actor.run({"actions": [{"type": "linked_hold", "repo": "site", "issue": ISSUE, "item": tp.uid(7), "waits": ["ticket ACME-3 done"],
                                    "note": True, "why": "x"}]})
        ((_, _, _, line),) = control.did("comment")
        self.assertTrue(any("the hold stands" in r[0] for r in actor.results), actor.results)
        self.assertLess(act.ORDER["linked_hold"], act.ORDER["work"])
        self.public_issue()
        saved = fx.comment(line, user=ACTIONS_BOT, at=fx.ago(minutes=5))
        p = self.tick(self.doc(), [tp.ledger_line(repo="site", issue=ISSUE), saved])
        self.assertEqual(self.work(p), [])
        self.assertEqual(len(self.parked(p)), 1)

    def test_a_saved_hold_stands_when_the_ledger_link_is_missing(self):
        """control#2562: the snapshot lacks the issue's ledger link (here, a
        member's label starts it without one): the saved hold holds it."""
        self.public_issue(actor=OWNER)
        p = self.tick(self.doc(), [hold_comment()])
        self.assertEqual(self.work(p), [])
        self.assertEqual(len(self.parked(p)), 1)

    def test_a_saved_hold_is_read_when_the_link_and_the_label_are_both_absent(self):
        """control#2563: no ledger link and no tracker label on the issue: the
        hold line is still read, and holds it."""
        self.public_issue(labels=("agent-ready",), actor=OWNER)
        p = self.tick(self.doc(held_item(), blocker_open=True), [hold_comment()])
        self.assertEqual(self.work(p), [])
        self.assertEqual(len(self.parked(p)), 1)
        # And once what it saved holds, it starts.
        p = self.tick(self.doc(blocker_open=False), [hold_comment()])
        self.assertEqual(len(self.work(p)), 1)

    def test_a_release_counts_only_from_the_tick_while_a_hold_counts_from_the_bot(self):
        self.public_issue(actor=OWNER)
        forged = hold_comment(waits=(), run=fx.work_run("site", ISSUE), at=fx.ago(minutes=1))
        p = self.tick(self.doc(), [hold_comment(), forged])
        self.assertEqual(len(self.parked(p)), 1, "a release from a run that is not a tick leaves the hold")
        released = hold_comment(waits=(), at=fx.ago(minutes=1))
        p = self.tick(self.doc(), [hold_comment(), released])
        self.assertEqual(self.parked(p), [])

    def test_the_item_waits_on_nothing_now_releases_the_hold(self):
        self.public_issue()
        p = self.tick(self.doc(held_item(text="")), [tp.ledger_line(repo="site", issue=ISSUE), hold_comment()])
        (hold,) = [a for a in p["actions"] if a["type"] == "linked_hold"]
        self.assertEqual((hold["waits"], hold["note"]), ([], False))
        self.assertEqual(len(self.work(p)), 1)

    def test_a_non_members_text_holds_nothing(self):
        self.public_issue()
        p = self.tick(self.doc(held_item(written_by=[{"id": tp.GUEST, "role": 5}])), [tp.ledger_line(repo="site", issue=ISSUE)])
        self.assertEqual([a for a in p["actions"] if a["type"] == "linked_hold"], [])

    def test_a_line_is_one_exact_shape(self):
        with self.assertRaises(ValueError):
            linkedholds.comment("site", ISSUE, "not-a-uuid", [], 1)
        with self.assertRaises(ValueError):
            linkedholds.comment("site", ISSUE, tp.uid(7), ["something else"], 1)
        (line,) = linkedholds.lines([hold_comment()], ACTIONS_BOT)
        self.assertEqual(([w["line"] for w in line["waits"]], line["release"]), (["ticket ACME-3 done"], False))
        self.assertEqual(linkedholds.lines([hold_comment()], "mallory"), [])


if __name__ == "__main__":
    unittest.main()
