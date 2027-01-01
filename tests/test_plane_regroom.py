"""A Plane item whose GitHub copy closed without a merge (agentlib/trackerclose.py;
docs/plane.md, "When the GitHub issue closes without a merge"). The work-flow
audit (control#2149) found such items left In Progress for good, and grooming
holding every item an issue was ever filed for: 306 items "started already,
never groomed again". Now who closed the copy, and how, decides: a person's
"completed" is Done, a person's "not planned" is Cancelled, anything else goes
back to the lead with the reason, into the backlog, and may be offered again."""

import json
import os
import sys
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW

from agentlib import heldcopies, idleghost, markers, planner, trackerclose

import test_ghost_tickets as tgt
import test_groom as tg
import test_plane as tp
import test_unstick as tu
import tickets_tick

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "broker"))

import broker  # noqa: E402

SYSTEM = BOT.removesuffix("[bot]")


def closed(by: str, reason: str | None, labels=()) -> dict:
    return {"number": 501, "state": "closed", "state_reason": reason, "closed_by": {"login": by} if by else None,
            "closed_at": fx.ago(hours=1), "labels": [{"name": label} for label in labels], "title": "Fix the parser (ACME-7)", "body": ""}


FOUND = [fx.comment("Already done: the agent found nothing to change. The agent's evidence:\n\n> #77 did it.", BOT)]


class Rule(unittest.TestCase):
    def test_who_closed_it_and_how(self):
        self.assertEqual(trackerclose.how_closed(closed("nick", "completed"), BOT), trackerclose.DONE)
        self.assertEqual(trackerclose.how_closed(closed("nick", "not_planned"), BOT), trackerclose.DROPPED)
        self.assertEqual(trackerclose.how_closed(closed("nick", "duplicate"), BOT), trackerclose.LEAD, "a duplicate is the lead's to read")
        self.assertEqual(trackerclose.how_closed(closed(SYSTEM, "not_planned"), BOT), trackerclose.LEAD, "the system closed it")
        self.assertEqual(trackerclose.how_closed(closed(BOT, "completed"), BOT), trackerclose.DONE, "its hand-off card was done")
        self.assertEqual(trackerclose.how_closed(closed("acme-merge-queue[bot]", "completed"), BOT), trackerclose.DONE, "a landed change closed it")
        self.assertEqual(trackerclose.how_closed(closed("acme-merge-queue[bot]", "not_planned"), BOT), trackerclose.LEAD)
        self.assertEqual(trackerclose.how_closed(closed("dependabot[bot]", "completed"), BOT), trackerclose.LEAD)
        self.assertEqual(trackerclose.how_closed(closed("github-actions", "completed"), BOT), trackerclose.LEAD)
        self.assertEqual(trackerclose.how_closed(closed("", "completed"), BOT), trackerclose.LEAD, "who closed it cannot be read")
        self.assertEqual(trackerclose.how_closed(dict(closed("nick", "completed"), state="open"), BOT), trackerclose.LEAD)
        self.assertEqual(trackerclose.how_closed(None, BOT), trackerclose.LEAD)

    def test_the_closed_items_only_when_listed(self):
        self.assertIsNone(trackerclose.closed_items({"projects": []}), "no `keep`: nothing is known closed")
        doc = {"keep": True, "projects": [{"keep": {"closed": [{"id": "a", "ref": "ACME-1", "group": "completed"},
                                                               {"id": "b", "ref": "ACME-2", "group": "started"}, "junk"]}}]}
        self.assertEqual(list(trackerclose.closed_items(doc)), ["a"])

    def test_the_reason_in_words(self):
        words = trackerclose.reason_words(closed(SYSTEM, "not_planned"), BOT, ["agent-stuck"], "Needs a person: too large.")
        self.assertEqual(words, "closed by the system as not planned; it carried `agent-stuck`. The last stop: Needs a person: too large.")


