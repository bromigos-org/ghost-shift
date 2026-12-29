"""What the tick says comes next, for the Command Center's list
(planner.py `next_up`; docs/sessions.md, "This first, not now")."""

import json
import unittest
from unittest import mock

import fake_github as fx
import session_tick
from agentlib import planner, trackerindex

import test_groom as tg
import test_idle_ghost as idle
import test_plane as tp
import test_tracker_index as ti
import test_work_order_tick as tw


class Next(tw.Tick):
    def test_the_ticks_own_order_with_a_reason_each(self):
        rows = [tg.row(21, labels=["queued"]), tg.row(22, labels=["queued"], priority="high"), tg.row(23, labels=["queued", "not-now"], priority="urgent"),
                tg.row(24, labels=["queued", "this-first"]), tg.row(25), tg.row(26, labels=["queued"], state={"name": "In Progress", "group": "started"})]
        said = self.plan(*rows)["next_up"]["plane"]["ACME"]
        self.assertEqual([e["ref"] for e in said], ["ACME-24", "ACME-22", "ACME-21", "ACME-25"], "the last one without the lead's label, decision-ready all the same")
        self.assertEqual(said[0]["why"], "Next because it was asked for first.")
        self.assertIn("it is marked high", said[1]["why"])

    def test_never_one_that_no_free_place_starts(self):
        """A ghost that let go still holds it, or its repository takes no copy of it."""
        self.ledger(tp.ledger_line(issue=501, n=7, at=fx.ago(hours=30)))
        said = self.plan(tg.row(21, labels=["queued"]), idle.on(labels=["queued"]))
        self.assertEqual(said["idle_ghosts"]["count"], 1)
        self.assertEqual([e["ref"] for e in said["next_up"]["plane"]["ACME"]], ["ACME-21"])

    def test_what_the_lead_decided_and_its_ticket_does_not_say_yet(self):
        rows = [tg.row(n, labels=["for:lead"]) for n in (21, 22, 23)] + [tg.row(24, labels=["queued"])]
        self.assertEqual(self.plan(*rows)["lead_decided"], {"plane": {"ACME": []}})
        self.gh.state_issue("Triage", 10, [idle.tl.triage_line(f"plane/{tp.uid(n)}", "accept") for n in (21, 24)])
        self.assertEqual(self.plan(*rows)["lead_decided"], {"plane": {"ACME": [{"ref": "ACME-21", "at": fx.ago(hours=1)}]}})

    def test_only_room_keeps_it_on_the_list(self):
        tick = mock.Mock(groom_why={"ACME-1": "waits-for-room", "ACME-2": "system", "ACME-3": "no-text", "ACME-5": "waits-for-room", "ACME-7": "started"})
        tick.copy_closed.return_value = False
        noted = {"ACME-4": "its GitHub copy waits: 112 tickets from Plane stand ready and unstarted (open_at_once 32)",
                 "ACME-5": "its GitHub copy waits: `x` is not a repository ghosts work in, or its listing failed"}
        self.assertEqual([n for n in range(1, 8) if planner._Planner.waits_for_room(tick, f"ACME-{n}", noted)], [1, 4, 6])
        tick.copy_closed.return_value = True
        self.assertEqual([n for n in range(1, 8) if planner._Planner.waits_for_room(tick, f"ACME-{n}", noted, "its id")], [1, 4],
                         "no word on 6, and its newest copy is closed")
        tick.newest_line.assert_called_with("its id")

    def test_a_decision_ready_ticket_stands_on_it_without_the_label(self):
        """2026-12-23: grooming left 54 waiting for a free place, and all twenty the list named were others that could not start."""
        rows = [tg.row(n, name=f"Keep the last line of file {n}") for n in (21, 22, 23, 24, 25)]
        plan = self.plan(*rows)
        filed = self.refs(plan)
        self.assertLess(len(filed), 5, "no place for all of them")
        self.assertEqual([e["ref"] for e in plan["next_up"]["plane"]["ACME"]], [f"ACME-{n}" for n in range(21, 26) if f"ACME-{n}" not in filed])

    def test_every_open_ticket_has_a_row_in_the_kept_plan(self):
        self.ledger(tp.ledger_line(issue=601, n=22, at=fx.ago(hours=2)))
        rows = [tg.row(21, labels=["queued"], blocked_by=[22]), tg.row(22, labels=["for:lead"]), dict(tg.row(23), description_html=None)]
        said = {t["ref"]: t for t in self.plan(*rows)["open_tickets"]}
        self.assertEqual(sorted(said), ["ACME-21", "ACME-22", "ACME-23"])
        self.assertEqual((said["ACME-21"]["title"], said["ACME-21"]["labels"], said["ACME-21"]["blocks"]), (rows[0]["name"], ["queued"], False))
        self.assertTrue(said["ACME-22"]["blocks"])
        self.assertEqual((said["ACME-21"]["issues"], said["ACME-22"]["issues"]), ([], ["app#601"]))
        self.assertEqual((said["ACME-23"]["asked"], said["ACME-23"]["chars"]), (None, None), "its text was not read")
        self.assertEqual((said["ACME-21"]["held"], said["ACME-22"]["held"], said["ACME-23"]["held"]), ("depends", "started", "no-text"), "and why each stands")
        self.assertNotIn(tg.row(21)["description_html"][:40], json.dumps(list(said.values())), "never its text")

    def test_a_list_nothing_reads_never_stops_the_plan(self):
        with mock.patch.object(planner._Planner, "open_tickets", side_effect=TypeError("x")):
            plan = self.plan(tg.row(21, labels=["queued"]))
        self.assertEqual((plan["open_tickets"], plan["next_up"]["plane"]["ACME"][0]["ref"]), ([], "ACME-21"))
        self.assertIn("the open tickets are not in this cycle's kept plan (TypeError)", plan["warnings"])


