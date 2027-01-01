"""Where each ask from a call went (docs/meetings.md, "What the digest
holds"; agentlib/wrapup.py `placement`): a replayed call (the
synthetic record of tests/fixtures/portable, the canned model answers of
test_wrapup and items the desk heard live, read through the desk's own
parser) gives every action item and automation ask exactly one owner state:
a ticket that exists, the one founder the call named, or unplaced with why.
A proposal this run asked for is not a ticket until the tracker makes it
one. A founder is only one the record says is a founder (its `founders`
list or the broker's attendance): a guest who speaks is never one. Fixtures
only. The narrowed ticket's replay test is also kept in
src/wrap_up/test_owner_states.py."""

from __future__ import annotations

import copy
import unittest

import test_wrapup as tw
from agentlib import desk, wrapup

HEARD = desk.live_items({"items": [
    # Handed over and started in the call: its ref is where it went.
    {"identity": "live/7100001.1/1", "type": "automation", "title": "Detect the pinned trigger word",
     "quote": "the sample trigger should run without manual input each time", "speaker": "Founder A", "owner": None, "due": None,
     "outward": False, "certainty": "explicit", "state": "started", "ticket": 1, "ref": "app#77"},
]})


# The fixture call with its founders said, as the broker's record gives them.
FOUNDED = dict(tw.RECORD, founders=["Founder A", "Founder B"])


def parts(owners: dict | None = None):
    """test_wrapup's canned answers, with the owners given by title."""
    part_1, part_2 = copy.deepcopy(tw.PART_1), copy.deepcopy(tw.PART_2)
    for entry in part_1 + part_2:
        if entry["title"] in (owners or {}):
            entry["owner"] = owners[entry["title"]]
    return part_1, part_2


def replay(cap: int, owners: dict | None = None, record: dict | None = None):
    """The wrap-up's file step on the fixture call, as scripts/schedule.py
    runs it: build, reconcile what was heard live, propose, render."""
    record = record or FOUNDED
    built = wrapup.build(tw.answer(*parts(owners)), tw.RECORD_TEXT, {"ABC-3", "ABC-40"})
    wrapup.reconcile(built, HEARD, tw.RECORD_TEXT)
    entries = wrapup.tracker_entries(record, built, cap, company="Acme")
    return built, entries, wrapup.placement(record, built, entries), wrapup.render(record, built, entries)


