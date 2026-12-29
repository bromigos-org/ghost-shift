"""No tracker item waits on no one (the coordinator's audit of 2026-12-16):

* an item whose GitHub copy closed without a merge and that went back to the
  backlog goes on a list: the coordinator's for engine work, the lead's for
  the rest (ticket 540, 542, 609, 626 counted as in progress for good);
* an item whose own text says it is not a ghost ticket goes on the
  coordinator's list;
* a copy closed as moved ("Moved to REF, REF" from a card) keeps the owner's
  item open, blocked by the items its work moved to, and closes it as done
  once they are all closed (brodec#703 and others);
* a `ticket <REF> done` wait on a ticket that no longer exists is let go and
  the shift doctor is told;
* the lead's structure keeps a path out of "What this is", so one path no
  longer holds an item from the standard for good;
* the broker lists every work item, not the oldest 2,500.

Business-neutral: every fixture here is made up."""

import os
import sys
import unittest

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW

from agentlib import choices, doctor, groom, planner, ticketstyle, triage

import test_groom as tg
import test_plane as tp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "broker"))

import broker  # noqa: E402


def close_line(issue, brief, n=1, repo="app"):
    cid = "cho_" + "a" * 25 + str(n)
    return fx.comment(choices.comment(cid, "close_not_planned", repo, issue, fx.TICK_RUN, None, brief, "Closed as not planned."),
                      user=ACTIONS_BOT, at=fx.ago(hours=3))


class Lists(tp.Base):
    def plan(self, *rows, ledger=(), choice_lines=(), doc=None):
        self.gh.state_issue("Plane", tp.PLANE_ISSUE, list(ledger))
        self.gh.state_issue("Choices", 30, list(choice_lines))
        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=doc or tg.document(*rows),
                                  ghost_policy={"policy": tg.pol(), "autostart": True})

    def lanes(self, p, family=("lane/", "moved")):
        return {u["item"]: (u["key"], u.get("lane"), u["text"]) for u in p["plane_updates"] if u["key"].startswith(family)}

    def test_an_item_whose_copy_closed_goes_on_a_list(self):
        row = tg.row(21, state={"name": "Backlog", "group": "backlog"})
        p = self.plan(row, ledger=[tp.ledger_line(issue=501, n=21)])
        key, lane, text = self.lanes(p)[tp.uid(21)]
        self.assertEqual((key, lane), ("lane/copyclosed/app/501", "for:lead"))
        self.assertIn("app#501 was closed without a merge", text)
        self.gh.add_issue("app", 501)
        still = self.plan(row, ledger=[tp.ledger_line(issue=501, n=21)])
        self.assertNotIn(tp.uid(21), self.lanes(still), "its copy is open: in progress, as before")

    def test_an_item_that_says_it_is_no_ghosts_is_the_leads_to_read(self):
        html = tg.GOOD.replace("Kind: fix.", "Kind: fix. This is not a ghost ticket.")
        p = self.plan(tg.row(22, description_html=html))
        key, lane, _text = self.lanes(p)[tp.uid(22)]
        self.assertEqual((key.split("/")[1], lane), ("notghost", "for:lead"))
        # Its yes outweighs the old line; its no, or a line nobody's tick wrote, does not.
        for decision, user, promoted in (("accept", ACTIONS_BOT, 1), ("coordinator", ACTIONS_BOT, 0), ("accept", "someone", 0)):
            self.gh.state_issue("Triage", 12, [fx.comment(triage.comment(f"plane/{tp.uid(22)}", decision, "c" * 32, fx.TICK_RUN, "A ghost can."), user=user)])
            p = self.plan(tg.row(22, description_html=html))
            self.assertEqual(len([a for a in p["actions"] if a["type"] == "file_plane_ticket"]), promoted, (decision, user))

    def test_a_copy_closed_as_moved_keeps_the_ask_open_until_its_new_items_close(self):
        row = tg.row(23, state={"name": "In Progress", "group": "started"})
        moved = close_line(502, "Moved to ACME-40, ACME-41: the parts were proposed again in the tracker.")
        open_parts = [tg.row(40), tg.row(41)]
        p = self.plan(row, *open_parts, ledger=[tp.ledger_line(issue=502, n=23)], choice_lines=[moved])
        key, lane, text = self.lanes(p)[tp.uid(23)]
        self.assertTrue(key.startswith("moved/"), key)
        self.assertIn("goes on as ACME-40, ACME-41", text)
        update = next(u for u in p["plane_updates"] if u["item"] == tp.uid(23) and u["key"].startswith("moved/"))
        self.assertEqual((update.get("state") or "", update.get("blocked_by")), ("", ["ACME-40", "ACME-41"]), "never cancelled")
        doc = tg.document(row)
        doc["projects"][0]["backlog_more"] = False
        done = self.plan(doc=doc, ledger=[tp.ledger_line(issue=502, n=23)], choice_lines=[moved])
        update = next(u for u in done["plane_updates"] if u["item"] == tp.uid(23) and u["key"].startswith("moved"))
        self.assertTrue(update["key"].startswith("moveddone/"), update["key"])
        self.assertEqual(update["state"], "group:completed")

    def test_a_close_without_moved_words_is_not_a_move(self):
        row = tg.row(24, state={"name": "In Progress", "group": "started"})
        p = self.plan(row, ledger=[tp.ledger_line(issue=503, n=24)], choice_lines=[close_line(503, "Not needed any more.")])
        self.assertFalse(any(u["key"].startswith("moved") for u in p["plane_updates"]))

    def test_a_wait_on_a_deleted_ticket_is_let_go(self):
        p = self.plan()
        planner_ = planner._Planner.__new__(planner._Planner)
        planner_.docs = {"plane": {"projects": [{"identifier": "ACME", "missing": [7, 9]}]}}
        planner_.missing_blockers = set()
        self.assertTrue(planner_.tracker_missing("ACME-7"))
        self.assertFalse(planner_.tracker_missing("ACME-8"))
        self.assertIn("missing_blockers", p)


class Doctor(unittest.TestCase):
    def test_deleted_blockers_are_filed(self):
        (found,) = doctor.check_missing_blockers({"missing_blockers": ["ACME-7", "bad ref"], "control_repo": "control"})
        self.assertEqual((found.check, found.action, found.facts), ("missing_blockers", "ticket", {"refs": ["ACME-7"]}))
        self.assertEqual(doctor.check_missing_blockers({}), [])


class Structure(unittest.TestCase):
    def test_a_path_in_what_this_is_moves_to_the_details(self):
        html = ("<h3>What this is</h3><p>Add the company page file at agents/pages/hub.md. It lists each live source the page reads, "
                "so the hub shows real numbers.</p><h3>Why it matters</h3><p>The hub page shows nothing live today, so nobody reads it.</p>"
                "<h3>Details for whoever does the work</h3><p>Done when: the page test passes.</p>")
        fields = groom.parse_text("Hub page, part 1 of 3: the company page file and its live sources (ACME-9, part 1)", html)
        made = groom.restructure(fields, "app")
        self.assertIsNotNone(made)
        self.assertEqual(ticketstyle.check({k: made["fields"].get(k, "") for k in ("title", "what", "why", "if_accepted", "if_declined", "risk")}), [])
        self.assertIn("agents/pages/hub.md", made["body"], "the item's own words stay, in the details")


class Broker(unittest.TestCase):
    def test_the_whole_list_is_read(self):
        self.assertGreaterEqual(broker.PLANE_LIST_PAGES * 500, 10000)
        self.assertGreaterEqual(broker.MAX_PLANE_BACKLOG, 3000)


if __name__ == "__main__":
    unittest.main()