class FollowBack(tp.Base):
    plan = tg.Planned.plan

    def setUp(self):
        super().setUp()
        self.ledger(tp.ledger_line())
        self.issue = closed(SYSTEM, "not_planned", ["agent-filed", "agent-plane", "agent-stuck"])
        read = self.gh.issue
        self.gh.issue = lambda owner, name, number: dict(self.issue) if (name, number) == ("app", 501) else closed(SYSTEM, "completed") if number == 9 else read(owner, name, number)
        self.gh.pulls[("app", 77)] = {"number": 77, "merged_at": fx.ago(hours=2)}

    def doc(self, state="started", closed_rows=(), keep=True, listed=True):
        rows = [tg.row(7, state={"name": "In Progress" if state == "started" else "Backlog", "group": state})] if listed else []
        doc = tg.document(*rows)
        if keep:
            doc["keep"] = True
            doc["projects"][0]["keep"] = {"cards": [], "closed": list(closed_rows)}
        return doc

    def updates(self, p):
        return [u for u in p["plane_updates"] if u["item"] == tp.uid(7)]

    def test_closed_by_the_system_goes_back_to_the_lead_with_the_reason(self):
        self.gh.comment_map[("app", 501)] = [fx.comment("Agents have been started on this issue 4 times.\n\nNeeds a person: do it by hand.")]
        p = self.plan(doc=self.doc())
        (update,) = self.updates(p)
        self.assertEqual((update["key"], update["state"]), ("regroom/app/501", "group:backlog"))
        self.assertIn("Back to the lead: acme/app#501 was closed on GitHub without a merge (closed by the system as not planned; it carried "
                      "`agent-stuck`. The last stop: Agents have been started on this issue 4 times.", update["text"])
        self.assertEqual(self.filed(p), [], "still In Progress this tick: not groomed until the move lands")

    def test_a_narrowed_copy_that_is_done_does_not_close_the_item(self):
        """The same rule as for an item its ghost let go (agentlib/idleghost.py `done_way`)."""
        self.issue = closed(SYSTEM, "completed", ["agent-plane", "already-done"])
        for way, behind, want in (("part", ["ACME-9"], ("closedpart/app/501", "group:backlog", ["ACME-9"])), ("part", [], ("closedpart/app/501", "group:backlog", None)),
                                  ("look", [], ("closedlook/app/501", "In Review", None))):
            with mock.patch.object(planner._Planner, "done_way", lambda *_a: (way, "Only a part of this is done.", behind)), \
                    mock.patch.object(planner._Planner, "review_state", lambda *_a: "In Review"):
                (update,) = self.updates(self.plan(doc=self.doc()))
            self.assertEqual((update["key"], update["state"], update.get("blocked_by")), want)
        with mock.patch.object(planner._Planner, "done_way", lambda *_a: ("unread", "", [])):
            self.assertEqual(self.updates(self.plan(doc=self.doc())), [], "the next tick")
        with mock.patch.object(planner._Planner, "backlog_row", lambda *_a: None), mock.patch.object(planner._Planner, "left_of", lambda *_a: {"unstick/app/501/follow": ("The rest", False)}):
            self.assertEqual(self.updates(self.plan(doc=self.doc())), [], "narrowed, and not on this tick's list")
        self.issue = closed("nick", "completed")
        with mock.patch.object(planner._Planner, "done_way", side_effect=AssertionError("a person said it is done")):
            self.assertEqual(self.updates(self.plan(doc=self.doc()))[0]["state"], "group:completed")

    def test_a_persons_completed_is_done_and_not_planned_is_cancelled(self):
        self.issue = closed("nick", "completed")
        (update,) = self.updates(self.plan(doc=self.doc()))
        self.assertEqual((update["key"], update["state"]), ("closeddone/app/501", "group:completed"))
        self.assertIn("completed by nick", update["text"])
        self.issue = closed(SYSTEM, "completed", ["agent-plane", "already-done"])
        self.gh.comment_map[("app", 501)] = FOUND
        for row in (planner._Planner.backlog_row, lambda *_a: None):         # on this tick's list, or not
            with mock.patch.object(planner._Planner, "backlog_row", row):
                (update,) = self.updates(self.plan(doc=self.doc()))
            self.assertEqual((update["key"], update["state"]), ("closeddone/app/501", "group:completed"), "a ghost found it done, and the reviewer agreed")
            self.assertIn("the reviewer agreed, and the evidence names what did it: app#77, merged.", update["text"])
            with mock.patch.object(idleghost, "PROOF_READS", 0), mock.patch.object(planner._Planner, "backlog_row", row):
                self.assertEqual(self.updates(self.plan(doc=self.doc())), [], "not read: the next tick")
        self.gh.comment_map.pop(("app", 501))
        for row in (planner._Planner.backlog_row, lambda *_a: None):         # on this tick's list, or not
            with mock.patch.object(planner._Planner, "backlog_row", row):
                (update,) = self.updates(self.plan(doc=self.doc()))
            self.assertEqual((update["key"], update["state"], update["lane"]), ("closedlead/app/501", "group:backlog", "for:lead"), "nothing names what did it (docs/lead.md)")
            self.assertIn("nothing names", update["text"])
        self.gh.comment_map[("app", 501)] = [fx.comment(heldcopies.landed_comment(9, 77, "agent-ready"), BOT)]
        (update,) = self.updates(self.plan(doc=self.doc()))
        self.assertEqual((update["key"], update["state"]), ("closeddone/app/501", "group:completed"), "held as a copy, and the other one landed")
        self.assertIn("app#501 asked for the same as app#9, and that one was closed as done.", update["text"])
        self.gh.comment_map.pop(("app", 501))
        self.issue = closed("acme-merge-queue[bot]", "completed", ["agent-plane", "agent-blocked"])
        self.gh.closers = {("app", 501): [{"number": 77, "repo": "acme/app", "merged_at": fx.ago(hours=2)}]}
        (update,) = self.updates(self.plan(doc=self.doc()))
        self.assertEqual((update["key"], update["state"]), ("closeddone/app/501", "group:completed"), "a builder's change landed and closed it")
        self.assertIn("app#77 did app#501 and is merged.", update["text"])
        self.issue = closed(SYSTEM, "completed", ["agent-plane"])
        with mock.patch.object(planner._Planner, "piled", lambda *_a: {"refile": "pile/app/501"}):
            (update,) = self.updates(self.plan(doc=self.doc()))
        self.assertEqual((update["key"], update["state"]), ("regroom/app/501", "group:backlog"), "only moved to the tracker")
        self.issue = closed("nick", "not_planned")
        (update,) = self.updates(self.plan(doc=self.doc()))
        self.assertEqual((update["key"], update["state"]), ("dropped/app/501", "group:cancelled"))

    def test_an_item_closed_in_the_tracker_hears_nothing(self):
        p = self.plan(doc=self.doc(listed=False, closed_rows=[{"id": tp.uid(7), "ref": "ACME-7", "group": "cancelled", "updated_at": fx.ago(hours=1)}]))
        self.assertEqual(self.updates(p), [], "never reopened by a GitHub close")

    def test_without_the_closed_list_it_is_said_as_before(self):
        (update,) = self.updates(self.plan(doc=self.doc(keep=False)))
        self.assertEqual((update["key"], update["state"]), ("closed/app/501", ""))

    def test_what_the_person_who_closed_it_wrote_goes_with_it(self):
        # 2026-12-17: 29 duplicates closed with a link to the ticket that took them in; their items must say it too.
        self.issue = closed("nick", "not_planned")
        self.gh.comment_map[("app", 501)] = [fx.comment("Duplicate of ACME-9: one finding a day.", "nick"), fx.comment("Run 12 ended.", BOT)]
        (update,) = self.updates(self.plan(doc=self.doc()))
        self.assertEqual((update["key"], update["state"]), ("dropped/app/501", "group:cancelled"))
        self.assertIn("They wrote: Duplicate of ACME-9: one finding a day.", update["text"])
        self.assertNotIn("Run 12", update["text"], "the system's own comments are not theirs")

    def test_every_closed_copy_gets_its_turn(self):
        """Two items a later rule put back In Progress took two of every tick's six reads, for good (2026-12-17)."""
        copies = [({"item": f"item-{n}"}, {}) for n in range(180)]
        stay = {"item-0", "item-1"}                  # read again and again, never moved; the oldest two
        ticks = 0
        waiting = list(copies)
        while {line["item"] for line, _states in waiting} != stay and ticks < 60:
            now = NOW + timedelta(minutes=13 * ticks)
            chosen = trackerclose.this_tick(waiting, now, 6)
            self.assertEqual(chosen, trackerclose.this_tick(list(reversed(waiting)), now, 6), "the same tick, the same choice")
            moved = {line["item"] for line, _states in chosen} - stay
            waiting = [copy for copy in waiting if copy[0]["item"] not in moved]
            ticks += 1
        self.assertLess(ticks, 45, "178 items at six a tick, the two that stay costing next to nothing")
        self.assertEqual(trackerclose.this_tick(copies, NOW, 0), [])
        self.assertEqual(len(trackerclose.this_tick(copies[:3], NOW, 6)), 3)

    def test_reads_are_capped_a_tick(self):
        with mock.patch.object(planner, "PLANE_CLOSED_READS", 0):
            self.assertEqual(self.updates(self.plan(doc=self.doc())), [])

    def test_a_drops_narrower_words_go_on_the_item_itself(self):
        from agentlib import unstick
        fields = {"why": "The route is not there yet; the parser part is.", "done_when": "The parser test passes.", "title": "Keep a file's last line", "home": "ACME-7"}

        def sent(state, home="ACME-7", rescopes=True, then=(), key=""):
            lines = [unstick.comment(("app", 501), "blocked", "drop", False, "issue", 0, "d" * 32, fx.TICK_RUN, {**fields, "home": home}, None), *then]
            self.gh.state_issue("Unstick", 88, [fx.comment(text, user=fx.ACTIONS_BOT, at=fx.ago(minutes=50 - n), id=n + 1) for n, text in enumerate(lines)])
            doc = self.doc(state=state)
            doc["rescopes"] = rescopes
            doc["projects"][0]["backlog"][0]["key"] = key
            return {u["key"]: u for u in self.updates(self.plan(doc=doc, policy=tu.pol()))}
        for state in ("started", "backlog"):
            found = sent(state)["narrowed/app/501"]
            self.assertEqual(found["rescope"], {"from": "app#501", "title": fields["title"], "why": fields["why"], "done_when": fields["done_when"]})
            self.assertNotIn("title", found, "a person's title stays")
        with mock.patch.object(planner.founderq, "system_made", return_value=True):
            found = sent("backlog", key="finding/ab12/20261126")["narrowed/app/501"]
            self.assertNotIn("title", found, "the doctor finds its open ticket by the title")
            found = sent("backlog", key="unstick/app/3/follow")["narrowed/app/501"]
        self.assertEqual(found["title"], fields["title"])
        self.assertIn("Its title was ", found["text"])
        # The whole way: the step that sends keeps it, and the broker takes it (a field one of them does not know drops the update).
        (passed,) = tickets_tick._updates([found])
        (taken,) = broker.parse_plane_updates(json.dumps({"updates": [passed]}).encode())
        self.assertEqual(taken["rescope"], found["rescope"])
        self.assertIn("regroom/app/501", sent("started"), "and it goes back to the backlog, as before")
        self.assertNotIn("narrowed/app/501", sent("backlog", rescopes=False), "a broker from before it")
        self.assertNotIn("narrowed/app/501", sent("backlog", home="ACME-9"), "another item's")
        self.assertNotIn("narrowed/app/501", sent("backlog", home=""), "the replacement was filed on its own")

    def test_other_work_filed_from_it_is_linked_on_the_item(self):
        from agentlib import unstick
        fields = {"why": "The tool belongs to the harness's repository.", "done_when": "The harness test passes.", "title": "Route tasks from the harness"}

        def sent(listed=True, refile="unstick/app/501", hours=1):
            text = unstick.comment(("app", 501), "blocked", "drop", False, "issue", 0, "d" * 32, fx.TICK_RUN, fields, refile)
            self.gh.state_issue("Unstick", 88, [fx.comment(text, user=fx.ACTIONS_BOT, at=fx.ago(hours=hours))])
            doc = self.doc(state="backlog")
            if listed:
                doc["projects"][0]["backlog"].append(tg.row(9, key="unstick/app/501"))
            return {u["key"]: u for u in self.updates(self.plan(doc=doc, policy=tu.pol()))}.get("linked/app/501")
        found = sent()
        self.assertIn('as ACME-9: "Route tasks from the harness"', found["text"])
        self.assertTrue(found["links"][0]["url"].startswith("https://"), found["links"])
        self.assertIsNone(sent(listed=False), "not filed yet: said once it is")
        self.assertIsNone(sent(refile=None), "nothing was filed")
        self.assertIsNone(sent(hours=49), "an old drop")

    def test_a_copy_closed_to_be_written_again_is_followed_however_old_it_is(self):
        """Past the 30 days a copy is followed, its item would leave the backlog and come back to nobody."""
        from agentlib import unstick
        self.enterContext(mock.patch.object(planner._Planner, "lead_line_ok", lambda this, line: True))      # the fixture's run is younger than this line
        self.ledger(tp.ledger_line(at=fx.ago(hours=24 * 40)))
        for again, moved, filed in ((False, [], 0), (True, ["regroom/app/501"], 1)):
            text = unstick.comment(("app", 501), "one_writer", "drop", False, "issue", 12, "", fx.TICK_RUN, {"why": "Both wrote it.", "home": "ACME-7", "head": fx.SHA}, None)
            if again:
                self.gh.state_issue("Unstick", 88, [fx.comment(text, user=fx.ACTIONS_BOT, at=fx.ago(minutes=50))])
            self.assertEqual([u["key"] for u in self.updates(self.plan(doc=self.doc(), policy=tu.pol(tu.UNSTICK + tg.GROOM))) if u["key"].startswith("regroom")], moved)
            self.assertEqual(len(self.filed(self.plan(doc=self.doc(state="backlog"), policy=tu.pol(tu.UNSTICK + tg.GROOM)))), filed)

    def test_a_proposal_of_the_systems_that_is_written_again_needs_no_second_yes(self):
        """Started once while writers stood free, it had no yes on record: sent back, it would wait behind every other proposal (23 December 2026)."""
        from agentlib import triage, unstick
        doc, rules = self.doc(state="backlog"), tu.pol(tu.UNSTICK + tg.GROOM)
        doc["projects"][0]["backlog"][0].update(system=True, key="unstick/app/400/follow")
        self.assertEqual(self.filed(self.plan(doc=doc, policy=rules)), [], "the system's own, and nobody said yes")

        def closed_as(klass, home):
            text = unstick.comment(("app", 501), klass, "drop", False, "issue", 12, "", fx.TICK_RUN, {"why": "Both wrote it.", "home": home, "head": home and fx.SHA}, None)
            self.gh.state_issue("Unstick", 88, [fx.comment(text, user=fx.ACTIONS_BOT, at=fx.ago(minutes=50))])
            return self.filed(self.plan(doc=doc, policy=rules))
        self.assertEqual(closed_as("declined", ""), [], "dropped for what it asks: that is a new question")
        (filed,) = closed_as("one_writer", "ACME-7")
        self.assertEqual(filed["item"]["id"], tp.uid(7))
        said = triage.comment(f"plane/{tp.uid(7)}", "decline", "c" * 32, fx.TICK_RUN, "Not wanted any more.")
        self.gh.state_issue("Triage", 89, [fx.comment(said, user=fx.ACTIONS_BOT, at=fx.ago(minutes=20))])
        self.assertEqual(closed_as("one_writer", "ACME-7"), [], "a no said since then counts")

    def test_back_in_the_backlog_it_is_groomed_and_offered_again(self):
        p = self.plan(doc=self.doc(state="backlog"))
        self.assertEqual([u["key"] for u in self.updates(p) if u["key"].startswith(("regroom", "closed"))], [], "moved already: nothing to say")
        (filed,) = self.filed(p)
        self.assertEqual((filed["repo"], filed["issue"], filed["item"]["id"]), ("app", 0, tp.uid(7)))
        self.assertIn("promoted from the backlog by the lead", filed["why"])

    def test_merged_items_stay_out_of_grooming(self):
        pull = dict(fx.pull(13, 501), state="closed", merged_at=fx.ago(minutes=5), merge_commit_sha="d" * 40, body="")
        self.gh.closed_pull_map["app"] = [pull]
        p = self.plan(doc=self.doc(state="backlog"))
        self.assertEqual(self.filed(p), [], "a merged item is never groomed again")

    def moved_since(self, hours=30, **plan):
        """The item stands In Review since `hours`, after its copy closed and its "Back to the lead"."""
        self.issue["closed_at"] = fx.ago(hours=36)
        doc = self.doc()
        doc["projects"][0]["backlog"][0].update(state={"name": "In Review", "group": "started"}, updated_at=fx.ago(hours=hours))
        p = self.plan(doc=doc, **plan)
        self.assertEqual(self.filed(p), [], "never started from there")
        return {u["key"]: u["state"] for u in self.updates(p)}

    def test_a_pull_request_that_finished_it_after_its_copy_closed_is_read(self):
        """25 December 2026: seven items a builder's merge closed ("Closes ACME-7") stood In Review for good,
        because the ghost's own copy had closed without a merge before it."""
        done = {"repo": "app", "number": 60, "title": "The parser", "body": "Closes ACME-7", "merged_at": fx.ago(hours=29), "created_at": fx.ago(hours=40)}
        self.assertEqual(self.moved_since(pulls=[done])["done/app/60"], "group:completed")
        opened = dict(done, merged_at=None)
        self.assertEqual(self.moved_since(open_pulls=[opened]), {"regroom/app/501": "group:backlog", "review/app/60": ""}, "open: it stays with it")

    def test_one_moved_since_with_nothing_open_goes_back_once_more(self):
        again = [key for key in self.moved_since() if key.startswith("regroom/app/501/")]
        self.assertEqual(len(again), 1, "a key of its own: the broker has the first one, and says each once")
        self.assertRegex(again[0], r"\Aregroom/app/501/[0-9]{8}T[0-9]{4}\Z")
        self.assertEqual(self.moved_since(), {again[0]: "group:backlog"}, "in the first one's place, with its reason")
        self.assertEqual(self.moved_since(hours=5), {"regroom/app/501": "group:backlog"}, "changed today: the first one may still be on its way")
        part = {"repo": "app", "number": 61, "title": "The parser (ACME-7, part)", "body": "", "merged_at": fx.ago(hours=50), "created_at": fx.ago(hours=60)}
        self.assertIn(again[0], self.moved_since(pulls=[part]), "a merged part has nobody on the rest")
        self.assertNotIn(again[0], self.moved_since(open_pulls=[dict(part, merged_at=None)]))