class EveryAskHasAnOwnerState(unittest.TestCase):
    def setUp(self):
        # A cap of 1: the call's other unticketed asks are over this job's limit.
        self.built, self.entries, self.rows, self.digest = replay(1)
        self.by_title = {r["title"]: r for r in self.rows}

    def test_every_live_action_and_automation_ask_gets_exactly_one_state(self):
        asks = [i for i in self.built["items"] if i["type"] in ("action", "automation") and not i.get("superseded_by")]
        self.assertGreaterEqual(len(asks), 6)
        self.assertEqual([(r["line"], r["title"]) for r in self.rows], [(i["line"], i["title"]) for i in asks])
        for row in self.rows:
            self.assertIn(row["state"], wrapup.OWNER_STATES, row)
            field = {"ticket": "ticket", "founder": "founder", "unplaced": "reason"}[row["state"]]
            self.assertTrue(row.get(field), row)
            self.assertEqual([k for k in ("ticket", "founder", "reason") if k in row], [field], row)
        self.assertEqual({r["state"] for r in self.rows}, set(wrapup.OWNER_STATES), "the replayed call exercises all three")

    def test_a_ticket_is_one_the_tracker_has_or_one_handed_over_live_with_its_ref(self):
        self.assertEqual(self.by_title["Build a 15% sample offer"], {"line": 369, "title": "Build a 15% sample offer", "type": "action",
                                                                     "state": "ticket", "ticket": "ABC-3"})
        self.assertEqual(self.by_title["Detect the pinned trigger word without a person"]["ticket"], "app#77")

    def test_this_runs_proposal_is_not_yet_a_ticket(self):
        [proposed] = self.entries
        [row] = [r for r in self.rows if r["line"] == proposed["line"]]
        self.assertEqual(row["state"], "unplaced")
        self.assertEqual(row["proposed"], proposed["identity"])
        self.assertIn("not yet a ticket", row["reason"])
        self.assertNotIn("ticket", row)

    def test_a_named_founder_owns_it_and_their_agents_do_not_make_them_the_owner(self):
        self.assertEqual(self.by_title["Add the offer to trial reminder emails"]["state"], "founder")
        self.assertEqual(self.by_title["Add the offer to trial reminder emails"]["founder"], "Founder A")
        dm = next(r for r in self.rows if r["line"] == 165)
        self.assertNotEqual(dm["state"], "founder", "owner \"Founder B's agents\" is the agents' work, not a founder's")

    def test_an_outward_ask_with_nobody_named_and_one_over_the_limit_are_flagged_unplaced(self):
        outward = self.by_title["Message everyone who said the trigger word"]
        self.assertEqual(outward["state"], "unplaced")
        self.assertIn("outward", outward["reason"])
        over = self.by_title["Compare reach on automated posts with the baseline"]
        self.assertEqual(over["state"], "unplaced")
        self.assertIn("not filed this run", over["reason"])

    def test_with_room_for_every_proposal_only_existing_tickets_are_placed(self):
        _, entries, rows, _ = replay(20)
        self.assertEqual(len(entries), 4)
        self.assertEqual(sorted((r["state"], r.get("ticket") or r.get("founder")) for r in rows if r["state"] != "unplaced"),
                         [("ticket", "ABC-3"), ("ticket", "app#77")])
        # Every proposal is an unplaced ask naming its key, the founder's own (L0369, Founder A's) included.
        self.assertEqual(sorted(r["proposed"] for r in rows if r.get("proposed")), sorted(e["identity"] for e in entries))
        founders = {r["title"]: r for r in rows}["Add the offer to trial reminder emails"]
        self.assertEqual(founders["state"], "unplaced")
        self.assertIn("for Founder A once it is", founders["reason"])

    def test_a_named_founder_on_a_ticketed_ask_stays_on_its_ticket(self):
        _, _, rows, digest = replay(1, owners={"Build a 15% sample offer": "Founder B"})
        self.assertEqual({r["title"]: r for r in rows}["Build a 15% sample offer"],
                         {"line": 369, "title": "Build a 15% sample offer", "type": "action", "state": "ticket", "ticket": "ABC-3"})
        self.assertNotIn("[founder: Founder B]", digest)

    def test_the_digest_shows_each_asks_state_with_its_source_lines(self):
        section = self.digest.split("## Where each ask went")[1].split("\n## ")[0]
        lines = [line for line in section.splitlines() if line.startswith("- ")]
        self.assertEqual(len(lines), len(self.rows))
        for line, row in zip(lines, self.rows):
            self.assertRegex(line, r"\[src: L[0-9]{4}\]")
            self.assertIn(f"[{row['state']}: ", line)
        self.assertIn("[ticket: ABC-3]", section)
        self.assertIn("[founder: Founder A]", section)
        self.assertIn("[ticket: app#77]", section)
        self.assertIn("[unplaced: an outward action", section)
        [proposed] = [line for line in lines if "not yet a ticket" in line]
        self.assertIn(f"; {self.entries[0]['identity']}]", proposed)
        self.assertNotIn(f"[ticket: {self.entries[0]['identity']}", section)


