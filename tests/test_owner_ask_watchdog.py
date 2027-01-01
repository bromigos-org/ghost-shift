"""The owner's asks that nobody started (docs/lead.md, "The owner's asks
that nobody started"; agentlib/watchdog.py). On 2026-12-02 several of the
owner's asks had tickets and nobody started them for days, and nobody
noticed until he did. Grooming now sees each one in Backlog or Todo with no
issue, pull request or session, older than policy.yml
`watchdog.owner_ask_hours`, and says it in the tick report, notes it on the
item once a day, promotes it past the day's caps when a ghost can do it, and
otherwise puts it on a person's lane with the reason. Each branch here."""

import unittest

import fake_github as fx

from agentlib import groom, planner, policy as policies, trackeritems, watchdog

import test_groom as tg
import test_plane as tp
import test_triage as tt

OWNER = tg.GOOD.replace("<h3>Details for whoever does the work</h3>",
                        "<h3>Who raised it</h3><p>The owner, 2026-11-25, on the founders' call.</p><h3>Details for whoever does the work</h3>")
KEY = "stall/owner-ask/2026-11-27"          # NOW is 2026-11-27 in the business's time zone
NO_ROOM = tg.GROOM.replace("per_tick: 2", "per_tick: 0")


def ask(n=22, **over):
    return tg.row(n, **{"name": "Keep the last line of every uploaded file", "description_html": OWNER, "created_at": fx.ago(hours=30), **over})


class Identified(unittest.TestCase):
    def test_the_leads_file_a_ticket_path_marks_the_owners_ask(self):
        self.assertTrue(groom.owner_asked('Make the pricing page clearer.\n\nAsked by the owner: "file a ticket for the pricing page"'))
        self.assertTrue(groom.owner_asked("Asked by the owner through NORTHWIND's coordinator, 2026-12-01."))
        self.assertTrue(groom.owner_asked(OWNER))
        self.assertFalse(groom.owner_asked("Asked by the reviewer: keep the old name."))


class Rules(unittest.TestCase):
    def test_what_becomes_of_each_reason(self):
        for reason, move in (("waits-for-room", "promote"), ("system-cap", "promote"), ("lane", "keep"), ("assigned", "keep"), ("no-text", "keep"),
                             ("owner", "needs-owner"), ("owner-act", "needs-owner"), ("no-repo", "keep"), ("style", "keep"), ("no-done", "keep"),
                             ("repo-ambiguous", "keep"), ("too-long", "for:lead"), ("closed-file", ""), ("public-words", "for:lead"), ("", "for:lead"), ("not-yet", ""), ("open-parts", ""), ("depends", "")):
            self.assertEqual(watchdog.owner_ask_move(reason), move, reason)

    def test_the_line_and_the_age(self):
        now = fx.markers.parse_time(fx.ago(minutes=0))
        self.assertEqual(watchdog.owner_ask_hours(fx.ago(hours=30, minutes=20), now), 30)
        self.assertIsNone(watchdog.owner_ask_hours("yesterday", now))
        self.assertEqual(watchdog.owner_ask_line(30, "ticket 123", "Make  it\nfaster", "promoted now"),
                         "Owner ask not started for 30 h: ticket 123 Make it faster (promoted now)")

    def test_policy(self):
        default = policies.parse(tt.POLICY)
        self.assertEqual((default.owner_ask_hours, default.owner_ask_per_tick), (24, 2))
        set_ = policies.parse(tt.POLICY + "watchdog:\n  owner_ask_hours: 48\n  owner_ask_per_tick: 0\n")
        self.assertEqual((set_.owner_ask_hours, set_.owner_ask_per_tick), (48, 0))
        for bad in ("watchdog:\n  owner_ask_hours: 0\n", "watchdog:\n  owner_ask_hours: 500\n", "watchdog:\n  owner_ask_per_tick: 11\n",
                    "watchdog:\n  stall_hours: 3\n", "watchdog: 3\n"):
            with self.assertRaises(policies.PolicyError, msg=bad):
                policies.parse(tt.POLICY + bad)


