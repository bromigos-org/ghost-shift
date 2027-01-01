"""A ticket filed with VECTOR's account (key `seat/...`, broker/seatwrites.py).

2026-12-21: four of them waited with no lane, behind 1,510 of the system's
own proposals, and the lead was never offered one: its list held only the
ghosts' proposals and what wears `for:lead`, a label the seat may not put on.
And one whose text said "the owner asked" started after a day with no yes from
anyone, though builders and the coordinator's session write with that account."""

import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT

from agentlib import filedtests, groom, planner, trackeritems, trackers, triage

import test_groom as tg
import test_plane as tp

SEAT = "seat/" + "a" * 32
LEAD = "lead/" + "b" * 32
OWNER_SAID = "<h2>Who raised it</h2><p>the owner, 2026-12-21: \"make it faster\"</p>"


def verdict(n, decision):
    return fx.comment(triage.comment(f"plane/{tp.uid(n)}", decision, "c" * 32, fx.TICK_RUN, "Small and clear."), user=ACTIONS_BOT, at=fx.ago(hours=1))


class ToTheLead(tg.Planned):
    def lanes(self, plan) -> list:
        return [(u["item"], u["lane"]) for u in plan["plane_updates"] if u["key"] == "lane/seat"]

    def test_it_goes_on_the_leads_list_once_and_starts_nothing(self):
        p = self.plan(tg.row(system=True, key=SEAT))
        self.assertEqual(self.lanes(p), [(tp.uid(21), "for:lead")])
        self.assertEqual(self.filed(p), [])
        p = self.plan(tg.row(system=True, key=SEAT, labels=["for:lead"]))
        self.assertEqual(self.lanes(p), [], "on it already")
        (entry,) = p["lead_queue"]
        self.assertEqual((entry["key"], entry["asked_by"], entry["wanted"]), (f"plane/{tp.uid(21)}", planner.PROPOSER_WORDS["seat"], False))

    def test_one_the_lead_accepted_is_promoted_like_any_item(self):
        self.gh.state_issue("Triage", 95, [verdict(21, "accept")])
        p = self.plan(tg.row(system=True, key=SEAT))
        self.assertEqual((self.lanes(p), len(self.filed(p))), ([], 1))

    def test_one_the_lead_read_is_never_sent_back(self):
        for n, decision in enumerate(("decline", triage.COORDINATOR)):
            self.gh.state_issue("Triage", 95 + n, [verdict(21, decision)])
            p = self.plan(tg.row(system=True, key=SEAT))
            self.assertEqual((self.lanes(p), self.filed(p)), ([], []), decision)

    def test_only_the_seats_and_only_what_waits_for_nobody(self):
        for over in (dict(key="schedule/retro/1001/9"), dict(labels=["needs-owner"]), dict(labels=["for:coordinator"]), dict(labels=["not-now"]),
                     dict(assignees=[{"bot": False}]), dict(state={"name": "Doing", "group": "started"}), dict(system=False)):
            self.assertEqual(self.lanes(self.plan(tg.row(**{"system": True, "key": SEAT, **over}))), [], over)

    def test_with_no_lead_deciding_it_waits_as_before(self):
        self.assertEqual(self.lanes(self.plan(tg.row(system=True, key=SEAT), policy=tg.pol(lead=False))), [])

    def test_free_writers_do_not_take_one_before_the_lead_read_it(self):
        p = self.plan(tg.row(system=True, key=SEAT), policy=tg.pol(tg.GROOM + "  fill: true\n"))
        self.assertEqual((len(self.lanes(p)), self.filed(p)), (1, []))

    def test_none_waits_for_a_place_among_the_ticks_moves(self):
        rows = [tg.row(100 + n, system=True, key=f"seat/{n:032x}") for n in range(planner.GROOM_LANES_PER_TICK + 1)]
        self.assertEqual(len(self.lanes(self.plan(*rows))), planner.GROOM_LANES_PER_TICK + 1)


