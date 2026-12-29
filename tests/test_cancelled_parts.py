"""An item whose filed parts are all closed, one of them cancelled
(docs/lead.md, "Parents and their parts"; agentlib/cancelledparts.py): the
lead decides what becomes of it, the owner where it is theirs. Every fixture
here is made up."""

import dataclasses
import unittest
from unittest import mock

import fake_github as fx
from fake_github import NOW

from agentlib import builderprs, planner

import test_assignment as ta
import test_groom as tg
import test_plane as tp
import test_split_parts as tsp
import test_triage as tt
import test_triage_lead as tl

ITEM, PART = tp.uid(21), tp.uid(32)
KEY = f"plane/{ITEM}"


class CancelledPart(tp.Base):
    split_filed, closed = tsp.Split.split_filed, tsp.Split.closed

    def plan(self, *rows, group="cancelled", ago=5, triaged=(), requests=(), open_part=None, picked=()):
        self.gh.state_issue("Tracker", 990, self.split_filed())
        self.gh.state_issue("Triage", 10, list(triaged))
        doc = tg.document(*(rows or [tsp.multi()]), *([open_part] if open_part else []))
        off = dict(self.closed("site", 32, group), updated_at=fx.ago(hours=ago))
        doc["projects"][0]["parts_closed"] = [self.closed("app", 31)] + ([] if open_part else [off])
        doc["projects"][0]["by_bot"] = list(picked)
        doc.update(if_unchanged=True, assignment=True, accounts={"ghosts": ta.SHARED})
        policy = tt.policy(lead=True, extra=tg.GROOM)
        with mock.patch.object(planner._Planner, "groom_pulls", return_value={"ACME": []}):
            return planner.build_plan(ta.cfg(), self.gh, NOW, 2, (), plane=doc, ghosts=ta.registry(), ghost_policy={"policy": policy, "autostart": True},
                                      lead={"requests": list(requests), "policy": policy, "autostart": True})

    def said(self, p) -> list:
        return [u for u in p["plane_updates"] if u["key"].startswith(("partsoff/", "partagain/", "partsdone/"))]

    def test_it_goes_on_the_leads_list(self):
        p = self.plan()
        (put,) = self.said(p)
        self.assertEqual((put["item"], put["key"], put["state"], put["lane"]), (ITEM, f"partsoff/{ITEM}/0", "group:backlog", "for:lead"))
        self.assertIn("its part ACME-32 was cancelled", put["text"])
        self.assertNotIn("person", put["text"])
        self.assertIn("1 with a cancelled part on the lead's list (ACME-21)", " ".join(p["groom_report"]))

    def test_the_lead_reads_which_part_and_what_was_said_there(self):
        self.ledger(tp.ledger_line(repo="site", issue=602, n=32))
        self.gh.comment_map[("site", 602)] = [dict(fx.comment("Not taken: nobody uses that field.", user="ada"), author_association="MEMBER"), fx.comment("Not started.")]
        p = self.plan(tsp.multi(labels=["repo:app", "repo:site", "for:lead"]))
        (entry,) = [e for e in p["lead_queue"] if e["key"] == KEY]
        self.assertIn('ACME-32 ("Not taken: nobody uses that field.")', entry["what"])
        self.assertIn("since", entry)

    def test_a_builders_or_a_named_persons_reason_is_read_though_github_calls_them_a_stranger(self):
        """An App is not told of a private membership. On 2026-12-26 the lead read the system's last stop instead of the reason two parts were closed for."""
        cfg = dataclasses.replace(ta.cfg(), builders=builderprs.Builders(logins=("mason",)))
        said = lambda user: dict(fx.comment("x", user=user), author_association="NONE")
        self.ledger(tp.ledger_line(repo="site", issue=602, n=32))
        self.gh.comment_map[("site", 602)] = [dict(said("mason"), body="Not taken: nobody uses that field."), dict(said("stranger"), body="Do it!"), fx.comment("Not started.")]
        with mock.patch.object(ta, "cfg", return_value=cfg):
            p = self.plan(tsp.multi(labels=["repo:app", "repo:site", "for:lead"]))
        (entry,) = [e for e in p["lead_queue"] if e["key"] == KEY]
        self.assertIn('ACME-32 ("Not taken: nobody uses that field.")', entry["what"])

    def test_a_yes_opens_the_part_again_and_only_one_from_after_it_was_cancelled(self):
        after = tl.triage_line(KEY, at=fx.ago(hours=1))
        p = self.plan(triaged=[after])
        (again,) = self.said(p)
        self.assertEqual((again["item"], again["state"], again["if_unchanged"], again["assignee"]), (PART, "group:backlog", fx.ago(hours=5), ta.SHARED))
        self.assertIn("1 with a cancelled part opened again on the lead's word (ACME-21)", " ".join(p["groom_report"]))
        # Said before the part was cancelled, it answers another question; and one cancelled again is asked again, under a new key.
        for ago in (0.5, 0.2):
            (put,) = self.said(self.plan(ago=ago, triaged=[after]))
            self.assertEqual((put["item"], put["key"], put["lane"]), (ITEM, f"partsoff/{ITEM}/1", "for:lead"))

    def test_the_part_open_again_is_waited_for(self):
        part = tg.row(32, labels=["repo:site"], system=True, key=f"parts/{ITEM}/site", parent=21)
        self.assertEqual(self.said(self.plan(open_part=part, triaged=[tl.triage_line(KEY)])), [])

    def test_the_part_open_again_goes_to_a_ghost_though_its_first_copy_was_closed(self):
        self.ledger(tp.ledger_line(issue=602, n=32))
        part = tg.row(32, labels=["repo:app"], system=True, key=f"parts/{ITEM}/site", parent=21)
        before = self.plan(open_part=part, triaged=[tl.triage_line(KEY, at=fx.ago(days=9))])
        self.assertIn("promoted 0", " ".join(before["groom_report"]), "a yes from before that copy was made says nothing of it")
        p = self.plan(open_part=part, triaged=[tl.triage_line(KEY)])
        self.assertIn("promoted 1", " ".join(p["groom_report"]))

    def test_a_split_item_never_starts_itself_whatever_lifts_its_hold(self):
        """On 2026-12-27 a whole the system had filed was started beside its own open part: the lead's yes, which had opened the part again,
        also lifted what held the whole, and nothing asked for its parts after that."""
        whole = tsp.multi(labels=["repo:app"], system=True, key="unstick/app/600/follow")
        part = tg.row(32, labels=["repo:site"], system=True, key=f"parts/{ITEM}/site", parent=21)
        started = lambda p: [a["item"]["ref"] for a in p["actions"] if a["type"] == "file_plane_ticket"]
        plan = lambda **how: self.plan(whole, triaged=[tl.triage_line(KEY)], **how)
        for name, how in {"has open sub-items": {"open_part": part}, "its parts are filed": {},                          # opened again this round
                          "on the lead's list": {"ago": 0.2}, "every part done": {"group": "completed"}}.items():      # cancelled again; closed this round
            with self.subTest(name):
                p = plan(**how)
                self.assertNotIn("ACME-21", started(p))
                self.assertIn(name, " ".join(p["groom_report"]))
        with mock.patch.object(CancelledPart, "split_filed", lambda self: []):
            self.assertIn("ACME-21", started(plan(group="completed")), "the same item with no part starts on that yes")
            self.assertNotIn("ACME-21", started(plan(open_part=dict(part, key=None, system=False))), "a sub-item made by hand is a part too")

    def test_a_part_someone_has_or_the_owner_decides_is_open_all_the_same(self):
        """On 2026-12-27 a whole was started in the round a ghost was given its part: that part stands apart from the backlog then, and was not looked for."""
        part = tg.row(32, labels=["repo:site"], parent=21)
        started = lambda **how: [a["item"]["ref"] for a in self.plan(tsp.multi(labels=["repo:app"]), group="completed", **how)["actions"]
                                 if a["type"] == "file_plane_ticket"]
        with mock.patch.object(CancelledPart, "split_filed", lambda self: []):
            self.assertIn("ACME-21", started())
            self.assertNotIn("ACME-21", started(picked=[dict(part, assignees=[{"id": tp.uid(90), "ghost": "builder", "bot": True}])]))
            self.assertNotIn("ACME-21", started(open_part=dict(part, labels=["repo:site", "needs-owner"])))

    def test_a_whole_under_way_goes_on_beside_its_open_part(self):
        self.ledger(tp.ledger_line(n=21))
        self.mirror(n=21)
        part = tg.row(32, labels=["repo:site"], parent=21)
        for how in ({}, {"open_part": part}, {"picked": [part]}):
            p = self.plan(tsp.multi(labels=["repo:app"]), group="completed", **how)
            self.assertEqual([(a["repo"], a["issue"]) for a in p["actions"] if a["type"] == "work"], [("app", 501)], how)

    def test_the_owners_ask_and_a_private_one_stay_theirs(self):
        told = tg.GOOD.replace("The parser drops", "The owner's own family photos: the parser drops")
        self.assertNotEqual(told, tg.GOOD)
        for row, why in ((tsp.multi(labels=["repo:app", "repo:site", "needs-owner"]), "It is on the owner's list"),
                         (tsp.multi(description_html=told), "It is about a person's private details")):
            (put,) = self.said(self.plan(row))
            self.assertEqual((put["key"], put.get("state"), put.get("lane")), (f"partsoff/{ITEM}/owner", "", None), why)
            self.assertIn(f"{why}, so what becomes of it is the owner's to say", put["text"])
        with mock.patch.object(planner._Planner, "asked_by_owner", return_value=True):
            (put,) = self.said(self.plan(triaged=[tl.triage_line(KEY)]))      # not even on the lead's yes
        self.assertIn("The owner asked for it, so what becomes of it is the owner's to say", put["text"])

    def test_its_text_not_read_it_waits(self):
        p = self.plan(tsp.multi(description_html=None))
        self.assertEqual(self.said(p), [])
        self.assertIn("whose text was not read this round (ACME-21)", " ".join(p["groom_report"]))


if __name__ == "__main__":
    unittest.main()