class Sent(unittest.TestCase):
    def events(self, coming):
        return trackerindex.index_events(ti.TENANT, "plane", ti.document(), "w", "UTC", fx.NOW, coming=coming)

    def synced(self, coming):
        return [e for e in self.events(coming) if e["type"] == "tracker.synced"]

    def test_it_goes_on_the_passs_closing_event(self):
        project = self.synced(None)[0]["payload"]["project"]
        (event, *_rest) = self.synced({project: [{"ref": f"{project}-7", "why": "Next because it is marked high."}, {"ref": "<b>", "why": "x"}]})
        self.assertEqual(event["payload"]["next"], [{"ref": f"{project}-7", "why": "Next because it is marked high."}])
        self.assertNotIn("next", self.synced({})[0]["payload"])

    def test_the_planner_cuts_where_the_index_does(self):
        """It may not import the index: that reaches the session store (test_sessions_boundary)."""
        import sources      # the store's, on the path since test_tracker_index
        import tracker
        self.assertEqual((planner.MAX_DECIDED, planner.NEXT_UP), (trackerindex.MAX_DECIDED, trackerindex.MAX_NEXT))
        self.assertEqual((planner.MAX_DECIDED, planner.NEXT_UP), (tracker.MAX_DECIDED, tracker.MAX_NEXT))
        self.assertEqual(planner.unstickplan.MAX_MAY, sources.MAX_LEAD_MAY)

    def test_the_leads_decisions_go_on_it_too(self):
        project = self.synced(None)[0]["payload"]["project"]
        sent = lambda decided: next(e["payload"] for e in trackerindex.index_events(ti.TENANT, "plane", ti.document(), "w", "UTC", fx.NOW, decided=decided)  # noqa: E731
                                    if e["type"] == "tracker.synced")
        one = {"ref": f"{project}-7", "at": "2026-12-23T10:00:00Z"}
        self.assertEqual(sent({project: [one, dict(one, ref="<b>"), {"ref": one["ref"]}, 3]})["decided"], [one])
        self.assertEqual(sent({project: []})["decided"], [])
        self.assertNotIn("decided", sent(None))

    def test_a_store_from_before_it_gets_the_pass_without_it_under_a_key_of_its_own_pass(self):
        project = self.synced(None)[0]["payload"]["project"]
        (event, *_rest) = self.synced({project: [{"ref": f"{project}-7", "why": "Next."}]})
        copy = session_tick.older_store_copy(event, "payload_key_not_allowed:next")
        plain = self.synced(None)[0]
        self.assertEqual((copy["payload"], copy["source"]["key"]), (plain["payload"], plain["source"]["key"]), "as a tick that says none sends it")


for _name in [name for name in dir(tw.Tick) if name.startswith("test_")]:
    setattr(Next, _name, None)

if __name__ == "__main__":
    unittest.main()