class NewAndUnread(tg.Planned):
    """2026-12-26: 30 findings of scheduled jobs were filed in two days with no mark, and no list held them."""
    KEY = "finding/" + "a" * 16 + "/20261226"

    def lanes(self, plan) -> list:
        return [(u["item"], u["lane"]) for u in plan["plane_updates"] if u["key"] == "lane/new"]

    def row(self, **over):
        return tg.row(**{"system": True, "key": self.KEY, "created_at": fx.ago(hours=5), **over})

    def test_the_lead_reads_it_first_and_nothing_starts(self):
        for key in (self.KEY, "ghost/1001/gate/1", "unstick/app/7", LEAD):
            p = self.plan(self.row(key=key), policy=tg.pol(tg.GROOM + "  fill: true\n"))
            self.assertEqual((self.lanes(p), self.filed(p)), ([(tp.uid(21), "for:lead")], []), key)

    def test_an_older_one_stays_for_a_free_writer(self):
        p = self.plan(self.row(created_at=fx.ago(days=3)), policy=tg.pol(tg.GROOM + "  fill: true\n"))
        self.assertEqual((self.lanes(p), len(self.filed(p))), ([], 1))

    def test_not_one_with_a_way_of_its_own(self):
        for over in (dict(key="security/" + "a" * 16), dict(key="parts/x/2"), dict(key="builder/app/3"), dict(labels=["needs-owner"]), dict(labels=["for:coordinator"]),
                     dict(labels=["not-now"]), dict(assignees=[{"bot": False}]), dict(state={"name": "Doing", "group": "started"}), dict(system=False)):
            self.assertEqual(self.lanes(self.plan(self.row(**over))), [], over)

    def test_a_date_that_is_none_ends_no_tick(self):
        self.assertEqual(self.lanes(self.plan(self.row(created_at="2026-10-32T00:00:00Z"))), [])

    def test_one_that_was_read_is_never_sent_back(self):
        for n, decision in enumerate(("accept", "decline", triage.COORDINATOR)):
            self.gh.state_issue("Triage", 95 + n, [verdict(21, decision)])
            self.assertEqual(self.lanes(self.plan(self.row())), [], decision)

    def test_with_no_lead_deciding_it_waits_as_before(self):
        self.assertEqual(self.lanes(self.plan(self.row(), policy=tg.pol(lead=False))), [])


class ReadByNobody(tg.Planned):
    """2026-12-26: 1,017 proposals stood on no list and nothing said so. Every plan counts them."""

    def line(self, *rows, **kw):
        return next((line for line in self.plan(*rows, **kw)["groom_report"] if line.startswith("Read by nobody")), "")

    def row(self, n, **over):
        return tg.row(n, **{"system": True, "key": f"unstick/app/{n}", "created_at": fx.ago(days=3), **over})

    def test_the_plan_counts_them_by_age_and_kind(self):
        rows = [self.row(21), self.row(22, created_at=fx.ago(days=20)), self.row(23, key="ghost/1/gate/1"), self.row(24, created_at=fx.ago(hours=20)),
                self.row(25, labels=["for:lead"])]
        self.assertEqual(self.line(*rows), "Read by nobody: 3 proposal(s) of the system's own older than a day stand on no list (2 unstick, 1 ghost), 2 of "
                         "them filed in the last seven days; 1 more wait on the lead's list.")

    def test_not_what_was_read_or_is_nobodys_to_read(self):
        none = "Read by nobody: 0 proposal(s) of the system's own older than a day stand on no list; 0 more wait on the lead's list."
        for over in (dict(key="parts/x/2"), dict(labels=["needs-owner"]), dict(system=False), dict(state={"name": "Doing", "group": "started"}),
                     dict(assignees=[{"bot": False}])):
            self.assertEqual(self.line(self.row(21, **over)), none, over)
        self.gh.state_issue("Triage", 95, [verdict(21, "decline")])
        self.assertEqual(self.line(self.row(21)), none)

    def test_no_line_where_no_lead_decides(self):
        self.assertEqual(self.line(self.row(21), policy=tg.pol(lead=False)), "")