class AmbiguousOwners(unittest.TestCase):
    """An owner that names no single founder of the call never hides a
    ticket or an unplaced ask behind a 'founder' state."""

    def test_a_team_or_two_founders_together_name_no_founder(self):
        _, _, rows, digest = replay(1, owners={"Build a 15% sample offer": "Marketing",
                                               "Compare reach on automated posts with the baseline": "Founder A and Founder B",
                                               "Message everyone who said the trigger word": "the founders"})
        by_title = {r["title"]: r for r in rows}
        self.assertEqual((by_title["Build a 15% sample offer"]["state"], by_title["Build a 15% sample offer"]["ticket"]), ("ticket", "ABC-3"))
        joint = by_title["Compare reach on automated posts with the baseline"]
        self.assertEqual(joint["state"], "unplaced")
        self.assertIn('"Founder A and Founder B", which names no single founder', joint["reason"])
        self.assertEqual(by_title["Message everyone who said the trigger word"]["state"], "unplaced")
        self.assertNotIn("[founder: Marketing]", digest)

    def test_the_records_own_founders_list_wins_over_the_speakers(self):
        record = dict(tw.RECORD, founders=["Founder B"])
        _, _, rows, _ = replay(1, record=record)
        self.assertEqual({r["title"]: r for r in rows}["Add the offer to trial reminder emails"]["state"], "unplaced",
                         "Founder A is not on this call's founders list")

    def test_named_founder_is_one_exact_name_of_the_calls_founders(self):
        founders = {"Founder A", "Founder B"}
        self.assertEqual(wrapup.named_founder(" founder  a ", founders), "Founder A")
        for nobody in (None, "", "the group", "We", "Marketing", "Founder A and Founder B", "Founder A, Founder B", "Founder B's agents",
                       "VECTOR", "owner unclear"):
            self.assertIsNone(wrapup.named_founder(nobody, founders), nobody)

    def test_the_agents_are_never_founders_even_on_the_list(self):
        self.assertEqual(wrapup.founders_of({"founders": ["Founder A", "VECTOR", "", None]}), {"Founder A"})


class AGuestWhoSpeaksIsNoFounder(unittest.TestCase):
    """Founder status needs the record's evidence (its `founders` list or the
    broker's attendance); a speaker the call quotes may be a guest. Replays
    where the same non-founder is both a speaker and an ask's owner."""

    GUEST = {"Add the offer to trial reminder emails": "Founder A", "Build a 15% sample offer": "Founder B"}

    def test_with_no_founders_in_the_record_a_speaker_who_owns_an_ask_is_not_a_founder(self):
        # Founder A and Founder B both speak in the record and both own an ask; nothing says either is a founder.
        built, _, rows, digest = replay(1, owners=self.GUEST, record=tw.RECORD)
        self.assertIn("Founder A", {i["speaker"] for i in built["items"]})
        self.assertEqual({r["state"] for r in rows} - {"ticket", "unplaced"}, set())
        by_title = {r["title"]: r for r in rows}
        self.assertEqual((by_title["Build a 15% sample offer"]["state"], by_title["Build a 15% sample offer"]["ticket"]), ("ticket", "ABC-3"))
        guest = by_title["Add the offer to trial reminder emails"]
        self.assertEqual(guest["state"], "unplaced")
        self.assertIn("the record names no founders to check it against", guest["reason"])
        self.assertNotIn("[founder: ", digest)
        self.assertEqual(wrapup.founders_of(tw.RECORD), set())

    def test_a_guest_who_speaks_and_owns_an_ask_is_not_on_the_founders_list(self):
        # Founder A speaks and owns the ask, but this call's founders are someone else.
        _, _, rows, _ = replay(1, owners=self.GUEST, record=dict(tw.RECORD, founders=["Dana"]))
        guest = {r["title"]: r for r in rows}["Add the offer to trial reminder emails"]
        self.assertEqual(guest["state"], "unplaced")
        self.assertIn("which names no single founder", guest["reason"])

    def test_the_brokers_attendance_names_the_founders(self):
        record = dict(tw.RECORD, attendance={"present": ["Dana"], "absent": ["Sam"]})
        self.assertEqual(wrapup.founders_of(record), {"Dana", "Sam"})
        _, _, rows, _ = replay(1, owners={"Add the offer to trial reminder emails": "Dana",
                                          "Message everyone who said the trigger word": "Founder A"}, record=record)
        by_title = {r["title"]: r for r in rows}
        self.assertEqual((by_title["Add the offer to trial reminder emails"]["state"], by_title["Add the offer to trial reminder emails"].get("founder")),
                         ("founder", "Dana"))
        self.assertEqual(by_title["Message everyone who said the trigger word"]["state"], "unplaced", "Founder A spoke, but is not in the attendance")

    def test_an_unsure_attendance_names_nobody(self):
        self.assertEqual(wrapup.founders_of(dict(tw.RECORD, attendance={"unsure": "unnamed_participant"})), set())


if __name__ == "__main__":
    unittest.main()
