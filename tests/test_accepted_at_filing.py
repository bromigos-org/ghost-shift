"""A ticket VECTOR's seat files with its own yes (docs/lead.md, "Accepted when it is filed").

2026-12-27: six tickets the owner's Lead session filed for the owner stood as "filed, not started yet" for hours: one round to
put each on the lead's list, one for the lead's yes, and then a waiting room that was full (32 ready, none promoted)."""

import unittest

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW

from agentlib import choices, planner, workorder

import test_groom as tg
import test_plane as tp
import test_work_order_tick as tw

KEY = "seat/" + "a" * 32


def cid(n):
    return "cho_" + "0123456789abcdefghjkmnpqrstvwxyz"[n % 32] * 26


def yes(n, **detail):
    return {"choice_id": cid(n), "choice": "accept", "issue": None, "target": f"ACME-{n}", "anchor": "", "session_id": "ses_x",
            "detail": {"by": "coordinator", "filed": True, **detail}}


def written(n, filed=True, kind="accept", hours=1):
    body = choices.comment(cid(n), kind, f"ACME-{n}", 0, fx.TICK_RUN, None, None, "x", by="a session using VECTOR's account", filed=filed)
    return fx.comment(body, user=ACTIONS_BOT, at=fx.ago(hours=hours))


class Filed(tw.StartLine):
    def plan(self, *rows, chosen=(), autostart=True, policy=None):
        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=tg.document(*rows), choices={"choices": list(chosen)},
                                  ghost_policy={"policy": policy or tg.pol(), "autostart": autostart})

    def full(self):
        self.ready(7, 8, 9, 10, 11)
        return [dict(tg.row(n), state={"name": "In Progress", "group": "started"}, description_html=None) for n in (7, 8, 9, 10, 11)]

    def row(self, n=21, **over):
        return tg.row(n, **{"system": True, "key": KEY[:-2] + f"{n:02d}", "created_at": fx.ago(minutes=9), "name": f"Keep the last line of file {n}", **over})

    def lanes(self, p):
        return [u["key"] for u in p["plane_updates"] if u.get("lane") == "for:lead"]


class TheRoundThatFirstSeesIt(Filed):
    def test_it_is_groomed_at_once_past_a_full_waiting_room(self):
        full = self.full()
        p = self.plan(*full, self.row(), chosen=[yes(21)])
        self.assertEqual((self.refs(p), self.lanes(p)), (["ACME-21"], []))
        (choice,) = [a for a in p["actions"] if a["type"] == "choice"]
        self.assertEqual((choice["filed"], choice["line"]), (True, "Accepted when it was filed: ACME-21 waits for a free place."))
        p = self.plan(*full, self.row())
        self.assertEqual((self.refs(p), self.lanes(p)), ([], ["lane/seat"]), "without the yes: the lead reads it first, as before")

    def test_a_yes_given_on_its_card_is_not_one(self):
        chosen = dict(yes(21), detail={"by": "coordinator"})
        self.assertEqual(self.refs(self.plan(self.row(), chosen=[chosen])), [], "the next round grooms it by the ledger's line")

    def test_every_check_still_holds_it(self):
        full = self.full()
        for over in (dict(labels=["needs-owner"]), dict(labels=["not-now"]), dict(labels=["repo:nowhere"]), dict(name="Buy a second server for the lab"),
                     dict(name="Rotate the API key of the mail account"), dict(description_html="<p>Do something about it.</p>")):
            with self.subTest(over):
                self.assertEqual(self.refs(self.plan(*full, self.row(**over), chosen=[yes(21)])), [])
        self.assertEqual(self.refs(self.plan(*full, self.row(), chosen=[yes(21)], autostart=False)), [], "nor past the switch")

    def test_nothing_while_the_trackers_list_is_not_todays(self):
        for more in ({"stale": {"since": fx.ago(hours=2)}}, {"cut": ["backlog"]}):
            doc = {**tg.document(self.row()), **more}
            p = planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=doc, choices={"choices": [yes(21)]}, ghost_policy={"policy": tg.pol(), "autostart": True})
            self.assertEqual((self.refs(p), [a for a in p["actions"] if a["type"] == "choice"]), ([], []), more)


    def test_a_yes_written_before_the_list_shows_the_ticket_still_counts(self):
        """Filed while the round was already reading the tracker: its line has the number alone."""
        first = self.plan(chosen=[yes(21)])
        (choice,) = [a for a in first["actions"] if a["type"] == "choice"]
        self.assertEqual(choice["key"], "")
        self.gh.state_issue("Choices", 14, [written(21)])
        self.assertEqual(self.refs(self.plan(*self.full(), self.row())), ["ACME-21"])
        p = planner._Planner(self.cfg, self.gh, NOW, 2, ())
        p.docs["plane"], p.choice_lines, p.lead_line_ok = tg.document(self.row()), choices.lines([written(21)], ACTIONS_BOT), lambda line: True
        p.open_issues = {"app": {40: {"number": 40, "user": {"login": self.cfg.bot_login}, "body": f"It.\n\nFor the system: key {self.row()['key']}", "labels": []}}}
        self.assertTrue(p.lead_accepted("app", 40), "and so does the bot's start label on its copy")