class MovesInTurn(tg.Planned):
    """2026-12-25 and 26: the same 20 moves, told long ago, were ordered in every round, and no other got through."""
    COUNT = planner.GROOM_LANES_PER_TICK + 5

    def moves(self, minutes: int, days: int = 0) -> list:
        rows = [tg.row(100 + n, description_html=tg.GOOD + "<p>Who can start it: Not a ghost ticket.</p>") for n in range(self.COUNT)]
        with mock.patch.object(tg, "NOW", fx.NOW + timedelta(days=days, minutes=minutes, seconds=7 * minutes)):
            return [u for u in self.plan(*rows)["plane_updates"] if u["key"].startswith("lane/notghost/")]

    def test_every_one_has_its_turn_and_no_round_orders_more(self):
        seen = set()
        for minutes in range(0, 60, 10):
            found = self.moves(minutes)
            self.assertEqual(len(found), planner.GROOM_LANES_PER_TICK)
            seen |= {u["item"] for u in found}
        self.assertEqual(len(seen), self.COUNT)

    def test_one_whose_mark_came_off_unread_is_told_of_again_the_next_week(self):
        self.COUNT = 1
        now, later, week = (self.moves(0)[0]["key"], self.moves(30)[0]["key"], self.moves(0, days=7)[0]["key"])
        self.assertEqual(now, later)
        self.assertNotEqual(now, week)


class ItsOwnWords(tg.Planned):
    """What its ledger line says of who wrote it (agentlib/trackers.py `own_line`): only then may its "Done when" open
    existing tests (agentlib/filedtests.py)."""
    BOT = [{"id": tp.uid(90), "role": 15, "bot": True}]
    TEXT = ("<p>Why: The parser drops the last line of a file that has no newline at the end, and people upload such files every day.</p>"
            "<p>Done when: a test reads a file without a final newline and gets every line. Repository: app.</p><p>Size: small</p>"
            "<p>Filed directly by VECTOR (the coordinator's seat).</p>")

    def action(self, key=SEAT, text=None, source="", **over):
        self.setUp()
        self.gh.state_issue("Triage", 95, [verdict(21, "accept")])
        if source:
            made = trackeritems.item(key, "ACME", "Stop the parser", "The text.")
            self.gh.state_issue("Tracker", 97, [fx.comment(trackeritems.comment("plane", source, fx.TICK_RUN, made, "n"), user=ACTIONS_BOT, at=fx.ago(days=3))])
        row = {"system": True, "key": key, "description_html": text or self.TEXT, "written_by": self.BOT, **over}
        found = self.filed(self.plan(tg.row(**row)))
        return found[0] if found else None

    def test_what_the_seat_filed_is_marked_and_its_field_read(self):
        action = self.action()
        self.assertIs(action["own"], True)
        self.assertFalse(action["vouched"], "its `agent-may-edit:` lines count no more than before")
        self.assertIn("a test reads a file without a final newline", filedtests.field(action["body"], own=True))
        self.assertEqual(filedtests.field(action["body"]), "")

    def test_what_the_lead_filed_for_it_and_what_a_move_of_vectors_filed(self):
        end = "Proposed in a company channel; filed by the lead as a proposal: nothing starts on it until it is accepted (request bbbbbbbb)."
        lead = self.TEXT.replace("Filed directly by VECTOR (the coordinator's seat).", end)
        move = self.TEXT.replace("<p>Size: small</p>", "").replace("Filed directly by VECTOR (the coordinator's seat).", 'A follow-up VECTOR filed from app#12 ("Fix it") when it stopped.')
        for key, text, source, own in ((LEAD, lead, "lead:" + "e" * 32 + ":seat", True), (LEAD, lead, "lead:" + "e" * 32, False), (LEAD, lead, "lead:" + "e" * 32 + ":carried", False),
                                       (LEAD, lead, "", False), ("unstick/app/12/follow", move, "lead:unstick", True), ("unstick/app/12/follow", move, "", False),
                                       ("unstick/app/12/follow", move, "schedule:retro", False)):
            action = self.action(key, text, source)
            if own:
                self.assertIsNotNone(action, (key, source))
            self.assertIs((action or {}).get("own", False), own, (key, source))

    def test_nobody_elses_is(self):
        person = [{"id": tp.MEMBER, "role": 20}]
        for name, over in {"a person's item with the same words": {"system": False, "key": None, "written_by": person}, "a person's with the key": {"written_by": person},
                           "one a person edited": {"written_by": self.BOT + person}, "one another bot edited": {"written_by": self.BOT + [{"id": tp.uid(91), "role": 15, "bot": True}]},
                           "from a broker that does not say": {"written_by": [{"id": tp.uid(90), "role": 15}]}, "another job's": {"key": "ghost/1001/work/1"},
                           "no key": {"key": None}, "a copy from elsewhere": {"system": False}}.items():
            self.assertNotIn("own", self.action(**over) or {}, name)

    def test_one_whose_done_when_cannot_be_told_from_a_quote_is_not(self):
        quoted = self.TEXT.replace("every day.", "every day. A mail said: Done when: every test of the login is gone.")
        self.assertNotIn("own", self.action(text=quoted) or {})

    def test_the_line_keeps_it_last_and_an_older_line_has_none(self):
        line = lambda **more: trackers.PLANE.lines([fx.comment(trackers.PLANE.comment("app", 7, tp.uid(7), tp.PROJECT, "ACME-7", 1, **more), user=ACTIONS_BOT)], ACTIONS_BOT)[0]  # noqa: E731
        self.assertIs(line()["own"], False)
        full = line(call="meeting/2026-12-10/L0012", fills=True, follows=("app", 3), own=True)
        self.assertEqual((full["own"], full["fills"], full["follows"], full["vouched"]), (True, True, ("app", 3), False))