class Planned(tp.Base):
    """Planner.groom on rows shaped like the tick's."""

    plan = tg.Planned.plan

    def stall(self, p):
        return [u for u in p["plane_updates"] if u["key"].startswith("stall/owner-ask/")]

    def lines(self, p):
        return [line for line in p["groom_report"] if line.startswith("Owner ask")]

    def waits(self, p):
        return [w for w in p["waiting"] if w["kind"] == "owner-ask"]

    def test_a_ready_ask_held_by_the_days_caps_is_promoted_past_them(self):
        p = self.plan(ask(), policy=tg.pol(NO_ROOM))
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-22"])
        self.assertEqual(self.lines(p), ["Owner ask not started for 30 h: ACME-22 Keep the last line of every uploaded file "
                                         "(promoted now, past the day's caps)"])
        (note,) = self.stall(p)
        self.assertEqual((note["key"], note.get("lane")), (KEY, None))
        self.assertIn("30 hours ago and nobody has started it", note["text"])
        self.assertEqual(self.waits(p), [], "promoted: nothing waits")

    def test_a_young_ask_has_one_of_the_few_places_and_nothing_is_said(self):
        """Until 27 December 2026 it waited a day for that (docs/lead.md, "Which ticket is next")."""
        for places, filed in ((2, ["ACME-22"]), (0, [])):
            p = self.plan(ask(created_at=fx.ago(hours=3)), policy=tg.pol(NO_ROOM + f"watchdog:\n  owner_ask_per_tick: {places}\n"))
            self.assertEqual([a["item"]["ref"] for a in self.filed(p)], filed, "none, where the policy gives none")
            self.assertEqual((self.lines(p), self.stall(p), self.waits(p)), ([], [], []))

    def test_owner_ask_hours_is_read(self):
        p = self.plan(ask(), policy=tg.pol(NO_ROOM + "watchdog:\n  owner_ask_hours: 48\n"))
        self.assertEqual((len(self.filed(p)), self.lines(p)), (1, []), "not overdue yet: no line")

    def test_an_ask_promoted_by_grooming_itself_needs_no_line(self):
        p = self.plan(ask())
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-22"])
        self.assertEqual((self.lines(p), self.stall(p)), ([], []))

    def test_with_the_switch_off_it_waits_on_the_waits_list_with_the_reason(self):
        p = self.plan(ask(), autostart=False)
        self.assertEqual(self.filed(p), [])
        (line,) = self.lines(p)
        self.assertIn("ready for a ghost, waits for room: LEAD_AUTOSTART is off", line)
        (note,) = self.stall(p)
        self.assertNotIn("lane", note, "a ghost can do it: it stays where grooming can promote it")
        (wait,) = self.waits(p)
        self.assertEqual((wait["repo"], wait["number"]), (self.cfg.control_repo, None), "no repo: label: the control repository's row")
        self.assertTrue(wait["why"].startswith("ACME-22: the owner's ask, not started for 30 h"))

    def test_past_the_caps_at_most_owner_ask_per_tick(self):
        p = self.plan(ask(22), ask(23), policy=tg.pol(NO_ROOM + "watchdog:\n  owner_ask_per_tick: 1\n"))
        self.assertEqual(len(self.filed(p)), 1)
        held = [line for line in self.lines(p) if "waits for room" in line]
        self.assertEqual(len(held), 1)
        self.assertIn("this tick's overdue asks past the caps are used (watchdog.owner_ask_per_tick: 1)", held[0])

    def test_one_no_ghost_can_take_goes_on_the_leads_lane(self):
        """Text someone outside the workspace wrote or edited: no ghost takes it, and the lead cannot fix that."""
        p = self.plan(ask(written_by=[{"id": tp.GUEST, "role": 5}]))
        self.assertEqual(self.filed(p), [])
        (note,) = self.stall(p)
        self.assertEqual((note["key"], note["lane"]), (KEY, "for:lead"))
        self.assertIn("No ghost can take it as it stands", note["text"])
        (line,) = self.lines(p)
        self.assertIn("(on the lead's list: ", line)
        self.assertEqual(len(self.waits(p)), 1)

    def test_one_held_only_for_its_done_when_stays_in_grooming_and_the_lead_is_asked_for_it(self):
        no_done = OWNER.replace("Done when: a test reads a file without a final newline and gets every line.", "")
        p = self.plan(ask(description_html=no_done))
        self.assertEqual(self.filed(p), [])
        (note,) = self.stall(p)
        self.assertNotIn("lane", note, "a lane would take it out of grooming, and the lead would never write its Done when")
        self.assertIn("The lead fixes that itself in grooming", note["text"])
        (line,) = self.lines(p)
        self.assertIn("(the lead fixes it in grooming: it does not say when it is done)", line)
        self.assertEqual([w["ref"] for w in p["groom_words"]], ["ACME-22"], "the lead is asked for its Done when")

    def test_one_someone_has_is_said_and_noted_not_moved(self):
        p = self.plan(ask(labels=["for:lead"]))
        (note,) = self.stall(p)
        self.assertNotIn("lane", note)
        self.assertIn("Whoever has it: start it", note["text"])
        (line,) = self.lines(p)
        self.assertIn("(it waits on the lead or the owner)", line)

    def test_an_ask_the_lead_filed_for_the_owner_is_decided_like_any_item_once_overdue(self):
        """The lead's "file a ticket for X" files a system item, which nothing starts until someone hands it over."""
        made = trackeritems.item("lead/" + "d1" * 16, "ACME", "A parser fix", "Fix it.\n\nAsked by the owner: \"file a ticket for the parser\"\n"
                                 + planner.FOR_THE_OWNER.format("d1d1d1d1"))
        self.gh.state_issue("Tracker", 97, [fx.comment(trackeritems.comment("plane", "lead:" + "e" * 32, fx.TICK_RUN, made, "n"), user=fx.ACTIONS_BOT,
                                                       at=fx.ago(hours=31))])
        filed = tg.GOOD + '<p>Asked by the owner: "file a ticket for the parser"</p><p>Filed by the lead for the owner (request d1d1d1d1).</p>'
        young = self.plan(tg.row(22, system=True, key="lead/" + "d1" * 16, description_html=filed, created_at=fx.ago(hours=3)))
        self.assertEqual((self.filed(young), self.lines(young)), ([], []), "not yet a day: it waits to be handed over, as before")
        p = self.plan(tg.row(22, system=True, key="lead/" + "d1" * 16, description_html=filed, created_at=fx.ago(hours=30)))
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-22"])
        louies = self.plan(tg.row(22, system=True, key="lead/" + "d1" * 16, description_html=filed, created_at=fx.ago(hours=30), assignees=[{"id": tp.MEMBER, "bot": False}]))
        self.assertEqual(self.filed(louies), [], "assigned to a person: theirs")
        (note,) = self.stall(louies)
        self.assertNotIn("lane", note)
        self.assertIn("someone has it", note["text"])

    def test_started_or_in_review_is_not_a_stall(self):
        p = self.plan(ask(state={"name": "In Progress", "group": "started"}, updated_at=fx.ago(hours=1)))
        self.assertEqual((self.lines(p), self.stall(p)), ([], []))
        open_pulls = [{"repo": "app", "number": 91, "title": "Keep a file's last line (ACME-22)", "merged_at": None, "body": "", "created_at": fx.ago(hours=2)}]
        p = self.plan(ask(), open_pulls=open_pulls, policy=tg.pol(NO_ROOM))
        self.assertEqual((self.filed(p), self.lines(p), self.stall(p)), ([], [], []))

    def test_an_item_the_owner_did_not_ask_for_is_not_watched(self):
        p = self.plan(tg.row(21, created_at=fx.ago(days=5)), policy=tg.pol(NO_ROOM))
        self.assertEqual((self.filed(p), self.lines(p), self.stall(p)), ([], [], []))


if __name__ == "__main__":
    unittest.main()