class TheFewPlaces(Filed):
    def test_two_a_round_go_past_a_full_waiting_room_and_no_more(self):
        full, rows = self.full(), [self.row(n) for n in range(21, 26)]
        self.gh.state_issue("Choices", 14, [written(n) for n in range(21, 26)])
        self.assertEqual(self.refs(self.plan(*full, *rows)), ["ACME-21", "ACME-22"])
        self.assertEqual(workorder.SOON_PLACES, 2)
        one = tg.pol(tg.GROOM + "watchdog:\n  owner_ask_per_tick: 1\n")
        self.assertEqual(self.refs(self.plan(*full, *rows, policy=one)), ["ACME-21"], "the policy's own number")

    def test_a_later_no_ends_it_and_a_yes_on_a_card_is_an_ordinary_one(self):
        full = self.full()
        self.gh.state_issue("Choices", 14, [written(21, hours=2), dict(written(21, kind="decline"), body=written(21, kind="decline")["body"].replace(cid(21), cid(3))),
                                            written(22, filed=False)])
        self.assertEqual(self.refs(self.plan(*full, self.row(21), self.row(22))), [])

    def test_the_owners_own_asks_have_the_same_places(self):
        full = self.full()
        rows = [tg.row(n, description_html=tw.OWNER, created_at=fx.ago(hours=2), name=f"Keep the last line of file {n}") for n in (21, 22, 23)]
        self.assertEqual(self.refs(self.plan(*full, *rows)), ["ACME-21", "ACME-22"])
        low = [dict(r, priority="low") for r in rows]
        self.assertEqual(self.refs(self.plan(*full, *low)), [], "one marked low keeps its place")

    def test_two_start_before_the_others_and_the_third_in_its_own_place(self):
        """Four places: the two, then the ordinary order."""
        self.ready(*range(7, 13))
        rows = [dict(self.row(n) if n >= 10 else tg.row(n), state={"name": "In Progress", "group": "started"}, description_html=None) for n in range(7, 13)]
        self.gh.state_issue("Choices", 14, [written(n) for n in (10, 11, 12)])
        self.cfg.limits.update(max_parallel_work=4, max_new_work_per_tick=4)
        p = self.plan(*rows)
        works = [(a["issue"] - 500, a["why_next"]) for a in p["actions"] if a["type"] == "work"]
        self.assertEqual([n for n, _why in works], [10, 11, 7, 8])
        self.assertTrue(works[0][1].startswith("Next because it was accepted when it was filed."), works[0][1])
        self.assertNotIn("filed", works[2][1])

    def test_one_that_cannot_start_costs_the_next_no_place(self):
        self.ready(*range(7, 13))
        self.gh.items["app"][3]["labels"].append({"name": "agent-stuck"})
        rows = [dict(self.row(n) if n >= 10 else tg.row(n), state={"name": "In Progress", "group": "started"}, description_html=None) for n in range(7, 13)]
        self.gh.state_issue("Choices", 14, [written(n) for n in (10, 11, 12)])
        works = [a["issue"] - 500 for a in self.plan(*rows)["actions"] if a["type"] == "work"]
        self.assertEqual(works, [11, 12])

    def test_the_list_of_what_comes_next_says_the_same(self):
        rows = [tg.row(n, labels=["queued"], name=f"Keep the last line of file {n}") for n in (21, 22)] + [self.row(n, labels=["queued"]) for n in (23, 24, 25)]
        self.gh.state_issue("Choices", 14, [written(n) for n in (23, 24, 25)])
        said = self.plan(*rows, autostart=False)["next_up"]["plane"]["ACME"]
        self.assertEqual([e["ref"] for e in said], ["ACME-23", "ACME-24", "ACME-21", "ACME-22", "ACME-25"])
        self.assertIn("it was accepted when it was filed", said[0]["why"])


class Words(unittest.TestCase):
    def test_the_line_and_the_comment_say_who_and_when(self):
        (line,) = choices.lines([written(21)], ACTIONS_BOT)
        self.assertEqual((line["filed"], line["by"]), (True, "a session using VECTOR's account"))
        self.assertFalse(choices.lines([written(21, filed=False)], ACTIONS_BOT)[0]["filed"])
        said = choices.tracker_words("accept", None, "coordinator", filed=True)
        self.assertRegex(said, r"^Accepted when it was filed, by a session using VECTOR's account\. ")
        self.assertNotIn("owner", said, "the seat's yes is never read as the owner's")

    def test_only_the_seats_yes_can_be_one(self):
        self.assertTrue(choices.close_detail({"by": "coordinator", "filed": True}).get("filed"))
        for detail in ({"filed": True}, {"by": "coordinator", "filed": "yes"}, {"by": "coordinator"}):
            self.assertNotIn("filed", choices.close_detail(detail), detail)


if __name__ == "__main__":
    unittest.main()