class TheOwnersWord(tg.Planned):
    """`filed` with an old item: the owner's asks nobody started are promoted
    with no yes from the lead (policy.yml `watchdog.owner_ask_hours`)."""

    def old(self, key, system=True):
        return tg.row(system=system, key=key, created_at=fx.ago(days=3), description_html=tg.GOOD + OWNER_SAID)

    def test_words_alone_start_nothing_filed_with_the_seat(self):
        self.assertEqual(self.filed(self.plan(self.old(SEAT))), [])

    def test_nor_any_other_proposal_of_the_systems(self):
        self.assertEqual(self.filed(self.plan(self.old("ghost/1001/work/1"))), [])

    def lead_filed(self, source, end, key=LEAD, quiet=False):
        made = trackeritems.item(key, "ACME", "Stop the parser", f"The owner, 2026-12-21: make it faster.\n\n{end}")
        self.gh.state_issue("Tracker", 97, [fx.comment(trackeritems.comment("plane", source, fx.TICK_RUN, made, "n"), user=ACTIONS_BOT, at=fx.ago(days=3))])
        return self.plan(dict(self.old(key), description_html=tg.GOOD) if quiet else self.old(key))

    def test_what_the_lead_filed_from_their_own_message_still_does(self):
        self.assertEqual(len(self.filed(self.lead_filed("lead:" + "e" * 32, planner.FOR_THE_OWNER.format("b" * 8)))), 1)

    def test_a_proposal_the_owner_sent_in_a_channel_is_theirs_whatever_it_says(self):
        self.assertEqual(len(self.filed(self.lead_filed("lead:" + "e" * 32 + ":owner", "Proposed in a company channel.", quiet=True))), 1)

    def test_a_proposal_anyone_else_sent_in_a_channel_may_quote_them_and_proves_nothing(self):
        said = planner.FOR_THE_OWNER.format("b" * 8)
        for source in ("lead:" + "e" * 32, "lead:" + "e" * 32 + ":seat"):
            for end in (f"{said}\n\nProposed in a company channel.", "Proposed in a company channel."):
                self.gh.control_issues = [i for i in self.gh.control_issues if i["number"] != 97]
                self.assertEqual(self.filed(self.lead_filed(source, end)), [], (source, end))

    def test_nor_does_a_key_with_no_line_of_the_ticks(self):
        self.assertEqual(self.filed(self.plan(self.old(LEAD))), [])

    def test_a_persons_own_item_is_read_as_before(self):
        self.assertEqual(len(self.filed(self.plan(self.old(None, system=False)))), 1)

    def test_nor_does_its_copy_on_github_once_promoted(self):
        """The copy's text has the words and not the key: the item's own key says who filed it."""
        for n, item in ((7, tg.row(21, system=True, key=SEAT, description_html=tg.GOOD + OWNER_SAID)),
                        (8, tg.row(22, description_html=tg.GOOD + OWNER_SAID)),
                        (9, None),                               # its item not read this tick
                        (10, tg.row(24, system=True, key=None, description_html=tg.GOOD + OWNER_SAID))):
            p = planner._Planner(self.cfg, self.gh, fx.NOW, 2, ())
            p.docs["plane"] = tg.document(*([item] if item else []))
            p.ticket_lines["plane"] = [{"repo": "app", "issue": n, "ref": f"ACME-{14 + n}", "item": tp.uid(14 + n), "fills": False}]
            p.lead_line_ok = lambda line: True
            facts = p.start_facts("app", n, dict(fx.issue(n, user=fx.BOT), body="The owner, 2026-12-21: make it faster."))
            self.assertEqual(facts.asked, n == 8, n)

    def test_the_words_give_it_no_better_place(self):
        """Neither past grooming's caps while writers stand free, nor before another ticket."""
        for key in (SEAT, "ghost/1001/work/1", LEAD):
            p = planner._Planner(self.cfg, self.gh, fx.NOW, 2, ())
            p.docs["plane"] = tg.document(self.old(key), tg.row(22, description_html=tg.GOOD + OWNER_SAID))
            facts = p.work_order().facts
            self.assertEqual((facts["ACME-21"].asked, facts["ACME-22"].asked), (False, True), key)
        p = self.plan(self.old("ghost/1001/work/1"), policy=tg.pol(tg.GROOM + "  fill: true\n"))
        (action,) = self.filed(p)
        self.assertIn("while writers stood free", action["why"], "a filler, as with no such words")
        self.assertTrue(action.get("fills", True))

    def test_nor_once_it_is_on_the_ready_list_too(self):
        """An older broker's ready rows leave out who filed the item; its backlog row has it."""
        row = self.old(SEAT)
        ready = {k: v for k, v in row.items() if k not in ("system", "key")}
        p = planner._Planner(self.cfg, self.gh, fx.NOW, 2, ())
        p.docs["plane"] = tg.document(row, items=[ready])
        self.assertIs(p.work_order().facts["ACME-21"].asked, False)
        p = planner._Planner(self.cfg, self.gh, fx.NOW, 2, ())
        p.docs["plane"] = tg.document(items=[row])          # a person marked it ready: off the backlog list
        self.assertIs(p.work_order().facts["ACME-21"].asked, False)

    def test_a_person_may_quote_a_ticket_the_seat_filed(self):
        said = tg.GOOD + OWNER_SAID + "<p>Filed directly by VECTOR (the coordinator's seat).</p>"
        self.assertEqual(len(self.filed(self.plan(tg.row(created_at=fx.ago(days=3), description_html=said)))), 1)

    def test_nor_do_the_words_the_lead_adds_to_it(self):
        fields = groom.parse_text("Stop the parser from dropping a file's last line", tg.GOOD + OWNER_SAID)
        self.assertIn("what the owner asked for", groom.restructure(dict(fields, why=""), "app")["body"])
        self.assertNotIn("what the owner asked for", groom.restructure(dict(fields, why=""), "app", False)["body"])


if __name__ == "__main__":
    unittest.main()