KEY = "ghost/2000001/author/1"


class StartedProposal(tp.Base):
    """A ghost's proposal that waited and then started by itself has its ticket in the Ghost tickets ledger alone. Its
    item was set In Progress and heard nothing after that (25 December 2026: 36, 23 of them merged)."""
    plan = tg.Planned.plan
    updates = FollowBack.updates

    def setUp(self):
        super().setUp()
        self.proposals()
        self.issue = closed(SYSTEM, "not_planned", ["agent-filed", "agent-stuck"])
        self.gh.pulls[("app", 77)] = {"number": 77, "merged_at": fx.ago(hours=2)}
        read = self.gh.issue
        self.gh.issue = lambda owner, name, number: dict(self.issue) if (name, number) == ("app", 501) else read(owner, name, number)

    def proposals(self, origin=("app", 7)):
        self.gh.state_issue("Ghost tickets", 9, [
            tgt.ghost_line(KEY, issue=0, rule="limit.open_at_once", at=fx.ago(hours=2)),
            tgt.ghost_line(KEY, issue=501, outcome="start", rule="queued.start_alone.fix", origin=origin, at=fx.ago(hours=1))])

    def doc(self, state="started", key=KEY):
        doc = tg.document(tg.row(7, system=True, key=key, state={"name": "In Progress" if state == "started" else "Backlog", "group": state}))
        doc["keep"] = True
        doc["projects"][0]["keep"] = {"cards": [], "closed": []}
        return doc

    def keys(self, **doc):
        return [(u["key"], u["state"]) for u in self.updates(self.plan(doc=self.doc(**doc)))]

    def merge(self, hours=1):
        pull = dict(fx.pull(13, 501, repo_name="app"), state="closed", merged_at=fx.ago(hours=hours), merge_commit_sha="d" * 40, body="")
        self.gh.closed_pull_map["app"] = [pull]
        self.gh.pulls[("app", 13)] = pull
        self.gh.run_ledger(fx.comment(markers.merged_marker("app", 501, 13, "d" * 40, fx.TICK_RUN, "tick"), user=fx.ACTIONS_BOT, at=fx.ago(minutes=50)))

    def test_its_merge_moves_the_item(self):
        self.merge()
        self.assertEqual(self.keys(), [("merged/app/13", ""), ("live/app/13", "group:completed")])

    def test_a_merge_not_read_this_tick_says_nothing_yet(self):
        """So the old ones come a few a tick, as many as the tick's shipping reads reach."""
        self.merge()
        with mock.patch.object(planner, "SHIPPING_CALLS", 0):
            self.assertEqual(self.keys(), [])

    def test_closed_without_a_merge_it_goes_to_the_lead_and_is_never_closed_for_it(self):
        self.assertEqual(self.keys(), [("regroom/app/501", "group:backlog")])
        for reason in ("not_planned", "completed"):
            self.issue = closed("nick", reason)
            self.assertEqual(self.keys(), [("regroom/app/501", "group:backlog")], "a person closed the ticket, not the item")
        self.issue = closed(SYSTEM, "completed", ["already-done"])
        self.gh.comment_map[("app", 501)] = FOUND
        self.assertEqual(self.keys(), [("closeddone/app/501", "group:completed")], "the reviewer agreed that it is done")
        doc = self.doc()
        doc["projects"][0]["backlog"][0]["system"] = False
        self.assertEqual([u["key"] for u in self.updates(self.plan(doc=doc))], ["regroom/app/501"], "a person's item is not done on that word alone")

    def test_only_the_start_of_its_own_proposal(self):
        """Two proposals of one run had one key (30 November 2026), and the item is the first one's."""
        self.proposals(origin=("app", 8))
        self.assertEqual(self.keys(), [])
        self.assertEqual([u["key"] for u in self.plan(doc=self.doc())["plane_updates"] if u["key"].startswith("started/")], [])

    def test_an_items_own_ledger_line_comes_first(self):
        self.ledger(tp.ledger_line(issue=502))
        self.assertEqual([key for key, _state in self.keys() if "/501" in key], [])
        self.ledger(tp.ledger_line(n=8))
        self.assertEqual(self.keys(), [], "a ticket another item's line names is that item's")


if __name__ == "__main__":
    unittest.main()
